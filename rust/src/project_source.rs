//! Exact project source reads reuse the bounded reader and recheck authority after extraction.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    document_source::{self, Error},
    project_collections, project_sources,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use futures_util::{FutureExt, future::BoxFuture};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// The caller's own session check (its route, app and device grants), repeated after a read
/// outside the transaction.
pub(crate) type Reopen<'r, 'a> =
    &'r (dyn Fn() -> BoxFuture<'a, Result<RequestTransaction, ApiError>> + Send + Sync + 'r);

/// A Projects route reopens through the Projects session check.
pub(crate) fn projects<'a>(
    db: &'a Database,
    headers: &'a HeaderMap,
    method: &'a Method,
    uri: &'a Uri,
) -> impl Fn() -> BoxFuture<'a, Result<RequestTransaction, ApiError>> + Send + Sync {
    move || project_collections::begin(db, headers, method, uri).boxed()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub id: Uuid,
    pub kind: String,
    pub revision: Value,
}

/// Holds a source in the version it was chosen in.
pub async fn check(
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    source: &Source,
    revision: i64,
) -> Result<Value, ApiError> {
    hold(tx, project, source, Some(revision)).await
}

/// Without a `revision` a note is held as it stands (`project_tool::standing`), also when somebody goes on writing
/// in it meanwhile.
pub(crate) async fn hold(
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    source: &Source,
    revision: Option<i64>,
) -> Result<Value, ApiError> {
    if let Some(project) = project {
        project_collections::current(tx, project).await?;
    }
    project_sources::require(tx, &source.kind, source.id).await?;
    let query = match source.kind.as_str() {
        "file" => "SELECT to_jsonb(f)-'taken' FROM files f WHERE id=$1 AND NOT trashed",
        "note" => {
            "SELECT jsonb_build_object('id',id,'title',title,'revision',revision,'ai_allowed',ai_allowed) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
        }
        "conversation" => {
            "SELECT jsonb_build_object('id',id,'title',title,'revision',context_revision,'conversation_id',conversation_id) FROM tasks WHERE id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed"
        }
        _ => return Err(invalid()),
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(source.id)
        .fetch_optional(tx.connection())
        .await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Die Projektquelle ist nicht mehr verfügbar.",
        ))?
        .0;
    if source.kind == "note" && row["ai_allowed"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
        ));
    }
    let now = row[if source.kind == "file" {
        "version"
    } else {
        "revision"
    }]
    .as_i64()
    .ok_or_else(invalid)?;
    if revision.is_some_and(|revision| revision != now) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die ausgewählte Quellenversion stimmt nicht überein.",
        ));
    }
    if let Some(project) = project {
        sqlx::query("SELECT lumen_lock_project_source($1,$2,$3,$4)")
            .bind(project)
            .bind(&source.kind)
            .bind(source.id)
            .bind(now as i32)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(e, "Die Projektquelle ist nicht mehr freigegeben.")
            })?;
    } else {
        tx.lock_project_material(&source.kind, source.id).await?;
    }
    let held: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(source.id)
        .fetch_optional(tx.connection())
        .await?;
    held.map(|held| held.0)
        .filter(|held| {
            *held == row || revision.is_none() && held["ai_allowed"] == row["ai_allowed"]
        })
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Die Quelle wurde geändert oder entzogen.",
        ))
}

pub fn decoder(error: Error) -> Result<Response, ApiError> {
    match error {
        Error::Access(error) => Err(error),
        Error::Decoder(code) => {
            let mut response = ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                crate::document_read::detail(code),
            )
            .into_response();
            response
                .headers_mut()
                .insert("x-lumen-document-error", HeaderValue::from_static(code));
            Ok(response)
        }
    }
}

pub async fn preview(
    State(db): State<Database>,
    Path(project): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let source: Source = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&source.revision)?;
    if revision > i64::from(i32::MAX)
        || !matches!(source.kind.as_str(), "file" | "note" | "conversation")
    {
        return Err(invalid());
    }
    drop(slot);
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
    if source.kind == "file" {
        // An exactly linked file that is no longer the current version is unavailable, as in Python.
        let gone: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM files WHERE id=$2 AND purpose='user' AND current AND NOT trashed) AND EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='file' AND resource_id=$2)")
            .bind(project)
            .bind(source.id)
            .fetch_one(tx.connection())
            .await?;
        if gone {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Die Projektdatei ist nicht mehr verfügbar.",
            ));
        }
    }
    let (tx, mut result) = match content(
        &db,
        tx,
        &projects(&db, &headers, &method, &uri),
        Some(project),
        &source,
        false,
        // Her preview shows the first portion.
        false,
    )
    .await
    {
        Ok(value) => value,
        Err(error) => return decoder(error),
    };
    let provenance = if let Some(evidence) = result.get("evidence") {
        evidence.clone()
    } else {
        let text = result["text"].as_str().ok_or_else(invalid)?;
        let digest = Sha256::digest(text.as_bytes())
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        json!({"revision":revision,"sha256":digest})
    };
    result["source"] =
        json!({"id":source.id,"kind":source.kind,"revision":revision,"mode":"reference"});
    result["project_id"] = json!(project);
    result["provenance"] = provenance;
    tx.commit().await?;
    Ok(Json(result).into_response())
}

