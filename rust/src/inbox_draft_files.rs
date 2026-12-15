//! Source references supplied to the draft tool. Only server-resolved bytes and metadata enter a draft.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    file_storage::Object,
};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

#[derive(Deserialize, Serialize, PartialEq, Eq, Hash)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Source {
    File { id: Uuid },
    Conversation { id: Uuid },
    Chat { chat: Uuid, number: i64 },
    Mail { message_id: Uuid, part: usize },
}

pub(super) fn sources(args: &mut Value) -> Result<Vec<Source>, ApiError> {
    let Some(raw) = args
        .as_object_mut()
        .ok_or_else(invalid)?
        .remove("attachments")
    else {
        return Ok(Vec::new());
    };
    let sources: Vec<Source> = serde_json::from_value(raw).map_err(|_| invalid())?;
    let mut seen = std::collections::HashSet::new();
    if sources.len() > crate::inbox_attachment_upload::MAX_ATTACHMENTS
        || sources.iter().any(|s| {
            !seen.insert(s)
                || matches!(s, Source::Mail { part, .. } if *part >= 1000)
                || matches!(s, Source::Chat { number, .. } if *number <= 0)
        })
    {
        return Err(invalid());
    }
    Ok(sources)
}

pub(super) struct Copy {
    row: Value,
    file: std::fs::File,
    drive: Option<Value>,
}

pub(super) struct Mail {
    copy: Copy,
    binding: Value,
}

async fn scratch_file() -> Result<std::fs::File, ApiError> {
    tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| crate::file_storage::DAMAGED)?
}

fn binding(row: &Value) -> Value {
    json!([
        row["account_id"],
        row["folder"],
        row["uid"],
        row["validity"]
    ])
}

pub(super) async fn fetch_mail(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    message: Uuid,
    part: usize,
) -> Result<Mail, ApiError> {
    let file = scratch_file().await?;
    let output = file.try_clone().map_err(crate::file_write::io_error)?;
    let (row, fetched) = crate::inbox_tools::fetch(
        db,
        call,
        proof,
        message,
        part,
        output,
        crate::file_upload::quota()?,
    )
    .await?;
    Ok(Mail {
        copy: Copy {
            file,
            row,
            drive: None,
        },
        binding: binding(&fetched),
    })
}

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Quelle wurde inzwischen geändert.",
);
const DENIED: ApiError = ApiError(StatusCode::FORBIDDEN, "Diese Datei ist nicht freigegeben.");

impl Source {
    pub(super) fn attachment_id(&self, draft: Uuid) -> Result<Uuid, ApiError> {
        Ok(Uuid::new_v5(
            &draft,
            &serde_json::to_vec(self).map_err(|_| invalid())?,
        ))
    }

