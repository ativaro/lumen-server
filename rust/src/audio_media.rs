//! R21 Audio Studio readers: processing summary, selected sources, recordings, library and tasks.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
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
    // What a browser calls an .m4a, as a phone records it.
    "audio/x-m4a",
    "audio/flac",
];
pub const APP: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
);
/// The jobs of the Audio Studio: transcriptions, speech and the scripts it asked for (ordinary tasks,
/// `engine_trace.audio`). `radio_script` and `meeting_summary` are the scripts of earlier versions, kept
/// readable; nothing creates them.
const KINDS: &str = "(kind IN ('transcription','speech','radio_script','meeting_summary') OR jsonb_exists(engine_trace,'audio')) AND NOT dismissed";

/// The former path grant: Audio Studio sessions only; Mobile only with the listed areas.
pub async fn begin(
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
pub async fn authorize(tx: &mut RequestTransaction, origin: &str) -> Result<(), ApiError> {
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

pub async fn processing(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (cfg, models) = crate::provider_models::media(&db, &headers).await?;
    let speech = crate::media_catalog::speech_status();
    let model = if crate::provider::anonymous(&cfg) {
        ""
    } else {
        crate::provider::text(&cfg, "model")
    };
    Ok(Json(json!({
        "transcription": {"ready": speech["ready"], "model": speech["model"], "local": speech["local"], "speakers": speech["speakers"]},
        "generation": {"provider": crate::provider::text(&cfg, "provider"), "model": model},
        "models": models.iter().map(|m| json!({"id": m["id"], "name": m["name"], "provider": m["provider"]})).collect::<Vec<_>>(),
    })))
}

fn params(uri: &Uri) -> Result<HashMap<String, String>, ApiError> {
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
    if source.named() {
        value["revision"] = json!(row.1);
    } else if Some(i64::from(row.1)) != source.revision.as_i64() {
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

pub async fn source(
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
pub(crate) async fn source_areas(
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

pub async fn library(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, Some(&["media"])).await?;
    let device = audio(&tx);
    let mut areas = None;
    let mut held = None;
    if let Some(device) = device {
        app(&mut tx, device, db.origin()).await?;
        held = Some(revision(&mut tx, device, None).await?);
        areas = Some(source_areas(&mut tx, device).await?);
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'mime',mime,'size',size,'created',created,'version',version,'sha256',sha256,'area',CASE WHEN folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END) FROM files WHERE current AND NOT trashed AND mime=ANY($1) ORDER BY created DESC LIMIT 200")
        .bind(AUDIO_MIMES)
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

pub async fn tasks(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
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
        .map(|SqlJson(row)| crate::task_api::public(row))
        .collect::<Vec<_>>();
    reader(&mut tx, origin).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}

// Recordings: explicit Audio Studio uploads and their bounded readers.
const RECORDING_MISSING: ApiError =
    ApiError(StatusCode::NOT_FOUND, "Die Aufnahme ist nicht verfügbar.");

/// `media.recording_record`: a current audio file under the actual file reader and device area.
pub(crate) async fn recording(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    content: bool,
) -> Result<Value, ApiError> {
    reader(tx, origin).await?;
    let binding = crate::file_read::binding(tx, id).await?;
    let (row, _) = crate::file_read::file(tx, id, binding, origin).await?;
    if !row["mime"]
        .as_str()
        .is_some_and(|m| AUDIO_MIMES.contains(&m))
        || !matches!(row["purpose"].as_str(), Some("user" | "task_result"))
        || row["trashed"] != false
    {
        return Err(RECORDING_MISSING);
    }
    if let Some(device) = audio(tx) {
        let area: String = sqlx::query_scalar(crate::task_create::AUDIO_FILE_AREA)
            .bind(vec![id])
            .fetch_one(tx.connection())
            .await?;
        grant(tx, device, &area).await?;
        // A shared file additionally needs the device's Drive grant while its bytes are read.
        let own: bool = sqlx::query_scalar("SELECT coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) FROM files WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
        if content && !own {
            grant(tx, device, "drive").await?;
        }
    }
    reader(tx, origin).await?;
    Ok(row)
}

pub async fn recording_info(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, None).await?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    let row = recording(&mut tx, id, db.origin(), false).await?;
    tx.commit().await?;
    Ok(Json(crate::file_read::public(row)))
}

/// The upload's reader at each publication step (`media.upload_recording.authorize`).
pub(crate) async fn upload_reader(
    tx: &mut RequestTransaction,
    origin: &str,
) -> Result<(), ApiError> {
    if let Device::Desktop { id, .. } = tx.session.device {
        app(tx, id, origin).await?;
        grant(tx, id, "drive").await?;
    }
    reader(tx, origin).await
}

pub async fn upload(
    State(db): State<Database>,
    request: axum::extract::Request,
) -> Result<Json<Value>, ApiError> {
    use tokio::io::AsyncSeekExt;
    let params = params(request.uri())?;
    let headers = request.headers().clone();
    begin(&db, &headers, &Method::POST, None)
        .await?
        .commit()
        .await?;
    let name = params
        .get("name")
        .filter(|n| (1..=200).contains(&n.chars().count()))
        .ok_or_else(invalid)?;
    let key = params
        .get("request_id")
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let mime = headers
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .split(';')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    if !AUDIO_MIMES.contains(&mime.as_str()) {
        return Err(ApiError(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "Bitte eine unterstützte Audiodatei auswählen.",
        ));
    }
    let name = name.trim_matches(lumen_memory::unicode::whitespace);
    if name.is_empty()
        || matches!(name, "." | "..")
        || name.chars().any(|c| c < ' ' || c == '/' || c == '\\')
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültiger Dateiname.",
        ));
    }
    let name = crate::file_upload::filename(name)?;
    let mut tx = begin(&db, &headers, &Method::POST, None).await?;
    upload_reader(&mut tx, db.origin()).await?;
    tx.commit().await?;
    let arriving = db.arriving_upload().await?;
    // An already configured separate processing volume; no local fallback.
    let file = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Für Aufnahmen fehlt ein separates Verarbeitungsvolume.",
        ))?;
    let full = |e: std::io::Error| {
        if matches!(e.raw_os_error(), Some(28 | 122)) {
            ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Der Verarbeitungs- oder Zielspeicher ist voll.",
            )
        } else {
            crate::file_storage::UNAVAILABLE
        }
    };
    let room = arriving
        .room(&file, crate::file_upload::announced(&headers))
        .await?;
    let mut file = tokio::fs::File::from_std(file);
    let mut body = request.into_body().into_data_stream();
    let mut size = 0_u64;
    // A recording has no size of its own: what the account may store bounds it.
    let most = crate::file_upload::quota()?;
    while let Some(chunk) = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        futures_util::StreamExt::next(&mut body),
    )
    .await
    .map_err(|_| crate::file_storage::UNAVAILABLE)?
    {
        let chunk = chunk.map_err(|_| invalid())?;
        if chunk.len() as u64 > most - size {
            return Err(ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Der Verarbeitungs- oder Zielspeicher ist voll.",
            ));
        }
        size += chunk.len() as u64;
        crate::file_upload::stage(&mut file, &chunk, &room).await?;
    }
    if size == 0 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die Aufnahme ist leer.",
        ));
    }
    file.sync_all().await.map_err(full)?;
    file.rewind().await.map_err(full)?;
    let slot = db.upload_slot().await?;
    // The task owns its descriptor and transaction even if the HTTP client disconnects.
    crate::telemetry::owned_request(async move {
        let (_slot, _room) = (slot, room);
        let tx = begin(&db, &headers, &Method::POST, None).await?;
        let mut row = tokio::time::timeout(
            std::time::Duration::from_secs(240),
            crate::file_upload::recording(&db, tx, name, mime, file.into_std().await, key, true),
        )
        .await
        .map_err(|_| crate::file_storage::UNAVAILABLE)??;
        row["can_write"] = json!(true);
        Ok::<_, ApiError>(row)
    })
    .await
    .map(Json)
}
