//! Marked messages (migration 370): messages of a chat that belong together under a name, for everyone there. Lumen
//! only asks (`lumen_chat_write` with `mark`); the marks are set with the person's yes (`tool_approval`), and whoever
//! set one takes it away again.

use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    chat,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// The longest name of a mark, and the most messages one yes marks.
const LABEL: usize = 60;
const MOST: usize = 50;
const TAKEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Eine dieser Nachrichten ist schon anders markiert. Eine Nachricht trägt eine Markierung; wer sie gesetzt hat, kann sie entfernen.",
);
const MARKED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Nachrichten sind schon so markiert.",
);
const NOTHING: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Keine dieser Nachrichten lässt sich noch markieren. Sie wurden inzwischen markiert oder zurückgezogen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Marking {
    label: String,
    numbers: Vec<i64>,
}

/// What she is asked to allow: this name on exactly these messages, shown with their words. `floor` as in
/// `chat_tool`: where others read along, only what every one of them can read. `english`: her language, for
/// what the card says.
pub(crate) async fn plan(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (floor, seen): &(i64, String),
    marking: Marking,
    known: &HashMap<Uuid, String>,
    english: bool,
) -> Result<Value, ApiError> {
    let label = marking.label.trim();
    let mut numbers = marking.numbers;
    numbers.sort_unstable();
    numbers.dedup();
    if label.is_empty()
        || label.chars().count() > LABEL
        || label.chars().any(char::is_control)
        || numbers.is_empty()
        || numbers.len() > MOST
    {
        return Err(invalid());
    }
    type Row = (Uuid, Uuid, String, Option<String>, Option<String>);
    let rows: Vec<Row> = sqlx::query_as("SELECT m.id,m.sender_id,CASE WHEN char_length(lumen_chat_words(m))>80 THEN left(lumen_chat_words(m),80)||'…' ELSE lumen_chat_words(m) END,m.file->>'name',k.label FROM chat_messages m LEFT JOIN chat_marks k ON k.message_id=m.id WHERE m.chat_id=$1 AND m.seq=ANY($2) AND m.seq>$3 AND m.seq<@$4::int8multirange AND m.note IS NULL AND m.withdrawn IS NULL ORDER BY m.seq")
        .bind(chat)
        .bind(&numbers)
        .bind(floor)
        .bind(seen)
        .fetch_all(tx.connection())
        .await?;
    // A number that names no message she may mark is an error: the card shows exactly what is marked.
    if rows.len() != numbers.len() {
        return Err(chat::NO_MESSAGE);
    }
    if rows
        .iter()
        .any(|row| row.4.as_deref().is_some_and(|old| old != label))
    {
        return Err(TAKEN);
    }
    let (mut messages, mut lines) = (Vec::new(), Vec::new());
    for (id, sender, words, file, old) in rows {
        if old.is_some() {
            continue;
        }
        let from = known.get(&sender).map_or_else(
            || crate::english::say(english, "ein früheres Konto"),
            Clone::clone,
        );
        let words = if words.is_empty() {
            file.unwrap_or_default()
        } else {
            words.replace('\n', " ")
        };
        messages.push(id);
        lines.push(format!("{from}: {words}"));
    }
    if messages.is_empty() {
        return Err(MARKED);
    }
    let name = chat::called(tx, chat, known).await?;
    let say = |german: &str| crate::english::say(english, german);
    Ok(json!({
        "title": say(&format!("Als „{label}“ markieren?")),
        "body": lines.join("\n"),
        "note": say(&format!("Die Nachrichten bleiben, wo sie sind. Alle Mitglieder des Chats „{name}“ sehen die Markierung.")),
        "together": true,
        "notice": {"title": "Eine Markierung wartet auf deine Erlaubnis", "body": format!("Lumen möchte Nachrichten in „{name}“ markieren{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts markiert. Sieh sie dir im Chat oder im Auftrag an.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and the messages are marked. Do not mark them again",
            "declined": "she declined; nothing was marked. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nothing was marked"},
        "mark_chat": chat,
        "name": name,
        "label": label,
        "messages": messages,
    }))
}

/// With her yes: exactly the messages she was shown get the mark. The receipt keeps which ones this yes marked, so
/// that it can be taken back.
pub(crate) async fn set(
    tx: &mut RequestTransaction,
    plan: &Value,
    receipt: Uuid,
) -> Result<(), ApiError> {
    let chat: Uuid = serde_json::from_value(plan["mark_chat"].clone()).map_err(|_| invalid())?;
    let messages: Vec<Uuid> =
        serde_json::from_value(plan["messages"].clone()).map_err(|_| invalid())?;
    let label = plan["label"].as_str().ok_or_else(invalid)?;
    chat::lock(tx, &chat.to_string()).await?;
    // Out of the chat meanwhile: nothing is marked.
    chat::room(tx, chat).await?;
    // One withdrawn or marked by somebody else meanwhile is left as it is.
    let marked: Vec<Uuid> = sqlx::query_scalar("INSERT INTO chat_marks(message_id,chat_id,label,added_by) SELECT id,chat_id,$3,lumen_uid() FROM chat_messages WHERE chat_id=$1 AND id=ANY($2) AND note IS NULL AND withdrawn IS NULL ON CONFLICT DO NOTHING RETURNING message_id")
        .bind(chat)
        .bind(&messages)
        .bind(label)
        .fetch_all(tx.connection())
        .await?;
    // Her yes must not count as done, and the run must not hear "marked", where nothing was.
    if marked.is_empty() {
        return Err(NOTHING);
    }
    crate::tool_approval::effect(
        tx,
        receipt,
        json!({"marked": marked, "label": label, "line": {"what": "Markieren", "subject": label}}),
    )
    .await?;
    tx.chat_announce(chat, None).await
}

/// The marks of the messages from `from` up to `upto`, as the caller can read them.
pub(crate) async fn shown(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (from, upto): (i64, i64),
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT jsonb_build_object('message',k.message_id,'label',k.label,'own',k.added_by=lumen_uid()) FROM {} JOIN chat_marks k ON k.message_id=m.id WHERE m.withdrawn IS NULL ORDER BY m.seq", chat::BETWEEN)))
        .bind(chat)
        .bind(from)
        .bind(upto)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// Takes away a mark the caller set.
pub(crate) async fn remove(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::DELETE).await?;
    chat::lock(&mut tx, &chat.to_string()).await?;
    chat::room(&mut tx, chat).await?;
    // Row security leaves the marks of others and of messages the caller cannot read.
    let done = sqlx::query("DELETE FROM chat_marks WHERE message_id=$1 AND chat_id=$2")
        .bind(message)
        .bind(chat)
        .execute(tx.connection())
        .await?;
    if done.rows_affected() == 1 {
        tx.chat_announce(chat, None).await?;
    } else {
        // Nothing of the caller to take is fine for a message of this chat (a second click). Under another chat it is
        // no success: the mark still stands in its own.
        sqlx::query_scalar::<_, Uuid>("SELECT id FROM chat_messages WHERE id=$1 AND chat_id=$2")
            .bind(message)
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(chat::NO_MESSAGE)?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}
