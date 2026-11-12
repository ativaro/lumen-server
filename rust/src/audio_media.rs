//! R21 Audio Studio readers: processing summary, selected sources, recordings, library and tasks.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    task_read,
    task_sources::Source,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) const AUDIO_MIMES: &[&str] = &[
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mpeg",
    "audio/ogg",
    "audio/webm",
    "audio/mp4",
    "audio/flac",
];
const APP: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
);
const KINDS: &str =
    "kind IN ('transcription','speech','radio_script','meeting_summary') AND NOT dismissed";

/// The former path grant: Audio Studio sessions only; Mobile only with the listed areas.
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    mobile: Option<&[&str]>,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Profile).await?;
    match &tx.session.device {
        Device::Browser => {}
        Device::Desktop { app, .. } if app == "audio" => {}
        Device::Mobile(_) => {
            let areas = mobile.ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
            ))?;
            if !areas
                .iter()
                .all(|area| tx.session.capabilities.iter().any(|v| v == area))
            {
                return Err(crate::access::Error::DeviceCapability.into());
            }
        }
        _ => return Err(APP),
    }
    Ok(tx)
}

fn audio(tx: &RequestTransaction) -> Option<Uuid> {
    match &tx.session.device {
        Device::Desktop { id, .. } => Some(*id),
        _ => None,
    }
}

/// Audio Studio's live app session (`media`) and the original device grant revision.
async fn app(tx: &mut RequestTransaction, device: Uuid, origin: &str) -> Result<i32, ApiError> {
    sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,'media')")
        .bind(device)
        .bind(tx.session.csrf.clone())
        .bind(origin)
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, "Die App-Sitzung oder Gerätefreigabe wurde entzogen."))?;
    revision(tx, device, None).await
}

async fn revision(
    tx: &mut RequestTransaction,
    device: Uuid,
    expected: Option<i32>,
) -> Result<i32, ApiError> {
    sqlx::query_scalar("SELECT lumen_audio_device($1,$2)")
        .bind(device)
        .bind(expected)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Gerätefreigabe wurde geändert oder entzogen.",
            )
        })
}

/// One concrete device area of Audio Studio (`audio_app_access.grant`).
pub(crate) async fn grant(
    tx: &mut RequestTransaction,
    device: Uuid,
    area: &str,
) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
        .bind(device)
        .bind(area)
        .execute(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Eine gewählte Audio-Quelle ist für dieses Gerät nicht freigegeben.",
            )
        })?;
    Ok(())
}

/// `check_reader`: Audio Studio's app reader, otherwise the account/Mobile task-result reader.
pub(crate) async fn reader(tx: &mut RequestTransaction, origin: &str) -> Result<(), ApiError> {
    match audio(tx) {
        Some(device) => app(tx, device, origin).await.map(drop),
        None => task_read::check_reader_area(tx, origin, "tasks").await,
    }
}

/// `audio_records.authorize`: Mobile additionally holds its live `media` grant.
pub(crate) async fn authorize(tx: &mut RequestTransaction, origin: &str) -> Result<(), ApiError> {
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,'media')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, "Die Gerätefreigabe wurde entzogen."))?;
    }
    reader(tx, origin).await
}

/// Processing summary access for the account model catalogue (`provider_models::media`).
pub(crate) async fn processing_access(
    db: &Database,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = begin(db, headers, &Method::GET, Some(&["media"])).await?;
    authorize(&mut tx, db.origin()).await?;
    Ok(tx)
}

pub(crate) async fn processing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let (cfg, models) = crate::provider_models::media(&db, &headers).await?;
    let speech = crate::media_catalog::speech_status();
    let model = if crate::provider::anonymous(&cfg) {
        ""
    } else {
        crate::provider::text(&cfg, "model")
    };
    Ok(Json(json!({
        "transcription": {"ready": speech["ready"], "model": speech["model"], "local": speech["local"]},
        "generation": {"provider": crate::provider::text(&cfg, "provider"), "model": model},
        "models": models.iter().map(|m| json!({"id": m["id"], "name": m["name"], "provider": m["provider"]})).collect::<Vec<_>>(),
    })))
}

fn params(uri: &Uri) -> Result<HashMap<String, String>, ApiError> {
    reject_retired_scope(uri)?;
    let Query(params) = Query::try_from_uri(uri).map_err(|_| invalid())?;
    Ok(params)
}

