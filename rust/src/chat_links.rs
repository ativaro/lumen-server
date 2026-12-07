//! References from a chat to things of other Lumen apps (migration 284). A link is a kind and an id: the thing
//! stays where it is, and every reader resolves it with their own rights (`project_sources::resolve`). Whoever may
//! not see it learns neither its title nor what kind of thing it is. No run, no model, no tool.

use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    chat::{begin, names, only},
    project_sources,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// What a chat can link to (the column of migration 284 holds the same).
const KINDS: [&str; 7] = [
    "note",
    "file",
    "folder",
    "project",
    "project_task",
    "inbox_task",
    "event",
];
/// References of one message (the column of migration 284 holds the same), and hits of one kind in the search.
const MOST: usize = 10;
const HITS: usize = 8;

const NOT_VISIBLE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diesen Inhalt kannst du nicht verknüpfen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Thing {
    kind: String,
    id: Uuid,
}

type Key = (String, Uuid);

/// What the caller may see of these things, as cards; one they may not see is not in the answer.
async fn cards(tx: &mut RequestTransaction, keys: &[Key]) -> Result<HashMap<Key, Value>, ApiError> {
    Ok(project_sources::resolve(tx, keys)
        .await?
        .into_iter()
        .map(|(key, value)| {
            let mut card = Map::from_iter([("kind".to_owned(), json!(key.0))]);
            for field in [
                "id",
                "title",
                "size",
                "mime",
                "done",
                "due",
                "start",
                "calendar",
                "calendar_id",
                "project_id",
            ] {
                if let Some(found) = value.get(field).filter(|found| !found.is_null()) {
                    card.insert(field.to_owned(), found.clone());
                }
            }
            (key, Value::Object(card))
        })
        .collect())
}

/// The card, or for a thing the reader may not see nothing but that there is one.
fn or_locked(cards: &HashMap<Key, Value>, key: &Key) -> Value {
    cards
        .get(key)
        .cloned()
        .unwrap_or_else(|| json!({"locked": true}))
}

/// The things chosen for a message, each once. The sender must see every one.
pub(crate) async fn chosen(
    tx: &mut RequestTransaction,
    things: Vec<Thing>,
) -> Result<Vec<Key>, ApiError> {
    let mut keys: Vec<Key> = Vec::new();
    for thing in things {
        if !KINDS.contains(&thing.kind.as_str()) {
            return Err(invalid());
        }
        let key = (thing.kind, thing.id);
        if !keys.contains(&key) {
            keys.push(key);
        }
    }
    if keys.len() > MOST {
        return Err(invalid());
    }
    let seen = cards(tx, &keys).await?;
    if keys.iter().any(|key| !seen.contains_key(key)) {
        return Err(NOT_VISIBLE);
    }
    Ok(keys)
}

