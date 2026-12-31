//! Lumen Chat & Meet, the writing half: people on this server write each other, one to one or in a group.
//! Membership is the only right: row security (migrations 282, 283) shows a member the chat and what is written
//! since they joined, and nothing after they are removed. A file or voice message stays in the sender's own Drive;
//! whoever may read its message reads it from there. References to things of other apps are in `chat_links.rs`.
//! The sender may change the words of an own message or take it back (migration 288): then its place stays and
//! nothing of what it said. Anyone in a chat pins a message there for everyone (migration 290). The browser, and a
//! paired phone or a Lumen Chat window of a desktop with the right `chat`. A person asks Lumen from a chat as she asks it anywhere: an ordinary task with her text and her rights
//! (`run`, migration 297). Where her question stands in the chat, the run reaches only what the others may see.
//! Lumen reads and writes chats with two tools of every run (`chat_tool.rs`).
//! Every write to a chat holds that chat's advisory lock, so `seq` grows in the order of the commits. Open
//! pages learn of a change from the account's event stream (`chat.changed`) and read again.

use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    chat_links,
    file_storage::Location,
    infrastructure_shares::act_as,
    notification_delivery as delivery,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// Messages of one page (opened at one message: half before it, half after), and how many newer ones one read returns.
const PAGE: i64 = 50;
const NEWER: i64 = 200;
/// The longest message and group name (the columns of migration 282 hold the same).
const TEXT: usize = 8000;
const NAME: usize = 60;
const ICONS: [&str; 4] = ["house", "mountain", "leaf", "ball"];
/// The reactions (the constraint of migration 333 holds the same).
const SIGNS: [&str; 17] = [
    "👍", "❤️", "😄", "🙏", "😂", "🎉", "👏", "👀", "✅", "🔥", "😮", "😢", "🤔", "💪", "🚚", "📦",
    "☕",
];
/// The longest voice message in seconds the server takes.
const VOICE: i32 = 600;

const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Diesen Chat gibt es nicht.");
/// What a phone or a chat window without the right `tasks` is told: it writes here and does not ask Lumen (`may_ask`).
const NO_ASKING: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Lumen antwortet von diesem Gerät erst mit dem Recht „Gespräche und Serveraufträge“. Du gibst es in Lumen im Browser unter Einstellungen → Verbindungen und Geräte → Geräte → Serverdaten.",
);
const MANAGES: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das kann nur, wer die Gruppe verwaltet.",
);
const GROUP_ONLY: ApiError = ApiError(StatusCode::CONFLICT, "Das geht nur in einer Gruppe.");
const LAST_MANAGER: ApiError = ApiError(StatusCode::CONFLICT, "Jemand muss die Gruppe verwalten.");
const NO_PERSON: ApiError = ApiError(StatusCode::BAD_REQUEST, "Dieses Konto gibt es nicht.");
const NOT_IN: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Person ist nicht in der Gruppe.",
);
const QUOTE: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Nachricht kannst du nicht zitieren.",
);

pub const NO_MESSAGE: ApiError = ApiError(StatusCode::NOT_FOUND, "Diese Nachricht gibt es nicht.");
pub(crate) const NO_FILE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Datei ist nicht mehr verfügbar.",
);
const NOT_YOURS: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Datei kannst du nicht senden.",
);
const JOB_GONE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Deine Antwort erreicht diesen Auftrag nicht mehr: Sein Gespräch ging woanders weiter, wurde gelöscht oder lässt sich nicht fortsetzen. Nimm den Bezug mit dem X weg, dann fragst du neu.",
);
const NOT_OWN: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das geht nur bei eigenen Nachrichten.",
);
/// Whether what her yes did with the call `c` was taken back since: the message it sent is withdrawn, or none of the
/// messages it marked still carries her mark. One definition for the card in the chat and for what a later run is told.
macro_rules! taken_back {
    () => {
        "(c.confirmation->'effect'->'marked' IS NOT NULL AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(c.confirmation->'effect'->'marked') x JOIN chat_marks k ON k.message_id=x.value::uuid AND k.added_by=lumen_uid() AND k.label=c.confirmation->'effect'->>'label') OR EXISTS(SELECT 1 FROM chat_messages s WHERE s.client_key=c.id AND s.sender_id=lumen_uid() AND s.lumen AND s.withdrawn IS NOT NULL))"
    };
}
pub(crate) use taken_back;

/// Whether the conversation of run `$task` holds a turn she asked of Lumen from chat `$chat` herself, alone or with
/// the others reading along. A job only stands in her window there (`job`): it reaches nothing by it.
macro_rules! asked_here {
    ($task:literal, $chat:literal) => {
        concat!(
            "EXISTS(SELECT 1 FROM tasks own JOIN tasks q ON q.conversation_id=own.conversation_id JOIN chat_runs x ON x.task_id=q.id WHERE own.id=",
            $task,
            " AND x.chat_id=",
            $chat,
            " AND q.asked AND q.routine_id IS NULL)"
        )
    };
}
pub(crate) use asked_here;
/// Whether run `$task` of her window came there on its own (a routine or a wake), in a conversation that did not begin
/// with a question she asked there alone. Such a run neither holds her input nor is what her next question goes on from
/// (`show`, `ask_herself`). `asked_here` is the wider one: it also counts the question the others read, and every turn
/// after an answer of hers.
macro_rules! came_alone {
    ($task:literal, $chat:literal) => {
        concat!(
            "(",
            $task,
            ".routine_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM tasks q JOIN chat_runs x ON x.task_id=q.id WHERE q.id=",
            $task,
            ".conversation_id AND q.routine_id IS NULL AND x.message_id IS NULL AND x.chat_id=",
            $chat,
            "))"
        )
    };
}
const WITHDRAWN: ApiError = ApiError(StatusCode::CONFLICT, "Diese Nachricht ist zurückgenommen.");
const FORWARDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Weitergeleitete Nachrichten lassen sich nicht ändern.",
);

/// One message as the member may see it: a quoted text from before they joined stays away.
const MESSAGE: &str = "SELECT jsonb_build_object('id',m.id,'seq',m.seq,'lumen',m.lumen,'sender',m.sender_id,'text',m.body,'note',m.note,'about',m.about,'created',m.created,'file',m.file-'id'-'opened','voice',m.voice,'said',CASE WHEN m.voice IS NOT NULL THEN lumen_chat_said(m) END,'edited',m.edited IS NOT NULL,'withdrawn',m.withdrawn IS NOT NULL,'mentions',m.mentions,'thread',m.thread,'forwarded',CASE WHEN m.withdrawn IS NULL THEN m.forwarded END,'reply',m.reply_to,'quote',CASE WHEN q.id IS NOT NULL THEN jsonb_build_object('sender',q.sender_id,'lumen',q.lumen,'text',CASE WHEN q.note='meeting' THEN '' ELSE left(lumen_chat_words(q),200) END,'file',q.file-'id'-'opened','voice',q.voice,'withdrawn',q.withdrawn IS NOT NULL)||CASE WHEN q.note IS NULL THEN '{}'::jsonb WHEN q.note='meeting' THEN jsonb_build_object('note',q.note,'meeting',nullif(q.body,'')) ELSE jsonb_build_object('note',q.note) END END,'key',CASE WHEN m.sender_id=lumen_uid() THEN m.client_key END) FROM chat_messages m LEFT JOIN chat_messages q ON q.id=m.reply_to WHERE m.chat_id=$1";

pub async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
) -> Result<RequestTransaction, ApiError> {
    // The browser passes; a paired phone or a Lumen Chat window of her desktop needs the right `chat`.
    Ok(db.begin(headers, &method, Scope::Area("chat")).await?)
}

/// Writes to chats at a time, of the API's connections; the others wait here in the order they came, holding none.
/// Not the places for request bodies (`notes::work_slot`): a chat write is small, and two at a time kept 70 people
/// who sent in the same moment waiting for seconds, some in vain.
// one line for all chats; one per chat if a slow write to one is ever felt in another.
static WRITES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(16);

/// What a chat write weighs at most; a question to Lumen weighs what every order to it may.
const BODY: usize = 64 * 1024;

/// The body of a write, read only for a session that may write in chats.
async fn received<T: DeserializeOwned>(
    db: &Database,
    request: Request,
    most: usize,
) -> Result<(HeaderMap, T), ApiError> {
    begin(db, request.headers(), request.method().clone())
        .await?
        .commit()
        .await?;
    let (headers, value) = crate::notes::object(request, most).await?;
    Ok((
        headers,
        serde_json::from_value(value).map_err(|_| invalid())?,
    ))
}

/// `received` and a place to write it.
pub async fn input<T: DeserializeOwned>(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, T, tokio::sync::SemaphorePermit<'static>), ApiError> {
    sized(db, request, BODY).await
}

/// `input` for a body that weighs up to `most`.
async fn sized<T: DeserializeOwned>(
    db: &Database,
    request: Request,
    most: usize,
) -> Result<(HeaderMap, T, tokio::sync::SemaphorePermit<'static>), ApiError> {
    let (headers, value) = received(db, request, most).await?;
    Ok((headers, value, write_place().await?))
}

async fn write_place() -> Result<tokio::sync::SemaphorePermit<'static>, ApiError> {
    // As long as `notes::work_slot` waits, for the same reason.
    tokio::time::timeout(std::time::Duration::from_secs(10), WRITES.acquire())
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Dienst ist vorübergehend nicht verfügbar.",
        ))
}

pub async fn lock(tx: &mut RequestTransaction, key: &str) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-chat:'||$1,0))")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The chat as the caller is in it: whether it is a group and whether they manage it.
pub async fn room(tx: &mut RequestTransaction, chat: Uuid) -> Result<(bool, bool), ApiError> {
    sqlx::query_as("SELECT c.kind='group',m.admin FROM chats c JOIN chat_members m ON m.chat_id=c.id AND m.user_id=lumen_uid() WHERE c.id=$1")
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(GONE)
}

/// What the caller's chat is called: the group's name, or the other person's.
pub(crate) async fn called(
    tx: &mut RequestTransaction,
    chat: Uuid,
    known: &HashMap<Uuid, String>,
) -> Result<String, ApiError> {
    let (name, other): (String, Option<Uuid>) = sqlx::query_as("SELECT c.name,(SELECT m.user_id FROM chat_members m WHERE m.chat_id=c.id AND c.kind='direct' AND m.user_id<>lumen_uid()) FROM chats c WHERE c.id=$1")
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(GONE)?;
    Ok(other
        .and_then(|other| known.get(&other).cloned())
        .unwrap_or(name))
}

/// A group the caller manages, locked for a change.
pub(crate) async fn managed(tx: &mut RequestTransaction, chat: Uuid) -> Result<(), ApiError> {
    lock(tx, &chat.to_string()).await?;
    match room(tx, chat).await? {
        (false, _) => Err(GROUP_ONLY),
        (true, false) => Err(MANAGES),
        (true, true) => Ok(()),
    }
}

// every answer reads all active accounts; look up only the mentioned ones once a server has thousands.
/// The accounts one may write to and add.
pub(crate) async fn accounts(
    tx: &mut RequestTransaction,
) -> Result<HashMap<Uuid, String>, ApiError> {
    Ok(tx.chat_directory().await?.into_iter().collect())
}

/// Who may have written in the caller's chats: the accounts, and the guests of those chats, marked as such.
pub async fn names(tx: &mut RequestTransaction) -> Result<HashMap<Uuid, String>, ApiError> {
    let mut known = accounts(tx).await?;
    // Row security answers only the guests of her own chats.
    let guests: Vec<(Uuid, String)> = sqlx::query_as("SELECT id,name||' (Gast)' FROM chat_guests")
        .fetch_all(tx.connection())
        .await?;
    known.extend(guests);
    Ok(known)
}

/// The chosen people, each once and without the caller; every one has an active account.
fn chosen(
    people: Vec<Uuid>,
    me: Uuid,
    known: &HashMap<Uuid, String>,
) -> Result<Vec<Uuid>, ApiError> {
    let mut out: Vec<Uuid> = Vec::new();
    for person in people {
        if !known.contains_key(&person) {
            return Err(NO_PERSON);
        }
        if person != me && !out.contains(&person) {
            out.push(person);
        }
    }
    Ok(out)
}

/// A group name: one line.
pub(crate) fn title(value: &str) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let text = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.is_empty() || text.chars().count() > NAME {
        return Err(invalid());
    }
    Ok(text)
}

