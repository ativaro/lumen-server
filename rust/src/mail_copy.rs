//! Stream selected mail parts into the existing immutable Drive store.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mail_folders::{Principal, Read},
};
use axum::{
    Json as ResponseJson,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json;
use tokio::io::AsyncSeekExt;
use uuid::Uuid;

async fn drive(tx: &mut RequestTransaction, principal: Principal<'_>) -> Result<(), ApiError> {
    if let Principal::Code(_, source) | Principal::CodeClock(_, _, source) = principal {
        crate::code_content::Principal {
            device: crate::task_read::device(tx),
            bound: source.proof.device.is_some(),
        }
        .area(tx, "drive")
        .await
    } else {
        crate::inbox_drive::grant(tx).await
    }
}

pub(crate) async fn project(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|areas| !areas.iter().any(|a| a == "projects"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Projekte sind für dieses Gerät nicht freigegeben.",
        ));
    }
    crate::project_collections::writable(tx, id).await?;
    Ok(())
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Target {
    Drive,
    Reader,
    Project,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Copy {
    #[serde(skip_serializing)]
    operation_id: Uuid,
    target: Target,
    project_id: Option<Uuid>,
    project_revision: Option<i64>,
}

pub(crate) async fn incoming(
    State(db): State<Database>,
    Path((message, part)): Path<(Uuid, usize)>,
    request: Request,
) -> Result<ResponseJson<Value>, ApiError> {
    let (headers, value, _) =
        crate::notes::input(&db, request, 8192, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Copy = serde_json::from_value(value).map_err(|_| invalid())?;
    if part >= 1000
        || body.project_revision.is_some_and(|v| v < 1)
        || matches!(body.target, Target::Project)
            && (body.project_id.is_none() || body.project_revision.is_none())
        || !matches!(body.target, Target::Project) && body.project_id.is_some()
    {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let principal = body.project_id.map_or(Principal::Inbox(&headers), |id| {
            Principal::InboxProject(&headers, id)
        });
        copy(&db, principal, message, part, &body).await
    })
    .await
    .map(ResponseJson)
}
async fn saved(
    tx: &mut RequestTransaction,
    id: Uuid,
    message: Uuid,
    fingerprint: &str,
    file: Uuid,
) -> Result<Option<Value>, ApiError> {
    let row: Option<Json<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM inbox_handoff_receipts r WHERE operation_id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let Some(row) = row else {
        return Ok(None);
    };
    if row.0["message_id"] != message.to_string() || row.0["fingerprint"] != fingerprint {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Übergabekennung wurde bereits anders verwendet.",
        ));
    }
    let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed)").bind(file).fetch_one(tx.connection()).await?;
    if !exists {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Die kopierte Datei ist nicht mehr verfügbar.",
        ));
    }
    Ok(Some(row.0["result"].clone()))
}
async fn copy(
    db: &Database,
    principal: Principal<'_>,
    message: Uuid,
    part: usize,
    body: &Copy,
) -> Result<Value, ApiError> {
    let address = match principal {
        Principal::Inbox(h) | Principal::InboxProject(h, _) | Principal::Code(h, _) => {
            db.request_address(h).await?
        }
        _ => db.main_address().await?,
    };
    let operation = body.operation_id;
    let file = Uuid::new_v5(&message, operation.to_string().as_bytes());
    let request = format!(
        "attachment:{part}:{}",
        serde_json::to_string(body).map_err(|_| invalid())?
    );
    let fingerprint = Sha256::digest(request.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    let mut tx = principal.begin(db).await?;
    drive(&mut tx, principal).await?;
    let row = crate::mail_actions::reference(&mut tx, message).await?;
    if let Some(old) = saved(&mut tx, operation, message, &fingerprint, file).await? {
        tx.commit().await?;
        return Ok(old);
    }
    tx.commit().await?;
    let temporary = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| invalid())??;
    let output = temporary.try_clone().map_err(|_| invalid())?;
    let account = row["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let uid = row["uid"]
        .as_u64()
        .and_then(|v| u32::try_from(v).ok())
        .ok_or_else(invalid)?;
    let validity = row["validity"]
        .as_u64()
        .and_then(|v| u32::try_from(v).ok())
        .ok_or_else(invalid)?;
    let folder = row["folder"].as_str().ok_or_else(invalid)?.to_owned();
    let (mut tx, _, value) = crate::mail_folders::request_as(
        db,
        principal,
        account,
        Read::Attachment(crate::mail_transport::AttachmentPage {
            message: crate::mail_transport::MessagePage {
                folder,
                uid,
                validity,
            },
            part,
            output: crate::mail_transport::AttachmentOutput::File(output),
            limit: crate::file_upload::quota()?,
        }),
    )
    .await?;
    drive(&mut tx, principal).await?;
    let current = crate::mail_actions::reference(&mut tx, message).await?;
    if ["account_id", "folder", "uid", "validity"]
        .iter()
        .any(|key| current[*key] != row[*key])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Mail wurde inzwischen verschoben. Bitte neu laden.",
        ));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("inbox-attachment:{}:{operation}", tx.session.id))
        .execute(tx.connection())
        .await?;
    if let Some(old) = saved(&mut tx, operation, message, &fingerprint, file).await? {
        tx.commit().await?;
        return Ok(old);
    }
    if let Some(id) = body.project_id {
        crate::project_collections::editing(
            &mut tx,
            id,
            body.project_revision.ok_or_else(invalid)?,
        )
        .await?;
    }
    let raw = crate::file_upload::filename(value["name"].as_str().ok_or_else(invalid)?)?;
    let path = std::path::Path::new(&raw);
    let stem = path
        .file_stem()
        .and_then(|v| v.to_str())
        .unwrap_or("attachment")
        .chars()
        .take(140)
        .collect::<String>();
    let suffix = path
        .extension()
        .and_then(|v| v.to_str())
        .map(|v| format!(".{v}"))
        .unwrap_or_default()
        .chars()
        .take(20)
        .collect::<String>();
    let name = format!("{stem} · {}{suffix}", &file.to_string()[..8]);
    let mut input = tokio::fs::File::from_std(temporary);
    input
        .seek(std::io::SeekFrom::Start(0))
        .await
        .map_err(|_| invalid())?;
    crate::file_copy::publish_copy(
        db,
        &mut tx,
        file,
        &name,
        None,
        &json!({"id":null,"mime":value["mime"],"size":value["size"],"sha256":value["sha256"]}),
        input,
    )
    .await?;
    if let Some(id) = body.project_id {
        crate::project_links::apply(
            &mut tx,
            id,
            "file",
            file,
            body.project_revision.ok_or_else(invalid)?,
            false,
        )
        .await?;
    }
    let app = if matches!(body.target, Target::Reader) {
        "reader"
    } else {
        "files"
    };
    let result = json!({"id":file,"mode":"copy","source_id":message,"url":format!("{}/?app={app}&file={file}",address)});
    sqlx::query("INSERT INTO inbox_handoff_receipts(owner_id,operation_id,message_id,fingerprint,result) VALUES(lumen_uid(),$1,$2,$3,$4)").bind(operation).bind(message).bind(fingerprint).bind(Json(result.clone())).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(result)
}
pub(crate) async fn all(
    db: &Database,
    principal: Principal<'_>,
    message: Uuid,
    token: Uuid,
) -> Result<Value, ApiError> {
    let mut tx = principal.begin(db).await?;
    drive(&mut tx, principal).await?;
    let row = crate::mail_actions::reference(&mut tx, message).await?;
    tx.commit().await?;
    let account = row["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let (_, value) = crate::mail_folders::fetch(
        db,
        principal,
        account,
        Read::Message(crate::mail_transport::MessagePage {
            folder: row["folder"].as_str().ok_or_else(invalid)?.to_owned(),
            uid: row["uid"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or_else(invalid)?,
            validity: row["validity"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or_else(invalid)?,
        }),
    )
    .await?;
    let parts = value["attachments"].as_array().ok_or_else(invalid)?;
    if parts.len() > 20 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Mehr als 20 Anhänge. Bitte einzeln prüfen.",
        ));
    }
    let mut files = Vec::new();
    for part in parts {
        let part = part["id"]
            .as_u64()
            .and_then(|v| usize::try_from(v).ok())
            .filter(|v| *v < 1000)
            .ok_or_else(invalid)?;
        files.push(
            copy(
                db,
                principal,
                message,
                part,
                &Copy {
                    operation_id: Uuid::new_v5(&token, part.to_string().as_bytes()),
                    target: Target::Drive,
                    project_id: None,
                    project_revision: None,
                },
            )
            .await?,
        );
    }
    Ok(json!({"mail_attachments":files}))
}
