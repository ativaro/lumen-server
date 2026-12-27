//! Revision-bound explicit context; copies retain evidence, references defer content reading.
pub(crate) mod report;
pub(crate) mod selection;
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    task_read,
};
use axum::http::{HeaderMap, StatusCode};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Clone, Deserialize, Serialize)]
pub(crate) struct Source {
    pub id: Uuid,
    pub kind: String,
    pub revision: Value,
    #[serde(default = "reference")]
    pub mode: String,
}
fn reference() -> String {
    "reference".into()
}
impl Source {
    /// A reference to a note is the note, whichever version it has by now; a copy is the text the person confirmed.
    pub(crate) fn named(&self) -> bool {
        self.kind == "note" && self.mode == "reference"
    }
    pub(crate) fn normalize(&mut self) -> Result<(), ApiError> {
        let revision = crate::project_collections::revision(&self.revision)?;
        if revision > i64::from(i32::MAX)
            || !matches!(self.kind.as_str(), "note" | "conversation" | "file")
            || !matches!(self.mode.as_str(), "reference" | "copy")
        {
            return Err(invalid());
        }
        self.revision = json!(revision);
        Ok(())
    }
}

async fn area(tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,$2)")
            .bind(device)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    Ok(())
}

async fn scalars(
    tx: &mut RequestTransaction,
    refs: &[Source],
    ids: &[Uuid],
    destination: &Owner,
    origin: &str,
) -> Result<Value, ApiError> {
    bounded(tx, refs, ids, destination, origin, false).await
}

/// `whole` keeps a copy complete instead of refusing one that spans several portions.
async fn bounded(
    tx: &mut RequestTransaction,
    refs: &[Source],
    ids: &[Uuid],
    destination: &Owner,
    origin: &str,
    whole: bool,
) -> Result<Value, ApiError> {
    if !ids.is_empty() {
        let kinds: Vec<String> =
            sqlx::query_scalar("SELECT DISTINCT kind FROM documents WHERE id=ANY($1)")
                .bind(ids)
                .fetch_all(tx.connection())
                .await?;
        for kind in kinds {
            area(
                tx,
                match kind.as_str() {
                    "note" => "notes",
                    "memory" => "memory_sync",
                    _ => "projects",
                },
            )
            .await?;
        }
    }
    let mut result = Vec::new();
    let mut total = 0;
    let limit = if whole { i32::MAX } else { 60001 };
    for source in refs {
        let query = match source.kind.as_str() {
            "note" => {
                "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'revision',revision,'allowed',ai_allowed,'text',CASE WHEN $2 THEN left(body,$3) ELSE '' END) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
            }
            "conversation" => {
                "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'revision',context_revision,'allowed',true,'text',CASE WHEN $2 THEN left(value,$3) ELSE '' END,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT *, 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed') source"
            }
            _ => return Err(invalid()),
        };
        area(
            tx,
            if source.kind == "note" {
                "notes"
            } else {
                "tasks"
            },
        )
        .await?;
        let row: SqlJson<Value> = sqlx::query_scalar(query)
            .bind(source.id)
            .bind(source.mode == "copy")
            .bind(limit)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                if source.kind == "note" {
                    "Die Kontextnotiz ist nicht mehr freigegeben."
                } else {
                    "Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben."
                },
            ))?;
        if row.0["allowed"] != true {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
            ));
        }
        let named = source.named();
        if !named && row.0["revision"] != source.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                if source.kind == "note" {
                    "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen."
                } else {
                    "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen."
                },
            ));
        }
        tx.lock_project_material(&source.kind, source.id).await?;
        if source.kind == "conversation" {
            if let Some(device) = crate::task_create::audio_app(tx) {
                // audio: the conversation is read as the account under the device's `tasks` area.
                crate::task_create::audio_area(tx, device, "tasks").await?;
            } else {
                task_read::result_area(tx, source.id, origin, "tasks").await?;
            }
        }
        task_read::audience(
            tx,
            row.0["owner"].as_str().ok_or_else(invalid)?,
            &destination.sql(),
        )
        .await?;
        let current: Option<SqlJson<Value>> = sqlx::query_scalar(query)
            .bind(source.id)
            .bind(source.mode == "copy")
            .bind(limit)
            .fetch_optional(tx.connection())
            .await?;
        // Somebody may have gone on writing in a named note until the lock stood.
        let row = current
            .filter(|current| {
                current.0 == row.0
                    || named
                        && ["owner", "allowed"]
                            .iter()
                            .all(|key| current.0[*key] == row.0[*key])
            })
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Die Quelle wurde geändert oder entzogen.",
            ))?;
        let text = row.0["text"].as_str().ok_or_else(invalid)?;
        if !whole && text.chars().count() > 60000 {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Diese Quelle wird abschnittsweise gelesen. Bitte als Verweis hinzufügen, damit weitere Abschnitte erreichbar bleiben.",
            ));
        }
        total += text.chars().count();
        if !whole && total > 60000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die gewählten Inhalte überschreiten 60.000 Zeichen.",
            ));
        }
        let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
        value["title"] = row.0["title"].clone();
        value["revision"] = row.0["revision"].clone();
        if source.mode == "copy" {
            value["text"] = json!(text);
        }
        if let Some(evidence) = row.0.get("evidence") {
            value["evidence"] = evidence.clone();
        }
        result.push(value);
    }
    Ok(json!(result))
}