    pub(super) async fn copy(
        &self,
        db: &Database,
        call: &mut ToolCall,
        mail: Option<Mail>,
    ) -> Result<Copy, ApiError> {
        let (row, location, drive) = match *self {
            Self::Mail { message_id, .. } => {
                let mail = mail.ok_or_else(invalid)?;
                let current =
                    crate::inbox_messages::reference(&mut call.request, message_id, false).await?;
                if binding(&current) != mail.binding {
                    return Err(CHANGED);
                }
                return Ok(mail.copy);
            }
            Self::Chat { chat, number } => {
                if !call.allows("lumen_chat_read") {
                    return Err(DENIED);
                }
                let tx = &mut call.request;
                crate::chat::lock(tx, &chat.to_string()).await?;
                let message: Uuid = sqlx::query_scalar("SELECT id FROM chat_messages WHERE chat_id=$1 AND seq=$2 AND withdrawn IS NULL AND file IS NOT NULL")
                    .bind(chat).bind(number).fetch_optional(tx.connection()).await?.ok_or(DENIED)?;
                let me = tx.session.id;
                let (row, location) = crate::chat::attachment(tx, chat, message, true).await?;
                let file = crate::drive_edit::id(&row, "id")?.ok_or_else(invalid)?;
                sqlx::query(
                    "SELECT id FROM files WHERE id=$1 AND NOT trashed AND revision=$2 FOR SHARE",
                )
                .bind(file)
                .bind(row["revision"].as_i64().ok_or_else(invalid)?)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(CHANGED)?;
                crate::infrastructure_shares::act_as(tx, me).await?;
                (row, location.ok_or_else(invalid)?, None)
            }
            Self::File { id } => {
                let row =
                    crate::inbox_drive::source(&mut call.request, id, None, db.origin()).await?;
                let source = json!({"id":id,"revision":row["revision"],"version":row["version"]});
                (row, call.request.file_storage(id).await?, Some(source))
            }
            Self::Conversation { id } => {
                let task = call.task_id().ok_or(DENIED)?;
                let context: Json<Value> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'conversation_id',conversation_id,'data_owner',to_jsonb(data_owner)) FROM tasks WHERE id=$1 AND NOT dismissed")
                    .bind(task).fetch_optional(call.request.connection()).await?.ok_or(DENIED)?;
                let selection =
                    crate::conversation_context::load(&mut call.request, &context.0).await?;
                let (reference, _) = selection
                    .refs
                    .iter()
                    .find(|(r, _)| r.kind == "file" && r.id == id)
                    .ok_or(DENIED)?;
                let row = crate::task_sources::file_row(
                    &mut call.request,
                    reference,
                    &crate::photo_publish::owner(&context.0)?,
                    db.origin(),
                )
                .await?;
                (row, call.request.file_storage(id).await?, None)
            }
        };
        let file = scratch_file().await?;
        let object = Object::open(location, false).await?;
        let file = crate::file_copy::verified(object, &row, Some(file), true)
            .await?
            .ok_or_else(invalid)?
            .into_std()
            .await;
        Ok(Copy { row, file, drive })
    }
}

pub(super) async fn publish(
    db: &Database,
    call: &mut ToolCall,
    draft: Uuid,
    id: Uuid,
    target: &str,
    copy: Copy,
) -> Result<(Value, Option<Value>), ApiError> {
    let size = copy.row["size"]
        .as_i64()
        .filter(|v| *v >= 0)
        .ok_or_else(invalid)?;
    let name = crate::file_upload::filename(copy.row["name"].as_str().ok_or_else(invalid)?)?;
    let sha = copy.row["sha256"].as_str().ok_or_else(invalid)?;
    let object = Uuid::new_v4();
    let key = format!("inbox-attachment-{}", object.simple());
    let tx = &mut call.request;
    crate::inbox_attachment_upload::capacity(tx, target, size as u64, false).await?;
    db.register_object_publication(target, &key).await?;
    crate::inbox_attachment_upload::write_object(db, tx, target, object, copy.file).await?;
    sqlx::query("INSERT INTO inbox_draft_attachments(id,owner_id,draft_id,name,size,sha256,target_id,object_key,ready) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,true)")
        .bind(id).bind(draft).bind(&name).bind(size).bind(sha).bind(target).bind(&key).execute(tx.connection()).await?;
    Ok((json!({"id":id,"name":name,"size":size}), copy.drive))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_source_references_and_the_existing_mail_limits() {
        let id = Uuid::new_v4();
        for item in [
            json!({"kind":"file","id":id,"path":"/tmp/file"}),
            json!({"kind":"mail","message_id":id,"part":1000}),
            json!({"kind":"chat","chat":id,"number":0}),
        ] {
            assert!(sources(&mut json!({"attachments":[item]})).is_err());
        }
        let file = json!({"kind":"file","id":id});
        assert!(sources(&mut json!({"attachments":[file,file]})).is_err());
        assert!(sources(&mut json!({"attachments":vec![file;1001]})).is_err());
        let mut args =
            json!({"body":"Hallo","attachments":[{"kind":"mail","message_id":id,"part":999}]});
        assert_eq!(sources(&mut args).map(|s| s.len()).ok(), Some(1));
        assert_eq!(args, json!({"body":"Hallo"}));
    }
}
