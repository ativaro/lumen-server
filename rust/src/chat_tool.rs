//! `lumen_chat_read` and `lumen_chat_write`: the person's chats as tools of her runs, wherever they start.
//! Membership is the only right (row security of the chat). Where her question stands in a chat and the others read
//! along (`project_chat::Readers`), both reach that chat alone, and reading only what every member of it can see.
//! Writing only asks: the message goes out with her yes (`tool_approval`).

use crate::{
    access::{Database, Error, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    chat,
    project_chat::{self, Readers},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, hash_map::Entry};
use uuid::Uuid;

const ELSEWHERE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Hier lesen andere mit: Erreichbar ist nur der Chat, in dem die Frage steht.",
);
const ASKED: &str = "Not sent yet: the person is asked to allow exactly this text. It is sent when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    chat: Option<Uuid>,
    query: Option<String>,
    before: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Writing {
    chat: Uuid,
    text: String,
}

pub(crate) async fn execute(
    database: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(database).await?;
    let bound = match call.task_id() {
        Some(task) => match project_chat::readers(&mut call.request, task).await? {
            Readers::Chat(chat) => Some(chat),
            _ => None,
        },
        None => None,
    };
    if call.name != "lumen_chat_write" {
        let arguments = call.arguments.clone();
        return read(&mut call.request, arguments, bound).await;
    }
    let receipt = operation.ok_or_else(invalid)?;
    if call.run().is_none() {
        return Err(Error::Scope.into());
    }
    let Writing { chat, text } =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if bound.is_some_and(|bound| bound != chat) {
        return Err(ELSEWHERE);
    }
    // Whoever is not in the chat gets no further.
    chat::room(&mut call.request, chat).await?;
    let text = chat::written(&text)?;
    let known = chat::names(&mut call.request).await?;
    let name = chat::called(&mut call.request, chat, &known).await?;
    let plan = json!({"title": format!("Nachricht in „{name}“ senden"), "body": text, "chat": chat, "name": name});
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"sent": false, "status": ASKED}))
}

/// Puts names where the rows of the database have accounts.
fn named(row: &mut Value, known: &HashMap<Uuid, String>, me: Uuid) {
    let Some(row) = row.as_object_mut() else {
        return;
    };
    for (stored, shown) in [
        ("sender", "from"),
        ("about", "concerns"),
        ("forwarded_from", "forwarded_from"),
    ] {
        let Some(id) = row
            .remove(stored)
            .and_then(|id| id.as_str()?.parse::<Uuid>().ok())
        else {
            continue;
        };
        let name = known.get(&id).map_or("a former account", String::as_str);
        row.insert(shown.into(), json!(name));
        if stored == "sender" && id == me {
            row.insert("own".into(), json!(true));
        }
    }
}

async fn read(
    tx: &mut RequestTransaction,
    arguments: Value,
    bound: Option<Uuid>,
) -> Result<Value, ApiError> {
    let Reading {
        chat,
        query,
        before,
    } = serde_json::from_value(arguments).map_err(|_| invalid())?;
    if chat.is_some_and(|chat| bound.is_some_and(|bound| bound != chat)) {
        return Err(ELSEWHERE);
    }
    let chat = chat.or(bound);
    if let Some(chat) = chat {
        chat::room(tx, chat).await?;
    }
    // Where others read along, nothing from before the one who joined last: they never saw it.
    let floor: i64 = match bound {
        Some(chat) => {
            sqlx::query_scalar("SELECT coalesce(max(since),0) FROM chat_members WHERE chat_id=$1")
                .bind(chat)
                .fetch_one(tx.connection())
                .await?
        }
        None => 0,
    };
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    if let Some(query) = query {
        let query = query.trim();
        if query.is_empty() || query.chars().count() > 200 {
            return Err(invalid());
        }
        // a substring search over her messages; a text index once chats get long.
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT m.chat_id,jsonb_build_object('chat',m.chat_id,'number',m.seq,'sender',m.sender_id,'time',m.created,'text',left(m.body,500)) FROM chat_messages m WHERE ($2::uuid IS NULL OR m.chat_id=$2) AND m.seq>$3 AND m.note IS NULL AND position(lower($1) in lower(m.body))>0 ORDER BY m.seq DESC LIMIT 30")
            .bind(query)
            .bind(chat)
            .bind(floor)
            .fetch_all(tx.connection())
            .await?;
        let mut names = HashMap::new();
        let mut hits = Vec::new();
        for (chat, SqlJson(mut row)) in rows {
            if let Entry::Vacant(slot) = names.entry(chat) {
                slot.insert(chat::called(tx, chat, &known).await?);
            }
            row["chat_name"] = json!(names[&chat]);
            named(&mut row, &known, me);
            hits.push(row);
        }
        return Ok(json!({"hits": hits}));
    }
    let Some(chat) = chat else {
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT c.id,jsonb_build_object('chat',c.id,'kind',c.kind,'members',(SELECT jsonb_agg(o.user_id ORDER BY o.joined,o.user_id) FROM chat_members o WHERE o.chat_id=c.id),'unread',(SELECT count(*) FROM chat_messages u WHERE u.chat_id=c.id AND u.seq>me.read AND u.note IS NULL AND u.withdrawn IS NULL AND u.sender_id<>me.user_id),'last_message',(SELECT max(x.created) FROM chat_messages x WHERE x.chat_id=c.id)) FROM chat_members me JOIN chats c ON c.id=me.chat_id WHERE me.user_id=lumen_uid() ORDER BY (SELECT max(x.seq) FROM chat_messages x WHERE x.chat_id=c.id) DESC NULLS LAST,c.id LIMIT 100")
            .fetch_all(tx.connection())
            .await?;
        let mut chats = Vec::new();
        for (chat, SqlJson(mut row)) in rows {
            row["name"] = json!(chat::called(tx, chat, &known).await?);
            let members = chat::only(row["members"].as_array().into_iter().flatten(), &known);
            row["members"] = members.values().cloned().collect();
            chats.push(row);
        }
        return Ok(json!({"chats": chats}));
    };
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_strip_nulls(jsonb_build_object('number',m.seq,'sender',m.sender_id,'time',m.created,'text',m.body,'file',m.file->>'name','voice_seconds',m.voice,'references',nullif(m.links,0),'answers_number',q.seq,'by_lumen',CASE WHEN m.lumen THEN true END,'forwarded_from',CASE WHEN m.withdrawn IS NULL THEN m.forwarded->'sender' END,'edited',CASE WHEN m.edited IS NOT NULL THEN true END,'withdrawn',CASE WHEN m.withdrawn IS NOT NULL THEN true END,'event',m.note,'about',m.about)) FROM chat_messages m LEFT JOIN chat_messages q ON q.id=m.reply_to AND q.seq>$3 WHERE m.chat_id=$1 AND m.seq<$2 AND m.seq>$3 ORDER BY m.seq DESC LIMIT 51")
        .bind(chat)
        .bind(before.unwrap_or(i64::MAX))
        .bind(floor)
        .fetch_all(tx.connection())
        .await?;
    let older = rows.len() > 50;
    rows.truncate(50);
    let messages: Vec<Value> = rows
        .into_iter()
        .rev()
        .map(|SqlJson(mut row)| {
            named(&mut row, &known, me);
            row
        })
        .collect();
    let members: Vec<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM chat_members WHERE chat_id=$1 ORDER BY joined,user_id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    let members: Vec<&String> = members.iter().filter_map(|id| known.get(id)).collect();
    Ok(json!({
        "chat": chat,
        "name": chat::called(tx, chat, &known).await?,
        "members": members,
        "messages": messages,
        "older": older,
    }))
}
