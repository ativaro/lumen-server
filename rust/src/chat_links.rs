//! References from a chat to things of other Lumen apps (migrations 284 and 435). A link is a kind and an id: the thing
//! stays where it is, and every reader resolves it with their own rights (`project_sources::resolve`). Whoever may
//! not see it learns neither its title nor what kind of thing it is, unless its sender lets it be read: then who reads
//! the message reads that thing in the chat (`lent`), and nothing else of it, with the sender's right, asked anew at
//! every read. A conversation is read as far as it went when it was sent (`UNTIL`), a file like an attachment
//! (`file`). The sender alone learns who in the chat cannot see what they sent, and a folder they may share with them
//! for reading in Drive. `lumen_chat_read` reads what may be read; no tool writes references; saved project notes
//! record the messages they link to (`noted`).

use crate::{
    access::{Database, Device, Error, RequestTransaction},
    api::{ApiError, invalid},
    audio_records,
    chat::{BETWEEN, NO_MESSAGE, begin, input, managed, names, only, room},
    code_library, document_index, document_source, drive_share,
    file_storage::Location,
    inbox_messages, inbox_tasks,
    infrastructure_shares::act_as,
    mail_folders, project_sources, task_sources,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet, HashMap};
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
/// The file a message carries itself: no reference of it (never one of `KINDS`), read by the same way.
pub(crate) const ATTACHMENT: &str = "attachment";
/// Its `item` in `lumen_chat_read`: after the places a message has for references.
pub(crate) const ATTACHED: i64 = MOST as i64 + 1;

/// What a reader is told a thing is: an attached file is a file.
pub(crate) fn told(kind: &str) -> &str {
    if kind == ATTACHMENT { "file" } else { kind }
}

const NOT_THEIRS: ApiError = ApiError(StatusCode::FORBIDDEN, "Freigeben kann nur, wem das gehört.");
const NOT_WRITABLE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Mitschreiben geht nur bei deinen eigenen Notizen.",
);
const NOT_NOW: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Das lässt sich gerade nicht lesen. Bitte gleich noch einmal versuchen.",
);
const FROM_START: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Dieser Teil ist so nicht zu lesen. Bitte bei offset 0 neu beginnen und den next_offset-Werten folgen.",
);
const NOT_VISIBLE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diesen Inhalt kannst du nicht verknüpfen.",
);

/// A thing a page names. `read` counts only where one is sent with a message or forwarded: the page showed that
/// everyone in the chat and their Lumen can read it, and the sender sent it so. `write`: they also change its text
/// (`writable`, a note of the sender's own); with `open_up` and `close` it says which of the two is meant.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Thing {
    kind: String,
    id: Uuid,
    #[serde(default)]
    read: bool,
    #[serde(default)]
    write: bool,
}

impl Thing {
    /// Of the things of a message those the sender wants read.
    pub(crate) fn lent(things: &[Thing]) -> Vec<Key> {
        things
            .iter()
            .filter(|thing| thing.read || thing.write)
            .map(|thing| (thing.kind.clone(), thing.id))
            .collect()
    }
    /// And those they let be written there.
    pub(crate) fn written(things: &[Thing]) -> Vec<Key> {
        things
            .iter()
            .filter(|thing| thing.write)
            .map(|thing| (thing.kind.clone(), thing.id))
            .collect()
    }
}

/// Of these things the notes that are the caller's own, not a project's: only those can be written in a chat.
async fn personal(tx: &mut RequestTransaction, keys: &[Key]) -> Result<BTreeSet<Uuid>, ApiError> {
    let ids: Vec<Uuid> = keys
        .iter()
        .filter(|key| key.0 == "note")
        .map(|key| key.1)
        .collect();
    if ids.is_empty() {
        return Ok(BTreeSet::new());
    }
    let own: Vec<Uuid> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT id FROM documents WHERE id=ANY($1) AND kind='note' AND NOT deleted AND data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AND {ACTIVE}"
    )))
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    Ok(own.into_iter().collect())
}

/// Whose note a message of this chat lets the caller write (the caller is in the chat: `room`): the message is one
/// they see, it still stands, its sender is in the chat since before it and lets it be written (`writable`), and the
/// note is still the sender's own. Asked anew at every read and save. `None` for everything else.
pub(crate) async fn writing(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    note: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    let sender: Option<Uuid> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT m.sender_id FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.id=$2 AND l.kind='note' AND l.resource_id=$3 AND l.writable AND {LENT}"
    )))
    .bind(chat)
    .bind(message)
    .bind(note)
    .fetch_optional(tx.connection())
    .await?;
    let Some(sender) = sender else {
        return Ok(None);
    };
    let me = tx.session.id;
    act_as(tx, sender).await?;
    let theirs = personal(tx, &[("note".to_owned(), note)]).await?;
    act_as(tx, me).await?;
    Ok(theirs.contains(&note).then_some(sender))
}

pub type Key = (String, Uuid);