pub(crate) async fn file_row(
    tx: &mut RequestTransaction,
    source: &Source,
    destination: &Owner,
    origin: &str,
) -> Result<Value, ApiError> {
    if matches!(tx.session.device, Device::Paired(_)) {
        if source.mode != "reference" || !tx.session.capabilities.iter().any(|c| c == "artifacts") {
            return Err(crate::access::Error::Scope.into());
        }
    } else if let Some(device) = crate::task_create::audio_app(tx) {
        // audio: the Audio Studio device holds the file's concrete source area.
        crate::task_create::audio_file(tx, device, source.id).await?;
    } else if let Device::Desktop { id, app } = &tx.session.device
        && app == "code"
    {
        // The Code app holds the file's concrete source areas, as its former producer did.
        let device = *id;
        let file = json!({"kind":"file","id":source.id.to_string()});
        crate::code_authoring::source_access(tx, device, &[], &[file]).await?;
    } else if !matches!(tx.session.device, Device::Worker) {
        // The worker rechecks a stored selection as its actor; the running task's device and
        // app grants are its body's own checks.
        crate::file_read::authorize(tx, source.id, false).await?;
    }
    source_file(tx, source, destination, origin).await
}

pub(crate) async fn source_file(
    tx: &mut RequestTransaction,
    source: &Source,
    destination: &Owner,
    origin: &str,
) -> Result<Value, ApiError> {
    let binding = crate::file_read::binding(tx, source.id).await?;
    let (row, _) = crate::file_read::file(tx, source.id, binding, origin).await?;
    if row["trashed"] != false {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Die Kontextdatei ist nicht mehr freigegeben.",
        ));
    }
    if row["version"] != source.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dateiversion stimmt nicht überein.",
        ));
    }
    // Explicit object shares are sufficient for a personal answer, but not a shared project result.
    if !(row["purpose"] == "user" && destination.1.is_none() && destination.0 == tx.session.id) {
        let owner: String = sqlx::query_scalar("SELECT data_owner::text FROM files WHERE id=$1")
            .bind(source.id)
            .fetch_one(tx.connection())
            .await?;
        task_read::audience(tx, &owner, &destination.sql()).await?;
    }
    sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended((data_owner).user_id::text||coalesce('/'||(data_owner).project_id::text,''),0)) FROM files WHERE id=$1")
        .bind(source.id).execute(tx.connection()).await?;
    let current = crate::file_read::file(tx, source.id, binding, origin)
        .await?
        .0;
    if [
        "version",
        "sha256",
        "size",
        "data_owner",
        "purpose",
        "trashed",
    ]
    .iter()
    .any(|k| row[*k] != current[*k])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontextdatei wurde während des Lesens geändert oder entzogen.",
        ));
    }
    Ok(current)
}