pub(crate) async fn content(
    db: &Database,
    mut tx: RequestTransaction,
    reopen: Reopen<'_, '_>,
    project: Option<Uuid>,
    source: &Source,
    metadata_only: bool,
    // The whole text, not one portion of it; `next_offset` then says that it is more than a request takes.
    whole: bool,
) -> Result<(RequestTransaction, Value), Error> {
    let revision = project_collections::revision(&source.revision)?;
    let most = if whole { i32::MAX } else { 60000 };
    if revision > i64::from(i32::MAX) {
        return Err(invalid().into());
    }
    let row = check(&mut tx, project, source, revision).await?;
    if metadata_only && source.kind != "conversation" {
        return Ok((
            tx,
            json!({"title":if source.kind=="file" {&row["name"]} else {&row["title"]}, "text":""}),
        ));
    }
    let mut result = if source.kind == "note" {
        let (text,len):(String,i32)=sqlx::query_as("SELECT left(body,$3),char_length(body) FROM documents WHERE id=$1 AND NOT deleted AND ai_allowed AND revision=$2")
            .bind(source.id).bind(revision as i32).bind(most).fetch_one(tx.connection()).await?;
        json!({"title":row["title"],"text":text,"next_offset":(len>most).then_some(most),"truncated":len>most})
    } else if source.kind == "conversation" {
        let (text,len,sha):(String,i32,String)=sqlx::query_as("SELECT left(value,$3),char_length(value),encode(sha256(convert_to(value,'UTF8')),'hex') FROM (SELECT 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=$2) source")
            .bind(source.id).bind(revision as i32).bind(most).fetch_one(tx.connection()).await?;
        json!({"title":row["title"],"text":text,"next_offset":(len>most).then_some(most),"truncated":len>most,"evidence":{"task_id":source.id,"conversation_id":row["conversation_id"],"roles":["user","assistant"],"revision":revision,"sha256":sha,"previous_ai_analysis":true}})
    } else {
        let reading = document_source::capability(&row);
        let languages = crate::text_languages::of_file(tx.connection(), &row).await?;
        // The whole takes every section held; one portion only the first.
        let (held, stored, resume) = if whole {
            let mut held = document_source::held(&mut tx, &row, reading.format, &languages).await?;
            let stored = held.take();
            (Some(held), stored, None)
        } else {
            let prepared = if reading.supported {
                crate::document_index::prepared(&mut tx, &row, reading.format, 0).await?
            } else {
                None
            };
            let (cached, resume) =
                document_source::cached(&row, reading.format, 0, None, &languages);
            (None, prepared.or(cached), resume)
        };
        let mut parsed = if let Some(value) = stored {
            Ok(value)
        } else if reading.supported || reading.format == "wav" {
            let location = tx.file_storage(source.id).await?;
            let actor =
                (tx.session.device == crate::access::Device::Worker).then_some(tx.session.id);
            tx.commit().await?;
            // A run reads here as the worker, a page as its person.
            let wait = if actor.is_some() {
                crate::waiting::RUN_WAIT
            } else {
                crate::waiting::WAIT
            };
            let result = if let Some(held) = held {
                document_source::extract_whole(db, location, &row, &reading, held, wait).await
            } else {
                document_source::extract(
                    db, location, &row, &reading, 0, None, resume, wait, &languages,
                )
                .await
            };
            tx = if let Some(actor) = actor {
                db.mcp_actor(actor).await?
            } else {
                reopen().await?
            };
            result
        } else {
            Ok(
                json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
            )
        };
        if !reading.supported {
            if let Err(Error::Decoder(code)) = parsed {
                parsed = Ok(
                    json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false},"inspection_error":code}),
                );
            }
            if let Ok(value) = &mut parsed {
                let metadata = json!({"name":row["name"],"mime":row["mime"],"size":row["size"],"version":row["version"],"sha256":row["sha256"]});
                let display = format!(
                    "{{\"name\": {}, \"mime\": {}, \"size\": {}, \"version\": {}, \"sha256\": {}}}",
                    row["name"], row["mime"], row["size"], row["version"], row["sha256"]
                );
                value["text"] = json!(format!(
                    "Verified file metadata only; contents have not been read or transcribed. Do not infer speech, topic or purpose from the filename. {}\n{}",
                    display,
                    value["text"].as_str().ok_or_else(invalid)?
                ));
                value["metadata"] = metadata;
                value["content_status"] = json!("metadata_only");
            }
        }
        let current = check(&mut tx, project, source, revision).await?;
        if ["version", "sha256", "size", "data_owner", "purpose"]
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
        let value = match parsed {
            Ok(value) => value,
            Err(error) => return Err(error),
        };
        let mut value = document_source::result(&current, value, reading.format, 0)?;
        if !reading.supported {
            value["evidence"]["metadata_only"] = json!(true);
        }
        value
    };
    if source.kind != "file" {
        check(&mut tx, project, source, revision).await?;
    }
    if metadata_only {
        result["text"] = json!("");
    }
    Ok((tx, result))
}