/// What a kind that can be read in a chat is, for who it belongs to (their own, or of a project they manage) and
/// until its app takes it away: `id`, `title`, `updated`, whether it is closed to Lumen (`locked`), the few facts its
/// view shows (`fields`) and its `text`, NULL where the words are kept outside the row (`words`). Exactly this one
/// thing: an appointment without its calendar, a turn of a conversation without the chat it was asked from. A query
/// over it begins with `BOUND`; only a conversation has something to leave out after it. The next kind is one arm
/// here.
fn reading(kind: &str) -> Option<&'static str> {
    Some(match kind {
        // Her own file, as it is now; a reference may name an earlier version. A person is served the file (`file`),
        // Lumen reads its words (`words`).
        "file" => {
            "SELECT a.id,f.name AS title,f.updated,false AS locked,jsonb_build_object('mime',f.mime,'size',f.size) AS fields,NULL::text AS text FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND f.current WHERE a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND NOT f.trashed AND a.data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner"
        }
        // The very version the message was sent with, as `chat::attachment` hands it out: nobody there got a later one.
        "attachment" => {
            "SELECT id,name AS title,updated,false AS locked,jsonb_build_object('mime',mime,'size',size) AS fields,NULL::text AS text FROM files WHERE purpose='user' AND NOT trashed AND data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner"
        }
        "note" => {
            "SELECT id,title,body AS text,updated,NOT coalesce(ai_allowed,false) AS locked,'{}'::jsonb AS fields FROM documents WHERE kind='note' AND NOT deleted AND lumen_data_role(data_owner)='manager'"
        }
        "project_task" => {
            "SELECT i.id,i.title,i.updated,false AS locked,jsonb_strip_nulls(jsonb_build_object('done',i.done,'due',i.due)) AS fields,concat_ws(E'\n\n',nullif(i.goal,''),nullif(i.notes,'')) AS text FROM project_items i JOIN project_collections p ON p.id=i.project_id WHERE i.kind<>'project' AND NOT i.archived AND NOT p.archived AND lumen_collection_role(i.project_id)='manager'"
        }
        "inbox_task" => {
            "SELECT id,title,updated,false AS locked,jsonb_strip_nulls(jsonb_build_object('done',done,'due',due)) AS fields,NULL::text AS text FROM inbox_tasks WHERE NOT trashed AND state='ready'"
        }
        "event" => {
            "SELECT e.id,e.payload->>'title' AS title,e.updated,false AS locked,jsonb_strip_nulls(jsonb_build_object('start',e.payload->'start','end',e.payload->'end','repeat',nullif(e.payload->>'repeat','none'),'recurrence',CASE WHEN e.payload->>'repeat'<>'none' THEN e.payload->'recurrence' END,'location',nullif(e.payload->>'location',''),'attendees',nullif(e.payload->'attendees','[]'::jsonb))) AS fields,coalesce(e.payload->>'description','') AS text FROM inbox_calendar_events e JOIN inbox_calendars c ON c.id=e.calendar_id AND NOT c.archived WHERE e.payload->>'_trashed' IS DISTINCT FROM 'true' AND lumen_calendar_role(e.calendar_id)='owner'"
        }
        "mail" => {
            "SELECT m.id,coalesce(m.metadata->>'subject','') AS title,NULL::timestamptz AS updated,false AS locked,'{}'::jsonb AS fields,NULL::text AS text FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.folder IS DISTINCT FROM a.preferences->>'trash_folder'"
        }
        // What she asked, what she added while Lumen worked and what it answered, turn by turn. The line a chat puts
        // under a question names that chat and stays out, as does the text of a run nobody asked. Neither a turn begun
        // after `until` nor what she added after it is there, nor gives it the title.
        "conversation" => concat!(
            "SELECT t.conversation_id AS id,(array_agg(t.title ORDER BY t.created DESC,t.id DESC))[1] AS title,max(t.updated) AS updated,false AS locked,'{}'::jsonb AS fields,",
            "string_agg(concat_ws(E'\n\n',CASE WHEN NOT jsonb_exists(coalesce(t.engine_trace,'{}'),'woken') THEN '> '||replace(CASE WHEN EXISTS(SELECT 1 FROM chat_runs r WHERE r.task_id=t.id) THEN regexp_replace(t.prompt,'\n\n\\([^\n]*\\)$','') ELSE t.prompt END,E'\n',E'\n> ') END,",
            "(SELECT string_agg('> '||replace(x.said->>'text',E'\n',E'\n> '),E'\n\n' ORDER BY x.n) FROM jsonb_array_elements(t.said) WITH ORDINALITY x(said,n) WHERE (x.said->>'read')::boolean AND coalesce((x.said->>'at')::timestamptz<=(SELECT until FROM bound),true)),",
            "CASE WHEN t.state='completed' THEN nullif(t.result,'') END),E'\n\n' ORDER BY t.created,t.id) AS text ",
            "FROM tasks t WHERE t.kind='assistant' AND NOT t.dismissed AND NOT t.conversation_deleted AND ",
            crate::task_read::listed!("t"),
            " AND t.conversation_id IS NOT NULL AND lumen_data_role(t.data_owner)='manager' AND coalesce(t.created<=(SELECT until FROM bound),true) GROUP BY t.conversation_id"
        ),
        "recording" => {
            "SELECT id,title,updated,false AS locked,jsonb_build_object('mode',mode) AS fields,NULL::text AS text FROM audio_records WHERE NOT archived"
        }
        "code" => {
            "SELECT id,title,updated,false AS locked,jsonb_build_object('type',kind) AS fields,NULL::text AS text FROM code_library WHERE NOT archived"
        }
        "bookmark" => {
            "SELECT id,name AS title,NULL::timestamptz AS updated,false AS locked,jsonb_build_object('url',url) AS fields,note AS text FROM bookmarks WHERE deleted IS NULL"
        }
        "household" => {
            "SELECT id,title,updated,false AS locked,jsonb_strip_nulls(jsonb_build_object('type',kind,'provider',nullif(provider,''),'reference',nullif(reference,''),'starts',starts,'due',due)) AS fields,coalesce(notes,'') AS text FROM household WHERE NOT archived AND lumen_data_role(data_owner)='manager'"
        }
        _ => return None,
    })
}

/// The row of the current version of the file `id` names, or with `sent` of the very one named, if it is of the account
/// the transaction acts as.
async fn current(
    tx: &mut RequestTransaction,
    id: Uuid,
    sent: bool,
) -> Result<(Uuid, Value), ApiError> {
    let found: Option<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT f.id,to_jsonb(f) FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND CASE WHEN $2 THEN f.id=a.id ELSE f.current END WHERE a.id=$1 AND a.data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND NOT f.trashed")
        .bind(id)
        .bind(sent)
        .fetch_optional(tx.connection())
        .await?;
    found
        .map(|(version, row)| (version, row.0))
        .ok_or(NO_MESSAGE)
}

/// A file a message of this chat lets the caller read, as `chat::attachment` hands out an attached one: the row of its
/// current version and, with `storage`, where its bytes are.
pub(crate) async fn file(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    id: Uuid,
    storage: bool,
) -> Result<(Value, Option<Location>), ApiError> {
    room(tx, chat).await?;
    let key = ("file".to_owned(), id);
    let (sender, _) = lent(tx, chat, message, &key).await?.ok_or(NO_MESSAGE)?;
    act_as(tx, sender).await?;
    let (version, row) = current(tx, id, false).await?;
    let location = if storage {
        Some(tx.file_storage(version).await?)
    } else {
        None
    };
    Ok((row, location))
}

/// What Lumen reads of a lent file: one portion of what the document reader finds from `offset` on, as it reads
/// Drive's files, and in `next_offset` where the rest begins. A picture gives what is written on it. Where nothing was
/// read (another type, a password, a damaged file, a picture without words) the text says that only name, type and size
/// are known.
async fn file_words(
    db: &Database,
    sender: Uuid,
    id: Uuid,
    sent: bool,
    offset: u64,
    fields: &mut Map<String, Value>,
) -> Result<String, ApiError> {
    use document_source::Error as Read;
    let mut tx = db.mcp_actor(sender).await?;
    let (version, row) = current(&mut tx, id, sent).await?;
    // The version these words are of; the card beside them may already show a newer one.
    fields.insert("updated".to_owned(), row["updated"].clone());
    let reading = document_source::capability(&row);
    if offset > 0 && !reading.supported {
        return Err(invalid());
    }
    let location = tx.file_storage(version).await?;
    let prepared = document_index::prepared(&mut tx, &row, reading.format, offset).await?;
    let languages = crate::text_languages::of_file(tx.connection(), &row).await?;
    tx.commit().await?;
    // With the bookmark of the portion before, a long PDF does not start at its first page again.
    let (cached, resume) = document_source::cached(&row, reading.format, offset, None, &languages);
    // Without its bookmark a long PDF is read from page one again, and can run out of the reader's time doing so.
    let lost = reading.format == "pdf" && offset > 0 && resume.is_none();
    let part = match prepared.or(cached) {
        Some(part) => Ok(part),
        None if reading.supported => {
            let wait = crate::waiting::RUN_WAIT;
            document_source::extract(
                db, location, &row, &reading, offset, None, resume, wait, &languages,
            )
            .await
        }
        None => Ok(json!({"text": ""})),
    };
    // Nothing read at the start: the text says what is known. A later portion that fails is an error, not the end.
    let read = part
        .as_ref()
        .is_ok_and(|part| !part["text"].as_str().unwrap_or_default().trim().is_empty());
    match task_sources::metadata_fallback(&row, part, offset > 0 || read) {
        Ok(part) => {
            fields.insert("next_offset".to_owned(), part["next_offset"].clone());
            Ok(part["text"].as_str().unwrap_or_default().to_owned())
        }
        Err(Read::Access(error)) => Err(error),
        Err(Read::Decoder("resource_limit")) if lost => Err(FROM_START),
        Err(Read::Decoder(_)) => Err(NOT_NOW),
    }
}