/// A message text: line breaks and tabs stay, other control characters go.
pub(crate) fn written(value: &str) -> Result<String, ApiError> {
    let text: String = value
        .chars()
        .filter(|c| !c.is_control() || matches!(c, '\n' | '\t'))
        .collect();
    let text = text.trim();
    if text.is_empty() || text.chars().count() > TEXT {
        return Err(invalid());
    }
    Ok(text.to_owned())
}

fn icon(value: &str) -> Result<&str, ApiError> {
    ICONS.contains(&value).then_some(value).ok_or_else(invalid)
}

/// Writes what happened to a group into its history and answers its `seq`.
pub(crate) async fn note(
    tx: &mut RequestTransaction,
    chat: Uuid,
    what: &str,
    about: Option<Uuid>,
    body: &str,
) -> Result<i64, ApiError> {
    Ok(sqlx::query_scalar("INSERT INTO chat_messages(chat_id,sender_id,note,about,body) VALUES($1,lumen_uid(),$2,$3,$4) RETURNING seq")
        .bind(chat)
        .bind(what)
        .bind(about)
        .bind(body)
        .fetch_one(tx.connection())
        .await?)
}

/// Enters a member who reads what comes after `since`.
async fn enter(
    tx: &mut RequestTransaction,
    chat: Uuid,
    person: Uuid,
    admin: bool,
    since: i64,
) -> Result<(), ApiError> {
    sqlx::query(
        "INSERT INTO chat_members(chat_id,user_id,admin,since,read) VALUES($1,$2,$3,$4,$4)",
    )
    .bind(chat)
    .bind(person)
    .bind(admin)
    .bind(since)
    .execute(tx.connection())
    .await?;
    Ok(())
}

/// Everyone with an active account, to write to.
pub async fn people(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    let me = tx.session.id;
    let people: Vec<Value> = tx
        .chat_directory()
        .await?
        .into_iter()
        .filter(|(id, _)| *id != me)
        .map(|(id, name)| json!({"id": id, "name": name}))
        .collect();
    tx.commit().await?;
    Ok(Json(json!({"people": people})))
}

/// One rule for the list, badges, Lumen, notices and the sender's read mark.
macro_rules! unread_sql {
    (filter) => {
        "u.chat_id=me.chat_id AND u.seq>me.read AND u.note IS NULL AND u.withdrawn IS NULL AND u.sender_id<>me.user_id"
    };
    () => {
        concat!(
            "(SELECT count(*) FROM chat_messages u WHERE ",
            crate::chat::unread_sql!(filter),
            ")"
        )
    };
    // What her list and the number at "Chat & Meet" show: one she left unread counts as one where nothing is new.
    (counted) => {
        concat!(
            "GREATEST(",
            crate::chat::unread_sql!(),
            ",me.left_unread::int)"
        )
    };
}
pub(crate) use unread_sql;

/// The unread messages of the caller's chats that are neither muted nor archived and that no quiet time of hers holds: the number at
/// "Chat & Meet", which the web adds up from the list (`tally` in `web/src/chat.tsx`), for a paired computer.
pub(crate) async fn unread(tx: &mut RequestTransaction) -> Result<i64, ApiError> {
    Ok(sqlx::query_scalar(concat!("SELECT coalesce(sum(",unread_sql!(counted),"),0)::bigint FROM chat_members me WHERE me.user_id=lumen_uid() AND NOT me.muted AND NOT me.archived AND lumen_quiet_until(jsonb_build_object('kind','chat','id',me.chat_id)) IS NULL"))
        .fetch_one(tx.connection())
        .await?)
}

/// The caller's chats, the latest first, each with its last message and what is unread, as `call` the first unread words
/// that are for her (a mention, or in a direct chat any message), and `quiet_until` while her quiet
/// time holds its notices (`lumen_quiet_until`: the chats she let through have none).
pub async fn list(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    // What the others wrote reaches this device with this answer: their pages then show „angekommen“. The caller's
    // own pages show nothing of it, so they are not told to read everything once more. `was` is the row before.
    tx.record_if_possible(async |tx| {
        let arrived: Vec<(Uuid, i64, i64)> = sqlx::query_as("UPDATE chat_members m SET delivered=(SELECT max(seq) FROM chat_messages x WHERE x.chat_id=m.chat_id) FROM chat_members was WHERE m.user_id=lumen_uid() AND was.chat_id=m.chat_id AND was.user_id=m.user_id AND EXISTS(SELECT 1 FROM chat_messages y WHERE y.chat_id=m.chat_id AND y.seq>GREATEST(m.delivered,m.read) AND y.sender_id<>m.user_id AND y.note IS NULL) RETURNING m.chat_id,GREATEST(was.delivered,was.read),m.delivered")
            .fetch_all(tx.connection())
            .await?;
        for (chat, was, now) in arrived {
            tx.chat_marked(chat, (was, now), false).await?;
        }
        Ok(())
    }).await?;
    let chats: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!("SELECT jsonb_build_object('id',c.id,'kind',c.kind,'name',c.name,'icon',c.icon,'guests',EXISTS(SELECT 1 FROM chat_guests g WHERE g.chat_id=c.id AND g.revoked IS NULL AND coalesce(g.seen,g.created)>clock_timestamp()-interval '30 days'),'muted',me.muted,'pinned',me.pinned,'archived',me.archived,'unread',",unread_sql!(counted),",'by_hand',me.left_unread AND NOT EXISTS(SELECT 1 FROM chat_messages u WHERE ",unread_sql!(filter),"),'mentioned',EXISTS(SELECT 1 FROM chat_messages u WHERE ",unread_sql!(filter)," AND me.user_id=ANY(u.mentions)),'call',(SELECT jsonb_build_object('id',u.id,'links',u.links,'sender',u.sender_id,'lumen',u.lumen,'text',left(lumen_chat_words(u),200),'file',u.file-'id'-'opened','voice',u.voice) FROM chat_messages u WHERE ",unread_sql!(filter)," AND (c.kind='direct' OR me.user_id=ANY(u.mentions)) ORDER BY u.seq LIMIT 1),'quiet_until',lumen_quiet_until(jsonb_build_object('kind','chat','id',c.id)),'members',(SELECT jsonb_agg(jsonb_build_object('id',o.user_id,'since',o.since,'read',o.read,'delivered',o.delivered) ORDER BY o.joined,o.user_id) FROM chat_members o WHERE o.chat_id=c.id),'last',l.message) FROM chat_members me JOIN chats c ON c.id=me.chat_id LEFT JOIN LATERAL (SELECT m.created,jsonb_build_object('id',m.id,'links',m.links,'seq',m.seq,'sender',m.sender_id,'lumen',m.lumen,'text',left(lumen_chat_words(m),200),'file',m.file-'id'-'opened','voice',m.voice,'withdrawn',m.withdrawn IS NOT NULL,'note',m.note,'about',m.about,'created',m.created) AS message FROM chat_messages m WHERE m.chat_id=c.id ORDER BY m.seq DESC LIMIT 1) l ON true WHERE me.user_id=lumen_uid() ORDER BY me.pinned DESC,coalesce(l.created,c.created) DESC,c.id"))
        .fetch_all(tx.connection())
        .await?;
    let mut chats: Vec<Value> = chats.into_iter().map(|row| row.0).collect();
    let shown = chats
        .iter_mut()
        .flat_map(|chat| chat.as_object_mut().into_iter().flatten())
        .filter_map(|(key, message)| matches!(key.as_str(), "last" | "call").then_some(message));
    name_by_link(&mut tx, shown.collect()).await?;
    let known = names(&mut tx).await?;
    tx.commit().await?;
    let named = chats.iter().flat_map(|chat| {
        let members = chat["members"].as_array().into_iter().flatten();
        members.map(|member| &member["id"]).chain([
            &chat["last"]["sender"],
            &chat["last"]["about"],
            &chat["call"]["sender"],
        ])
    });
    let named = only(named, &known);
    Ok(Json(json!({"chats": chats, "names": named})))
}

/// A message that is only references is named by its first one.
async fn name_by_link(
    tx: &mut RequestTransaction,
    messages: Vec<&mut Value>,
) -> Result<(), ApiError> {
    let bare = |message: &Value| {
        (message["links"].as_i64() > Some(0) && message["text"] == "" && message["file"].is_null())
            .then(|| message["id"].as_str()?.parse::<Uuid>().ok())
            .flatten()
    };
    let only_linked: Vec<Uuid> = messages
        .iter()
        .filter_map(|message| bare(message))
        .collect();
    let firsts = chat_links::firsts(tx, &only_linked).await?;
    for message in messages {
        // Not taken out of the map: the list names one message twice where it is the latest and the one that wants her.
        if let Some(link) = bare(message).and_then(|id| firsts.get(&id).cloned()) {
            message["link"] = link;
        }
    }
    Ok(())
}

/// The names of the accounts an answer mentions; one that is gone or disabled has none.
pub(crate) fn only<'a>(
    ids: impl Iterator<Item = &'a Value>,
    known: &HashMap<Uuid, String>,
) -> Map<String, Value> {
    ids.filter_map(|id| id.as_str()?.parse::<Uuid>().ok())
        .filter_map(|id| Some((id.to_string(), json!(known.get(&id)?))))
        .collect()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Span {
    before: Option<i64>,
    after: Option<i64>,
    /// The oldest message the page shows: reactions may change on any of them.
    from: Option<i64>,
    /// A message to open the chat at, in the middle of its history: by its id,
    around: Option<Uuid>,
    /// or by its number in the chat, as a notice names it (`origin.item_ref`).
    at: Option<i64>,
    /// The newest message the page shows while newer ones are not on it: nothing newer is answered.
    to: Option<i64>,
    /// Only the thread of this number: its first message and its answers, paged like the chat.
    thread: Option<i64>,
    /// The voice messages the page holds without words, their own or quoted, by number with commas between.
    bare: Option<String>,
}

/// The messages of one chat (`MESSAGE` and `rest`), span by span of what the caller can read (`lumen_chat_open`): bounded
/// like that, the database does not walk what stays hidden from her. Row security is the rule all the same.
fn by_spans(rest: &str, down: bool, limit: &str) -> String {
    let way = if down { " DESC" } else { "" };
    format!(
        "SELECT x.message FROM lumen_chat_open($1) s CROSS JOIN LATERAL ({MESSAGE} AND m.seq>s.after AND m.seq<=s.upto AND {rest}{limit}) x(message) ORDER BY (x.message->>'seq')::bigint{way}{limit}"
    )
}

/// The messages of the chat `$1` from number `$2` to `$3` the caller reads, as `m`, span by span (`lumen_chat_open`):
/// for what hangs on them. Asked without the spans, the database walks everything that stays hidden from her.
pub(crate) const BETWEEN: &str = "lumen_chat_open($1) s CROSS JOIN LATERAL (SELECT * FROM chat_messages WHERE chat_id=$1 AND seq>s.after AND seq<=s.upto AND seq>=$2 AND seq<=$3 OFFSET 0) m";

/// Up to `most` messages of the chat on one side of `edge`, and whether there are further ones there.
async fn span_of(
    tx: &mut RequestTransaction,
    chat: Uuid,
    side: &str,
    edge: i64,
    most: i64,
) -> Result<(Vec<SqlJson<Value>>, bool), ApiError> {
    let query = by_spans(side, side.ends_with("DESC"), " LIMIT $3");
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(query))
        .bind(chat)
        .bind(edge)
        .bind(most + 1)
        .fetch_all(tx.connection())
        .await?;
    let further = rows.len() as i64 > most;
    rows.truncate(most as usize);
    Ok((rows, further))
}

