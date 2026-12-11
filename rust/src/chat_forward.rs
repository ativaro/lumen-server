//! „Weiterleiten“: a message of one chat becomes a new message of the caller in another (migration 310). No new right:
//! reading the message is being in its chat, writing the new one is being in the other, exactly as for any message.
//! The words are copied by the server, never taken from the page, so nobody can put words into another's mouth; the
//! message says whose they are (`forwarded`) and cannot be reworded. A file is copied into the caller's own Drive and
//! opens there with her rights, never with those of the person it came from. One message in one chat: nothing is told
//! to anyone outside the chat it goes to.

use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
    chat::{self, Draft, NO_MESSAGE},
    chat_links, drive_edit, file_copy,
    file_storage::Object,
    file_upload,
    infrastructure_shares::act_as,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

const NOTHING: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Von dieser Nachricht lässt sich nichts weiterleiten.",
);
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Speicher ist nicht verfügbar. Bitte erneut versuchen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Forwarding {
    /// The chat the new message goes into.
    to: Uuid,
    /// The same key again answers the message that was stored, and copies nothing twice.
    key: Uuid,
}

/// What the caller reads of the message to forward.
struct Source {
    chat: Uuid,
    message: Uuid,
    sender: Uuid,
    lumen: bool,
    text: String,
    file: bool,
    voice: Option<i32>,
    /// Already forwarded: its words keep the first origin.
    forwarded: Option<Value>,
    links: Vec<chat_links::Key>,
}

async fn read(tx: &mut RequestTransaction, chat: Uuid, message: Uuid) -> Result<Source, ApiError> {
    chat::room(tx, chat).await?;
    // Row security answers only what the caller can read.
    let (sender, lumen, text, file, voice, forwarded): (
        Uuid,
        bool,
        String,
        bool,
        Option<i32>,
        Option<SqlJson<Value>>,
    ) = sqlx::query_as("SELECT sender_id,lumen,body,file IS NOT NULL,voice,forwarded FROM chat_messages WHERE id=$1 AND chat_id=$2 AND note IS NULL AND withdrawn IS NULL")
        .bind(message)
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NO_MESSAGE)?;
    let links: Vec<(String, Uuid)> = sqlx::query_as(
        "SELECT kind,resource_id FROM chat_links WHERE message_id=$1 AND how='shared' ORDER BY position",
    )
    .bind(message)
    .fetch_all(tx.connection())
    .await?;
    Ok(Source {
        chat,
        message,
        sender,
        lumen,
        text,
        file,
        voice,
        forwarded: forwarded.map(|origin| origin.0),
        links,
    })
}

/// The message this key made in the chat before, if any.
async fn stored(
    tx: &mut RequestTransaction,
    chat: Uuid,
    key: Uuid,
) -> Result<Option<i64>, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT seq FROM chat_messages WHERE chat_id=$1 AND sender_id=lumen_uid() AND client_key=$2",
    )
    .bind(chat)
    .bind(key)
    .fetch_optional(tx.connection())
    .await?)
}