/// The words of the kinds that keep them outside their row, fetched as the sender and outside the reader's
/// transaction: a task from its object, a recording from its file, a mail from the mailbox, a tool's instructions
/// from its definition. With them what only those words bring along (a mail's addresses).
pub(crate) async fn words(
    db: &Database,
    sender: Uuid,
    key: &Key,
    offset: u64,
) -> Result<(String, Map<String, Value>), ApiError> {
    let mut fields = Map::new();
    let text = match key.0.as_str() {
        "file" => file_words(db, sender, key.1, false, offset, &mut fields).await?,
        "attachment" => file_words(db, sender, key.1, true, offset, &mut fields).await?,
        "inbox_task" => {
            let mut tx = db.mcp_actor(sender).await?;
            let (current, location) = inbox_tasks::body_snapshot(&mut tx, key.1).await?;
            tx.commit().await?;
            inbox_tasks::read_body(&current, location).await?
        }
        "recording" => {
            let mut tx = db.mcp_actor(sender).await?;
            let row = audio_records::row(&mut tx, key.1, false).await?;
            let found = audio_records::load(&mut tx, &row, db.origin()).await?;
            tx.commit().await?;
            found["text"].as_str().unwrap_or_default().to_owned()
        }
        "code" => {
            let mut tx = db.mcp_actor(sender).await?;
            let (description, definition): (String, SqlJson<Value>) =
                sqlx::query_as("SELECT description,definition FROM code_library WHERE id=$1")
                    .bind(key.1)
                    .fetch_optional(tx.connection())
                    .await?
                    .ok_or(NO_MESSAGE)?;
            tx.commit().await?;
            // As a saved tool is handed on: its instructions, never its sources, outputs or grants. A definition
            // that no longer parses has none to show.
            let instructions = match definition.0["flow"]
                .as_str()
                .filter(|flow| !flow.is_empty())
            {
                Some(flow) => code_library::portable_prompt(flow).unwrap_or_default(),
                None => definition.0["prompt"]
                    .as_str()
                    .unwrap_or_default()
                    .to_owned(),
            };
            [description, instructions]
                .into_iter()
                .filter(|part| !part.is_empty())
                .collect::<Vec<_>>()
                .join("\n\n")
        }
        "mail" => {
            let mut tx = db.mcp_actor(sender).await?;
            let (account, page) =
                inbox_messages::page(&inbox_messages::reference(&mut tx, key.1, false).await?)?;
            tx.commit().await?;
            let (tx, _, mail) = mail_folders::request_as(
                db,
                mail_folders::Principal::Actor(sender),
                account,
                mail_folders::Read::Message(page),
            )
            .await?;
            tx.commit().await?;
            for field in ["sender", "to", "sent", "truncated"] {
                let found = &mail[field];
                if found.as_str().is_some_and(|text| !text.is_empty()) || *found == true {
                    fields.insert(field.to_owned(), found.clone());
                }
            }
            // The text alone: no HTML, so nothing that loads or runs.
            mail["body"].as_str().unwrap_or_default().to_owned()
        }
        _ => return Err(NO_MESSAGE),
    };
    Ok((text, fields))
}

/// Puts fetched `words` into the thing `lent` found.
pub(crate) fn fill(thing: &mut Value, (text, mut fields): (String, Map<String, Value>)) {
    thing["text"] = json!(text);
    // Where the next portion of a file begins stands beside its text, as with Drive's files.
    if let Some(next) = fields.remove("next_offset") {
        thing["next_offset"] = next;
    }
    if let Some(known) = thing["fields"].as_object_mut() {
        known.extend(fields);
    }
}

/// Words that could not be fetched: gone is like nothing to read (`gone`). Why a mailbox or a store failed is the
/// sender's business, not the reader's.
pub(crate) fn unread(error: ApiError, gone: ApiError) -> ApiError {
    if error.0 == StatusCode::NOT_FOUND {
        gone
    } else if error.1 == FROM_START.1 {
        FROM_START
    } else {
        NOT_NOW
    }
}

/// A message (`m`) whose word for what it carries still stands: not taken back, and its sender in the chat since before
/// it.
macro_rules! stands {
    () => {
        "m.withdrawn IS NULL AND EXISTS(SELECT 1 FROM chat_members s WHERE s.chat_id=m.chat_id AND s.user_id=m.sender_id AND s.since<m.seq)"
    };
}
/// A reference (`l`) of a message (`m`) that is let be read; of one let be read later on an older message, only for
/// who was in the chat then (`lumen_chat_back`). Whether the thing still is theirs is asked as them (`theirs`, `lent`).
const LENT: &str = concat!(
    "l.how='shared' AND l.readable AND (l.opened IS NULL OR m.seq>lumen_chat_since(m.chat_id) OR lumen_chat_back(m.chat_id,m.seq,l.opened)) AND ",
    stands!()
);
/// A message (`m`) whose own file is let be read: its sender said so with it or later (`turn`), and it is no recording.
const GIVEN: &str = concat!(
    "m.file->'read'='true' AND m.voice IS NULL AND (m.file->>'opened' IS NULL OR m.seq>lumen_chat_since(m.chat_id) OR lumen_chat_back(m.chat_id,m.seq,(m.file->>'opened')::timestamptz)) AND ",
    stands!()
);

/// The account a transaction acts as is open. Not every kind's row security asks that, so it is asked here, for all
/// kinds, wherever a thing is read or named as somebody's.
const ACTIVE: &str = "lumen_data_role(ROW(lumen_uid(),NULL)::lumen_data_owner) IS NOT NULL";

/// Up to when a reference (`l`) lets its thing be read: a conversation as far as it went when it was sent, so that
/// what she asks afterwards stays hers. Every other thing as it is now.
const UNTIL: &str = "CASE WHEN l.kind='conversation' THEN l.created::text END";

/// Stands before a query over `reading`: its second parameter is `UNTIL` of the reference the thing is read through,
/// NULL where the owner asks for herself and sees all of it.
const BOUND: &str = "WITH bound(until) AS (VALUES($2::text::timestamptz))";

/// A sender's word for a thing, and up to when (`UNTIL`).
type Sent = (Uuid, Key, Option<String>);

/// A thing as who could lend it knows it: title, whether it is closed to Lumen, and its `fields`.
type Owned = (String, bool, Value);

/// Of these things those the asking account could let be read; with `until` what the title was then.
async fn owned(
    tx: &mut RequestTransaction,
    keys: &[Key],
    until: Option<&str>,
) -> Result<HashMap<Key, Owned>, ApiError> {
    let mut out = HashMap::new();
    let kinds: BTreeSet<&str> = keys.iter().map(|key| key.0.as_str()).collect();
    for kind in kinds {
        let Some(select) = reading(kind) else {
            continue;
        };
        let ids: Vec<Uuid> = keys
            .iter()
            .filter(|key| key.0 == kind)
            .map(|key| key.1)
            .collect();
        let rows: Vec<(Uuid, String, bool, SqlJson<Value>)> =
            sqlx::query_as(sqlx::AssertSqlSafe(format!(
                "{BOUND} SELECT id,title,locked,fields FROM ({select}) t WHERE id=ANY($1) AND {ACTIVE}"
            )))
            .bind(ids)
            .bind(until)
            .fetch_all(tx.connection())
            .await?;
        out.extend(
            rows.into_iter().map(|(id, title, locked, fields)| {
                ((kind.to_owned(), id), (title, locked, fields.0))
            }),
        );
    }
    Ok(out)
}