pub(crate) async fn paired_file(
    tx: &mut RequestTransaction,
    task: &Value,
    source: &Source,
    origin: &str,
) -> Result<Value, ApiError> {
    let Device::Paired(device) = tx.session.device else {
        return Err(invalid());
    };
    if task["target"] != device.to_string()
        || !tx.session.capabilities.iter().any(|c| c == "artifacts")
        || !task["attachments"].as_array().is_some_and(|refs| {
            refs.iter().any(|r| {
                r["kind"] == "file"
                    && r["id"] == source.id.to_string()
                    && r["revision"] == source.revision
                    && r["mode"] == "reference"
            })
        })
    {
        return Err(ApiError(
            axum::http::StatusCode::FORBIDDEN,
            task_read::DENIED,
        ));
    }
    source_file(tx, source, &Owner(tx.session.id, None), origin).await
}

pub(crate) async fn scalar_copy(
    tx: &mut RequestTransaction,
    source: &Source,
    origin: &str,
) -> Result<Value, ApiError> {
    let mut source = source.clone();
    if source.kind == "note" {
        // The task names the note; the device is given it as it stands.
        let now: Option<i32> = sqlx::query_scalar("SELECT revision FROM documents WHERE id=$1")
            .bind(source.id)
            .fetch_optional(tx.connection())
            .await?;
        source.revision = now.map_or(source.revision, |now| json!(now));
    }
    source.mode = "copy".into();
    Ok(scalars(tx, &[source], &[], &Owner(tx.session.id, None), origin).await?[0].clone())
}

pub(crate) fn metadata_fallback(
    row: &Value,
    mut result: Result<Value, crate::document_source::Error>,
    supported: bool,
) -> Result<Value, crate::document_source::Error> {
    use crate::document_source::Error;
    if !supported {
        if let Err(Error::Decoder(code)) = result {
            result = Ok(
                json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false},"inspection_error":code}),
            );
        }
        if let Ok(value) = &mut result {
            let display = format!(
                "{{\"name\": {}, \"mime\": {}, \"size\": {}, \"version\": {}, \"sha256\": {}}}",
                row["name"], row["mime"], row["size"], row["version"], row["sha256"]
            );
            value["text"] = json!(format!(
                "Verified file metadata only; contents have not been read or transcribed. Do not infer speech, topic or purpose from the filename. {}\n{}",
                display,
                value["text"].as_str().ok_or_else(invalid)?
            ));
        }
    }
    result
}

pub(crate) async fn validate(
    tx: &mut RequestTransaction,
    refs: &[Source],
    ids: &[Uuid],
    destination: &Owner,
    origin: &str,
) -> Result<(), ApiError> {
    scalars(tx, &[], ids, destination, origin).await?;
    for source in refs {
        if source.kind == "file" {
            file_row(tx, source, destination, origin).await?;
        } else {
            let reference = Source {
                mode: "reference".into(),
                ..source.clone()
            };
            scalars(
                tx,
                std::slice::from_ref(&reference),
                &[],
                destination,
                origin,
            )
            .await?;
        }
    }
    Ok(())
}