/// One chat: its people, its pinned messages and either the latest messages, the ones before `before`, the ones
/// after `after` or those around one message (`around`), with the reactions of every message from `from` (or the
/// first one answered) on. With `thread` the messages are those of one thread; `threads` says of every thread that the
/// answered span touches how many answers it has and what its first message is. With `after` also `changed`: those from `from` up to `after` that were changed or taken
/// back, and those that quote such a one; of voice messages the ones named (`bare`) and those whose recording, or the
/// quoted one, is not there any more. `older` and `more` say that there are further ones before and after, and
/// `spoken` that the number asked for (`at`) is a line said in a meeting;
/// while there are newer ones that the page does not show (`to`), reactions and references stop there too.
pub async fn show(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    Query(span): Query<Span>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    let (_, admin) = room(&mut tx, chat).await?;
    let (muted, pinned, archived, left_unread): (bool, bool, bool, bool) = sqlx::query_as(
        "SELECT muted,pinned,archived,left_unread FROM chat_members WHERE chat_id=$1 AND user_id=lumen_uid()",
    )
    .bind(chat)
    .fetch_one(tx.connection())
    .await?;
    let head: SqlJson<Value> = sqlx::query_scalar(
        "SELECT jsonb_build_object('id',id,'kind',kind,'name',name,'icon',icon) FROM chats WHERE id=$1",
    )
    .bind(chat)
    .fetch_one(tx.connection())
    .await?;
    let members: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',user_id,'admin',admin,'since',since,'read',read,'delivered',delivered) FROM chat_members WHERE chat_id=$1 ORDER BY joined,user_id")
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    // A number, so it can stand in the statement.
    let within = span.thread.map_or_else(String::new, |thread| {
        format!("(m.thread={thread} OR m.seq={thread}) AND ")
    });
    let up = format!("{within}m.seq>$2 ORDER BY m.seq");
    let down = format!("{within}m.seq<$2 ORDER BY m.seq DESC");
    let (mut older, mut more) = (None, None);
    let around = match span.around {
        // Row security answers only what the caller can read.
        Some(message) => Some(
            sqlx::query_scalar("SELECT seq FROM chat_messages WHERE id=$1 AND chat_id=$2")
                .bind(message)
                .bind(chat)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(NO_MESSAGE)?,
        ),
        // A number that names nothing she can read still opens the chat, as near to it as her history reaches.
        None => span.at.map(|at: i64| at.clamp(0, i64::MAX - 1)),
    };
    let messages = if let Some(at) = around {
        let (mut rows, before) = span_of(&mut tx, chat, &down, at + 1, PAGE / 2).await?;
        rows.reverse();
        let (newer, after) = span_of(&mut tx, chat, &up, at, PAGE / 2).await?;
        rows.extend(newer);
        (older, more) = (Some(before), Some(after));
        rows
    } else if let Some(after) = span.after {
        let (rows, further) = match span.to {
            None => span_of(&mut tx, chat, &up, after, NEWER).await?,
            Some(to) => {
                let newer = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
                    "SELECT EXISTS(SELECT 1 FROM lumen_chat_open($1) s CROSS JOIN LATERAL (SELECT 1 FROM chat_messages m WHERE {within}m.chat_id=$1 AND m.seq>s.after AND m.seq<=s.upto AND m.seq>$2 LIMIT 1) x)"
                )))
                .bind(chat)
                .bind(to)
                .fetch_one(tx.connection())
                .await?;
                (Vec::new(), newer)
            }
        };
        more = Some(further);
        rows
    } else {
        let before = span.before.unwrap_or(i64::MAX);
        let (mut rows, further) = span_of(&mut tx, chat, &down, before, PAGE).await?;
        rows.reverse();
        older = Some(further);
        rows
    };
    let from = span
        .from
        .or_else(|| messages.first().and_then(|row| row.0["seq"].as_i64()))
        .unwrap_or(i64::MAX);
    // The newest message the page shows after this read, when it is not the newest one of the chat.
    let upto = span.to.unwrap_or_else(|| {
        let last = messages.last().and_then(|row| row.0["seq"].as_i64());
        last.filter(|_| more == Some(true)).unwrap_or(i64::MAX)
    });
    // every read repeats the changed ones of the loaded span, like the reactions; give changes their own
    // counter once long histories are edited a lot.
    // The words of a voice message come later and go with the recording (`chat_said`). One the page holds without them
    // it names; one whose words it shows comes again only once the recording is not there. Written words beside a quoted
    // recording hide from the page that the spoken ones are missing, so such a quote always comes.
    let bare = span
        .bare
        .iter()
        .flat_map(|list| list.split(','))
        .map(str::parse)
        .collect::<Result<Vec<i64>, _>>()
        .map_err(|_| invalid())?;
    let changed: Vec<SqlJson<Value>> = match span.after {
        None => Vec::new(),
        Some(after) => sqlx::query_scalar(sqlx::AssertSqlSafe(by_spans(&format!("{within}m.seq>=$2 AND m.seq<=$3 AND (m.edited IS NOT NULL OR m.withdrawn IS NOT NULL OR q.edited IS NOT NULL OR q.withdrawn IS NOT NULL OR m.file ? 'turned' OR m.seq=ANY($4) OR m.voice IS NOT NULL AND lumen_chat_said(m) IS NULL OR q.voice IS NOT NULL AND (q.body<>'' OR lumen_chat_said(q) IS NULL)) ORDER BY m.seq"), false, "")))
            .bind(chat)
            .bind(from)
            .bind(after)
            .bind(bare)
            .fetch_all(tx.connection())
            .await?,
    };
    // a thread's read carries reactions, references and marks of everything since its first message; narrow
    // them to the thread once that is felt.
    let reactions: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT jsonb_build_object('message',r.message_id,'sign',r.sign,'who',jsonb_agg(r.user_id ORDER BY r.created,r.user_id)) FROM {BETWEEN} JOIN chat_reactions r ON r.message_id=m.id GROUP BY r.message_id,r.sign ORDER BY min(r.created),r.sign")))
        .bind(chat)
        .bind(from)
        .bind(upto)
        .fetch_all(tx.connection())
        .await?;
    // All of them, however old, the one pinned last first; row security leaves out what is from before one joined.
    let pins: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',m.id,'seq',m.seq,'sender',m.sender_id,'lumen',m.lumen,'text',left(lumen_chat_words(m),200),'file',m.file-'id'-'opened','voice',m.voice,'links',m.links) FROM chat_pins p JOIN chat_messages m ON m.id=p.message_id WHERE m.chat_id=$1 AND m.withdrawn IS NULL ORDER BY p.created DESC,m.seq DESC")
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    let mut pins: Vec<Value> = pins.into_iter().map(|row| row.0).collect();
    name_by_link(&mut tx, pins.iter_mut().collect()).await?;
    // Counted as she reads them: withdrawn answers and those from before she joined are not among them.
    let threads: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT jsonb_build_object('thread',t.thread,'count',t.count,'first',(SELECT jsonb_build_object('id',r.id,'seq',r.seq,'sender',r.sender_id,'lumen',r.lumen,'text',left(lumen_chat_words(r),200),'file',r.file-'id'-'opened','voice',r.voice,'links',r.links,'withdrawn',r.withdrawn IS NOT NULL) FROM chat_messages r WHERE r.chat_id=$1 AND r.seq=t.thread)) FROM (SELECT thread,count(*) FILTER (WHERE withdrawn IS NULL) AS count FROM chat_messages WHERE chat_id=$1 AND thread IN (SELECT coalesce(m.thread,m.seq) FROM {BETWEEN}) GROUP BY thread) t")))
        .bind(chat)
        .bind(from)
        .bind(upto)
        .fetch_all(tx.connection())
        .await?;
    let mut threads: Vec<Value> = threads.into_iter().map(|row| row.0).collect();
    let firsts = threads.iter_mut().filter_map(|row| row.get_mut("first"));
    name_by_link(&mut tx, firsts.collect()).await?;
    // What she asked Lumen from here, with how far it is: the newest 20 of her own conversation, of what stands under
    // questions in the chat and of the jobs, and whatever waits for her yes however old. Nobody else is told. Its words and its answer only where
    // the session may read her conversations (`tasks`); a device with `chat` alone learns that there is a run, and how many
    // steps and proposed changes wait for her yes (`waiting`), which only a session with `tasks` can answer. `result` is the
    // answer of a finished run and of no other: a page left open over an update shows it as one. The text a run has written
    // and did not finish is `written`. `proposals`: how
    // many changes the run proposed, decided or not (the rows of `proposal_api::listing`, before it leaves out what this
    // device may not read), so that the page asks for them
    // only where there are some; `sent`: a message of Lumen stands in a
    // chat that a yes of this run sent (`deliver` keeps the receipt as its `client_key`); `marked`: the marks her yes set that still
    // stand, as whoever set them recorded on the receipt (`effect`); `woken`: Lumen's own turn after her yes to what it held (`wake::allowed`), which has no question of hers (its text is Lumen's); of the run's trace only whether it waits for the model provider, when her yes is taken too; `cards`: the cards of the run that wait for her yes (their `title`) or that her yes carried out (their `effect`, whose `line`
    // says it; `sent`: the message her yes sent, while it stands), for under the message the run is about, where `tasks` is read.
    // The page reads this again and again: of a long question it carries the beginning, the conversation holds it whole.
    let tasks = tx
        .project_resource_grants()
        .await?
        .is_none_or(|rights| rights.iter().any(|right| right == "tasks"));
    // „Erneut versuchen“: `revision` where this session may repeat a run that failed or was stopped (`task_rerun`; no
    // window of the desktop), `retried` once one was.
    let repeats = tasks && !matches!(tx.session.device, Device::Desktop { .. });
    let runs: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('task',t.id,'key',substr(t.idempotency_key,6),'message',r.message_id,'created',r.created,'state',t.state,'error',t.error,'result',CASE WHEN $2 AND t.state='completed' THEN t.result END,'written',CASE WHEN $2 AND t.state<>'completed' AND t.result<>'' THEN t.result END,'question',CASE WHEN $2 AND r.message_id IS NULL AND t.routine_id IS NULL AND NOT coalesce((t.engine_trace->>'woken')::boolean,false) THEN CASE WHEN char_length(t.prompt)>2000 THEN regexp_replace(left(t.prompt,2000),'\\n\\n\\([^\\n]*$','')||'…' ELSE t.prompt END END,'steps',CASE WHEN $2 THEN (SELECT count(*) FROM acts a WHERE a.task_id=t.id) END,'waiting',(SELECT count(*) FROM acts a WHERE a.task_id=t.id AND a.state='proposed' AND a.expires>now())+(SELECT count(*) FROM proposals p WHERE p.task_id=t.id AND p.state='pending' AND p.expires>now() AND NOT p.before ? 'direct_memory'),'proposals',CASE WHEN $2 THEN (SELECT count(*) FROM proposals p WHERE p.task_id=t.id AND NOT p.before ? 'direct_memory' AND NOT (p.state='applied' AND p.title='' AND p.body='' AND p.before='{}')) END,'sent',EXISTS(SELECT 1 FROM chat_messages s JOIN assistant_tool_calls c ON c.id=s.client_key WHERE c.task_id=t.id AND s.sender_id=lumen_uid() AND s.lumen),'marked',(SELECT jsonb_agg(jsonb_build_object('chat',k.chat_id,'message',k.message_id)) FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_array_elements_text(c.confirmation->'effect'->'marked') x JOIN chat_marks k ON k.message_id=x.value::uuid AND k.added_by=lumen_uid() AND k.label=c.confirmation->'effect'->>'label' WHERE c.task_id=t.id AND c.decision_state='queued'),'revision',CASE WHEN $3 AND (t.state IN ('failed','cancelled','interrupted') OR t.state='paused' AND t.routine_id IS NULL) AND NOT lumen_wrote_text(t) THEN t.revision END,'retried',EXISTS(SELECT 1 FROM tasks n JOIN chat_runs x ON x.task_id=n.id WHERE n.rerun_of=t.id AND x.chat_id=r.chat_id AND NOT n.dismissed),'waits_for_part',",
        crate::task_read::waits_for_part!("t"),
        ")||jsonb_build_object('attachments',CASE WHEN $2 AND r.message_id IS NULL AND t.routine_id IS NULL AND NOT coalesce((t.engine_trace->>'woken')::boolean,false) THEN jsonb_path_query_array(t.attachments,'$[*].title') END,'aside',r.aside,'asked',CASE WHEN t.state='waiting_approval' THEN t.revision END,'followed',EXISTS(SELECT 1 FROM tasks n WHERE n.parent_id=t.id),'job',CASE WHEN t.routine_id IS NOT NULL AND (r.aside OR NOT coalesce((t.engine_trace->>'woken')::boolean,false)) THEN t.title END,'about',r.about,'engine_trace',jsonb_build_object('provider',jsonb_build_object('state',t.engine_trace#>>'{provider,state}'))||CASE WHEN jsonb_exists(t.engine_trace,'shortened') THEN jsonb_build_object('shortened',true) ELSE '{}'::jsonb END,'woken',coalesce((t.engine_trace->>'woken')::boolean,false),'done',CASE WHEN $2 THEN EXISTS(SELECT 1 FROM acts a WHERE a.task_id IN (t.id,CASE WHEN t.idempotency_key LIKE '%:allowed' THEN t.parent_id END) AND a.state='done') OR EXISTS(SELECT 1 FROM proposals p WHERE p.task_id IN (t.id,CASE WHEN t.idempotency_key LIKE '%:allowed' THEN t.parent_id END) AND p.state='applied' AND NOT p.before ? 'direct_memory' AND NOT (p.title='' AND p.body='' AND p.before='{}')) END,'cards',CASE WHEN $2 THEN coalesce((SELECT jsonb_agg(jsonb_build_object('id',c.id,'created',c.created,'title',left(c.confirmation->>'title',200),'effect',c.confirmation->'effect','sent',(SELECT jsonb_build_object('chat',s.chat_id,'message',s.id) FROM chat_messages s WHERE s.client_key=c.id AND s.sender_id=lumen_uid() AND s.lumen AND s.withdrawn IS NULL),'state',CASE WHEN c.decision_state='pending' THEN 'proposed' WHEN ",
        taken_back!(),
        " THEN 'undone' ELSE 'done' END) ORDER BY c.created,c.id) FROM assistant_tool_calls c WHERE c.task_id=t.id AND (c.decision_state='pending' OR (c.decision_state='queued' AND c.confirmation->'effect' IS NOT NULL))),'[]'::jsonb) END) FROM (SELECT y.*,u.state,a.aside,row_number() OVER (PARTITION BY a.aside,y.message_id IS NULL ORDER BY y.created DESC) AS place FROM chat_runs y JOIN tasks u ON u.id=y.task_id CROSS JOIN LATERAL (SELECT y.message_id IS NULL AND ",
        came_alone!("u", "y.chat_id"),
        " AS aside) a WHERE y.chat_id=$1 AND y.user_id=lumen_uid() AND NOT u.dismissed) r JOIN tasks t ON t.id=r.task_id WHERE r.place<=20 OR r.state='waiting_approval' OR EXISTS(SELECT 1 FROM acts a WHERE a.task_id=r.task_id AND a.state='proposed' AND a.expires>now()) OR EXISTS(SELECT 1 FROM proposals p WHERE p.task_id=r.task_id AND p.state='pending' AND p.expires>now() AND NOT p.before ? 'direct_memory') OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=r.task_id AND c.decision_state='pending') ORDER BY r.created DESC"
    ))
        .bind(chat)
        .bind(tasks)
        .bind(repeats)
        .fetch_all(tx.connection())
        .await?;
    // A browser fetches other chats, including their private runs, before they are on screen.
    // The native phone still reports its own results on fetch. Don't report an answer that
    // only finished between the read above and the state check in notifications::shown.
    if tasks
        && matches!(tx.session.device, Device::Mobile(_))
        && !headers.contains_key("x-lumen-account")
    {
        let ran: Vec<Uuid> = runs
            .iter()
            .filter(|run| {
                matches!(
                    run.0["state"].as_str(),
                    Some("completed" | "failed" | "interrupted" | "waiting_approval")
                )
            })
            .filter_map(|run| run.0["task"].as_str()?.parse().ok())
            .collect();
        crate::notifications::shown(&mut tx, &ran, false).await?;
    }
    let known = names(&mut tx).await?;
    let links = chat_links::shown(&mut tx, chat, (from, upto), &known).await?;
    let marks = crate::chat_marks::shown(&mut tx, chat, (from, upto)).await?;
    let project = chat_links::project(&mut tx, chat).await?;
    let mut guests = crate::chat_guests::listed(&mut tx, chat).await?;
    crate::chat_guests::links(&db, &mut tx, &mut guests).await?;
    // A number may also name what was said in a meeting (one numbering, migration 350): then the page opens the
    // transcript there.
    let spoken: Option<(Uuid, i64)> = match span.at {
        Some(at) => {
            sqlx::query_as("SELECT meeting_id,seq FROM meeting_lines WHERE chat_id=$1 AND seq=$2")
                .bind(chat)
                .bind(at)
                .fetch_optional(tx.connection())
                .await?
        }
        None => None,
    };
    tx.commit().await?;
    let named = only(
        members
            .iter()
            .map(|row| &row.0["id"])
            .chain(messages.iter().chain(&changed).flat_map(|row| {
                [
                    &row.0["sender"],
                    &row.0["about"],
                    &row.0["quote"]["sender"],
                    &row.0["forwarded"]["sender"],
                ]
                .into_iter()
                .chain(row.0["mentions"].as_array().into_iter().flatten())
            }))
            .chain(
                reactions
                    .iter()
                    .flat_map(|row| row.0["who"].as_array().into_iter().flatten()),
            )
            .chain(pins.iter().map(|pin| &pin["sender"]))
            .chain(threads.iter().map(|row| &row["first"]["sender"])),
        &known,
    );
    let mut value = head.0;
    value["admin"] = json!(admin);
    value["muted"] = json!(muted);
    value["pinned"] = json!(pinned);
    value["archived"] = json!(archived);
    value["left_unread"] = json!(left_unread);
    value["reactions"] = reactions.into_iter().map(|row| row.0).collect();
    value["links"] = links.into();
    value["marks"] = marks.into();
    value["pins"] = pins.into();
    value["threads"] = threads.into();
    value["runs"] = runs.into_iter().rev().map(|row| row.0).collect();
    value["project"] = json!(project);
    value["guests"] = guests.into();
    value["members"] = members.into_iter().map(|row| row.0).collect();
    // Without the recognizer no voice message offers its text (`chat_said`).
    value["speech"] = json!(crate::media_catalog::speech_ready());
    value["messages"] = messages.into_iter().map(|row| row.0).collect();
    value["changed"] = changed.into_iter().map(|row| row.0).collect();
    for (key, further) in [("older", older), ("more", more)] {
        if let Some(further) = further {
            value[key] = json!(further);
        }
    }
    value["names"] = named.into();
    if let Some((meeting, line)) = spoken {
        value["spoken"] = json!({"meeting": meeting, "line": line});
    }
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Opening {
    person: Option<Uuid>,
    name: Option<String>,
    icon: Option<String>,
    people: Option<Vec<Uuid>>,
}