/// Of these references, each with its sender, those that still are theirs. Asked as each sender.
async fn theirs(
    tx: &mut RequestTransaction,
    wanted: &[Sent],
) -> Result<HashMap<Sent, Owned>, ApiError> {
    let mut out = HashMap::new();
    let me = tx.session.id;
    let asked: BTreeSet<_> = wanted.iter().map(|row| (row.0, &row.2)).collect();
    for (sender, until) in asked {
        let keys: Vec<Key> = wanted
            .iter()
            .filter(|row| row.0 == sender && row.2 == *until)
            .map(|row| row.1.clone())
            .collect();
        act_as(tx, sender).await?;
        let found = owned(tx, &keys, until.as_deref()).await?;
        act_as(tx, me).await?;
        out.extend(
            found
                .into_iter()
                .map(|(key, thing)| ((sender, key, until.clone()), thing)),
        );
    }
    Ok(out)
}

/// The card of a thing one reads only in the chat: what it is and how it is called. A file is shown as an attachment
/// is, which needs its type and size.
fn lent_card(key: &Key, (title, _, fields): &Owned) -> Value {
    let mut card = json!({"kind": key.0, "id": key.1, "title": title, "read": true});
    if key.0 == "file" {
        card["mime"] = fields["mime"].clone();
        card["size"] = fields["size"].clone();
    }
    card
}

/// One thing a message of this chat lets the caller read, as it is now (`reading`), and whose word that is. `None`
/// for everything that ends it or never opened it: no reference of a message they read (taken back, from before they
/// joined), not let be read, its sender gone, the thing gone or no longer theirs.
pub(crate) async fn lent(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    key: &Key,
) -> Result<Option<(Uuid, Value)>, ApiError> {
    let Some(select) = reading(&key.0) else {
        return Ok(None);
    };
    // A message carries its attached file itself; every other thing is a reference of it.
    let of = if key.0 == ATTACHMENT {
        format!(
            "SELECT m.sender_id,NULL::text FROM chat_messages m WHERE m.chat_id=$1 AND m.id=$2 AND $3::text IS NOT NULL AND (m.file->>'id')::uuid=$4 AND {GIVEN}"
        )
    } else {
        format!(
            "SELECT m.sender_id,{UNTIL} FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.id=$2 AND l.kind=$3 AND l.resource_id=$4 AND {LENT}"
        )
    };
    let found: Option<(Uuid, Option<String>)> = sqlx::query_as(sqlx::AssertSqlSafe(of))
        .bind(chat)
        .bind(message)
        .bind(&key.0)
        .bind(key.1)
        .fetch_optional(tx.connection())
        .await?;
    let Some((sender, until)) = found else {
        return Ok(None);
    };
    let me = tx.session.id;
    act_as(tx, sender).await?;
    let thing: Option<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "{BOUND} SELECT jsonb_build_object('title',title,'text',text,'updated',updated,'locked',locked,'fields',fields) FROM ({select}) t WHERE id=$1 AND {ACTIVE}"
    )))
    .bind(key.1)
    .bind(until)
    .fetch_optional(tx.connection())
    .await?;
    act_as(tx, me).await?;
    Ok(thing.map(|thing| (sender, thing.0)))
}

/// What the messages of these numbers let be read, by number: `item` (the place among its references), kind and title,
/// and whether it is closed to Lumen (`locked`).
pub(crate) async fn lent_in(
    tx: &mut RequestTransaction,
    chat: Uuid,
    numbers: &[i64],
    along: Option<Uuid>,
) -> Result<HashMap<i64, Vec<Value>>, ApiError> {
    type Row = (i64, Uuid, i16, String, Uuid, Option<String>);
    let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!(
        "SELECT m.seq,m.sender_id,l.position,l.kind,l.resource_id,{UNTIL} FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.seq=ANY($2) AND lumen_chat_all_saw($4,m.seq,l.opened) AND {LENT} UNION ALL SELECT m.seq,m.sender_id,$3::smallint,'attachment',(m.file->>'id')::uuid,NULL FROM chat_messages m WHERE m.chat_id=$1 AND m.seq=ANY($2) AND lumen_chat_all_saw($4,m.seq,(m.file->>'opened')::timestamptz) AND {GIVEN} ORDER BY 1,3"
    )))
    .bind(chat)
    .bind(numbers)
    .bind((ATTACHED - 1) as i16)
    .bind(along)
    .fetch_all(tx.connection())
    .await?;
    let wanted: Vec<Sent> = rows
        .iter()
        .map(|row| (row.1, (row.3.clone(), row.4), row.5.clone()))
        .collect();
    let found = theirs(tx, &wanted).await?;
    let mut out: HashMap<i64, Vec<Value>> = HashMap::new();
    for ((seq, _, position, kind, thing, ..), wanted) in rows.into_iter().zip(wanted) {
        if let Some((title, locked, _)) = found.get(&wanted) {
            // `things`: deleting it for good finds the title in what a run kept (`purge/receipts.rs`).
            out.entry(seq).or_default().push(
                json!({"item": position + 1, "kind": told(&kind), "title": title, "locked": locked, "things": [thing]}),
            );
        }
    }
    Ok(out)
}

/// Kinds of references whose words the search finds (`found`): a file by Drive's index, the others by what their row
/// holds. A conversation, a mail, a recording, a task of the Inbox and a tool keep their words elsewhere or are put
/// together when read, and are not searched.
const SEARCHED: [&str; 6] = [
    "file",
    "note",
    "project_task",
    "event",
    "bookmark",
    "household",
];

/// What to look for in the things messages let be read.
pub(crate) struct Inside<'a> {
    pub words: &'a str,
    pub chat: Option<Uuid>,
    pub person: Option<Uuid>,
    pub from: Option<&'a str>,
    pub to: Option<&'a str>,
    /// Only messages after this number, and before `below`.
    pub after: i64,
    /// Only these numbers (an `int8multirange`), for what is said where others read along, and that chat: of what
    /// was let be read later, only what each of them was there for.
    pub only: Option<&'a str>,
    pub along: Option<Uuid>,
    pub below: Option<i64>,
    /// For Lumen the chat its run was asked from: what is closed to it opens there only. `None` for a person.
    pub lumen: Option<Option<Uuid>>,
}

/// A message whose thing holds all the words, and of that thing `{item, kind, title}`, for a person also the passage
/// (`text`) and in a PDF its `page`.
pub(crate) struct Hit {
    pub seq: i64,
    pub chat: Uuid,
    pub sender: Uuid,
    pub created: String,
    pub found: Value,
}