/// Who reopens the source transaction after a document was read without one.
#[derive(Clone, Copy)]
pub(crate) enum Reopen<'a> {
    Session(&'a HeaderMap),
    Mcp(crate::access::McpIdentity),
    /// A tool call proves its receipt and device grant again.
    Tool(&'a [u8]),
    /// The reader of a Code project (`true`: its paired bridge).
    Code(&'a HeaderMap, bool),
}
impl Reopen<'_> {
    async fn begin(&self, db: &Database) -> Result<RequestTransaction, ApiError> {
        match self {
            Self::Mcp(caller) => {
                let mut tx = caller.begin(db, Some("tasks")).await?;
                crate::task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
                Ok(tx)
            }
            Self::Session(headers) => crate::task_create::source_admission(db, headers).await,
            Self::Tool(proof) => crate::mail_folders::Principal::Tool(proof).begin(db).await,
            Self::Code(headers, bridge) => {
                crate::code_runtime::source_reader(db, headers, *bridge).await
            }
        }
    }
}

pub(crate) async fn prepare(
    db: &Database,
    tx: RequestTransaction,
    reopen: Reopen<'_>,
    refs: &[Source],
    destination: &Owner,
) -> Result<(RequestTransaction, Value), crate::document_source::Error> {
    snapshots(db, tx, reopen, refs, destination, false).await
}

/// The materials of a Code turn: a copy is read completely, portion after portion, and its
/// evidence names the digest of the whole text.
pub(crate) async fn prepare_whole(
    db: &Database,
    tx: RequestTransaction,
    reopen: Reopen<'_>,
    refs: &[Source],
    destination: &Owner,
) -> Result<(RequestTransaction, Value), crate::document_source::Error> {
    snapshots(db, tx, reopen, refs, destination, true).await
}

async fn snapshots(
    db: &Database,
    mut tx: RequestTransaction,
    reopen: Reopen<'_>,
    refs: &[Source],
    destination: &Owner,
    whole: bool,
) -> Result<(RequestTransaction, Value), crate::document_source::Error> {
    use crate::document_source;
    use sha2::{Digest, Sha256};
    let digest = |text: &str| -> String {
        Sha256::digest(text.as_bytes())
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect()
    };
    let mut items = Vec::new();
    let mut total = 0;
    for source in refs {
        let value = if source.kind != "file" {
            let mut value = bounded(
                &mut tx,
                std::slice::from_ref(source),
                &[],
                destination,
                db.origin(),
                whole,
            )
            .await?[0]
                .clone();
            if whole && source.mode == "copy" {
                value["evidence"]["snapshot_sha256"] =
                    json!(digest(value["text"].as_str().unwrap_or("")));
            }
            value
        } else {
            let row = file_row(&mut tx, source, destination, db.origin()).await?;
            let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
            value["title"] = row["name"].clone();
            if source.mode == "copy" {
                let reading = document_source::capability(&row);
                let (mut text, mut offset) = (String::new(), 0u64);
                let evidence = loop {
                    let prepared = if reading.supported {
                        crate::document_index::prepared(&mut tx, &row, reading.format, offset)
                            .await?
                    } else {
                        None
                    };
                    let (cached, resume) =
                        document_source::cached(&row, reading.format, offset, None);
                    let mut result = if let Some(value) = prepared.or(cached) {
                        Ok(value)
                    } else if reading.supported || reading.format == "wav" {
                        let location = tx.file_storage(source.id).await?;
                        tx.commit().await?;
                        let result = document_source::extract(
                            db,
                            location,
                            &row,
                            &reading,
                            offset,
                            None,
                            resume,
                            crate::waiting::WAIT,
                        )
                        .await;
                        tx = reopen.begin(db).await?;
                        result
                    } else {
                        Ok(
                            json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
                        )
                    };
                    result = metadata_fallback(&row, result, reading.supported);
                    let current = file_row(&mut tx, source, destination, db.origin()).await?;
                    if ["sha256", "size", "data_owner", "purpose"]
                        .iter()
                        .any(|key| row[*key] != current[*key])
                        || document_source::capability(&current).format != reading.format
                    {
                        return Err(ApiError(
                            StatusCode::CONFLICT,
                            "Die Kontextdatei wurde während des Lesens geändert oder entzogen.",
                        )
                        .into());
                    }
                    let parsed =
                        document_source::result(&current, result?, reading.format, offset)?;
                    text.push_str(parsed["text"].as_str().unwrap_or(""));
                    match parsed["next_offset"].as_u64() {
                        Some(next) if whole => {
                            if next <= offset {
                                return Err(ApiError(
                                    StatusCode::BAD_GATEWAY,
                                    "Der Dokumentleser hat die Auswahl nicht fortgesetzt.",
                                )
                                .into());
                            }
                            offset = next;
                        }
                        None if whole || parsed["truncated"] != true => {
                            break parsed["evidence"].clone();
                        }
                        _ => {
                            return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY,"Diese Quelle wird abschnittsweise gelesen. Bitte als Verweis hinzufügen, damit weitere Abschnitte erreichbar bleiben.").into());
                        }
                    }
                };
                value["evidence"] = evidence;
                if whole {
                    value["evidence"]["snapshot_sha256"] = json!(digest(&text));
                }
                value["text"] = json!(text);
                if !reading.supported {
                    value["evidence"]["metadata_only"] = json!(true);
                }
            }
            value
        };
        total += value["text"]
            .as_str()
            .map(|s| s.chars().count())
            .unwrap_or(0);
        if !whole && total > 60000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die gewählten Inhalte überschreiten 60.000 Zeichen.",
            )
            .into());
        }
        items.push(value);
    }
    Ok((tx, json!(items)))
}