/// Explicit source capabilities of the Audio device (`code_app_access.source_access`).
pub(crate) async fn source_access(
    tx: &mut RequestTransaction,
    device: Uuid,
    sources: &[Source],
) -> Result<(), ApiError> {
    for source in sources {
        match source.kind.as_str() {
            "note" => crate::task_create::audio_area(tx, device, "memory").await?,
            "conversation" => crate::task_create::audio_area(tx, device, "tasks").await?,
            _ => crate::task_create::audio_file(tx, device, source.id).await?,
        }
    }
    Ok(())
}

/// `context.source_metadata`: the selected reference's title and reading capability.
pub(crate) async fn metadata(
    tx: &mut RequestTransaction,
    source: &Source,
    current_user_file: bool,
) -> Result<Value, ApiError> {
    let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
    let changed = |text| Err(ApiError(StatusCode::CONFLICT, text));
    if source.kind == "file" {
        let row: SqlJson<Value> = sqlx::query_scalar(if current_user_file {
            "SELECT to_jsonb(f) FROM files f WHERE id=$1 AND NOT trashed AND purpose='user' AND current"
        } else {
            "SELECT to_jsonb(f) FROM files f WHERE id=$1 AND NOT trashed"
        })
        .bind(source.id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Die Kontextdatei ist nicht mehr freigegeben.",
        ))?;
        if row.0["version"] != source.revision {
            return changed("Die Dateiversion stimmt nicht überein.");
        }
        value["title"] = row.0["name"].clone();
        let reading = crate::document_source::capability(&row.0).public();
        value
            .as_object_mut()
            .expect("serialized source")
            .extend(reading.as_object().expect("fixed object").clone());
        return Ok(value);
    }
    let note = source.kind == "note";
    let row: (String, i32, bool) = sqlx::query_as(if note {
        "SELECT title,revision,ai_allowed FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
    } else {
        "SELECT title,context_revision,true FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'"
    })
    .bind(source.id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(ApiError(
        StatusCode::NOT_FOUND,
        if note {
            "Die Kontextnotiz ist nicht mehr freigegeben."
        } else {
            "Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben."
        },
    ))?;
    if !row.2 {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
        ));
    }
    if Some(i64::from(row.1)) != source.revision.as_i64() {
        return changed(if note {
            "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen."
        } else {
            "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen."
        });
    }
    value["title"] = json!(row.0);
    value.as_object_mut().expect("serialized source").extend(
        json!({"supported":true,"readable":null,"format":source.kind,"limits":{"characters":60000},"reason":""})
            .as_object()
            .expect("fixed object")
            .clone(),
    );
    Ok(value)
}

pub(crate) async fn source(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let params = params(&uri)?;
    let mut tx = begin(&db, &headers, &Method::GET, None).await?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    let kind = params
        .get("kind")
        .filter(|k| matches!(k.as_str(), "note" | "file" | "conversation"))
        .ok_or_else(invalid)?
        .clone();
    authorize(&mut tx, db.origin()).await?;
    let revision: Option<i32> = sqlx::query_scalar(match kind.as_str() {
        "note" => "SELECT revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted",
        "file" => "SELECT version FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed",
        _ => "SELECT context_revision FROM tasks WHERE id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed",
    })
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let revision = revision.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Die ausgewählte Quelle ist nicht verfügbar.",
    ))?;
    let source = Source {
        id,
        kind: kind.clone(),
        revision: json!(revision),
        mode: "reference".into(),
    };
    if let Some(device) = audio(&tx) {
        source_access(&mut tx, device, std::slice::from_ref(&source)).await?;
    }
    let mut value = metadata(&mut tx, &source, true).await?;
    if kind != "file" {
        // Metadata checks already validated the bounded text row.
        value["readable"] = json!(true);
    }
    authorize(&mut tx, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(value))
}

/// The Audio device areas usable as library candidates (`audio_app_access.source_areas`).
async fn source_areas(
    tx: &mut RequestTransaction,
    device: Uuid,
) -> Result<Vec<&'static str>, ApiError> {
    let mut available = vec!["tasks"];
    for area in ["memory", "artifacts", "drive", "photos"] {
        sqlx::query("SAVEPOINT audio_area")
            .execute(tx.connection())
            .await?;
        match sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
            .bind(device)
            .bind(area)
            .execute(tx.connection())
            .await
        {
            Ok(_) => available.push(area),
            Err(e) if e.as_database_error().and_then(|e| e.code()).as_deref() == Some("42501") => {
                sqlx::query("ROLLBACK TO SAVEPOINT audio_area")
                    .execute(tx.connection())
                    .await?;
            }
            Err(e) => return Err(task_read::policy(e, task_read::DENIED)),
        }
        sqlx::query("RELEASE SAVEPOINT audio_area")
            .execute(tx.connection())
            .await?;
    }
    Ok(available)
}