/// Stores the references a new message carries.
pub(crate) async fn attach(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    keys: &[Key],
) -> Result<(), ApiError> {
    for (position, (kind, id)) in keys.iter().enumerate() {
        sqlx::query("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,position,added_by) VALUES($1,$2,'shared',$3,$4,$5,lumen_uid())")
            .bind(chat)
            .bind(message)
            .bind(kind)
            .bind(id)
            .bind(position as i16)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// The references of every message from `from` on, as the caller sees them.
pub(crate) async fn shown(
    tx: &mut RequestTransaction,
    chat: Uuid,
    from: i64,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<(Uuid, String, String, Uuid)> = sqlx::query_as("SELECT l.message_id,l.how,l.kind,l.resource_id FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.seq>=$2 ORDER BY m.seq,l.created,l.position")
        .bind(chat)
        .bind(from)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = rows.iter().map(|row| (row.2.clone(), row.3)).collect();
    let seen = cards(tx, &keys).await?;
    Ok(rows
        .into_iter()
        .zip(keys)
        .map(|((message, how, ..), key)| {
            let mut link = or_locked(&seen, &key);
            link["message"] = json!(message);
            link["how"] = json!(how);
            link
        })
        .collect())
}

/// For the chat list: the first reference of each of these messages, as the caller sees it.
pub(crate) async fn firsts(
    tx: &mut RequestTransaction,
    messages: &[Uuid],
) -> Result<HashMap<Uuid, Value>, ApiError> {
    let rows: Vec<(Uuid, String, Uuid)> = sqlx::query_as("SELECT message_id,kind,resource_id FROM chat_links WHERE message_id=ANY($1) AND how='shared' AND position=0")
        .bind(messages)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = rows.iter().map(|row| (row.1.clone(), row.2)).collect();
    let seen = cards(tx, &keys).await?;
    Ok(rows
        .into_iter()
        .zip(keys)
        .map(|((message, ..), key)| (message, or_locked(&seen, &key)))
        .collect())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Search {
    #[serde(default)]
    query: String,
}

/// "Aus Lumen": what the caller can link, the newest of each kind or those whose name holds `query`.
pub(crate) async fn things(
    State(db): State<Database>,
    Query(search): Query<Search>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    let mut keys: Vec<Key> = Vec::new();
    for kind in KINDS {
        let found = project_sources::lookup(&mut tx, kind, search.query.trim(), 0, "all").await?;
        keys.extend(
            found["items"]
                .as_array()
                .into_iter()
                .flatten()
                .take(HITS)
                .filter_map(|item| Some((kind.to_owned(), item["id"].as_str()?.parse().ok()?))),
        );
    }
    let seen = cards(&mut tx, &keys).await?;
    tx.commit().await?;
    let items: Vec<&Value> = keys.iter().filter_map(|key| seen.get(key)).collect();
    Ok(Json(json!({"items": items})))
}

/// "In Chat & Meet", next to a thing in its own app: where in the caller's chats it comes up, and the chats it could
/// go into. Whoever may not see the thing learns of no place.
pub(crate) async fn linked(
    State(db): State<Database>,
    Query(thing): Query<Thing>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    let key = chosen(&mut tx, vec![thing]).await?.remove(0);
    // A file keeps its places when it gets a new version.
    let ids: Vec<Uuid> = if key.0 == "file" {
        sqlx::query_scalar("SELECT f.id FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=$1")
            .bind(key.1)
            .fetch_all(tx.connection())
            .await?
    } else {
        vec![key.1]
    };
    // The second half are files a message carries from the sender's device. Row security keeps both to the
    // caller's chats and to what was written since they joined.
    // that half reads every message the caller may see; keep a column to index once chats grow large.
    let places: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('chat',p.chat_id,'how',p.how,'message',p.message_id,'sender',m.sender_id,'text',left(m.body,80),'created',coalesce(m.created,p.created)) FROM (SELECT chat_id,message_id,how,created FROM chat_links WHERE kind=$1 AND resource_id=ANY($2) UNION ALL SELECT chat_id,id,'shared',created FROM chat_messages WHERE $1='file' AND file->>'id'=ANY($3)) p LEFT JOIN chat_messages m ON m.id=p.message_id ORDER BY coalesce(m.created,p.created) DESC LIMIT 50")
        .bind(&key.0)
        .bind(&ids)
        .bind(ids.iter().map(Uuid::to_string).collect::<Vec<_>>())
        .fetch_all(tx.connection())
        .await?;
    let chats: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'kind',c.kind,'name',c.name,'peer',CASE WHEN c.kind='direct' THEN (SELECT o.user_id FROM chat_members o WHERE o.chat_id=c.id AND o.user_id<>me.user_id LIMIT 1) END) FROM chat_members me JOIN chats c ON c.id=me.chat_id WHERE me.user_id=lumen_uid() ORDER BY coalesce((SELECT max(x.created) FROM chat_messages x WHERE x.chat_id=c.id),c.created) DESC,c.id")
        .fetch_all(tx.connection())
        .await?;
    let known = names(&mut tx).await?;
    tx.commit().await?;
    let named = only(
        chats
            .iter()
            .map(|row| &row.0["peer"])
            .chain(places.iter().map(|row| &row.0["sender"])),
        &known,
    );
    let places: Vec<Value> = places.into_iter().map(|row| row.0).collect();
    let chats: Vec<Value> = chats.into_iter().map(|row| row.0).collect();
    Ok(Json(
        json!({"places": places, "chats": chats, "names": named}),
    ))
}