/// With `person` the one chat with them, opened if there is none yet; otherwise a new group.
pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Opening>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    let chat = match body {
        Opening {
            person: Some(person),
            name: None,
            icon: None,
            people: None,
        } => direct(&mut tx, person).await?,
        Opening {
            person: None,
            name: Some(name),
            icon: Some(picture),
            people: Some(people),
        } => {
            let chat = Uuid::new_v4();
            group(&mut tx, chat, &name, &picture, people).await?;
            chat
        }
        _ => return Err(invalid()),
    };
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// The new group `chat` of the caller, who manages it, and `people`, each with an active account: the one way a group
/// comes to be, by hand (`create`) and with Lumen after her yes (`chat_tool`).
pub(crate) async fn group(
    tx: &mut RequestTransaction,
    chat: Uuid,
    name: &str,
    picture: &str,
    people: Vec<Uuid>,
) -> Result<(), ApiError> {
    let me = tx.session.id;
    let known = accounts(tx).await?;
    let name = title(name)?;
    let picture = icon(picture)?;
    let people = chosen(people, me, &known)?;
    if people.is_empty() {
        return Err(invalid());
    }
    sqlx::query(
        "INSERT INTO chats(id,kind,name,icon,created_by) VALUES($1,'group',$2,$3,lumen_uid())",
    )
    .bind(chat)
    .bind(&name)
    .bind(picture)
    .execute(tx.connection())
    .await?;
    enter(tx, chat, me, true, 0).await?;
    for person in people {
        enter(tx, chat, person, false, 0).await?;
    }
    note(tx, chat, "created", None, &name).await?;
    tx.chat_announce(chat, None).await?;
    Ok(())
}