/// „Weiterleiten“ at a message of this chat: the same words, file and references as a new message of the caller in
/// chat `to`, from whom they were is said on it.
pub(crate) async fn forward(
    State(db): State<Database>,
    Path((from, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Forwarding>(&db, request).await?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let source = read(&mut tx, from, message).await?;
    if !source.file {
        let seq = pass(&db, &mut tx, source, &body).await?;
        tx.commit().await?;
        return Ok(Json(json!({"seq": seq})));
    }
    tx.commit().await?;
    // A file is copied while the caller holds no transaction in line for a place (two transfers run at once).
    let slot = db.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let mut tx = chat::begin(&db, &headers, Method::POST).await?;
            let source = read(&mut tx, from, message).await?;
            let seq = pass(&db, &mut tx, source, &body).await?;
            tx.commit().await?;
            Ok(Json(json!({"seq": seq})))
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

/// The new message. The chat is locked only at the end, once the file (the slow part) is in the caller's Drive: nobody
/// writing there waits for it.
async fn pass(
    db: &Database,
    tx: &mut RequestTransaction,
    source: Source,
    body: &Forwarding,
) -> Result<i64, ApiError> {
    chat::room(tx, body.to).await?;
    if let Some(seq) = stored(tx, body.to, body.key).await? {
        return Ok(seq);
    }
    // Only what the caller sees of a reference goes on: it gives nobody a right, and one she cannot open says nothing.
    let links = if source.links.is_empty() {
        Vec::new()
    } else {
        chat_links::visible(tx, source.links).await?
    };
    if source.text.is_empty() && !source.file && links.is_empty() {
        return Err(NOTHING);
    }
    let file = match source.file {
        true => Some(copy(db, tx, source.chat, source.message, body.key).await?),
        false => None,
    };
    chat::lock(tx, &body.to.to_string()).await?;
    chat::room(tx, body.to).await?;
    if let Some(seq) = stored(tx, body.to, body.key).await? {
        return Ok(seq);
    }
    let known = chat::names(tx).await?;
    let origin = source.forwarded.unwrap_or_else(
        || json!({"sender": source.sender, "chat": source.chat, "lumen": source.lumen}),
    );
    let draft = Draft {
        text: source.text,
        reply_to: None,
        key: body.key,
        file,
        voice: source.voice,
        links,
        forwarded: Some(SqlJson(origin)),
    };
    // Whom the words name is not told: they were not written for this chat.
    chat::store(tx, body.to, draft, &[], &known, None).await
}

/// The file of the message as a file of the caller's own Drive, which the new message carries. Read as the chat reads
/// it (`chat::attachment`: whoever may read the message may read that file), written as an upload of the caller.
// a fourth place that publishes bytes the way `file_save` does; one shared publication once they are more.
async fn copy(
    db: &Database,
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    key: Uuid,
) -> Result<SqlJson<Value>, ApiError> {
    let me = tx.session.id;
    let (original, location) = chat::attachment(tx, chat, message, true).await?;
    act_as(tx, me).await?;
    let location = location.ok_or(STORAGE)?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    let temporary = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| STORAGE)?
        .map_err(|_| STORAGE)?;
    let stored = Object::open(location, false).await?;
    let pinned = file_copy::verified(stored, &original, Some(temporary), true)
        .await?
        .ok_or(STORAGE)?;
    let id = Uuid::new_v5(
        &Uuid::NAMESPACE_URL,
        format!("lumen-chat-forward:{me}:{key}").as_bytes(),
    );
    let owner = file_upload::Owner(me, None);
    let size = original["size"].as_u64().ok_or(STORAGE)?;
    // The owner's lock first: nobody else puts a file of that name there before this one stands.
    tx.upload_quota(&owner, 0, file_upload::quota()?).await?;
    let name = free_name(tx, &owner, original["name"].as_str().unwrap_or("file"), id).await?;
    tx.upload_quota(&owner, size, file_upload::quota()?).await?;
    let target = tx.upload_target(false).await?;
    db.register_upload(&target, id).await?;
    tx.upload_publication_lock(&target, id).await?;
    db.write_upload(&target, id, pinned.into_std().await, false)
        .await?;
    let row = file_copy::insert(tx, id, &name, None, &original, &target).await?;
    drive_edit::event(tx, &owner, "file.created", json!({"id": id})).await?;
    tx.complete_upload(&target, id).await?;
    Ok(SqlJson(json!({
        "id": id, "name": row["name"], "mime": row["mime"], "size": row["size"],
    })))
}

/// The name of the original, or with a piece of the new file's id if the Drive has one of that name at the top.
async fn free_name(
    tx: &mut RequestTransaction,
    owner: &file_upload::Owner,
    name: &str,
    id: Uuid,
) -> Result<String, ApiError> {
    let taken: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE data_owner=$1::text::lumen_data_owner AND folder_id IS NULL AND name=$2 AND purpose='user' AND current AND NOT trashed)")
        .bind(owner.sql())
        .bind(name)
        .fetch_one(tx.connection())
        .await?;
    if !taken {
        return Ok(name.to_owned());
    }
    let path = std::path::Path::new(name);
    let stem: String = path
        .file_stem()
        .and_then(|v| v.to_str())
        .unwrap_or(name)
        .chars()
        .take(145)
        .collect();
    let suffix: String = path
        .extension()
        .and_then(|v| v.to_str())
        .map(|v| format!(".{v}").chars().take(15).collect())
        .unwrap_or_default();
    Ok(format!("{stem} · {}{suffix}", &id.to_string()[..8]))
}