pub(crate) async fn library(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let params = params(&uri)?;
    let mut tx = begin(&db, &headers, &Method::GET, Some(&["media"])).await?;
    let name = params.get("name");
    if name.is_some_and(|n| n.chars().count() > 200) {
        return Err(invalid());
    }
    let device = audio(&tx);
    let mut areas = None;
    let mut held = None;
    if let Some(device) = device {
        app(&mut tx, device, db.origin()).await?;
        held = Some(revision(&mut tx, device, None).await?);
        areas = Some(source_areas(&mut tx, device).await?);
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'mime',mime,'size',size,'created',created,'version',version,'sha256',sha256,'area',CASE WHEN lumen_photo_contains(data_owner,folder_id) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END) FROM files WHERE current AND NOT trashed AND mime=ANY($1) AND ($2::text IS NULL OR name=$2) ORDER BY created DESC LIMIT 200")
        .bind(AUDIO_MIMES)
        .bind(name)
        .fetch_all(tx.connection())
        .await?;
    let mobile = matches!(tx.session.device, Device::Mobile(_));
    let mut result = Vec::new();
    for SqlJson(mut row) in rows {
        let area = row["area"].as_str().unwrap_or("").to_owned();
        if areas.as_ref().is_some_and(|a| !a.contains(&area.as_str()))
            || mobile && !tx.session.capabilities.contains(&area)
        {
            continue;
        }
        if !mobile {
            row.as_object_mut().expect("built object").remove("area");
        }
        result.push(crate::drive::public_row(SqlJson(row)));
    }
    if let Some(device) = device {
        app(&mut tx, device, db.origin()).await?;
        revision(&mut tx, device, held).await?;
    }
    tx.commit().await?;
    Ok(Json(json!(result)))
}

pub(crate) async fn tasks(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = begin(&db, &headers, &Method::GET, Some(&["media", "tasks"])).await?;
    let origin = db.origin();
    reader(&mut tx, origin).await?;
    let mobile = matches!(tx.session.device, Device::Mobile(_));
    if mobile {
        authorize(&mut tx, origin).await?;
    }
    let app = audio(&tx).is_some();
    let condition = if app {
        format!("{KINDS} AND actor_id=lumen_uid()")
    } else {
        KINDS.to_owned()
    };
    let candidates: Vec<Uuid> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT id FROM tasks WHERE {condition} ORDER BY created DESC LIMIT 100"
    )))
    .fetch_all(tx.connection())
    .await?;
    let mut visible = Vec::new();
    for id in candidates {
        sqlx::query("SAVEPOINT audio_task")
            .execute(tx.connection())
            .await?;
        match task_read::result_area(&mut tx, id, origin, "tasks").await {
            Ok(_) => visible.push(id),
            Err(error)
                if app
                    && matches!(
                        error.0,
                        StatusCode::FORBIDDEN | StatusCode::NOT_FOUND | StatusCode::CONFLICT
                    ) =>
            {
                sqlx::query("ROLLBACK TO SAVEPOINT audio_task")
                    .execute(tx.connection())
                    .await?;
            }
            Err(error) => return Err(error),
        }
        sqlx::query("RELEASE SAVEPOINT audio_task")
            .execute(tx.connection())
            .await?;
    }
    let selection = if mobile {
        "jsonb_build_object('id',id,'title',title,'state',state,'kind',kind,'revision',revision,'conversation_id',conversation_id)"
    } else {
        "to_jsonb(t)"
    };
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT {selection}||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM tasks t WHERE id=ANY($1) AND {condition} ORDER BY created DESC LIMIT 100"
    )))
    .bind(&visible)
    .fetch_all(tx.connection())
    .await?;
    let result = rows
        .into_iter()
        .map(|SqlJson(row)| crate::task_api::public(row, origin))
        .collect::<Vec<_>>();
    reader(&mut tx, origin).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}
