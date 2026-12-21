//! References from a chat to things of other Lumen apps (migration 284). A link is a kind and an id: the thing
//! stays where it is, and every reader resolves it with their own rights (`project_sources::resolve`). Whoever may
//! not see it learns neither its title nor what kind of thing it is. The sender alone learns who in the chat cannot
//! see what they sent, and for a file or folder may let those read it. No tool reads or writes references itself; saved
//! project notes record the messages they link to (`noted`).

use crate::{
    access::{Database, Device, Error, RequestTransaction},
    api::{ApiError, invalid},
    chat::{NO_MESSAGE, begin, input, managed, names, only},
    drive_share,
    infrastructure_shares::act_as,
    project_sources,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeSet, HashMap};
use uuid::Uuid;

/// What can be attached to a message. Private contacts and drafts only have a way back.
const KINDS: [&str; 16] = [
    "note",
    "file",
    "folder",
    "project",
    "project_task",
    "inbox_task",
    "event",
    "mail",
    "conversation",
    "recording",
    "code",
    "system",
    "incident",
    "bookmark",
    "household",
    // Made from a message and linked back, but not offered by "Aus Lumen": nobody else could read it.
    "memory",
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

pub(crate) type Key = (String, Uuid);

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
                "sender",
                "url",
                "location",
                "type",
                "owner",
            ] {
                if let Some(found) = value.get(field).filter(|found| !found.is_null()) {
                    card.insert(field.to_owned(), found.clone());
                }
            }
            // A conversation is linked as a whole; its card also names the newest turn, which opens it.
            if key.0 == "conversation" {
                card.insert("task".to_owned(), card["id"].clone());
                card.insert("id".to_owned(), json!(key.1));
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

/// Of these things those the caller may see; the others they cannot pass on (a reference of someone else's message,
/// forwarded, keeps only what its forwarder sees).
pub(crate) async fn visible(
    tx: &mut RequestTransaction,
    keys: Vec<Key>,
) -> Result<Vec<Key>, ApiError> {
    let seen = cards(tx, &keys).await?;
    Ok(keys
        .into_iter()
        .filter(|key| seen.contains_key(key))
        .collect())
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

/// For each of these things (with the `seq` of its message): who else can read the message and may not see the
/// thing. Asked as each of them, like their notifications.
// one round per member on every read of one's own references; ask on demand once groups are large.
async fn blind(
    tx: &mut RequestTransaction,
    chat: Uuid,
    wanted: &[(i64, Key)],
    known: &HashMap<Uuid, String>,
) -> Result<Vec<Vec<Uuid>>, ApiError> {
    let mut out = vec![Vec::new(); wanted.len()];
    if wanted.is_empty() {
        return Ok(out);
    }
    let others: Vec<(Uuid, i64)> = sqlx::query_as("SELECT user_id,since FROM chat_members WHERE chat_id=$1 AND user_id<>lumen_uid() ORDER BY joined,user_id")
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = wanted.iter().map(|row| row.1.clone()).collect();
    let me = tx.session.id;
    for (person, since) in others.into_iter().filter(|row| known.contains_key(&row.0)) {
        act_as(tx, person).await?;
        let theirs = cards(tx, &keys).await?;
        for (without, (seq, key)) in out.iter_mut().zip(wanted) {
            if since < *seq && !theirs.contains_key(key) {
                without.push(person);
            }
        }
    }
    act_as(tx, me).await?;
    Ok(out)
}

/// The references of every message from `from` up to `upto`, as the caller sees them. On their own they also learn who
/// does not (`blind`) and whether they can change that here (`share`).
pub(crate) async fn shown(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (from, upto): (i64, i64),
    known: &HashMap<Uuid, String>,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<(Uuid, String, String, Uuid, i64, bool, bool)> = sqlx::query_as("SELECT l.message_id,l.how,l.kind,l.resource_id,m.seq,m.sender_id=lumen_uid(),l.added_by=lumen_uid() FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.seq>=$2 AND m.seq<=$3 AND (l.how<>'shared' OR m.withdrawn IS NULL) ORDER BY m.seq,l.created,l.position")
        .bind(chat)
        .bind(from)
        .bind(upto)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = rows.iter().map(|row| (row.2.clone(), row.3)).collect();
    let seen = cards(tx, &keys).await?;
    let own: Vec<usize> = (0..rows.len())
        .filter(|&at| rows[at].5 && rows[at].1 == "shared" && seen.contains_key(&keys[at]))
        .collect();
    let wanted: Vec<(i64, Key)> = own
        .iter()
        .map(|&at| (rows[at].4, keys[at].clone()))
        .collect();
    let without = blind(tx, chat, &wanted, known).await?;
    let mut links: Vec<Value> = rows
        .iter()
        .zip(&keys)
        .map(|((message, how, _, _, _, _, mine), key)| {
            let mut link = if key.0 == "vault_entry" && *mine {
                json!({"kind":key.0,"id":key.1})
            } else {
                or_locked(&seen, key)
            };
            link["message"] = json!(message);
            link["how"] = json!(how);
            link
        })
        .collect();
    for (at, people) in own.into_iter().zip(without) {
        if people.is_empty() {
            continue;
        }
        let (kind, id) = &keys[at];
        if matches!(kind.as_str(), "file" | "folder") && drive_share::changes(&tx.session) {
            let may = drive_share::grantable(tx, kind == "folder", *id).await;
            links[at]["share"] = json!(matches!(may, Ok(Some(_))));
        }
        links[at]["blind"] = json!(people);
    }
    Ok(links)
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
    for kind in KINDS.into_iter().filter(|kind| *kind != "memory") {
        let found =
            match project_sources::lookup(&mut tx, kind, search.query.trim(), 0, "all").await {
                // A device is offered what its rights open; a kind without them is left out.
                Err(error) if error.0 == StatusCode::FORBIDDEN => continue,
                found => found?,
            };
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

/// A reference keeps the id it was made with, while its card names the newest version of a file: every id the file
/// has had, so that each of them finds the reference. Other things have the one.
async fn versions(
    tx: &mut RequestTransaction,
    kind: &str,
    id: Uuid,
) -> Result<Vec<Uuid>, ApiError> {
    if kind != "file" {
        return Ok(vec![id]);
    }
    Ok(sqlx::query_scalar("SELECT f.id FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=$1")
        .bind(id)
        .fetch_all(tx.connection())
        .await?)
}

/// "In Chat & Meet", next to a thing in its own app: where in the caller's chats it comes up, and the chats it could
/// go into. Whoever may not see the thing learns of no place.
pub(crate) async fn linked(
    State(db): State<Database>,
    Query(thing): Query<Thing>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    if !KINDS.contains(&thing.kind.as_str())
        && !matches!(
            thing.kind.as_str(),
            "contact" | "mail_draft" | "vault_entry" | "reminder"
        )
    {
        return Err(invalid());
    }
    let key = (thing.kind, thing.id);
    let visible = if key.0 == "vault_entry" {
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_links WHERE kind='vault_entry' AND resource_id=$1 AND added_by=lumen_uid())")
            .bind(key.1).fetch_one(tx.connection()).await?
    } else {
        cards(&mut tx, std::slice::from_ref(&key))
            .await?
            .contains_key(&key)
    };
    if !visible {
        return Err(NOT_VISIBLE);
    }
    // A file keeps its places when it gets a new version.
    let ids = versions(&mut tx, &key.0, key.1).await?;
    // The second part are files a message carries from the sender's device, the third the chats the caller asked
    // @Lumen from in this conversation. Row security keeps the first two to the caller's chats and to what was
    // written since they joined; her runs stay hers after she left a chat, so the third asks whether she is in it.
    // the second part reads every message the caller may see; keep a column to index once chats grow large.
    let places: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('chat',p.chat_id,'how',p.how,'message',p.message_id,'sender',m.sender_id,'text',left(m.body,80),'created',coalesce(m.created,p.created)) FROM (SELECT chat_id,message_id,how,created FROM chat_links WHERE kind=$1 AND resource_id=ANY($2) AND ($1<>'vault_entry' OR added_by=lumen_uid()) UNION ALL SELECT chat_id,id,'shared',created FROM chat_messages WHERE $1='file' AND file->>'id'=ANY($3) UNION ALL SELECT r.chat_id,r.message_id,'asked',r.created FROM chat_runs r JOIN tasks t ON t.id=r.task_id WHERE $1='conversation' AND t.conversation_id=ANY($2) AND lumen_chat_since(r.chat_id) IS NOT NULL) p LEFT JOIN chat_messages m ON m.id=p.message_id WHERE p.how<>'shared' OR m.withdrawn IS NULL ORDER BY coalesce(m.created,p.created) DESC LIMIT 50")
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

/// "Zum Lesen freigeben": for a file or folder in one's own message, lets those read it who can read the message
/// and not the thing. The one place where Chat gives a right, and only on this click.
pub(crate) async fn open_up(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, thing, _slot): (_, Thing, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    // A chat message is no way around the rights for Drive's sharing.
    drive_share::gate(&mut tx, &Method::POST).await?;
    if !matches!(thing.kind.as_str(), "file" | "folder") {
        return Err(invalid());
    }
    // The page names what its card shows; the message may have been sent with an earlier version of that file.
    let ids = versions(&mut tx, &thing.kind, thing.id).await?;
    let seq: i64 = sqlx::query_scalar("SELECT m.seq FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.id=$2 AND m.sender_id=lumen_uid() AND m.withdrawn IS NULL AND l.how='shared' AND l.kind=$3 AND l.resource_id=ANY($4)")
        .bind(chat)
        .bind(message)
        .bind(&thing.kind)
        .bind(&ids)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NOT_VISIBLE)?;
    let folder = thing.kind == "folder";
    let known = names(&mut tx).await?;
    let people = blind(&mut tx, chat, &[(seq, (thing.kind, thing.id))], &known)
        .await?
        .remove(0);
    if !people.is_empty() {
        drive_share::let_read(&mut tx, folder, thing.id, &people).await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"people": people})))
}

