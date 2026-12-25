//! „Weiterleiten“: a message of one chat becomes a new message of the caller in another (migration 310). No new right:
//! reading the message is being in its chat, writing the new one is being in the other, exactly as for any message.
//! The words are copied by the server, never taken from the page, so nobody can put words into another's mouth; the
//! message says whose they are (`forwarded`) and cannot be reworded. A file is copied into the caller's own Drive and
//! opens there with her rights, never with those of the person it came from. A selection is read and stored together
//! in source order; nothing is told to anyone outside the chat it goes to.

use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    chat::{self, Draft, NO_MESSAGE},
    chat_links, drive_edit, file_copy,
    file_storage::Object,
    file_upload,
    infrastructure_shares::act_as,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{HashMap, HashSet},
    time::Duration,
};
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
    /// The page showed that everyone there can read what of the forwarded things is one's own.
    #[serde(default)]
    read: bool,
}

/// What the caller reads of the message to forward.
struct Source {
    chat: Uuid,
    message: Uuid,
    seq: i64,
    sender: Uuid,
    lumen: bool,
    text: String,
    file: bool,
    voice: Option<i32>,
    /// Already forwarded: its words keep the first origin.
    forwarded: Option<Value>,
    links: Vec<chat_links::Key>,
    /// When each of them was first sent, read with them: a message taken back while files are copied changes nothing.
    since: HashMap<chat_links::Key, String>,
}