/// The same direct chat for creating a conversation and forwarding into one, in the caller's transaction.
pub async fn direct(tx: &mut RequestTransaction, person: Uuid) -> Result<Uuid, ApiError> {
    let me = tx.session.id;
    let known = accounts(tx).await?;
    let [person] = chosen(vec![person], me, &known)?[..] else {
        return Err(NO_PERSON);
    };
    let pair = format!("{}:{}", me.min(person), me.max(person));
    lock(tx, &pair).await?;
    if let Some(old) = sqlx::query_scalar::<_, Uuid>("SELECT id FROM chats WHERE pair=$1")
        .bind(&pair)
        .fetch_optional(tx.connection())
        .await?
    {
        return Ok(old);
    }
    let chat = Uuid::new_v4();
    sqlx::query("INSERT INTO chats(id,kind,pair,created_by) VALUES($1,'direct',$2,lumen_uid())")
        .bind(chat)
        .bind(&pair)
        .execute(tx.connection())
        .await?;
    enter(tx, chat, me, true, 0).await?;
    enter(tx, chat, person, false, 0).await?;
    tx.chat_announce(chat, None).await?;
    Ok(chat)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Look {
    name: Option<String>,
    icon: Option<String>,
}

/// A group's name and picture, by those who manage it.
pub async fn change(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Look>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::PATCH).await?;
    managed(&mut tx, chat).await?;
    if let Some(name) = body.name.as_deref().map(title).transpose()? {
        let renamed = sqlx::query("UPDATE chats SET name=$2 WHERE id=$1 AND name<>$2")
            .bind(chat)
            .bind(&name)
            .execute(tx.connection())
            .await?;
        if renamed.rows_affected() == 1 {
            note(&mut tx, chat, "renamed", None, &name).await?;
        }
    }
    if let Some(picture) = body.icon.as_deref().map(icon).transpose()? {
        let pictured = sqlx::query("UPDATE chats SET icon=$2 WHERE id=$1 AND icon<>$2")
            .bind(chat)
            .bind(picture)
            .execute(tx.connection())
            .await?;
        if pictured.rows_affected() == 1 {
            note(&mut tx, chat, "pictured", None, "").await?;
        }
    }
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Joining {
    people: Vec<Uuid>,
}

/// Adds people to a group; each reads from here on.
pub async fn add(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Joining>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    managed(&mut tx, chat).await?;
    let me = tx.session.id;
    let known = accounts(&mut tx).await?;
    for person in chosen(body.people, me, &known)? {
        let there: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM chat_members WHERE chat_id=$1 AND user_id=$2)",
        )
        .bind(chat)
        .bind(person)
        .fetch_one(tx.connection())
        .await?;
        if !there {
            // The first thing the new member reads is that they were added.
            let seq = note(&mut tx, chat, "added", Some(person), "").await?;
            enter(&mut tx, chat, person, false, seq - 1).await?;
            crate::chat_meetings::lock(&mut tx, chat).await?;
            crate::chat_meeting_dates::joined(&mut tx, chat, person).await?;
        }
    }
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// Lets another member manage the group too.
pub async fn promote(
    State(db): State<Database>,
    Path((chat, person)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::POST).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    managed(&mut tx, chat).await?;
    let admin: bool =
        sqlx::query_scalar("SELECT admin FROM chat_members WHERE chat_id=$1 AND user_id=$2")
            .bind(chat)
            .bind(person)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NOT_IN)?;
    if !admin {
        sqlx::query("UPDATE chat_members SET admin=true WHERE chat_id=$1 AND user_id=$2")
            .bind(chat)
            .bind(person)
            .execute(tx.connection())
            .await?;
        note(&mut tx, chat, "admin", Some(person), "").await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// The counterpart of `promote`: someone keeps managing the group. It only takes a right away, so like removing
/// someone it needs no key.
pub async fn demote(
    State(db): State<Database>,
    Path((chat, person)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::DELETE).await?;
    managed(&mut tx, chat).await?;
    let members: Vec<(Uuid, bool)> =
        sqlx::query_as("SELECT user_id,admin FROM chat_members WHERE chat_id=$1")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    let (_, admin) = members.iter().find(|(id, _)| *id == person).ok_or(NOT_IN)?;
    if *admin {
        let known = names(&mut tx).await?;
        if !members
            .iter()
            .any(|(id, admin)| *admin && *id != person && known.contains_key(id))
        {
            return Err(LAST_MANAGER);
        }
        sqlx::query("UPDATE chat_members SET admin=false WHERE chat_id=$1 AND user_id=$2")
            .bind(chat)
            .bind(person)
            .execute(tx.connection())
            .await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// Removes a member, or with the caller's own id leaves the group. When the last one who manages it goes,
/// the member who is in it longest takes over.
pub async fn remove(
    State(db): State<Database>,
    Path((chat, person)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::DELETE).await?;
    lock(&mut tx, &chat.to_string()).await?;
    // Also waits for a meeting that is telling its members it has begun, so that what goes below is not opened again.
    crate::chat_meetings::lock(&mut tx, chat).await?;
    let me = tx.session.id;
    let (group, admin) = room(&mut tx, chat).await?;
    if !group {
        return Err(GROUP_ONLY);
    }
    if person != me && !admin {
        return Err(MANAGES);
    }
    let members: Vec<(Uuid, bool)> = sqlx::query_as(
        "SELECT user_id,admin FROM chat_members WHERE chat_id=$1 ORDER BY joined,user_id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    if !members.iter().any(|(id, _)| *id == person) {
        return Err(NOT_IN);
    }
    if person == me {
        // Their last words in the history are written while they are still a member.
        let known = names(&mut tx).await?;
        let rest = members
            .iter()
            .filter(|(id, _)| *id != me && known.contains_key(id));
        if admin
            && !rest.clone().any(|(_, admin)| *admin)
            && let Some((next, _)) = rest.clone().next()
        {
            sqlx::query("UPDATE chat_members SET admin=true WHERE chat_id=$1 AND user_id=$2")
                .bind(chat)
                .bind(next)
                .execute(tx.connection())
                .await?;
            note(&mut tx, chat, "admin", Some(*next), "").await?;
        }
        note(&mut tx, chat, "left", Some(me), "").await?;
    }
    // Still a member here, so the meetings of the chat can be read: their Termine leave the calendar of the one who goes.
    crate::chat_meeting_dates::left(&mut tx, chat, person).await?;
    let declined = crate::chat_meetings::said_no(&mut tx, chat, person).await?;
    sqlx::query("DELETE FROM chat_members WHERE chat_id=$1 AND user_id=$2")
        .bind(chat)
        .bind(person)
        .execute(tx.connection())
        .await?;
    crate::chat_meetings::gone(&mut tx, declined, person).await?;
    if person != me {
        note(&mut tx, chat, "removed", Some(person), "").await?;
    }
    act_as(&mut tx, person).await?;
    settle(&mut tx, chat, Settle::All).await?;
    // Its meetings are closed to them too: what invites to one goes, as for a muted chat.
    settle(&mut tx, chat, Settle::Muted).await?;
    act_as(&mut tx, me).await?;
    tx.chat_announce(chat, Some(person)).await?;
    tx.commit().await?;
    crate::chat_meetings::left(&db, chat, Some(person)).await;
    Ok(Json(json!({"id": chat})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Sending {
    text: String,
    reply_to: Option<Uuid>,
    /// „Im Faden antworten“: the answer goes into the thread of `reply_to`; without it, it is a quote in the chat
    /// (migration 445). Left out by a page that knows no threads.
    #[serde(default)]
    in_thread: bool,
    key: Uuid,
    /// A file of the sender's own Drive, with or without words.
    file: Option<Uuid>,
    /// The page showed that everyone in the chat and their Lumen can read that file, and the sender sent it so.
    #[serde(default)]
    read: bool,
    /// The seconds of a voice message: the file is its recording.
    voice: Option<i32>,
    /// Words typed where no page reads them first (an answer from a hint of the iPhone): if they ask Lumen, they are
    /// her question alone from this chat, as the page asks it with „Nur ich“, and no message of the chat.
    #[serde(default)]
    ask_alone: bool,
    /// References to things of other apps, with or without words.
    #[serde(default)]
    links: Vec<chat_links::Thing>,
    /// Its words were changed after it did not seem to go: if it had arrived after all, they replace the stored ones.
    #[serde(default)]
    changed: bool,
    /// The message also asks Lumen: this is the text of the task, as the sender's page shows it to her.
    lumen: Option<String>,
    /// Names of uploads already sent before this question. Keep them out of the prompt until the audience is known.
    #[serde(default)]
    lumen_files: Vec<String>,
}

/// Whether this session may ask Lumen at all: a device only with the right `tasks` (`run` holds it again).
fn may_ask(tx: &RequestTransaction) -> bool {
    !matches!(
        tx.session.device,
        Device::Mobile(_) | Device::Desktop { .. }
    ) || tx.session.capabilities.iter().any(|right| right == "tasks")
}

/// The task her question from this chat made already, by the key it was sent with.
async fn answered(
    tx: &mut RequestTransaction,
    chat: Uuid,
    key: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT t.id FROM chat_runs r JOIN tasks t ON t.id=r.task_id WHERE r.chat_id=$1 AND r.user_id=lumen_uid() AND t.idempotency_key=$2",
    )
    .bind(chat)
    .bind(format!("chat:{key}"))
    .fetch_optional(tx.connection())
    .await?)
}

/// A question to Lumen from this chat: an ordinary task of the person, with `prompt` as its text, what she attached to
/// it and her rights. With `message` the question stands in the chat and the others read along
/// (`project_chat::Readers`). The same `key` again answers the same task.
async fn run(
    tx: &mut RequestTransaction,
    chat: Uuid,
    key: Uuid,
    (prompt, attached): (String, (&[crate::task_sources::Source], &Value)),
    (message, about): (Option<Uuid>, Option<i64>),
    parent: Option<Uuid>,
    origin: &str,
) -> Result<Uuid, ApiError> {
    if let Some(task) = answered(tx, chat, key).await? {
        return Ok(task);
    }
    let key = format!("chat:{key}");
    if let Device::Desktop { id, .. } = tx.session.device {
        // A chat window of the desktop: the device itself must be allowed to talk to Lumen, and to chat. The run is
        // bound to the device and reaches what its rights open.
        sqlx::query("SELECT lumen_lock_desktop_device($1,'chat')")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    } else {
        crate::task_read::check_reader_area(tx, origin, "tasks").await?;
    }
    // In the lists the task goes by her words, without what her page wrote under them.
    let title: String = prompt
        .split("\n\n")
        .next()
        .unwrap_or_default()
        .chars()
        .take(100)
        .collect();
    let task = crate::task_create::personal_turn(
        tx,
        prompt,
        parent,
        key,
        attached,
        origin,
        crate::task_create::Start::Person,
    )
    .await?;
    sqlx::query("UPDATE tasks SET title=$2 WHERE id=$1")
        .bind(task)
        .bind(title)
        .execute(tx.connection())
        .await?;
    // In the one transaction of the task: no run starts before it is known who reads along.
    sqlx::query(
        "INSERT INTO chat_runs(task_id,chat_id,user_id,message_id,about) VALUES($1,$2,lumen_uid(),$3,COALESCE($4,(SELECT about FROM chat_runs WHERE task_id=$5 AND chat_id=$2)))",
    )
    .bind(task)
    .bind(chat)
    .bind(message)
    .bind(about)
    .bind(parent)
    .execute(tx.connection())
    .await?;
    Ok(task)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Asking {
    key: Uuid,
    prompt: String,
    /// The run of hers this question continues: the same conversation, as in the conversation page.
    #[serde(default)]
    after: Option<Uuid>,
    /// The page accepted her question before it knew the previous turn.
    #[serde(default)]
    continue_latest: bool,
    /// The number of the message of this chat the question is about („Mach das“): what the run does shows there.
    #[serde(default)]
    about: Option<i64>,
    /// What she attached, as in a conversation: sources of her task, which stay hers. Nothing of them is in the chat.
    #[serde(default)]
    attachments: Vec<crate::task_sources::Source>,
}

/// „Nur ich“: asks Lumen from this chat without putting anything into it.
pub async fn ask(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, body, mut slot) =
        sized::<Asking>(&db, request, crate::task_create::PROMPT_BODY).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    if !may_ask(&tx) {
        return Err(NO_ASKING);
    }
    // What she attached is read as it stands, as for `POST /tasks`, before the chat is locked: a copy of a file is read
    // outside a transaction. The same key again answers its task and reads nothing. The chat window of her desktop opens
    // neither a file nor a note, so it attaches none (`source_admission`).
    let mut attachments = json!([]);
    if !body.attachments.is_empty() {
        room(&mut tx, chat).await?;
        if answered(&mut tx, chat, body.key).await?.is_none() {
            tx.commit().await?;
            // Reading the files holds neither a chat write place nor a chat transaction.
            drop(slot);
            let reading = crate::task_create::source_admission(&db, &headers).await?;
            let order = json!({"prompt": body.prompt, "idempotency_key": body.key, "attachments": body.attachments});
            match crate::task_create::read_attachments(&db, reading, &headers, order).await? {
                Ok(read) => attachments = read,
                Err(response) => return Ok(response),
            }
            slot = write_place().await?;
            tx = begin(&db, &headers, Method::POST).await?;
        }
    }
    lock(&mut tx, &chat.to_string()).await?;
    room(&mut tx, chat).await?;
    let mut parent = None;
    if let Some(after) = body.after {
        let end = end_of(&mut tx, chat, after, true).await?;
        parent = goes_on(&db, &mut tx, end.ok_or_else(invalid)?).await?;
        // Her own question may begin a new conversation by itself. Her answer to a job may not: that one would know
        // nothing of what she answers.
        if parent.is_none()
            && sqlx::query_scalar(concat!(
                "SELECT ",
                came_alone!("t", "$2"),
                " FROM tasks t WHERE t.id=$1"
            ))
            .bind(after)
            .bind(chat)
            .fetch_one(tx.connection())
            .await?
        {
            return Err(JOB_GONE);
        }
    } else if body.continue_latest {
        parent = latest_private(&db, &mut tx, chat).await?;
    }
    // Only a message she can read here has the number; for any other the run is about none.
    let about: Option<i64> = match body.about {
        Some(number) => {
            sqlx::query_scalar("SELECT seq FROM chat_messages WHERE chat_id=$1 AND seq=$2")
                .bind(chat)
                .bind(number)
                .fetch_optional(tx.connection())
                .await?
        }
        None => None,
    };
    let task = run(
        &mut tx,
        chat,
        body.key,
        (body.prompt, (&body.attachments, &attachments)),
        (None, about),
        parent,
        db.origin(),
    )
    .await?;
    tx.commit().await?;
    drop(slot);
    Ok(Json(json!({"task": task})).into_response())
}

/// Sends what Lumen wrote and its sender allowed (`tool_approval`): her message, marked as Lumen's, with the
/// message it answers and the file of the plan she saw. `key` is the receipt of the call, so that one yes sends once.
pub(crate) async fn deliver(
    tx: &mut RequestTransaction,
    chat: Uuid,
    plan: &Value,
    key: Uuid,
) -> Result<(), ApiError> {
    let text = plan["body"].as_str().ok_or_else(invalid)?;
    let text = written(text)?;
    lock(tx, &chat.to_string()).await?;
    // Out of the chat meanwhile: nothing is sent.
    room(tx, chat).await?;
    let reply: Option<Uuid> = match plan["reply"].as_str() {
        None => None,
        Some(message) => {
            let message = message.parse().map_err(|_| invalid())?;
            quotable(tx, chat, message, true).await?;
            Some(message)
        }
    };
    let file = match plan["file"]["id"].as_str() {
        None => None,
        Some(id) => {
            let (file, revision) = own_file(tx, id.parse().map_err(|_| invalid())?, true).await?;
            // The file she allowed, not what has become of it since.
            if plan["file"]["revision"] != revision {
                return Err(NO_FILE);
            }
            Some(SqlJson(file))
        }
    };
    let known = names(tx).await?;
    let named = addressed(tx, chat, i64::MAX, &text, &known).await?;
    let (message, seq): (Uuid, i64) = sqlx::query_as("INSERT INTO chat_messages(chat_id,sender_id,body,client_key,mentions,reply_to,file,thread,lumen) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,true) RETURNING id,seq")
        .bind(chat)
        .bind(text)
        .bind(key)
        .bind(&named)
        .bind(reply)
        .bind(file)
        .bind(plan["in_thread"].as_bool().unwrap_or(false).then_some(0_i64))
        .fetch_one(tx.connection())
        .await?;
    keep_unread(tx, chat, false).await?;
    sent(tx, chat, (message, seq), &named, &known).await
}

/// An own message can advance the mark across other own messages, never across somebody else's unread words.
/// The chat is locked for writing. An explicit read on another device may still advance the mark concurrently.
async fn sent(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (message, seq): (Uuid, i64),
    named: &[Uuid],
    known: &HashMap<Uuid, String>,
) -> Result<(), ApiError> {
    sqlx::query(concat!(
        "UPDATE chat_members me SET read=$2 WHERE me.chat_id=$1 AND me.user_id=lumen_uid() AND me.read<$2
         AND NOT EXISTS(SELECT 1 FROM chat_messages u WHERE ",
        unread_sql!(filter),
        " AND u.seq<$2)"
    ))
    .bind(chat)
    .bind(seq)
    .execute(tx.connection())
    .await?;
    // Writing says nothing about a mention added to an older message after she read it.
    let me = tx.session.id;
    notify(tx, chat, (message, seq), me, named, true, known).await?;
    tx.chat_announce(chat, None).await
}

enum Settle {
    All,
    Read,
    Muted,
}

/// Settle this person's notices on every device. Reading keeps what still waits; muting
/// keeps mentions and also stops invitations and ringing that a muted chat would not send.
async fn settle(tx: &mut RequestTransaction, chat: Uuid, what: Settle) -> Result<(), ApiError> {
    let settled: Vec<i64> = sqlx::query_scalar(concat!(
        "WITH waiting AS (
            SELECT me.user_id=ANY(u.mentions) AS named FROM chat_messages u,chat_members me
            WHERE $3 AND me.chat_id=$4 AND me.user_id=lumen_uid() AND ", unread_sql!(filter), "
         ) UPDATE notifications SET read=true,resolved=true,push_pending=false
         WHERE user_id=lumen_uid() AND NOT (read AND resolved) AND (
            (source_key=$1 AND NOT EXISTS(SELECT 1 FROM waiting))
            OR (NOT $5 AND source_key=$2 AND NOT EXISTS(SELECT 1 FROM waiting WHERE named))
            OR ($5 AND origin->>'kind'='chat' AND origin->>'id'=$4::uuid::text AND source_key LIKE 'meeting:%')
         ) RETURNING id"))
        .bind(format!("chat:{chat}"))
        .bind(format!("chat:{chat}:mention"))
        .bind(matches!(what, Settle::Read))
        .bind(chat)
        .bind(matches!(what, Settle::Muted))
        .fetch_all(tx.connection())
        .await?;
    for id in settled {
        crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
    }
    Ok(())
}

/// Words were taken away: whoever has nothing unread left behind a Mitteilung about them loses it.
async fn emptied(
    tx: &mut RequestTransaction,
    chat: Uuid,
    known: &HashMap<Uuid, String>,
) -> Result<(), ApiError> {
    let others: Vec<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM chat_members WHERE chat_id=$1 AND user_id<>lumen_uid() ORDER BY user_id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    let me = tx.session.id;
    for person in others.into_iter().filter(|id| known.contains_key(id)) {
        act_as(tx, person).await?;
        settle(tx, chat, Settle::Read).await?;
    }
    act_as(tx, me).await
}

/// Whom a text names: "@" and a member's name, the longest one that fits there, as a word of its own.
fn mentioned(text: &str, members: &[(Uuid, &str)]) -> Vec<Uuid> {
    let letter = |c: char| c.is_alphanumeric() || c == '_';
    let text = text.to_lowercase();
    let members: Vec<(Uuid, String)> = members
        .iter()
        .map(|(id, name)| (*id, name.to_lowercase()))
        .collect();
    let mut out = Vec::new();
    for (at, _) in text.match_indices('@') {
        // An address is no mention.
        if text[..at].ends_with(letter) {
            continue;
        }
        let rest = &text[at + 1..];
        let fits = |name: &str| {
            !name.is_empty()
                && rest
                    .strip_prefix(name)
                    .is_some_and(|after| !after.starts_with(|c| letter(c) || c == '-'))
        };
        let longest = members
            .iter()
            .filter(|(_, name)| fits(name))
            .map(|(_, name)| name.len())
            .max();
        for (id, name) in &members {
            if Some(name.len()) == longest && fits(name) && !out.contains(id) {
                out.push(*id);
            }
        }
    }
    out
}

/// Whom the words of message `seq` in a group name, of those who can read it.
async fn addressed(
    tx: &mut RequestTransaction,
    chat: Uuid,
    seq: i64,
    text: &str,
    known: &HashMap<Uuid, String>,
) -> Result<Vec<Uuid>, ApiError> {
    if !text.contains('@') {
        return Ok(Vec::new());
    }
    let readers: Vec<Uuid> = sqlx::query_scalar("SELECT m.user_id FROM lumen_chat_readers($1,ARRAY[$2]) r JOIN chat_members m ON m.chat_id=$1 AND m.user_id=r.person JOIN chats c ON c.id=m.chat_id WHERE c.kind='group' AND m.user_id<>lumen_uid() ORDER BY m.joined,m.user_id")
        .bind(chat)
        .bind(seq)
        .fetch_all(tx.connection())
        .await?;
    let members: Vec<(Uuid, &str)> = readers
        .iter()
        .filter_map(|id| Some((*id, known.get(id)?.as_str())))
        .collect();
    Ok(mentioned(text, &members))
}

/// A guest wrote: the members are told as when a member writes. Done with the rights of who invited them, after the
/// message is stored; the guest gets no transaction of their own.
pub(crate) async fn told(db: &Database, chat: &Value, new: &Value) -> Result<(), ApiError> {
    let id = |value: &Value| {
        value
            .as_str()
            .and_then(|id| id.parse::<Uuid>().ok())
            .ok_or_else(invalid)
    };
    let (chat, message, guest) = (id(chat)?, id(&new["message"])?, id(&new["guest"])?);
    let mut tx = db.mcp_actor(id(&new["by"])?).await?;
    let known = names(&mut tx).await?;
    let seq = new["seq"].as_i64().ok_or_else(invalid)?;
    notify(&mut tx, chat, (message, seq), guest, &[], true, &known).await?;
    tx.commit().await?;
    Ok(())
}

/// Mitteilungen about one message of `from`: to those it names that they were named, also in a chat they muted; with `rest`
/// to everyone else who has not muted it that there is something new. One of each per chat, which a newer message
/// renews. It says who wrote and where, not what; the words stay with the chat and its members. It goes to the phone
/// at once, in a group as in a chat of two, unless the person chose otherwise for her account; her quiet hours hold.
async fn notify(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (message, seq): (Uuid, i64),
    from: Uuid,
    named: &[Uuid],
    rest: bool,
    known: &HashMap<Uuid, String>,
) -> Result<(), ApiError> {
    let (group, name): (bool, String) =
        sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_one(tx.connection())
            .await?;
    // The last message alone says nothing: it may be the recipient's own reply. This looks with the writer's rights (a
    // guest's: the inviter's), which show nothing from before they joined or came back: whoever had not read up to
    // there opens at „Neu ab hier“ all the same, which is this message where nothing waited.
    let others: Vec<(Uuid, bool, bool)> = sqlx::query_as(concat!(
        "SELECT me.user_id,me.muted,coalesce(me.read<lumen_chat_since($1),false) OR EXISTS(SELECT 1 FROM chat_messages u WHERE ",
        unread_sql!(filter),
        " AND u.seq<$3 AND u.seq>lumen_chat_since($1))
         FROM chat_members me WHERE me.chat_id=$1 AND me.user_id<>$2 ORDER BY me.user_id"
    ))
    .bind(chat)
    .bind(from)
    .bind(seq)
    .fetch_all(tx.connection())
    .await?;
    let sender: String = known
        .get(&from)
        .map(|name| name.chars().take(100).collect())
        .unwrap_or_default();
    let (title, body) = if group {
        (
            format!("Neue Nachricht in „{name}“"),
            format!("Von {sender}"),
        )
    } else {
        (format!("Neue Nachricht von {sender}"), String::new())
    };
    let mention = format!("{sender} hat dich in „{name}“ erwähnt");
    let (key, called_key) = (format!("chat:{chat}"), format!("chat:{chat}:mention"));
    let (mut at_message, mut at_new) = (Vec::new(), Vec::new());
    for (person, muted, waits) in others {
        let called = named.contains(&person);
        if known.contains_key(&person) && (called || (!muted && rest)) {
            let each = delivery::Each {
                user: person,
                title: if called { &mention } else { &title },
                body: if called { "" } else { &body },
                key: if called { &called_key } else { &key },
            };
            if waits && !called {
                at_new.push(each);
            } else {
                at_message.push(each);
            }
        }
    }
    // The Mitteilung opens the chat at its message; about new messages with unread ones before it, at „Neu ab hier“.
    let mut origin =
        json!({"kind": "chat", "id": chat, "item_ref": seq.to_string(), "item_id": message});
    delivery::publish_each(tx, "message", origin.clone(), &at_message).await?;
    origin["new"] = json!(true);
    delivery::publish_each(tx, "message", origin, &at_new).await
}

/// An own message as it is stored; row security shows only what the caller can read.
struct Own {
    seq: i64,
    text: String,
    voice: bool,
    /// A file or references: it may then have no words.
    carries: bool,
    withdrawn: bool,
    /// Others' words under the sender's name: not hers to reword.
    forwarded: bool,
    mentions: Vec<Uuid>,
}

/// Changing and taking back go only for what was written since she last joined; reading may go further back
/// (`lumen_chat_spans`), as the rule of the table says (`chat_messages_change`).
async fn own(tx: &mut RequestTransaction, chat: Uuid, message: Uuid) -> Result<Own, ApiError> {
    let (mine, seq, text, voice, carries, withdrawn, forwarded, mentions): (bool, i64, String, bool, bool, bool, bool, Vec<Uuid>) = sqlx::query_as("SELECT sender_id=lumen_uid(),seq,body,voice IS NOT NULL,file IS NOT NULL OR links>0,withdrawn IS NOT NULL,forwarded IS NOT NULL,mentions FROM chat_messages WHERE id=$1 AND chat_id=$2 AND note IS NULL AND seq>lumen_chat_since(chat_id)")
        .bind(message)
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NO_MESSAGE)?;
    if !mine {
        return Err(NOT_OWN);
    }
    Ok(Own {
        seq,
        text,
        voice,
        carries,
        withdrawn,
        forwarded,
        mentions,
    })
}

/// New words for an own message, for everyone; the same words again change nothing. Who is named only now gets a
/// Mitteilung; nobody else does.
async fn rewrite(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    value: &str,
) -> Result<(), ApiError> {
    let old = own(tx, chat, message).await?;
    if old.withdrawn {
        return Err(WITHDRAWN);
    }
    if old.forwarded {
        return Err(FORWARDED);
    }
    // A voice message goes alone, without words.
    if old.voice {
        return Err(invalid());
    }
    let text = if old.carries && value.trim().is_empty() {
        String::new()
    } else {
        written(value)?
    };
    if text == old.text {
        return Ok(());
    }
    let known = names(tx).await?;
    let named = addressed(tx, chat, old.seq, &text, &known).await?;
    sqlx::query(
        "UPDATE chat_messages SET body=$2,mentions=$3,edited=clock_timestamp() WHERE id=$1",
    )
    .bind(message)
    .bind(&text)
    .bind(&named)
    .execute(tx.connection())
    .await?;
    let new: Vec<Uuid> = named
        .iter()
        .filter(|id| !old.mentions.contains(id))
        .copied()
        .collect();
    // First away, then new: whoever is named only now may have read the message, and would lose the new one at once.
    if old.mentions.iter().any(|id| !named.contains(id)) {
        emptied(tx, chat, &known).await?;
    }
    if !new.is_empty() {
        let me = tx.session.id;
        notify(tx, chat, (message, old.seq), me, &new, false, &known).await?;
    }
    tx.chat_announce(chat, None).await?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Wording {
    text: String,
}

/// The sender changes the words of an own message, at any time. No earlier wording is kept.
pub async fn edit(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Wording>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::PATCH).await?;
    lock(&mut tx, &chat.to_string()).await?;
    room(&mut tx, chat).await?;
    rewrite(&mut tx, chat, message, &body.text).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// The sender takes an own message back, at any time and for everyone: its place stays, and nothing of its words,
/// file, references, quote, reactions and pin. The file stays in the sender's Drive and what was made from the message
/// stays where it is; the chat gives access to neither any more.
pub async fn withdraw(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::DELETE).await?;
    lock(&mut tx, &chat.to_string()).await?;
    room(&mut tx, chat).await?;
    if !own(&mut tx, chat, message).await?.withdrawn {
        sqlx::query("UPDATE chat_messages SET body='',file=NULL,voice=NULL,links=0,reply_to=NULL,mentions='{}',edited=NULL,withdrawn=clock_timestamp() WHERE id=$1")
            .bind(message)
            .execute(tx.connection())
            .await?;
        // Only after the mark: it is what lets the sender remove these. What was made from the message stays, and so
        // does a reference somebody made something of (hidden from then on): together they still say that the thing
        // hung here and was not made from these words.
        sqlx::query("DELETE FROM chat_links s WHERE message_id=$1 AND how='shared' AND NOT EXISTS(SELECT 1 FROM chat_links k WHERE k.message_id=s.message_id AND k.how='made' AND k.kind=s.kind AND k.resource_id=s.resource_id)")
            .bind(message)
            .execute(tx.connection())
            .await?;
        sqlx::query("DELETE FROM chat_reactions WHERE message_id=$1")
            .bind(message)
            .execute(tx.connection())
            .await?;
        sqlx::query("DELETE FROM chat_pins WHERE message_id=$1")
            .bind(message)
            .execute(tx.connection())
            .await?;
        // Only her own mark goes (row security); one of somebody else no longer shows (`chat_marks::shown`).
        sqlx::query("DELETE FROM chat_marks WHERE message_id=$1")
            .bind(message)
            .execute(tx.connection())
            .await?;
        let known = names(&mut tx).await?;
        emptied(&mut tx, chat, &known).await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// One message: a text, a file of the sender's own Drive, references, or several of these. The same `key` again
/// answers the stored one.
pub async fn send(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Sending>(&db, request).await?;
    let carries = body.file.is_some() || !body.links.is_empty();
    let text = if carries && body.text.trim().is_empty() {
        String::new()
    } else {
        written(&body.text)?
    };
    if body
        .voice
        .is_some_and(|seconds| body.file.is_none() || !(1..=VOICE).contains(&seconds))
    {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, Method::POST).await?;
    // Read before the lock: everyone who writes into this chat waits for what stands behind it.
    let known = names(&mut tx).await?;
    lock(&mut tx, &chat.to_string()).await?;
    room(&mut tx, chat).await?;
    // Her device may write and not ask: the message goes out, and she reads what is missing.
    let notice = (body.lumen.is_some() && !may_ask(&tx)).then_some(NO_ASKING.1);
    let correction = body.changed.then(|| text.clone());
    let answer = |seq: i64, present: bool| {
        let mut receipt = json!({"seq": seq});
        if let Some(notice) = notice {
            receipt["notice"] = json!(notice);
        }
        // A withdrawn message still has its number, but cannot confirm a correction.
        if let Some(words) = correction.as_ref().filter(|_| present) {
            receipt["text"] = json!(words);
        }
        Json(receipt)
    };
    let sent: Option<(Uuid, i64, bool)> = sqlx::query_as(
        "SELECT id,seq,withdrawn IS NULL FROM chat_messages WHERE chat_id=$1 AND sender_id=lumen_uid() AND client_key=$2",
    )
    .bind(chat)
    .bind(body.key)
    .fetch_optional(tx.connection())
    .await?;
    if let Some((message, seq, there)) = sent {
        if body.changed && there {
            rewrite(&mut tx, chat, message, &body.text).await?;
        }
        tx.commit().await?;
        return Ok(answer(seq, there));
    }
    if let Some(message) = body.reply_to {
        quotable(&mut tx, chat, message, false).await?;
    }
    let file = match body.file {
        None => None,
        Some(id) => {
            let mut file = own_file(&mut tx, id, body.voice.is_none()).await?.0;
            // Only what she was told is read: a recording goes without that sentence.
            if body.read && body.voice.is_none() {
                file["read"] = json!(true);
            }
            Some(SqlJson(file))
        }
    };
    let lend = chat_links::Thing::lent(&body.links);
    let write = chat_links::Thing::written(&body.links);
    let links = chat_links::chosen(&mut tx, body.links).await?;
    if body.ask_alone && asks_lumen(&text) {
        // A question is words: what carries or quotes something is refused and not dropped.
        if carries || body.reply_to.is_some() {
            return Err(invalid());
        }
        let task = ask_herself(&db, &mut tx, chat, body.key, &text, &known).await?;
        tx.commit().await?;
        return Ok(Json(json!({"task": task})));
    }
    // Everyone who is in the chat now can read what is written now.
    let named = addressed(&mut tx, chat, i64::MAX, &text, &known).await?;
    let draft = Draft {
        text,
        reply_to: body.reply_to,
        in_thread: body.in_thread,
        key: body.key,
        file,
        voice: body.voice,
        said: None,
        links,
        lend,
        write,
        forwarded: None,
        since: HashMap::new(),
    };
    let ask = body
        .lumen
        .filter(|_| notice.is_none())
        .map(|prompt| (prompt, body.lumen_files, db.origin()));
    let seq = store(&mut tx, chat, draft, &named, &known, ask).await?;
    keep_unread(&mut tx, chat, false).await?;
    tx.commit().await?;
    if body.voice.is_some() {
        crate::chat_said::wake();
    }
    Ok(answer(seq, true))
}

/// A message can answer only one of this chat that its sender can read (row security). What Lumen wrote may also
/// answer the note of an ended meeting (`minutes`): its minutes stand there.
async fn quotable(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    minutes: bool,
) -> Result<(), ApiError> {
    let there: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM chat_messages WHERE id=$1 AND chat_id=$2 AND (note IS NULL OR $3 AND note='meeting'))",
    )
    .bind(message)
    .bind(chat)
    .bind(minutes)
    .fetch_one(tx.connection())
    .await?;
    there.then_some(()).ok_or(QUOTE)
}

/// A file as a message carries it, and its revision. Only one of the sender's own Drive: nobody passes on what
/// someone else shared with them. Without `any`, a recording (a voice message).
pub(crate) async fn own_file(
    tx: &mut RequestTransaction,
    id: Uuid,
    any: bool,
) -> Result<(Value, i64), ApiError> {
    let (file, revision): (SqlJson<Value>, i64) = sqlx::query_as("SELECT jsonb_build_object('id',id,'name',name,'mime',mime,'size',size),revision::bigint FROM files WHERE id=$1 AND data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AND purpose='user' AND current AND NOT trashed AND ($2 OR mime LIKE 'audio/%')")
        .bind(id)
        .bind(any)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NOT_YOURS)?;
    Ok((file.0, revision))
}

/// One new message as its sender made it up: what `send` takes from a page and `chat_forward` takes from another chat.
pub struct Draft {
    pub text: String,
    pub reply_to: Option<Uuid>,
    pub in_thread: bool,
    pub key: Uuid,
    pub file: Option<SqlJson<Value>>,
    pub voice: Option<i32>,
    /// The words of a voice message that are written already (`chat_said`); without them it waits for them.
    pub said: Option<String>,
    pub links: Vec<chat_links::Key>,
    /// Those of them the sender lets be read in the chat (`chat_links::attach` keeps only what is theirs).
    pub lend: Vec<chat_links::Key>,
    /// And those of the lent ones that can also be written there.
    pub write: Vec<chat_links::Key>,
    /// Whose words these are, when they were forwarded: `{sender, chat, lumen}`.
    pub forwarded: Option<SqlJson<Value>>,
    /// Of words passed on: when their references were first sent (`chat_links::attach`).
    pub since: HashMap<chat_links::Key, String>,
}

/// Stores a new message of the caller in a chat that is locked and that the caller is in, and does what goes with it:
/// its references, the question to Lumen it asks (`ask`: the task's text and the origin), that the caller has read up to
/// it, the Mitteilungen and the news to the open pages. Answers its `seq`.
pub async fn store(
    tx: &mut RequestTransaction,
    chat: Uuid,
    draft: Draft,
    named: &[Uuid],
    known: &HashMap<Uuid, String>,
    ask: Option<(String, Vec<String>, &str)>,
) -> Result<i64, ApiError> {
    let waits =
        draft.voice.is_some() && draft.said.is_none() && crate::media_catalog::speech_ready();
    let (message, seq): (Uuid, i64) = sqlx::query_as("INSERT INTO chat_messages(chat_id,sender_id,body,reply_to,client_key,file,voice,links,mentions,forwarded,thread,said,said_due) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,CASE WHEN $12 THEN clock_timestamp() END) RETURNING id,seq")
        .bind(chat)
        .bind(&draft.text)
        .bind(draft.reply_to)
        .bind(draft.key)
        .bind(&draft.file)
        .bind(draft.voice)
        .bind(draft.links.len() as i16)
        .bind(named)
        .bind(draft.forwarded)
        // Only whether the sender asks for the thread: the database sets the number (445).
        .bind(draft.in_thread.then_some(0_i64))
        .bind(&draft.said)
        .bind(waits)
        .fetch_one(tx.connection())
        .await?;
    let linked = chat_links::attach(
        tx,
        chat,
        message,
        &draft.links,
        (&draft.lend, &draft.write),
        &draft.since,
    )
    .await?;
    if let Some((mut prompt, mut files, origin)) = ask {
        if let Some(file) = draft.file
            && file.0["read"] == true
            && let Some(name) = file.0["name"].as_str()
        {
            files.push(name.to_owned());
        }
        files.extend(linked);
        if !files.is_empty()
            && crate::project_chat::chat_readers(tx, chat)
                .await?
                .may_read_lent()
        {
            let label = crate::english::say(crate::english::chosen(tx).await?, "Dateien: {0}");
            prompt.push_str("\n\n");
            prompt.push_str(&label.replace("{0}", &json!(files).to_string()));
        }
        run(
            tx,
            chat,
            draft.key,
            // Its files are the message's own: the run reads them in the chat, as everyone there may.
            (prompt, (&[], &json!([]))),
            (Some(message), None),
            None,
            origin,
        )
        .await?;
    }
    sent(tx, chat, (message, seq), named, known).await?;
    // Routines and wakes that watch this chat (`routine_jobs::ARRIVALS`). A voice message passed on brings its words.
    let words = [
        draft.text.as_str(),
        draft.said.as_deref().unwrap_or_default(),
    ]
    .join("\n");
    tx.chat_message(chat, seq, &words).await?;
    Ok(seq)
}

/// The rule of the chat page (`chat-lumen.tsx`, `asksLumen`): `@Lumen` stands in the words as a name of its own.
fn asks_lumen(text: &str) -> bool {
    !mentioned(text, &[(Uuid::nil(), "Lumen")]).is_empty()
}

/// The turn her next question to herself goes on from: none if its run would be refused („… Beginne ein neues
/// Gespräch.“, above all once somebody ended what it had read), so that a new conversation begins by itself.
async fn goes_on(
    db: &Database,
    tx: &mut RequestTransaction,
    turn: Option<Uuid>,
) -> Result<Option<Uuid>, ApiError> {
    Ok(match turn {
        Some(turn) if crate::proposal_sources::carries_on(db, tx, turn).await? => Some(turn),
        _ => None,
    })
}

/// Where her next question goes on from `turn`, a run of her window of `chat` (`None`: it is none): the end of that
/// conversation where a job came after it, or where she answers a job. Only her own question to herself from this chat:
/// what one answer read never goes into a turn others follow. `Some(None)`: nothing to go on from, where it was
/// continued elsewhere or deleted, or where the job at its end still works. Her next question then begins a new
/// conversation; her answer to a job is refused instead (`named`: that working turn is given, and taking it on is
/// refused; `ask` refuses the rest).
async fn end_of(
    tx: &mut RequestTransaction,
    chat: Uuid,
    turn: Uuid,
    named: bool,
) -> Result<Option<Option<Uuid>>, ApiError> {
    Ok(sqlx::query_scalar("SELECT (SELECT e.id FROM tasks e JOIN chat_runs n ON n.task_id=e.id AND n.chat_id=r.chat_id AND n.message_id IS NULL WHERE e.conversation_id=t.conversation_id AND NOT e.conversation_deleted AND NOT EXISTS(SELECT 1 FROM tasks c WHERE c.parent_id=e.id) AND (e.id=t.id OR e.routine_id IS NOT NULL OR t.routine_id IS NOT NULL) AND (e.state IN ('completed','failed','cancelled','interrupted') OR $3 AND (e.id=t.id OR t.routine_id IS NOT NULL)) ORDER BY e.created DESC LIMIT 1) FROM chat_runs r JOIN tasks t ON t.id=r.task_id WHERE r.task_id=$1 AND r.chat_id=$2 AND r.user_id=lumen_uid() AND r.message_id IS NULL")
        .bind(turn)
        .bind(chat)
        .bind(named)
        .fetch_optional(tx.connection())
        .await?)
}

/// A run that works for a chat stands in her window there („Nur ich“): the run of a routine or a wake on that chat,
/// while she is in it. Nobody else sees anything of it.
pub(crate) async fn job(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO chat_runs(task_id,chat_id,user_id) SELECT t.id,r.chat_id,r.user_id FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE t.id=$1 AND r.user_id=lumen_uid() AND lumen_chat_since(r.chat_id) IS NOT NULL ON CONFLICT DO NOTHING")
        .bind(task)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Her newest private conversation in this chat, excluding jobs that arrived by themselves.
async fn latest_private(
    db: &Database,
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    let last: Option<Uuid> = sqlx::query_scalar(concat!(
        "SELECT t.id FROM chat_runs r JOIN tasks t ON t.id=r.task_id WHERE r.chat_id=$1 AND r.user_id=lumen_uid() AND r.message_id IS NULL AND NOT t.dismissed AND NOT ",
        came_alone!("t", "r.chat_id"),
        " ORDER BY r.created DESC LIMIT 1"
    ))
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?;
    let end = match last {
        Some(last) => end_of(tx, chat, last, false).await?,
        None => None,
    };
    goes_on(db, tx, end.flatten()).await
}

/// Her question from this chat that only she reads, for words no page built one from. As the page does it: its text
/// stands under her words (`lumenPrompt`), it goes on from her newest turn here that did not come on its own
/// (`end_of`). It neither posts a message nor reads the chat.
async fn ask_herself(
    db: &Database,
    tx: &mut RequestTransaction,
    chat: Uuid,
    key: Uuid,
    words: &str,
    known: &HashMap<Uuid, String>,
) -> Result<Uuid, ApiError> {
    if !may_ask(tx) {
        return Err(NO_ASKING);
    }
    let parent = latest_private(db, tx, chat).await?;
    let title = called(tx, chat, known).await?;
    let english = crate::english::chosen(tx).await?;
    let say = |german: &str| crate::english::say(english, german);
    let prompt = format!(
        "{words}\n\n({} {})",
        say(&format!("Gefragt im Chat „{title}“ (Chat-Kennung {chat}).")),
        say("Die Antwort sehe nur ich.")
    );
    run(
        tx,
        chat,
        key,
        (prompt, (&[], &json!([]))),
        (None, None),
        parent,
        db.origin(),
    )
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ShownRun {
    task: Uuid,
    state: String,
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum Reading {
    /// `stays`: she has the chat open already, so what she left unread stays so (her browser). Without it this is an
    /// opening, as older apps report one.
    Messages {
        seq: i64,
        #[serde(default)]
        stays: bool,
    },
    /// „Als ungelesen markieren“ and taking that away.
    Unread {
        unread: bool,
    },
    Run {
        shown: ShownRun,
    },
}

/// Reading a private result is independent of reading the messages around it.
pub async fn read(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Only her own mark, and every page sets it when a message arrives: it stands in no line before the messages.
    let (headers, body) = received::<Reading>(&db, request, BODY).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    room(&mut tx, chat).await?;
    match body {
        Reading::Messages { seq, stays } => seen(&mut tx, chat, seq, stays).await?,
        Reading::Unread { unread } => {
            // Only her own pages read again: nobody else learns of it.
            if keep_unread(&mut tx, chat, unread).await? {
                tx.chat_marked(chat, (0, 0), true).await?;
            }
        }
        Reading::Run { shown } => {
            // A stale page must not settle a newer result or one in a different chat.
            if crate::notifications::visible(&headers) && may_ask(&tx) {
                let task: Option<Uuid> = sqlx::query_scalar(
                    "SELECT t.id FROM chat_runs r JOIN tasks t ON t.id=r.task_id
                     WHERE r.chat_id=$1 AND r.user_id=lumen_uid() AND t.id=$2
                     AND t.state=$3 AND NOT t.dismissed FOR SHARE OF t",
                )
                .bind(chat)
                .bind(shown.task)
                .bind(shown.state)
                .fetch_optional(tx.connection())
                .await?;
                if let Some(task) = task {
                    crate::notifications::shown(&mut tx, &[task], true).await?;
                }
            }
        }
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// Her own „ungelesen“ on a chat (migration 489), beside the read mark, which only goes forward. Whether it changed.
/// It goes where she opens the chat or writes there herself (her message, one passed on, her yes to Lumen's words).
pub async fn keep_unread(
    tx: &mut RequestTransaction,
    chat: Uuid,
    unread: bool,
) -> Result<bool, ApiError> {
    let changed = sqlx::query("UPDATE chat_members SET left_unread=$2 WHERE chat_id=$1 AND user_id=lumen_uid() AND left_unread<>$2")
        .bind(chat)
        .bind(unread)
        .execute(tx.connection())
        .await?;
    Ok(changed.rows_affected() > 0)
}

/// The caller has seen the chat up to `upto`: that much is read, and its Mitteilungen are settled. Unless the chat
/// `stays` open on her page, this is also what takes „ungelesen“ away.
async fn seen(
    tx: &mut RequestTransaction,
    chat: Uuid,
    upto: i64,
    stays: bool,
) -> Result<(), ApiError> {
    let opened = !stays && keep_unread(tx, chat, false).await?;
    // Never past the newest message there is.
    let moved: Option<(i64, i64)> = sqlx::query_as("UPDATE chat_members m SET read=n.seq FROM (SELECT LEAST($2,coalesce(max(seq),0)) AS seq FROM chat_messages WHERE chat_id=$1) n,chat_members was WHERE m.chat_id=$1 AND m.user_id=lumen_uid() AND was.chat_id=$1 AND was.user_id=m.user_id AND m.read<n.seq RETURNING was.read,m.read")
        .bind(chat)
        .bind(upto)
        .fetch_optional(tx.connection())
        .await?;
    // Whatever is still unread keeps its Mitteilung, also where only part of the chat was seen. A name put by changing
    // words she had read moves nothing: that one is settled all the same.
    settle(tx, chat, Settle::Read).await?;
    if let Some(moved) = moved.or(opened.then_some((0, 0))) {
        tx.chat_marked(chat, moved, true).await?;
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Muting {
    muted: bool,
}

/// A muted chat sends the caller no Mitteilungen except that they were named; it is read and counted like any other.
pub async fn mute(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Muting>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    lock(&mut tx, &chat.to_string()).await?;
    crate::chat_meetings::lock(&mut tx, chat).await?;
    room(&mut tx, chat).await?;
    sqlx::query("UPDATE chat_members SET muted=$2 WHERE chat_id=$1 AND user_id=lumen_uid()")
        .bind(chat)
        .bind(body.muted)
        .execute(tx.connection())
        .await?;
    if body.muted {
        settle(&mut tx, chat, Settle::Muted).await?;
    }
    tx.chat_marked(chat, (0, 0), true).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Keeping {
    pinned: bool,
}

/// A chat she pinned stands on top of her list; nobody else's changes.
pub async fn keep_on_top(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Keeping>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    room(&mut tx, chat).await?;
    sqlx::query("UPDATE chat_members SET pinned=$2 WHERE chat_id=$1 AND user_id=lumen_uid()")
        .bind(chat)
        .bind(body.pinned)
        .execute(tx.connection())
        .await?;
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Archiving {
    archived: bool,
}

/// A chat she archived stands behind „Archiviert“ in her list alone, until a new message brings it back
/// (`lumen_chat_surface`, migration 474).
pub async fn archive(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Archiving>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    room(&mut tx, chat).await?;
    sqlx::query("UPDATE chat_members SET archived=$2 WHERE chat_id=$1 AND user_id=lumen_uid()")
        .bind(chat)
        .bind(body.archived)
        .execute(tx.connection())
        .await?;
    // It counts for no badge: what was told of it is settled as by reading.
    if body.archived {
        settle(&mut tx, chat, Settle::All).await?;
    }
    // Only her own pages: nobody else is told.
    tx.chat_marked(chat, (0, 0), true).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Reacting {
    sign: String,
    on: bool,
}

/// A message of this chat that the caller can read and that still says something, with the chat locked.
async fn readable(tx: &mut RequestTransaction, chat: Uuid, message: Uuid) -> Result<(), ApiError> {
    lock(tx, &chat.to_string()).await?;
    room(tx, chat).await?;
    // Row security answers only what the caller can read.
    let there: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM chat_messages WHERE id=$1 AND chat_id=$2 AND note IS NULL AND withdrawn IS NULL)",
    )
    .bind(message)
    .bind(chat)
    .fetch_one(tx.connection())
    .await?;
    there.then_some(()).ok_or(NO_MESSAGE)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Pinning {
    on: bool,
}

/// Anyone in the chat pins a message there for everyone, or takes the pin away, whoever set it.
pub async fn pin(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Pinning>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    readable(&mut tx, chat, message).await?;
    let query = if body.on {
        "INSERT INTO chat_pins(message_id) VALUES($1) ON CONFLICT DO NOTHING"
    } else {
        "DELETE FROM chat_pins WHERE message_id=$1"
    };
    let done = sqlx::query(query)
        .bind(message)
        .execute(tx.connection())
        .await?;
    if done.rows_affected() == 1 {
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// Puts one of the signs on a message, or takes the caller's own away.
pub async fn react(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = input::<Reacting>(&db, request).await?;
    if !SIGNS.contains(&body.sign.as_str()) {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, Method::POST).await?;
    readable(&mut tx, chat, message).await?;
    let query = if body.on {
        "INSERT INTO chat_reactions(message_id,user_id,sign) VALUES($1,lumen_uid(),$2) ON CONFLICT DO NOTHING"
    } else {
        "DELETE FROM chat_reactions WHERE message_id=$1 AND user_id=lumen_uid() AND sign=$2"
    };
    let done = sqlx::query(query)
        .bind(message)
        .bind(&body.sign)
        .execute(tx.connection())
        .await?;
    if done.rows_affected() == 1 {
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": chat})))
}

/// The file of a message for whoever may read the message: that version in the sender's own Drive, as long as it
/// is there. Read with the sender's rights, and nothing but this one file (`file_content::chat_attachment`).
pub async fn attachment(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    storage: bool,
) -> Result<(Value, Option<Location>), ApiError> {
    room(tx, chat).await?;
    let (sender, file): (Uuid, Uuid) = sqlx::query_as(
        "SELECT sender_id,(file->>'id')::uuid FROM chat_messages WHERE id=$1 AND chat_id=$2 AND file IS NOT NULL",
    )
    .bind(message)
    .bind(chat)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(NO_FILE)?;
    act_as(tx, sender).await?;
    sent_file(tx, file, storage).await
}

/// The file a message carries, read as its sender (who the transaction acts as), as long as it is there.
pub(crate) async fn sent_file(
    tx: &mut RequestTransaction,
    file: Uuid,
    storage: bool,
) -> Result<(Value, Option<Location>), ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AND purpose='user' AND NOT trashed")
        .bind(file)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NO_FILE)?;
    let location = if storage {
        Some(tx.file_storage(file).await?)
    } else {
        None
    };
    Ok((row.0, location))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_message_keeps_its_lines_and_a_name_is_one_line() {
        assert_eq!(written(" a\n\tb\u{7} ").ok().as_deref(), Some("a\n\tb"));
        assert!(written(" \n ").is_err() && written(&"x".repeat(TEXT + 1)).is_err());
        assert_eq!(
            title(" Garten\n haus ").ok().as_deref(),
            Some("Garten haus")
        );
        assert!(title("  ").is_err() && title(&"x".repeat(NAME + 1)).is_err());
        assert!(icon("leaf").is_ok() && icon("").is_err());
    }

    #[test]
    fn a_mention_is_the_longest_name_that_stands_as_a_word() {
        let [anna, probe, ben] = [1, 2, 3].map(Uuid::from_u128);
        let members = [(anna, "Anna"), (probe, "Anna Probe"), (ben, "Ben Ümit")];
        let named = |text| mentioned(text, &members);
        assert_eq!(named("@Anna Probe, kommst du?"), [probe]);
        assert_eq!(named("Frag @anna. Oder (@BEN ÜMIT)!"), [anna, ben]);
        assert_eq!(named("@Anna und noch einmal @Anna"), [anna]);
        for no in [
            "post@anna.de",
            "@Annabel",
            "@Anna-Lena",
            "@Ben",
            "Anna",
            "@",
            "@ Anna",
        ] {
            assert_eq!(named(no), [] as [Uuid; 0], "{no}");
        }
    }
}