/// The newest `most` messages whose files or things hold all the words. Looked into is only what a message lets the
/// caller read (`LENT`, `GIVEN`), and as its sender, whose it still has to be: what could not be opened there gives
/// no hit, so also no number and no name.
// a word nothing holds still asks about every message with a reference in the chats asked; narrow those past
// row security too once that is slow (a thousand answer in time).
pub(crate) async fn found(
    tx: &mut RequestTransaction,
    asked: &Inside<'_>,
    most: usize,
) -> Result<Vec<Hit>, ApiError> {
    type Row = (i64, Uuid, Uuid, i16, String, Uuid, Option<String>, String);
    /// Whose word it is, of which kind, and up to when.
    type Of = (Uuid, String, Option<String>);
    /// Title, the version of a file, closed to Lumen, the passage of a row.
    type Holds = (Uuid, Option<Uuid>, String, bool, Option<String>);
    let patterns = crate::search::patterns(asked.words);
    // The places that refer to something or carry a file holding the words, found past row security as
    // `lumen_chat_find` does (migration 450); what of them may be looked into is decided here, under it.
    let places: Vec<i64> = sqlx::query_scalar(
        "SELECT seq FROM lumen_chat_carrying($1,$2::text::timestamptz,$3::text::timestamptz,$4,$5,$6,$7,$8) AS carrying(seq) WHERE $9::int8multirange IS NULL OR seq<@$9::int8multirange",
    )
    .bind(asked.person)
    .bind(asked.from)
    .bind(asked.to)
    .bind(asked.chat)
    .bind(asked.after)
    .bind(asked.below)
    .bind(&patterns)
    .bind(asked.words)
    .bind(asked.only)
    .fetch_all(tx.connection())
    .await?;
    if places.is_empty() {
        return Ok(Vec::new());
    }
    let first = asked.words.split_whitespace().next().unwrap_or_default();
    let passage = crate::search::AROUND
        .replace("$1", "$4")
        .replace("{text}", "coalesce(text,'')");
    let me = tx.session.id;
    let mut hits: Vec<Hit> = Vec::new();
    // From the newest, in growing steps: a word that many things hold is answered by the first.
    let (mut left, mut step) = (places.as_slice(), 200);
    while !left.is_empty() && hits.len() < most {
        let (now, later) = left.split_at(step.min(left.len()));
        (left, step) = (later, step * 4);
        // The messages are read once, under row security, for both ways a message lets something be read.
        let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!(
            "WITH m AS MATERIALIZED (SELECT seq,id,chat_id,sender_id,file,voice,withdrawn,created,links FROM chat_messages WHERE seq=ANY($1)) SELECT m.seq,m.chat_id,m.sender_id,l.position,l.kind,l.resource_id,{UNTIL},to_jsonb(m.created)#>>'{{}}' FROM chat_links l JOIN m ON m.id=l.message_id AND m.links>0 WHERE l.kind=ANY($2) AND lumen_chat_all_saw($4,m.seq,l.opened) AND {LENT} UNION ALL SELECT m.seq,m.chat_id,m.sender_id,$3::smallint,'attachment',(m.file->>'id')::uuid,NULL,to_jsonb(m.created)#>>'{{}}' FROM m WHERE lumen_chat_all_saw($4,m.seq,(m.file->>'opened')::timestamptz) AND {GIVEN} ORDER BY 1 DESC,4"
        )))
        .bind(now)
        .bind(SEARCHED.as_slice())
        .bind((ATTACHED - 1) as i16)
        .bind(asked.along)
        .fetch_all(tx.connection())
        .await?;
        let mut groups: BTreeMap<Of, Vec<Uuid>> = BTreeMap::new();
        for row in &rows {
            groups
                .entry((row.2, row.4.clone(), row.6.clone()))
                .or_default()
                .push(row.5);
        }
        let mut holding: HashMap<(Of, Uuid), Holds> = HashMap::new();
        for (of, ids) in groups {
            act_as(tx, of.0).await?;
            let kept: Vec<Holds> = match of.1.as_str() {
                // The index holds current versions: an attached file replaced since is found by its name only. Which of
                // the sender's own files hold the words is asked past row security first (migration 450), since under
                // it every passage of every file would be checked before its words.
                "file" | ATTACHMENT => {
                    // An attached file is that version itself, a linked one the current version of its family.
                    let (key, from) = if of.1 == ATTACHMENT {
                        ("f.id", "files f WHERE f.id=ANY($1)")
                    } else {
                        (
                            "a.id",
                            "files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND f.current WHERE a.id=ANY($1) AND a.purpose='user' AND NOT a.trashed",
                        )
                    };
                    sqlx::query_as(sqlx::AssertSqlSafe(format!(
                        "WITH mine AS (SELECT {key} AS id,f.id AS version,f.name,f.revision FROM {from} AND f.purpose='user' AND NOT f.trashed AND f.data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AND {ACTIVE}), held AS (SELECT s.file_id,p.resume->'revision' FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id WHERE s.file_id=ANY(ARRAY(SELECT lumen_documents_holding(ARRAY(SELECT version FROM mine),$3))) AND p.reader=$4 AND s.search @@ plainto_tsquery('simple',$3)) SELECT id,version,name,false,NULL::text FROM mine WHERE name ILIKE ALL($2) OR (version,to_jsonb(revision)) IN (SELECT * FROM held)"
                    )))
                    .bind(&ids)
                    .bind(&patterns)
                    .bind(asked.words)
                    .bind(document_index::VERSION)
                    .fetch_all(tx.connection())
                    .await?
                }
                kind => {
                    let select = reading(kind).ok_or(NO_MESSAGE)?;
                    sqlx::query_as(sqlx::AssertSqlSafe(format!(
                        "{BOUND} SELECT id,NULL::uuid,title,locked,{passage} FROM ({select}) t WHERE id=ANY($1) AND {ACTIVE} AND concat_ws(E'\n',title,text) ILIKE ALL($3::text[] COLLATE \"pg_c_utf8\")"
                    )))
                    .bind(&ids)
                    .bind(&of.2)
                    .bind(&patterns)
                    .bind(first)
                    .fetch_all(tx.connection())
                    .await?
                }
            };
            act_as(tx, me).await?;
            holding.extend(kept.into_iter().map(|row| ((of.clone(), row.0), row)));
        }
        for (seq, chat, sender, position, kind, id, until, created) in rows {
            if hits.len() == most {
                break;
            }
            // One hit a message: the first of its things that holds the words.
            if hits.last().is_some_and(|hit| hit.seq == seq) {
                continue;
            }
            let of = (sender, kind.clone(), until);
            let Some((_, version, title, locked, around)) = holding.get(&(of, id)) else {
                continue;
            };
            if *locked && asked.lumen.is_some_and(|from| from != Some(chat)) {
                continue;
            }
            let mut thing = json!({"item": position + 1, "kind": told(&kind), "title": title});
            if asked.lumen.is_some() {
                thing["things"] = json!([id]);
            }
            if asked.lumen.is_none() {
                if let Some(version) = version {
                    // The passage as Drive shows it, asked as the sender too.
                    act_as(tx, sender).await?;
                    let passages =
                        crate::drive::matches(tx.connection(), &[*version], asked.words).await?;
                    act_as(tx, me).await?;
                    if let Some(at) = passages.first().map(|file| &file["matches"][0]) {
                        thing["text"] = at["snippet"].clone();
                        thing["page"] = at["location"]["page"].clone();
                    }
                } else {
                    thing["text"] = json!(around);
                }
            }
            hits.push(Hit {
                seq,
                chat,
                sender,
                created,
                found: thing,
            });
        }
    }
    Ok(hits)
}