async fn read(tx: &mut RequestTransaction, chat: Uuid, message: Uuid) -> Result<Source, ApiError> {
    chat::room(tx, chat).await?;
    // Row security answers only what the caller can read.
    let (seq, sender, lumen, text, file, voice, forwarded): (
        i64,
        Uuid,
        bool,
        String,
        bool,
        Option<i32>,
        Option<SqlJson<Value>>,
    ) = sqlx::query_as("SELECT seq,sender_id,lumen,body,file IS NOT NULL,voice,forwarded FROM chat_messages WHERE id=$1 AND chat_id=$2 AND note IS NULL AND withdrawn IS NULL")
        .bind(message)
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NO_MESSAGE)?;
    let links: Vec<(String, Uuid, String)> = sqlx::query_as(
        "SELECT kind,resource_id,created::text FROM chat_links WHERE message_id=$1 AND how='shared' ORDER BY position",
    )
    .bind(message)
    .fetch_all(tx.connection())
    .await?;
    Ok(Source {
        chat,
        message,
        seq,
        sender,
        lumen,
        text,
        file,
        voice,
        forwarded: forwarded.map(|origin| origin.0),
        since: links
            .iter()
            .map(|(kind, id, sent)| ((kind.clone(), *id), sent.clone()))
            .collect(),
        links: links.into_iter().map(|(kind, id, _)| (kind, id)).collect(),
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

/// A destination is either an existing chat or a person, never both.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    messages: Vec<Uuid>,
    to: Option<Uuid>,
    person: Option<Uuid>,
    key: Uuid,
    #[serde(default)]
    read: bool,
}

enum Target {
    Chat(Uuid),
    Person(Uuid),
}

/// The existing single-message endpoint uses the very same copying and rights checks as a selection.
pub(crate) async fn forward(
    State(db): State<Database>,
    Path((from, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Forwarding>(&db, request).await?;
    let (_, seqs) = send(
        db,
        headers,
        from,
        vec![(message, body.key)],
        Target::Chat(body.to),
        body.read,
    )
    .await?;
    Ok(Json(json!({"seq": seqs[0]})))
}

pub(crate) async fn selection(
    State(db): State<Database>,
    Path(from): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Selection>(&db, request).await?;
    let target = match (body.to, body.person) {
        (Some(to), None) => Target::Chat(to),
        (None, Some(person)) => Target::Person(person),
        _ => return Err(invalid()),
    };
    let mut seen = HashSet::new();
    if body.messages.is_empty() || body.messages.iter().any(|id| !seen.insert(*id)) {
        return Err(invalid());
    }
    // One stable key per original, independent of click order; retries do not make another copy.
    let messages = body
        .messages
        .into_iter()
        .map(|id| (id, Uuid::new_v5(&body.key, id.as_bytes())))
        .collect();
    let (to, seqs) = send(db, headers, from, messages, target, body.read).await?;
    Ok(Json(json!({"to": to, "seqs": seqs})))
}

async fn read_selection(
    tx: &mut RequestTransaction,
    from: Uuid,
    messages: &[(Uuid, Uuid)],
) -> Result<Vec<(Source, Uuid)>, ApiError> {
    let mut sources = Vec::with_capacity(messages.len());
    for &(message, key) in messages {
        sources.push((read(tx, from, message).await?, key));
    }
    sources.sort_by_key(|(source, _)| source.seq);
    Ok(sources)
}

async fn send(
    db: Database,
    headers: HeaderMap,
    from: Uuid,
    messages: Vec<(Uuid, Uuid)>,
    target: Target,
    lend: bool,
) -> Result<(Uuid, Vec<i64>), ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let sources = read_selection(&mut tx, from, &messages).await?;
    if !sources.iter().any(|(source, _)| source.file) {
        let result = pass(&db, &mut tx, sources, target, lend).await?;
        tx.commit().await?;
        return Ok(result);
    }
    tx.commit().await?;
    // No transaction waits in line for the existing file-transfer slot. Recheck every source afterwards.
    let slot = db.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let mut tx = chat::begin(&db, &headers, Method::POST).await?;
            let sources = read_selection(&mut tx, from, &messages).await?;
            let result = pass(&db, &mut tx, sources, target, lend).await?;
            tx.commit().await?;
            Ok(result)
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

/// Prepare every copy before locking the target chat (the upload-owner lock comes first). All messages and a
/// newly opened direct chat commit together; a denied source or failed copy leaves no partial conversation.
async fn pass(
    db: &Database,
    tx: &mut RequestTransaction,
    sources: Vec<(Source, Uuid)>,
    target: Target,
    lend: bool,
) -> Result<(Uuid, Vec<i64>), ApiError> {
    let to = match target {
        Target::Chat(to) => to,
        Target::Person(person) => chat::direct(tx, person).await?,
    };
    chat::room(tx, to).await?;
    let mut drafts = Vec::with_capacity(sources.len());
    for (source, key) in sources {
        if let Some(seq) = stored(tx, to, key).await? {
            drafts.push((Some(seq), None));
            continue;
        }
        // References carry no new right; invisible ones say nothing.
        let links = chat_links::visible(tx, source.links).await?;
        // Nothing of this one can go along: it stays behind, the rest goes.
        if source.text.is_empty() && !source.file && links.is_empty() {
            continue;
        }
        let file = if source.file {
            let mut file = copy(db, tx, source.chat, source.message, key).await?;
            // A new sending: read there as far as the page said so now, whatever the original allowed.
            if lend && source.voice.is_none() {
                file.0["read"] = json!(true);
            }
            Some(file)
        } else {
            None
        };
        let origin = source.forwarded.unwrap_or_else(
            || json!({"sender": source.sender, "chat": source.chat, "lumen": source.lumen}),
        );
        drafts.push((
            None,
            Some(Draft {
                text: source.text,
                reply_to: None,
                in_thread: false,
                key,
                file,
                voice: source.voice,
                lend: if lend { links.clone() } else { Vec::new() },
                links,
                forwarded: Some(SqlJson(origin)),
                since: source.since,
            }),
        ));
    }
    if drafts.is_empty() {
        return Err(NOTHING);
    }
    chat::lock(tx, &to.to_string()).await?;
    chat::room(tx, to).await?;
    let known = chat::names(tx).await?;
    let mut seqs = Vec::with_capacity(drafts.len());
    for (previous, draft) in drafts {
        if let Some(seq) = previous {
            seqs.push(seq);
        } else if let Some(draft) = draft {
            let seq = match stored(tx, to, draft.key).await? {
                Some(seq) => seq,
                // Names in the copied words do not mention anyone in this chat.
                None => chat::store(tx, to, draft, &[], &known, None).await?,
            };
            seqs.push(seq);
        }
    }
    Ok((to, seqs))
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
