//! Explicit context selection: metadata is paged; content is read only after a fresh grant check.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    task_sources::Source,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// `picker`: the source list and the metadata-only capability check, which the Inbox rule
/// editor's source picker also uses (decision of 18.11.2026) under the same Code workflow grant
/// as the Code app; previews and folder listings stay with the Code and Audio apps.
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    picker: bool,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    match &tx.session.device {
        Device::Browser => {}
        Device::Mobile(id) => {
            sqlx::query("SELECT lumen_lock_mobile($1,'tasks')")
                .bind(*id)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        Device::Desktop { id, app } if matches!(app.as_str(), "code" | "audio") => {
            let (id, app) = (*id, app.clone());
            crate::task_access::app_reader(&mut tx, id, &app, db.origin()).await?
        }
        Device::Desktop { id, app } if picker && app == "inbox" => {
            let id = *id;
            crate::task_access::app_reader(&mut tx, id, "inbox", db.origin()).await?;
            sqlx::query("SELECT lumen_lock_code_workflow_device($1,NULL)")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        _ => return Err(crate::access::Error::Scope.into()),
    }
    Ok(tx)
}
async fn grant(tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
    let (id, query) = match tx.session.device {
        Device::Browser => return Ok(()),
        Device::Mobile(id) => (id, "SELECT lumen_lock_mobile($1,$2)"),
        Device::Desktop { id, .. } => (id, "SELECT lumen_lock_code_area($1,$2)"),
        _ => return Err(crate::access::Error::Scope.into()),
    };
    sqlx::query(query)
        .bind(id)
        .bind(area)
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    Ok(())
}
fn missing() -> ApiError {
    ApiError(
        StatusCode::NOT_FOUND,
        "Die Kontextquelle ist nicht mehr freigegeben.",
    )
}
fn stale() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Quelle wurde geändert. Bitte erneut auswählen.",
    )
}
async fn row(
    tx: &mut RequestTransaction,
    source: &Source,
    origin: &str,
) -> Result<Value, ApiError> {
    let result = if source.kind == "file" {
        let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(f)||jsonb_build_object('photo',lumen_photo_contains(data_owner,folder_id)) FROM files f WHERE id=$1 AND NOT trashed").bind(source.id).fetch_optional(tx.connection()).await?.ok_or_else(missing)?;
        if matches!(tx.session.device, Device::Desktop { .. })
            && (row.0["purpose"] != "user" || row.0["current"] != true)
        {
            return Err(missing());
        }
        if matches!(tx.session.device, Device::Desktop { .. }) {
            grant(tx, "artifacts").await?;
        }
        grant(
            tx,
            if row.0["photo"] == true {
                "photos"
            } else if row.0["purpose"] == "task_result" {
                "artifacts"
            } else {
                "drive"
            },
        )
        .await?;
        crate::task_sources::source_file(
            tx,
            source,
            &crate::file_upload::Owner(tx.session.id, None),
            origin,
        )
        .await?
    } else {
        grant(
            tx,
            if source.kind == "note" {
                if matches!(tx.session.device, Device::Mobile(_)) {
                    "notes"
                } else {
                    "memory"
                }
            } else {
                "tasks"
            },
        )
        .await?;
        let query = if source.kind == "note" {
            "SELECT jsonb_build_object('id',id,'title',title,'revision',revision,'allowed',ai_allowed) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
        } else {
            "SELECT jsonb_build_object('id',id,'title',title,'revision',context_revision,'allowed',true) FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'"
        };
        let row: SqlJson<Value> = sqlx::query_scalar(query)
            .bind(source.id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(missing)?;
        if row.0["allowed"] != true {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Notiz ist für Lumen gesperrt.",
            ));
        }
        tx.lock_project_material(&source.kind, source.id).await?;
        row.0
    };
    if result[if source.kind == "file" {
        "version"
    } else {
        "revision"
    }] != source.revision
    {
        return Err(stale());
    }
    Ok(result)
}
fn metadata(source: &Source, row: &Value) -> Result<Value, ApiError> {
    let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
    value["title"] = row[if source.kind == "file" {
        "name"
    } else {
        "title"
    }]
    .clone();
    let reading = if source.kind == "file" {
        crate::document_source::capability(row).public()
    } else {
        json!({"supported":true,"readable":null,"format":source.kind,"limits":{"characters":60000},"reason":""})
    };
    value
        .as_object_mut()
        .unwrap()
        .extend(reading.as_object().unwrap().clone());
    Ok(value)
}
fn params(uri: &Uri) -> Result<HashMap<String, String>, ApiError> {
    let Query(params) = Query::try_from_uri(uri).map_err(|_| invalid())?;
    Ok(params)
}
fn offset(params: &HashMap<String, String>, max: u64) -> Result<u64, ApiError> {
    let value = params
        .get("offset")
        .map(|v| v.parse())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if value > max {
        return Err(invalid());
    }
    Ok(value)
}
async fn input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Source, bool, u64), ApiError> {
    let query = params(request.uri())?;
    let preview = request.uri().path().ends_with("/preview");
    let offset = offset(&query, i64::MAX as u64 - 60001)?;
    let (headers, value, _slot) =
        crate::notes::input(db, request, 16384, Some(Scope::Profile), "tasks").await?;
    let mut source: Source = serde_json::from_value(value).map_err(|_| invalid())?;
    source.normalize()?;
    Ok((headers, source, preview, offset))
}
pub(crate) async fn read(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, source, preview, offset) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, &Method::POST, !preview).await?;
    let initial = row(&mut tx, &source, db.origin()).await?;
    if !preview {
        let value = metadata(&source, &initial)?;
        tx.commit().await?;
        return Ok(Json(value).into_response());
    }
    let mut value = serde_json::to_value(&source).map_err(|_| invalid())?;
    if source.kind != "file" {
        let query = if source.kind == "note" {
            "SELECT jsonb_build_object('title',title,'text',substring(body FROM least($2::bigint+1,2147483647)::int FOR 60000),'next_offset',CASE WHEN length(body)>$2+60000 THEN $2+60000 END,'truncated',length(body)>$2+60000) FROM documents WHERE id=$1"
        } else {
            "SELECT jsonb_build_object('title',title,'text',substring(value FROM least($2::bigint+1,2147483647)::int FOR 60000),'next_offset',CASE WHEN length(value)>$2+60000 THEN $2+60000 END,'truncated',length(value)>$2+60000,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT *, 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1) source"
        };
        let content: SqlJson<Value> = sqlx::query_scalar(query)
            .bind(source.id)
            .bind(offset as i64)
            .fetch_one(tx.connection())
            .await?;
        value
            .as_object_mut()
            .unwrap()
            .extend(content.0.as_object().unwrap().clone());
    } else {
        let reading = crate::document_source::capability(&initial);
        if !reading.supported && offset > 0 {
            return Err(invalid());
        }
        let prepared = if reading.supported {
            crate::document_index::prepared(&mut tx, &initial, reading.format, offset).await?
        } else {
            None
        };
        let languages = crate::text_languages::of_file(tx.connection(), &initial).await?;
        let (cached, resume) =
            crate::document_source::cached(&initial, reading.format, offset, None, &languages);
        let result = if let Some(value) = prepared.or(cached) {
            Ok(value)
        } else if reading.supported || reading.format == "wav" {
            let location = tx.file_storage(source.id).await?;
            tx.commit().await?;
            let result = crate::document_source::extract(
                &db,
                location,
                &initial,
                &reading,
                offset,
                None,
                resume,
                crate::waiting::WAIT,
                &languages,
            )
            .await;
            tx = begin(&db, &headers, &Method::POST, false).await?;
            result
        } else {
            Ok(
                json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
            )
        };
        let current = row(&mut tx, &source, db.origin()).await?;
        if ["sha256", "size", "purpose", "data_owner"]
            .iter()
            .any(|k| initial[*k] != current[*k])
            || crate::document_source::capability(&current).format != reading.format
        {
            return Err(stale());
        }
        let result = crate::task_sources::metadata_fallback(&initial, result, reading.supported);
        let result = match result {
            Ok(value) => value,
            Err(crate::document_source::Error::Access(error)) => return Err(error),
            Err(crate::document_source::Error::Decoder(code)) => {
                let mut response = ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    crate::document_read::detail(code),
                )
                .into_response();
                response.headers_mut().insert(
                    "x-lumen-document-error",
                    code.parse().map_err(|_| invalid())?,
                );
                return Ok(response);
            }
        };
        let mut result = crate::document_source::result(&initial, result, reading.format, offset)?;
        if !reading.supported {
            // Like the project source preview: only the verified file metadata was read.
            result["metadata"] = json!({"name":initial["name"],"mime":initial["mime"],"size":initial["size"],"version":initial["version"],"sha256":initial["sha256"]});
            result["content_status"] = json!("metadata_only");
            result["evidence"]["metadata_only"] = json!(true);
        }
        value
            .as_object_mut()
            .unwrap()
            .extend(result.as_object().unwrap().clone());
    }
    tx.commit().await?;
    Ok(Json(value).into_response())
}
#[derive(Deserialize)]
struct Candidate {
    id: Uuid,
    kind: String,
    revision: Value,
    title: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    mime: String,
    #[serde(default)]
    size: u64,
}
fn candidate(row: Candidate) -> Result<Value, ApiError> {
    metadata(
        &Source {
            id: row.id,
            kind: row.kind,
            revision: row.revision,
            mode: "reference".into(),
        },
        &json!({"name":row.name,"mime":row.mime,"size":row.size,"title":row.title}),
    )
}
async fn areas(tx: &mut RequestTransaction) -> Result<(bool, bool, bool, bool), ApiError> {
    let available = tx.project_resource_grants().await?;
    let has = |name: &str| {
        available
            .as_ref()
            .is_none_or(|v| v.iter().any(|s| s == name))
    };
    let mobile = matches!(tx.session.device, Device::Mobile(_));
    Ok((
        has(if mobile { "notes" } else { "memory" }),
        has("drive") && (mobile || has("artifacts")),
        has("photos") && (mobile || has("artifacts")),
        mobile && has("artifacts"),
    ))
}
pub(crate) async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let args = params(&uri)?;
    let after = offset(&args, 5000)?;
    let query = args.get("query").map(String::as_str).unwrap_or("");
    let kind = args.get("kind").map(String::as_str);
    if query.chars().count() > 200
        || kind.is_some_and(|v| !matches!(v, "file" | "note" | "conversation"))
    {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::GET, true).await?;
    let (notes, drive, photos, artifacts) = areas(&mut tx).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(concat!("SELECT to_jsonb(s) FROM (SELECT id,title,'note'::text AS kind,revision,updated,''::text AS name,''::text AS mime,0::bigint AS size FROM documents WHERE $1 AND kind='note' AND ai_allowed AND NOT deleted UNION ALL SELECT id,name,'file',version,updated,name,mime,size FROM files WHERE current AND NOT trashed AND ((purpose='user' AND CASE WHEN folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN $3 ELSE $2 END) OR (purpose='task_result' AND $4)) UNION ALL SELECT id,title,'conversation',context_revision,updated,'','',0 FROM tasks WHERE kind='assistant' AND state='completed' AND NOT dismissed AND ", crate::task_read::listed!("tasks"), ") s WHERE ($5::text IS NULL OR kind=$5) AND strpos(lower(title),lower($6))>0 ORDER BY updated DESC,id,kind LIMIT 101 OFFSET $7"))
        .bind(notes).bind(drive).bind(photos).bind(artifacts).bind(kind).bind(query).bind(after as i64).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 100).then_some(after + 100);
    let items = rows
        .into_iter()
        .take(100)
        .map(|r| {
            serde_json::from_value(r.0)
                .map_err(|_| invalid())
                .and_then(candidate)
        })
        .collect::<Result<Vec<_>, _>>()?;
    tx.commit().await?;
    Ok(Json(json!({"items":items,"next_offset":next})))
}
pub(crate) async fn folder(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let args = params(&uri)?;
    let after = offset(&args, 5000)?;
    let revision = args
        .get("revision")
        .and_then(|v| v.parse::<i64>().ok())
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::GET, false).await?;
    let folder:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'revision',revision,'photo',lumen_photo_contains(data_owner,id)) FROM file_folders WHERE id=$1 AND NOT trashed FOR SHARE").bind(id).fetch_optional(tx.connection()).await?.ok_or_else(missing)?;
    if folder.0["revision"] != revision {
        return Err(stale());
    }
    grant(
        &mut tx,
        if folder.0["photo"] == true {
            "photos"
        } else {
            "drive"
        },
    )
    .await?;
    if matches!(tx.session.device, Device::Desktop { .. }) {
        grant(&mut tx, "artifacts").await?;
    }
    let (_, drive, photos, _) = areas(&mut tx).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("WITH RECURSIVE folders AS (SELECT id,data_owner,1 AS depth FROM file_folders WHERE id=$1 AND NOT trashed UNION SELECT c.id,c.data_owner,p.depth+1 FROM file_folders c JOIN folders p ON c.parent_id=p.id AND c.data_owner=p.data_owner WHERE NOT c.trashed AND p.depth<32) SELECT DISTINCT jsonb_build_object('id',f.id,'kind','file','revision',f.version,'title',f.name,'name',f.name,'mime',f.mime,'size',f.size) AS value,f.name,f.id FROM files f JOIN folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner WHERE f.purpose='user' AND f.current AND NOT f.trashed AND CASE WHEN f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN $3 ELSE $2 END ORDER BY f.name,f.id LIMIT 101 OFFSET $4")
        .bind(id).bind(drive).bind(photos).bind(after as i64).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 100).then_some(after + 100);
    let items = rows
        .into_iter()
        .take(100)
        .map(|r| {
            serde_json::from_value(r.0)
                .map_err(|_| invalid())
                .and_then(candidate)
        })
        .collect::<Result<Vec<_>, _>>()?;
    let mut folder = folder.0;
    folder.as_object_mut().unwrap().remove("photo");
    tx.commit().await?;
    Ok(Json(
        json!({"folder":folder,"items":items,"next_offset":next}),
    ))
}
