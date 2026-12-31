//! Revalidate the original, the currently published variant and any linked task under RLS.
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::collections::HashMap;
use uuid::Uuid;

use crate::{
    access::RequestTransaction,
    api::ApiError,
    file_read,
    photo_catalog::{ALIASES, FORMATS},
};

pub(crate) const MISSING: ApiError =
    ApiError(StatusCode::NOT_FOUND, "Fotovorschau nicht verfügbar.");
const TRACKED: &[&str] = &[
    "id",
    "family",
    "version",
    "revision",
    "purpose",
    "author_id",
    "data_owner",
    "mime",
    "current",
    "trashed",
    "size",
    "sha256",
    "storage_target",
    "storage_key",
    "saved_from",
];
pub struct Variant {
    pub id: Uuid,
    pub row: Value,
    pub stamp: Value,
    pub binding: Option<Uuid>,
    pub bound: bool,
}
pub async fn snapshot(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    kind: &str,
    origin: &str,
) -> Result<HashMap<Uuid, Variant>, ApiError> {
    let rows=sqlx::query("SELECT f.id AS file_id, v.id, current_role='lumen_app' AND lumen_uid()=$3 AS actor,
       to_jsonb(f) AS original,to_jsonb(v) AS variant,
       ARRAY(SELECT id FROM lumen_file_task_bindings(f.id)) AS ft,ARRAY(SELECT id FROM lumen_file_task_bindings(v.id)) AS vt
       FROM lumen_photo_media($1,$2) v JOIN files f ON f.id=v.saved_from")
       .bind(ids).bind(kind).bind(tx.session.id).fetch_all(tx.connection()).await?;
    if rows.len() != ids.len() {
        return Err(MISSING);
    }
    let mut map = HashMap::with_capacity(rows.len());
    for r in rows {
        if !r.try_get::<bool, _>("actor")? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Die Dateitransaktion gehört nicht zu diesem Benutzer.",
            ));
        }
        let orig: Uuid = r.try_get("file_id")?;
        let id: Uuid = r.try_get("id")?;
        let files: Vec<Uuid> = r.try_get("ft")?;
        let variants: Vec<Uuid> = r.try_get("vt")?;
        if files.len() > 1 || variants.len() > 1 {
            return Err(MISSING);
        }
        let mut a = r.try_get::<SqlJson<Value>, _>("original")?.0;
        let mut v = r.try_get::<SqlJson<Value>, _>("variant")?.0;
        let binding = variants.first().copied();
        let mut bound = false;
        if let Some(task) = files.first() {
            (a, _) = file_read::file(tx, orig, Some(*task), origin).await?;
        }
        if binding.is_some() {
            (v, bound) = file_read::file(tx, id, binding, origin).await?;
        }
        let mime = a["mime"].as_str().unwrap_or("");
        if a["purpose"] != "user"
            || a["current"] != true
            || a["trashed"] != false
            || !(FORMATS.iter().any(|pair| pair.1 == mime)
                || ALIASES.iter().any(|pair| pair.0 == mime))
            || v["purpose"] != "photo_preview"
            || v["saved_from"] != orig.to_string()
        {
            return Err(MISSING);
        }
        let stamp = json!([
            TRACKED.iter().map(|k| &a[*k]).collect::<Vec<_>>(),
            TRACKED.iter().map(|k| &v[*k]).collect::<Vec<_>>(),
            files,
            variants
        ]);
        map.insert(
            orig,
            Variant {
                id,
                row: v,
                stamp,
                binding,
                bound,
            },
        );
    }
    Ok(map)
}
