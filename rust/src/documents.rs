//! Human document reads authorize the stored kind before fetching any content.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

fn area(kind: &str) -> Result<&'static str, ApiError> {
    match kind {
        "note" => Ok("notes"),
        "memory" => Ok("memory_sync"),
        "project" => Ok("projects"),
        _ => Err(invalid()),
    }
}

async fn context(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    identity: &str,
) -> Result<(Uuid, &'static str), ApiError> {
    // Profile authenticates this metadata lookup; the stored kind then decides actual app access.
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    let notes_only = match &tx.session.device {
        Device::Desktop { app, .. } if app == "notes" => true,
        Device::Desktop { .. } => return Err(crate::access::Error::Scope.into()),
        _ => false,
    };
    let id = Uuid::parse_str(identity).map_err(|_| {
        if matches!(
            tx.session.device,
            Device::Mobile(_) | Device::Desktop { .. }
        ) {
            ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden.")
        } else {
            invalid()
        }
    })?;
    let kind: Option<String> = sqlx::query_scalar(
        "SELECT kind FROM documents WHERE id=$1 AND NOT deleted AND (NOT $2 OR kind='note')",
    )
    .bind(id)
    .bind(notes_only)
    .fetch_optional(tx.connection())
    .await?;
    let kind = kind.ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?;
    let area = area(&kind)?;
    if tx.session.device != Device::Browser && !tx.session.capabilities.iter().any(|v| v == area) {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok((id, area))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    reject_retired_scope(&uri)?;
    let (id, area) = context(&db, &headers, &Method::GET, &identity).await?;
    let slot = crate::notes::work_slot().await?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND NOT deleted AND kind=$2")
        .bind(id).bind(match area {"notes"=>"note","memory_sync"=>"memory",_=>"project"}).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    tx.commit().await?;
    let export = uri.path().ends_with("/export");
    let response = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = file_read::public(row.0);
        if export {
            let label = if row["kind"] == "memory" {
                "Erinnerung-"
            } else {
                "Notiz-"
            };
            let name = format!("attachment; filename=\"Lumen-{label}{id}.md\"");
            Response::builder()
                .header("content-type", "text/markdown; charset=utf-8")
                .header("content-disposition", name)
                .header("content-security-policy", "default-src 'none'; sandbox")
                .body(axum::body::Body::from(format!(
                    "# {}\n\n{}\n",
                    row["title"].as_str().unwrap_or(""),
                    row["body"].as_str().unwrap_or("")
                )))
                .expect("validated UUID and constant headers")
        } else {
            if row["kind"] == "note" {
                row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
            }
            Json(row).into_response()
        }
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Eintrag konnte nicht verarbeitet werden.",
        )
    })?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let visible: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND NOT deleted)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    tx.commit().await?;
    Ok(response)
}

enum Reference {
    Id(Uuid),
    Path(String),
}

fn reference(raw: &str, base: Option<&str>) -> Option<Reference> {
    let mut url = raw
        .trim_start_matches(|c: char| c <= ' ')
        .replace(['\t', '\r', '\n'], "");
    if let Some(colon) = url.find(':')
        && colon > 0
        && url.as_bytes()[0].is_ascii_alphabetic()
        && url[..colon]
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'-' | b'.'))
    {
        return None;
    }
    if url.starts_with("//") {
        let end = url[2..]
            .find(['/', '?', '#'])
            .map(|v| v + 2)
            .unwrap_or(url.len());
        if end > 2 {
            return None;
        }
        url = url[2..].to_owned();
    }
    let url = url.split('#').next().unwrap_or("");
    let (path, query) = url.split_once('?').unwrap_or((url, ""));
    if let Some((_, value)) = form_urlencoded::parse(query.as_bytes())
        .find(|(key, value)| key == "document" && !value.is_empty())
        && let Ok(id) = Uuid::parse_str(&value)
    {
        return Some(Reference::Id(id));
    }
    let base = base?;
    if path.is_empty() || path.starts_with('/') {
        return None;
    }
    let path = percent_encoding::percent_decode_str(path).decode_utf8_lossy();
    if path.starts_with('/') || path.contains(['\0', '\\']) {
        return None;
    }
    let dir = base.rsplit_once('/').map(|(dir, _)| dir).unwrap_or("");
    let joined = format!("{dir}/{path}");
    let mut parts = Vec::new();
    for part in joined.split('/') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|v| *v != "..") => {
                parts.pop();
            }
            _ => parts.push(part),
        }
    }
    let path = parts.join("/");
    (!path.starts_with("../") && path.ends_with(".md")).then_some(Reference::Path(path))
}

fn references(body: &str, base: Option<&str>) -> (Vec<Uuid>, Vec<String>) {
    let mut ids = Vec::new();
    let mut paths = Vec::new();
    let mut offset = 0;
    let mut count = 0;
    let bytes = body.as_bytes();
    while count < 100 {
        let Some(start) = body[offset..].find('[').map(|v| offset + v) else {
            break;
        };
        if start > 0 && bytes[start - 1] == b'!' {
            offset = start + 1;
            continue;
        }
        let Some(end) = body[start + 1..].find([']', '\n']).map(|v| start + 1 + v) else {
            break;
        };
        if bytes[end] != b']' || bytes.get(end + 1) != Some(&b'(') {
            offset = end + 1;
            continue;
        }
        let Some(close) = body[end + 2..].find([')', '\n']).map(|v| end + 2 + v) else {
            break;
        };
        offset = close + 1;
        if bytes[close] != b')' || close == end + 2 {
            continue;
        }
        count += 1;
        match reference(&body[end + 2..close], base) {
            Some(Reference::Id(id)) => ids.push(id),
            Some(Reference::Path(path)) => paths.push(path),
            None => {}
        }
    }
    (ids, paths)
}

pub(crate) async fn connections(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    let (id, area) = context(&db, &headers, &Method::GET, &identity).await?;
    let slot = crate::notes::work_slot().await?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,body,note_path FROM documents WHERE id=$1 AND NOT deleted").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    let owner = crate::file_upload::Owner::row(&row)?;
    let body: String = row.try_get("body")?;
    let base: Option<String> = row.try_get("note_path")?;
    tx.commit().await?;
    let (ids, paths) = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        references(&body, base.as_deref())
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Verknüpfungen konnten nicht gelesen werden.",
        )
    })?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND NOT deleted AND data_owner=$2::text::lumen_data_owner)").bind(id).bind(owner.sql()).fetch_one(tx.connection()).await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND (id=ANY($2) OR note_path=ANY($3)) ORDER BY title,id LIMIT 100")
        .bind(owner.sql()).bind(ids).bind(paths).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(Value::Array(rows.into_iter().map(|v| v.0).collect())))
}
