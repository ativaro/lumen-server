//! OCR text is copied only from its current authorized source, with a stable receipt ID.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    drive_edit,
    file_upload::Owner,
    photo_catalog::{ELIGIBLE, mimes},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;
fn collection(body: &Value, id: Uuid) -> Result<(String, String), ApiError> {
    let value = match &body["collection"] {
        Value::Null => "",
        Value::String(s) => s,
        _ => return Err(invalid()),
    };
    let path = if value.is_empty() {
        format!("{id}.md")
    } else {
        format!("{value}/{id}.md")
    };
    if path.chars().count() > 512
        || value.trim() != value
        || path.starts_with('/')
        || path.contains('\\')
        || path.chars().any(|c| c < ' ')
        || path
            .split('/')
            .any(|p| p.is_empty() || p.starts_with('.') || p.trim() != p || p.len() > 200)
        || path.split('/').next() == Some("attachments")
    {
        return Err(invalid());
    }
    Ok((value.into(), path))
}
/// Reviewed Mobile route grants of the OCR note transfer.
const MOBILE: &[&str] = &["photos", "notes", "tasks"];

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let task = request
        .uri()
        .path()
        .strip_prefix("/api/photos/text/")
        .and_then(|v| v.strip_suffix("/note"))
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let headers = request.headers().clone();
    let mut initial = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    crate::photo_submit::mobile_grants(&mut initial, db.origin(), MOBILE).await?;
    initial.commit().await?;
    let raw = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 1024 * 1024),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    if body.as_object().is_none_or(|o| {
        o.keys().any(|k| {
            !matches!(
                k.as_str(),
                "request_id" | "title" | "text" | "collection" | "ai_allowed" | "ai_override"
            )
        })
    }) {
        return Err(invalid());
    }
    for key in ["ai_allowed", "ai_override"] {
        if !body[key].is_null() {
            drive_edit::boolean(&body, key, None)?;
        }
    }
    let request = drive_edit::id(&body, "request_id")?.ok_or_else(invalid)?;
    let id = Uuid::new_v5(&task, request.to_string().as_bytes());
    let (collection, path) = collection(&body, id)?;
    let title = body["title"]
        .as_str()
        .filter(|v| !v.is_empty() && v.chars().count() <= 200)
        .ok_or_else(invalid)?;
    let text = body["text"]
        .as_str()
        .filter(|v| !v.is_empty() && v.chars().count() <= 160000)
        .ok_or_else(invalid)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    crate::photo_submit::mobile_grants(&mut tx, db.origin(), MOBILE).await?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,media_file,to_jsonb(t)->>'updated' AS updated FROM tasks t WHERE id=$1 AND kind='photo_ocr' AND state='completed'").bind(task).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Abgeschlossene Texterkennung nicht gefunden."))?;
    let owner = Owner::row(&row)?;
    for lock in [format!("memory-sync:{}", owner.key()), owner.key()] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(lock)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,false)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|_| Error::Scope)?;
    let source: Uuid = row.try_get("media_file")?;
    let sql = format!(
        "SELECT version FROM files f WHERE f.id=$2 AND f.data_owner=$3::text::lumen_data_owner AND {ELIGIBLE}"
    );
    let version: i32 = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(source)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Die erkannte Fotoversion wurde inzwischen ersetzt oder entfernt.",
        ))?;
    let mut timestamp = json!({"updated":row.try_get::<String,_>("updated")?});
    timestamp = crate::drive::public_row(SqlJson(timestamp));
    let content = format!(
        "{}\n\n---\n\nQuelle: [Foto in Lumen Fotos öffnen](?app=photos&photo={source}) · Dateiversion {version}\n\nLokal erkannt am: {} · Tesseract (Deutsch/Englisch). Text vor Übernahme bearbeitbar.\n",
        text.trim_end(),
        timestamp["updated"].as_str().ok_or(Error::Database)?
    );
    let content = crate::english::say(crate::english::chosen(&mut tx).await?, &content);
    let previous=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1").bind(id).fetch_optional(tx.connection()).await?;
    let row = if let Some(row) = previous {
        if row.0["body"] != content
            || row.0["title"] != title
            || row.0["collection"] != collection
            || row.0["deleted"] == true
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Übernahme wurde bereits mit anderen Daten gespeichert.",
            ));
        }
        row.0
    } else {
        let destination = Owner(tx.session.id, None);
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(destination.key())
            .execute(tx.connection())
            .await?;
        let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND note_path=$2 AND id!=$3)").bind(destination.sql()).bind(&path).bind(id).fetch_one(tx.connection()).await?;
        if exists {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "In dieser Sammlung gibt es bereits eine Notiz mit demselben Dateinamen.",
            ));
        }
        let row=sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,ai_override) VALUES($1,$2::text::lumen_data_owner,$3,'note',$4,$5,$6,false) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(documents)||jsonb_build_object('can_write',true)").bind(id).bind(destination.sql()).bind(tx.session.id).bind(title).bind(&content).bind(&path).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Diese Übernahme wurde bereits mit anderen Daten gespeichert."))?;
        drive_edit::event(
            &mut tx,
            &destination,
            "document.changed",
            json!({"id":id,"kind":"note","revision":1}),
        )
        .await?;
        row.0
    };
    crate::photo_submit::mobile_grants(&mut tx, db.origin(), MOBILE).await?;
    tx.commit().await?;
    Ok(Json(crate::file_read::public(row)))
}