/// The project a group belongs to, as the caller sees it.
pub(crate) async fn project(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Option<Value>, ApiError> {
    let id: Option<Uuid> =
        sqlx::query_scalar("SELECT resource_id FROM chat_links WHERE chat_id=$1 AND how='group'")
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?;
    let Some(id) = id else {
        return Ok(None);
    };
    let key = ("project".to_owned(), id);
    let seen = cards(tx, std::slice::from_ref(&key)).await?;
    Ok(Some(or_locked(&seen, &key)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Binding {
    id: Option<Uuid>,
}

/// Who manages a group links it to one project they see, or to none. It gives nobody a right in that project.
pub(crate) async fn bind(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot): (_, Binding, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::PUT).await?;
    managed(&mut tx, chat).await?;
    if let Some(id) = value.id {
        let kind = "project".to_owned();
        chosen(&mut tx, vec![Thing { kind, id }]).await?;
    }
    sqlx::query("DELETE FROM chat_links WHERE chat_id=$1 AND how='group'")
        .bind(chat)
        .execute(tx.connection())
        .await?;
    if let Some(id) = value.id {
        sqlx::query("INSERT INTO chat_links(chat_id,how,kind,resource_id,added_by) VALUES($1,'group','project',$2,lumen_uid())")
            .bind(chat)
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

/// Remove the optional chat origin from a create request before the app validates its own fields.
pub(crate) fn take_origin(value: &mut Value) -> Result<Option<Uuid>, ApiError> {
    let source = value
        .as_object_mut()
        .and_then(|fields| fields.remove("from_message"));
    serde_json::from_value(source.unwrap_or_default()).map_err(|_| invalid())
}

fn writes_chat(tx: &RequestTransaction) -> bool {
    match tx.session.device {
        Device::Browser => true,
        Device::Mobile(_) | Device::Desktop { .. } => {
            tx.session.capabilities.iter().any(|right| right == "chat")
        }
        _ => false,
    }
}

/// The messages a text links to, as `lumen_chat_read` writes such a link (`chat_tool::sources`).
fn linked_messages(text: &str) -> BTreeSet<(Uuid, i64)> {
    text.split("app=chat&chat=")
        .skip(1)
        .filter_map(|rest| {
            let chat = rest.get(..36)?.parse().ok()?;
            let number = rest.get(36..)?.strip_prefix("&message=")?;
            let end = number
                .find(|c: char| !c.is_ascii_digit())
                .unwrap_or(number.len());
            // `message=12ab…` is the id of a message (another address of the app), not message 12.
            if number[end..].starts_with(|c: char| c.is_alphanumeric() || c == '-') {
                return None;
            }
            Some((chat, number[..end].parse().ok()?))
        })
        .collect()
}

/// The notes of a project were saved: a message they newly link to is recorded as made into that project, one whose
/// link went is not any more. So message and project lead to each other ("✓" on a marked message, "In Chat" at the
/// project), whoever wrote the notes, and taking a change back takes the record along. Only for messages the caller
/// can read; the record gives nobody a right.
pub(crate) async fn noted(
    tx: &mut RequestTransaction,
    project: Uuid,
    before: &str,
    after: &str,
) -> Result<(), ApiError> {
    const ADD: &str = "INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) SELECT chat_id,id,'made','project',$3,lumen_uid() FROM chat_messages WHERE chat_id=$1 AND seq=$2 AND note IS NULL ON CONFLICT DO NOTHING";
    const TAKE: &str = "DELETE FROM chat_links WHERE chat_id=$1 AND how='made' AND kind='project' AND resource_id=$3 AND added_by=lumen_uid() AND message_id=(SELECT id FROM chat_messages WHERE chat_id=$1 AND seq=$2)";
    let (old, new) = (linked_messages(before), linked_messages(after));
    // A run writes for the person (`Worker`), like its chat tools.
    if old == new || !(writes_chat(tx) || tx.session.device == Device::Worker) {
        return Ok(());
    }
    let mut chats = BTreeSet::new();
    let added = new.difference(&old).map(|link| (ADD, *link));
    for (sql, (chat, number)) in added.chain(old.difference(&new).map(|link| (TAKE, *link))) {
        let done = sqlx::query(sql)
            .bind(chat)
            .bind(number)
            .bind(project)
            .execute(tx.connection())
            .await?;
        if done.rows_affected() > 0 {
            chats.insert(chat);
        }
    }
    for chat in chats {
        tx.chat_announce(chat, None).await?;
    }
    Ok(())
}

/// "Daraus anlegen" for what takes the words of the message with it (a note, a project task): the app's own create
/// records the message in the same transaction. The record says whose words the thing holds (`lumen_chat_taken`),
/// so the thing never exists without it, and no limit applies.
pub(crate) async fn record(
    tx: &mut RequestTransaction,
    message: Uuid,
    kind: &str,
    id: Uuid,
) -> Result<(), ApiError> {
    // Like every write of Chat (`chat::begin`), here inside the transaction of another app's create.
    if !writes_chat(tx) {
        return Err(Error::Scope.into());
    }
    let chat: Uuid =
        sqlx::query_scalar("SELECT chat_id FROM chat_messages WHERE id=$1 AND note IS NULL")
            .bind(message)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NO_MESSAGE)?;
    sqlx::query("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) VALUES($1,$2,'made',$3,$4,lumen_uid()) ON CONFLICT DO NOTHING")
        .bind(chat)
        .bind(message)
        .bind(kind)
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.chat_announce(chat, None).await
}

/// What a step of a run made (`made` of its way back: kind and id) is recorded as made from the message the run is
/// about, like "Daraus anlegen" does by hand. The step's own take-back removes it again (`unmake`).
pub(crate) async fn made_by_step(
    tx: &mut RequestTransaction,
    step: Uuid,
    made: &Value,
) -> Result<(), ApiError> {
    let (Some(kind), Some(id)) = (
        made["kind"].as_str(),
        made["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()),
    ) else {
        return Ok(());
    };
    let task: Option<Uuid> = sqlx::query_scalar("SELECT task_id FROM acts WHERE id=$1")
        .bind(step)
        .fetch_optional(tx.connection())
        .await?;
    match task {
        Some(task) => made_in_run(tx, task, kind, id).await,
        None => Ok(()),
    }
}

/// What a tool of a run made is recorded as made from the message the run is about (`chat_runs.about`): message and
/// thing lead to each other. The one way for every kind of thing a run makes; a run about no message records
/// nothing. A record that cannot be written never undoes what was already made: it is left out.
pub(crate) async fn made_in_run(
    tx: &mut RequestTransaction,
    task: Uuid,
    kind: &str,
    id: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("SAVEPOINT made_in_run")
        .execute(tx.connection())
        .await?;
    let chat: Option<Uuid> = match sqlx::query_scalar("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) SELECT m.chat_id,m.id,'made',$2,$3,lumen_uid() FROM chat_runs r JOIN chat_messages m ON m.chat_id=r.chat_id AND m.seq=r.about AND m.note IS NULL WHERE r.task_id=lumen_root($1) AND (SELECT count(*) FROM chat_links WHERE message_id=m.id AND how='made' AND added_by=lumen_uid())<$4 ON CONFLICT DO NOTHING RETURNING chat_id")
        .bind(task)
        .bind(kind)
        .bind(id)
        .bind(MOST as i64)
        .fetch_optional(tx.connection())
        .await
    {
        Ok(chat) => chat,
        Err(_) => {
            sqlx::query("ROLLBACK TO SAVEPOINT made_in_run")
                .execute(tx.connection())
                .await?;
            None
        }
    };
    if let Some(chat) = chat {
        tx.chat_announce(chat, None).await?;
    }
    Ok(())
}

/// A step that is taken back takes the record of what it made along.
pub(crate) async fn unmake(tx: &mut RequestTransaction, made: &Value) -> Result<(), ApiError> {
    let (Some(kind), Some(id)) = (
        made["kind"].as_str(),
        made["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()),
    ) else {
        return Ok(());
    };
    let chats: Vec<Uuid> = sqlx::query_scalar("DELETE FROM chat_links WHERE how='made' AND kind=$1 AND resource_id=$2 AND added_by=lumen_uid() RETURNING chat_id")
        .bind(kind)
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    for chat in chats.into_iter().collect::<BTreeSet<_>>() {
        tx.chat_announce(chat, None).await?;
    }
    Ok(())
}

/// "Daraus anlegen": a reader records what they made from a message with an app's own way, so that message and
/// thing lead to each other. The chat creates nothing itself.
pub(crate) async fn made(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, thing, _slot): (_, Thing, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    let there: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM chat_messages WHERE id=$1 AND chat_id=$2 AND note IS NULL)",
    )
    .bind(message)
    .bind(chat)
    .fetch_one(tx.connection())
    .await?;
    if !there {
        return Err(NO_MESSAGE);
    }
    let (kind, id) = chosen(&mut tx, vec![thing]).await?.remove(0);
    // Per person as many as a message can carry; recording the same again changes nothing.
    sqlx::query("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) SELECT $1,$2,'made',$3,$4,lumen_uid() WHERE (SELECT count(*) FROM chat_links WHERE message_id=$2 AND how='made' AND added_by=lumen_uid())<$5 ON CONFLICT DO NOTHING")
        .bind(chat)
        .bind(message)
        .bind(kind)
        .bind(id)
        .bind(MOST as i64)
        .execute(tx.connection())
        .await?;
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}