/// What the caller may see of these things, as cards; one they may not see is not in the answer. `own`: the caller
/// could let it be read in a chat.
async fn cards(tx: &mut RequestTransaction, keys: &[Key]) -> Result<HashMap<Key, Value>, ApiError> {
    let own = owned(tx, keys, None).await?;
    let mine = personal(tx, keys).await?;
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
            if own.contains_key(&key) {
                card.insert("own".to_owned(), json!(true));
                // Only such a note can also be written in a chat.
                if key.0 == "note" && mine.contains(&key.1) {
                    card.insert("mine".to_owned(), json!(true));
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

/// Of these things those the caller may see; the others they cannot pass on (a reference of someone else's message,
/// forwarded, keeps only what its forwarder sees).
pub async fn visible(tx: &mut RequestTransaction, keys: Vec<Key>) -> Result<Vec<Key>, ApiError> {
    let seen = cards(tx, &keys).await?;
    Ok(keys
        .into_iter()
        .filter(|key| seen.contains_key(key))
        .collect())
}

/// Stores the references a new message carries. Those of `lend` that the sender could let be read are readable, and
/// of those the notes of their own in `write` can also be written there. Words
/// passed on keep `since` when each was first sent: a conversation is read no further than there (`UNTIL`), so that
/// what she asked for herself since stays hers.
pub(crate) async fn attach(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    keys: &[Key],
    (lend, write): (&[Key], &[Key]),
    since: &HashMap<Key, String>,
) -> Result<Vec<String>, ApiError> {
    let own = owned(tx, lend, None).await?;
    let mine = personal(tx, write).await?;
    for (position, key) in keys.iter().enumerate() {
        sqlx::query("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,position,added_by,readable,created,writable) VALUES($1,$2,'shared',$3,$4,$5,lumen_uid(),$6,coalesce($7::timestamptz,clock_timestamp()),$8)")
            .bind(chat)
            .bind(message)
            .bind(&key.0)
            .bind(key.1)
            .bind(position as i16)
            .bind(own.contains_key(key))
            .bind(since.get(key))
            .bind(key.0 == "note" && own.contains_key(key) && write.contains(key) && mine.contains(&key.1))
            .execute(tx.connection())
            .await?;
    }
    // Only names from the same grant as the files Lumen may read in the chat.
    Ok(keys
        .iter()
        .filter(|key| key.0 == "file")
        .filter_map(|key| own.get(key).map(|row| row.0.clone()))
        .collect())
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
    let numbers: Vec<i64> = wanted.iter().map(|row| row.0).collect();
    let others: Vec<(Uuid, Vec<i64>)> = sqlx::query_as("SELECT m.user_id,array_agg(r.number) FROM lumen_chat_readers($1,$2) r JOIN chat_members m ON m.chat_id=$1 AND m.user_id=r.person WHERE m.user_id<>lumen_uid() GROUP BY m.user_id,m.joined ORDER BY m.joined,m.user_id")
        .bind(chat)
        .bind(numbers)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = wanted.iter().map(|row| row.1.clone()).collect();
    let me = tx.session.id;
    for (person, reads) in others.into_iter().filter(|row| known.contains_key(&row.0)) {
        act_as(tx, person).await?;
        let theirs = cards(tx, &keys).await?;
        for (without, (seq, key)) in out.iter_mut().zip(wanted) {
            if reads.contains(seq) && !theirs.contains_key(key) {
                without.push(person);
            }
        }
    }
    act_as(tx, me).await?;
    Ok(out)
}

/// The references of every message from `from` up to `upto`, as the caller sees them; what a sender lets be read
/// they get with its title (`read`). On their own they also learn whether it is let be read (`readable`) or no longer
/// (`ended`), who does not see it (`blind`) and whether they can change that here (`share`).
pub(crate) async fn shown(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (from, upto): (i64, i64),
    known: &HashMap<Uuid, String>,
) -> Result<Vec<Value>, ApiError> {
    type Row = (
        Uuid,
        String,
        String,
        Uuid,
        i64,
        bool,
        bool,
        Uuid,
        bool,
        Option<String>,
        bool,
        bool,
        bool,
    );
    let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT l.message_id,l.how,l.kind,l.resource_id,m.seq,m.sender_id=lumen_uid(),l.added_by=lumen_uid(),m.sender_id,coalesce({LENT},false),{UNTIL},l.ended,l.writable,m.seq>lumen_chat_since(m.chat_id) FROM {BETWEEN} JOIN chat_links l ON l.message_id=m.id WHERE l.how<>'shared' OR m.withdrawn IS NULL ORDER BY m.seq,l.created,l.position")))
        .bind(chat)
        .bind(from)
        .bind(upto)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = rows.iter().map(|row| (row.2.clone(), row.3)).collect();
    let seen = cards(tx, &keys).await?;
    let sent = |at: usize| (rows[at].7, keys[at].clone(), rows[at].9.clone());
    let lent: Vec<Sent> = (0..rows.len()).filter(|&at| rows[at].8).map(sent).collect();
    let lent = theirs(tx, &lent).await?;
    let readable = |at: usize| rows[at].8.then(|| lent.get(&sent(at))).flatten();
    // Of what she wrote before she was away, nothing is let be read again (`stands!`), so nothing is offered for it.
    let own: Vec<usize> = (0..rows.len())
        .filter(|&at| {
            rows[at].5 && rows[at].12 && rows[at].1 == "shared" && seen.contains_key(&keys[at])
        })
        .collect();
    let hidden: Vec<usize> = own
        .iter()
        .copied()
        .filter(|&at| readable(at).is_none())
        .collect();
    let wanted: Vec<(i64, Key)> = hidden
        .iter()
        .map(|&at| (rows[at].4, keys[at].clone()))
        .collect();
    let without = blind(tx, chat, &wanted, known).await?;
    let mut links: Vec<Value> = rows
        .iter()
        .zip(&keys)
        .enumerate()
        .map(|(at, (row, key))| {
            let mut link = if key.0 == "vault_entry" && row.6 {
                json!({"kind":key.0,"id":key.1})
            } else {
                match (seen.get(key), readable(at)) {
                    (None, Some(thing)) => lent_card(key, thing),
                    _ => or_locked(&seen, key),
                }
            };
            link["message"] = json!(row.0);
            link["how"] = json!(row.1);
            link
        })
        .collect();
    // Said on every message of one's own, also where this session may not open the thing in its app: ending it needs
    // Chat alone.
    for at in (0..rows.len()).filter(|&at| rows[at].5 && readable(at).is_some()) {
        links[at]["readable"] = json!(true);
    }
    // Who reads the message writes this note there (`write`), its owner included: it opens in the chat for all.
    for at in (0..rows.len()).filter(|&at| rows[at].11 && readable(at).is_some()) {
        links[at]["write"] = json!(true);
    }
    // And that they ended it, which also where everyone sees the thing another way (no `blind`).
    for at in (0..rows.len()).filter(|&at| rows[at].5 && rows[at].10) {
        links[at]["ended"] = json!(true);
    }
    for (at, people) in hidden.into_iter().zip(without) {
        if people.is_empty() {
            continue;
        }
        let (kind, id) = &keys[at];
        if kind == "folder" && drive_share::changes(&tx.session) {
            let may = drive_share::grantable(tx, *id).await;
            links[at]["share"] = json!(matches!(may, Ok(Some(_))));
        } else if reading(kind).is_some() {
            links[at]["share"] = json!(links[at]["own"] == true);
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
    Ok(named(tx, messages, 1).await?.into_iter().collect())
}

/// What these messages name, of each the references in front of place `upto`, in their order, as the caller sees them:
/// the card, the card of what the sender lets be read, or nothing but that there is one. No hint who else cannot see it.
async fn named(
    tx: &mut RequestTransaction,
    messages: &[Uuid],
    upto: usize,
) -> Result<Vec<(Uuid, Value)>, ApiError> {
    type Row = (Uuid, String, Uuid, Uuid, bool, Option<String>);
    let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT l.message_id,l.kind,l.resource_id,m.sender_id,coalesce({LENT},false),{UNTIL} FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE l.message_id=ANY($1) AND l.how='shared' AND l.position<$2 ORDER BY l.message_id,l.position")))
        .bind(messages)
        .bind(upto as i16)
        .fetch_all(tx.connection())
        .await?;
    let keys: Vec<Key> = rows.iter().map(|row| (row.1.clone(), row.2)).collect();
    let seen = cards(tx, &keys).await?;
    let lent: Vec<Sent> = rows
        .iter()
        .zip(&keys)
        .filter(|(row, _)| row.4)
        .map(|(row, key)| (row.3, key.clone(), row.5.clone()))
        .collect();
    let lent = theirs(tx, &lent).await?;
    Ok(rows
        .into_iter()
        .zip(keys)
        .map(|((message, _, _, sender, open, until), key)| {
            let card = match open
                .then(|| lent.get(&(sender, key.clone(), until)))
                .flatten()
            {
                Some(thing) if !seen.contains_key(&key) => lent_card(&key, thing),
                _ => or_locked(&seen, &key),
            };
            (message, card)
        })
        .collect())
}

/// Messages of one page of "Geteiltes".
const SHARED: usize = 30;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Before {
    before: Option<i64>,
}

/// "Geteiltes" in the info of a chat: its messages that carry a file or name a thing, newest first, in pages, each with
/// what the caller may see of it. Row security keeps who joined later from what was written before; what was taken
/// back is not listed.
pub async fn shared(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    Query(page): Query<Before>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    room(&mut tx, chat).await?;
    // No lower bound here: row security keeps to what was written since the caller joined, and naming it would lead the
    // database to walk the messages of every chat (the index over `seq`) instead of this chat's.
    let found: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',m.id,'seq',m.seq,'sender',m.sender_id,'created',m.created,'file',CASE WHEN m.voice IS NULL THEN m.file-'id'-'opened' END) FROM chat_messages m WHERE m.chat_id=$1 AND m.seq<$2 AND m.withdrawn IS NULL AND (m.links>0 OR m.file IS NOT NULL AND m.voice IS NULL) ORDER BY m.seq DESC LIMIT $3")
        .bind(chat)
        .bind(page.before.unwrap_or(i64::MAX))
        .bind(SHARED as i64 + 1)
        .fetch_all(tx.connection())
        .await?;
    let more = found.len() > SHARED;
    let mut rows: Vec<Value> = found.into_iter().take(SHARED).map(|row| row.0).collect();
    let known = names(&mut tx).await?;
    // As under the messages themselves, so that the sender reads here too who does not see a reference of hers. Newest
    // first: the page reaches from the last row's `seq` to the first's.
    let seq = |row: Option<&Value>| row.and_then(|row| row["seq"].as_i64()).unwrap_or(0);
    let cards = shown(&mut tx, chat, (seq(rows.last()), seq(rows.first())), &known).await?;
    tx.commit().await?;
    for row in &mut rows {
        let links: Vec<Value> = cards
            .iter()
            .filter(|card| card["how"] == "shared" && card["message"] == row["id"])
            .map(|card| {
                let mut card = card.clone();
                if let Some(fields) = card.as_object_mut() {
                    fields.remove("how");
                    fields.remove("message");
                }
                card
            })
            .collect();
        row["links"] = json!(links);
    }
    let senders = only(rows.iter().map(|row| &row["sender"]), &known);
    Ok(Json(
        json!({"messages": rows, "more": more, "names": senders}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Search {
    #[serde(default)]
    query: String,
}

/// "Aus Lumen": what the caller can link, the newest of each kind or those whose name holds `query`.
pub async fn things(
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
    let mut ids: Vec<Uuid> = sqlx::query_scalar("SELECT f.id FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=$1")
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    // The one named, also where its file is gone: what was lent of it can still be ended.
    ids.push(id);
    Ok(ids)
}

/// "In Chat & Meet", next to a thing in its own app: where in the caller's chats it comes up, and the chats it could
/// go into. Whoever may not see the thing learns of no place.
pub async fn linked(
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
    let (visible, own, mine) = if key.0 == "vault_entry" {
        let there = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_links WHERE kind='vault_entry' AND resource_id=$1 AND added_by=lumen_uid())")
            .bind(key.1).fetch_one(tx.connection()).await?;
        (there, false, false)
    } else {
        let seen = cards(&mut tx, std::slice::from_ref(&key)).await?;
        let card = seen.get(&key);
        let is = |field: &str| card.is_some_and(|card| card[field] == true);
        (card.is_some(), is("own"), is("mine"))
    };
    if !visible {
        return Err(NOT_VISIBLE);
    }
    // Ending needs no key: that it is read somewhere is said of what is hers, also where this session cannot lend it.
    let hers = owned(&mut tx, std::slice::from_ref(&key), None)
        .await?
        .contains_key(&key);
    // A file keeps its places when it gets a new version.
    let ids = versions(&mut tx, &key.0, key.1).await?;
    // The second part are files a message carries from the sender's device, the third the chats the caller asked
    // @Lumen from in this conversation. Row security keeps the first two to the caller's chats and to what was
    // written since they joined; her runs stay hers after she left a chat, so the third asks whether she is in it.
    // the second part reads every message the caller may see; keep a column to index once chats grow large.
    // Her word stands only for what she wrote since she last joined (`stands!`).
    let places: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('chat',p.chat_id,'how',p.how,'message',p.message_id,'sender',m.sender_id,'text',left(lumen_chat_words(m),80),'created',coalesce(m.created,p.created)) || CASE WHEN p.readable AND $4 AND m.seq>lumen_chat_since(m.chat_id) THEN jsonb_build_object('readable',true) ELSE '{}'::jsonb END FROM (SELECT chat_id,message_id,how,created,readable AND added_by=lumen_uid() AS readable FROM chat_links WHERE kind=$1 AND resource_id=ANY($2) AND ($1<>'vault_entry' OR added_by=lumen_uid()) UNION ALL SELECT chat_id,id,'shared',created,false FROM chat_messages WHERE $1='file' AND file->>'id'=ANY($3) UNION ALL SELECT r.chat_id,r.message_id,'asked',r.created,false FROM chat_runs r JOIN tasks t ON t.id=r.task_id WHERE $1='conversation' AND t.conversation_id=ANY($2) AND lumen_chat_since(r.chat_id) IS NOT NULL) p LEFT JOIN chat_messages m ON m.id=p.message_id WHERE p.how<>'shared' OR m.withdrawn IS NULL ORDER BY coalesce(m.created,p.created) DESC LIMIT 50")
        .bind(&key.0)
        .bind(&ids)
        .bind(ids.iter().map(Uuid::to_string).collect::<Vec<_>>())
        .bind(hers)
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
    let mut found = json!({"places": places, "chats": chats, "names": named});
    // Only when it is so, like `read` and `readable`.
    if own {
        found["own"] = json!(true);
    }
    if mine {
        found["mine"] = json!(true);
    }
    Ok(Json(found))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Grant {
    kind: String,
    id: Uuid,
    #[serde(default)]
    write: bool,
    #[serde(default, deserialize_with = "recipients")]
    people: Option<BTreeSet<Uuid>>,
}

// Only an omitted field is an old client. A supplied value must be a list.
fn recipients<'de, D: serde::Deserializer<'de>>(
    value: D,
) -> Result<Option<BTreeSet<Uuid>>, D::Error> {
    BTreeSet::deserialize(value).map(Some)
}

/// "Zum Lesen freigeben" for a folder in one's own message: lets those read it who can read the message and not the
/// folder, as a share of Drive. "Hier lesen lassen" for a thing that is read in the chat (`reading`): no share, only
/// the sender's word for this message.
pub async fn open_up(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, thing, _slot): (_, Grant, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    if thing.kind == ATTACHMENT {
        turn(&mut tx, chat, message, true).await?;
        tx.commit().await?;
        return Ok(Json(json!({"people": []})));
    }
    let here = reading(&thing.kind).is_some();
    if !here {
        // A chat message is no way around the rights for Drive's sharing.
        drive_share::gate(&mut tx, &Method::POST).await?;
        if thing.kind != "folder" {
            return Err(invalid());
        }
        crate::chat::lock(&mut tx, &chat.to_string()).await?;
    }
    // The page names what its card shows; the message may have been sent with an earlier version of that file.
    let ids = versions(&mut tx, &thing.kind, thing.id).await?;
    let seq: i64 = sqlx::query_scalar("SELECT m.seq FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.id=$2 AND m.sender_id=lumen_uid() AND m.seq>lumen_chat_since(m.chat_id) AND m.withdrawn IS NULL AND l.how='shared' AND l.kind=$3 AND l.resource_id=ANY($4)")
        .bind(chat)
        .bind(message)
        .bind(&thing.kind)
        .bind(&ids)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NOT_VISIBLE)?;
    let key = (thing.kind, thing.id);
    if here {
        // Seen with this session's rights (a device needs the app's right), and theirs.
        let seen = cards(&mut tx, std::slice::from_ref(&key)).await?;
        match seen.get(&key) {
            None => return Err(NOT_VISIBLE),
            Some(card) if card["own"] != true => return Err(NOT_THEIRS),
            Some(card) if thing.write && card["mine"] != true => return Err(NOT_WRITABLE),
            Some(_) => {}
        }
    } else if thing.write {
        return Err(invalid());
    }
    let known = names(&mut tx).await?;
    let mut people = blind(&mut tx, chat, &[(seq, key.clone())], &known)
        .await?
        .remove(0);
    if here {
        let done = sqlx::query("UPDATE chat_links SET readable=true,ended=false,writable=writable OR $4 WHERE message_id=$1 AND how='shared' AND kind=$2 AND resource_id=ANY($3) AND (NOT readable OR $4 AND NOT writable)")
            .bind(message)
            .bind(&key.0)
            .bind(&ids)
            .bind(thing.write)
            .execute(tx.connection())
            .await?;
        if done.rows_affected() == 0 {
            people.clear();
        } else {
            tx.chat_announce(chat, None).await?;
        }
    } else if thing
        .people
        .is_some_and(|expected| expected != people.iter().copied().collect::<BTreeSet<_>>())
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Liste hat sich geändert. Bitte prüfe, wer den Ordner lesen darf.",
        ));
    } else if !people.is_empty() {
        drive_share::let_read(&mut tx, key.1, &people).await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"people": people})))
}

/// "Nicht mehr lesen lassen": ends everything the caller let be read of this thing in this chat.
pub async fn close(
    State(db): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, thing, _slot): (_, Thing, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::DELETE).await?;
    if thing.kind == ATTACHMENT {
        turn(&mut tx, chat, message, false).await?;
        tx.commit().await?;
        return Ok(Json(json!({"ok": true})));
    }
    let ids = versions(&mut tx, &thing.kind, thing.id).await?;
    let mine: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_links WHERE chat_id=$1 AND message_id=$2 AND how='shared' AND kind=$3 AND resource_id=ANY($4) AND added_by=lumen_uid())")
        .bind(chat)
        .bind(message)
        .bind(&thing.kind)
        .bind(&ids)
        .fetch_one(tx.connection())
        .await?;
    if !mine {
        return Err(NOT_VISIBLE);
    }
    if thing.kind == "note" {
        // A save under way is finished first; the next one asks again and finds it ended.
        let me = tx.session.id;
        crate::document_write::lock(&mut tx, &crate::file_upload::Owner(me, None)).await?;
    }
    // With `write` only writing ends and reading stays; without it both end.
    let done = sqlx::query(if thing.write {
        "UPDATE chat_links SET writable=false WHERE chat_id=$1 AND how='shared' AND kind=$2 AND resource_id=ANY($3) AND added_by=lumen_uid() AND writable"
    } else {
        "UPDATE chat_links SET readable=false,writable=false,ended=true WHERE chat_id=$1 AND how='shared' AND kind=$2 AND resource_id=ANY($3) AND added_by=lumen_uid() AND readable"
    })
        .bind(chat)
        .bind(&thing.kind)
        .bind(&ids)
        .execute(tx.connection())
        .await?;
    if done.rows_affected() > 0 {
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

/// The sender lets Lumen read the file their own message carries, or ends that; what people get of it stays as it is.
/// `turned` tells the open pages to take the message anew. Only a new grant sets `opened`;
/// repeating an earlier grant must not change who was there when it was given.
async fn turn(
    tx: &mut RequestTransaction,
    chat: Uuid,
    message: Uuid,
    on: bool,
) -> Result<(), ApiError> {
    let done = sqlx::query("UPDATE chat_messages SET file=file||jsonb_build_object('read',$3::boolean,'turned',true)
            || CASE WHEN $3 AND file->'read' IS DISTINCT FROM 'true'::jsonb THEN jsonb_build_object('opened',clock_timestamp()) ELSE '{}'::jsonb END
        WHERE chat_id=$1 AND id=$2 AND sender_id=lumen_uid() AND withdrawn IS NULL AND voice IS NULL AND file IS NOT NULL")
        .bind(chat)
        .bind(message)
        .bind(on)
        .execute(tx.connection())
        .await?;
    if done.rows_affected() == 0 {
        return Err(NOT_VISIBLE);
    }
    tx.chat_announce(chat, None).await?;
    Ok(())
}

/// Characters of a text one answer of the reading view carries.
const PORTION: usize = 64_000;

/// `text` from its character `from` on: at most `PORTION` characters, ending where a line ends if one does in the
/// second half; and where the rest begins.
fn portion(text: &str, from: usize) -> (&str, Option<usize>) {
    let rest = text
        .char_indices()
        .nth(from)
        .map_or("", |(at, _)| &text[at..]);
    let Some((end, _)) = rest.char_indices().nth(PORTION) else {
        return (rest, None);
    };
    let cut = rest[..end]
        .rfind('\n')
        .map(|at| at + 1)
        .filter(|at| *at > end / 2)
        .unwrap_or(end);
    (&rest[..cut], Some(from + rest[..cut].chars().count()))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Part {
    #[serde(default)]
    from: usize,
}

/// The reading view: one thing a message lets the caller read, in portions.
pub async fn read(
    State(db): State<Database>,
    Path((chat, message, kind, id)): Path<(Uuid, Uuid, String, Uuid)>,
    Query(part): Query<Part>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::GET).await?;
    room(&mut tx, chat).await?;
    // A person is served their attachment as it is; only Lumen reads its words.
    if kind == ATTACHMENT {
        return Err(NO_MESSAGE);
    }
    let key = (kind, id);
    let (sender, mut thing) = lent(&mut tx, chat, message, &key)
        .await?
        .ok_or(NO_MESSAGE)?;
    tx.commit().await?;
    // A person is served a file as it is (`file`); only Lumen reads its words.
    if thing["text"].is_null() && key.0 != "file" {
        let found = words(&db, sender, &key, 0)
            .await
            .map_err(|error| unread(error, NO_MESSAGE))?;
        // Asked again: what was ended while the words were fetched stays unread.
        let mut tx = begin(&db, &headers, Method::GET).await?;
        room(&mut tx, chat).await?;
        (_, thing) = lent(&mut tx, chat, message, &key)
            .await?
            .ok_or(NO_MESSAGE)?;
        tx.commit().await?;
        fill(&mut thing, found);
    }
    let (text, next) = portion(thing["text"].as_str().unwrap_or_default(), part.from);
    Ok(Json(
        json!({"kind": key.0, "id": key.1, "title": thing["title"], "fields": thing["fields"], "text": text,
        "updated": thing["updated"], "next": next}),
    ))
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
pub async fn bind(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot): (_, Binding, _) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::PUT).await?;
    managed(&mut tx, chat).await?;
    if let Some(id) = value.id {
        let kind = "project".to_owned();
        chosen(
            &mut tx,
            vec![Thing {
                kind,
                id,
                read: false,
                write: false,
            }],
        )
        .await?;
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
pub async fn made(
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
