//! Chat & Meet: writing a note together (migration 459). The sender of a message may let its note be written there
//! (`chat_links.writable`): who reads that message then changes the note's text, with the sender's right, asked anew
//! at every read and save (`chat_links::writing`). Only the text: title, tags, collection, Lumen access, deleting and
//! earlier versions stay the sender's. A save goes the way of every note edit (`document_write::edit_in`, so
//! `note_merge`), and what someone else wrote is foreign to its owner and everyone else (`outflow`).
//!
//! Lumen, asked in that chat, reads and proposes a change with the asking person's right: the same judgement as for
//! reading there, the card waits for that person, and allowing it saves this way too. No rule of the owner's
//! collections applies, and nothing is applied by itself.
//!
//! An open view learns of a new state and of who else has the note open from one stream. It asks once a second
//! whether its person may still write, so an end reaches it at once; a save made here wakes it sooner. Nothing is
//! stored for it.
// one process (the chart runs one replica) and one query per second and open view; carry the wake-up over
// a PostgreSQL notification, as `events.rs` does, once there are replicas or many views.

use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    chat::{asked_here, begin, names, room},
    chat_links,
    document_write::{self, Write},
    file_upload::Owner,
    infrastructure_shares::act_as,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{
        IntoResponse, Response,
        sse::{Event, KeepAlive, Sse},
    },
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    convert::Infallible,
    sync::{
        Mutex, OnceLock,
        atomic::{AtomicU64, Ordering},
    },
    time::Duration,
};
use tokio::sync::broadcast;
use uuid::Uuid;

/// How often a view asks for the state and its right.
const TICK: Duration = Duration::from_secs(1);
/// How far back it is looked for who wrote a line last: so many turns of a writer, and so much of their text.
const LOOK_BACK: i64 = 30;
const LOOK_BYTES: i64 = 2 * 1024 * 1024;
/// Of each turn of one writer the last version (notes save themselves every few seconds), newest first.
const TURNS: &str = "SELECT writer,by_lumen,body FROM (SELECT writer,by_lumen,body,revision,sum(octet_length(body)) OVER (ORDER BY revision DESC) AS size FROM (SELECT writer,by_lumen,body,revision,lag(ROW(writer,by_lumen)::text) OVER (ORDER BY revision DESC) AS newer FROM (SELECT writer,by_lumen,body,revision FROM note_versions WHERE document_id=$1 ORDER BY revision DESC LIMIT 2000) recent) marked WHERE newer IS DISTINCT FROM ROW(writer,by_lumen)::text) turns WHERE size<=$3 ORDER BY revision DESC LIMIT $2";
/// As the edit of one's own note reads it.
const MOST: usize = 4 * 1024 * 1024;
const ENDED: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Hier kannst du diese Notiz nicht mehr mitschreiben.",
);
const TEXT_ONLY: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Hier änderst du nur den Text der Notiz.",
);
/// Who only the chat lets change a note is told the same where Lumen asks.
pub(crate) const NOT_HERS: ApiError = TEXT_ONLY;
pub(crate) const NOT_OPEN: ApiError =
    ApiError(StatusCode::NOT_FOUND, "Notiz nicht für Lumen freigegeben.");

type At = Path<(Uuid, Uuid, Uuid)>;

/// Who has the note open now (by view), and the wake-up of those views.
struct Open {
    views: HashMap<u64, Uuid>,
    wake: broadcast::Sender<()>,
}

fn open() -> &'static Mutex<HashMap<Uuid, Open>> {
    static OPEN: OnceLock<Mutex<HashMap<Uuid, Open>>> = OnceLock::new();
    OPEN.get_or_init(Default::default)
}

struct View {
    note: Uuid,
    number: u64,
    woken: broadcast::Receiver<()>,
}

impl View {
    fn new(note: Uuid, person: Uuid) -> Self {
        static NUMBER: AtomicU64 = AtomicU64::new(0);
        let number = NUMBER.fetch_add(1, Ordering::Relaxed);
        let mut all = open().lock().expect("note views");
        let entry = all.entry(note).or_insert_with(|| Open {
            views: HashMap::new(),
            wake: broadcast::channel(4).0,
        });
        entry.views.insert(number, person);
        let woken = entry.wake.subscribe();
        // The others see at once who came.
        let _ = entry.wake.send(());
        Self {
            note,
            number,
            woken,
        }
    }

    /// The other people who have it open.
    fn others(&self, me: Uuid) -> BTreeSet<Uuid> {
        open()
            .lock()
            .expect("note views")
            .get(&self.note)
            .map(|entry| entry.views.values().copied().filter(|p| *p != me).collect())
            .unwrap_or_default()
    }
}

impl Drop for View {
    fn drop(&mut self) {
        let mut all = open().lock().expect("note views");
        if let Some(entry) = all.get_mut(&self.note) {
            entry.views.remove(&self.number);
            let _ = entry.wake.send(());
            if entry.views.is_empty() {
                all.remove(&self.note);
            }
        }
    }
}

fn wake(note: Uuid) {
    if let Some(entry) = open().lock().expect("note views").get(&note) {
        let _ = entry.wake.send(());
    }
}

/// The caller, in the chat, and whose note they may write here.
async fn writer(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
    (chat, message, note): (Uuid, Uuid, Uuid),
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let mut tx = begin(db, headers, method).await?;
    room(&mut tx, chat).await?;
    let sender = chat_links::writing(&mut tx, chat, message, note)
        .await?
        .ok_or(ENDED)?;
    Ok((tx, sender))
}

/// A version of a note: who wrote it, whether Lumen did for them, and its text.
type Version = (Option<Uuid>, bool, String);

/// Of the lines of `body` those somebody else than `me` wrote last, or Lumen for anyone, going by the versions,
/// newest first.
fn marks(versions: &[Version], body: &str, me: Uuid) -> Vec<(String, Uuid, bool)> {
    let here: HashSet<&str> = body.lines().map(str::trim).collect();
    let mut seen = HashSet::new();
    let mut found = Vec::new();
    for pair in versions.windows(2) {
        let (writer, lumen, newer) = &pair[0];
        let older: HashSet<&str> = pair[1].2.lines().map(str::trim).collect();
        for line in newer.lines().map(str::trim) {
            if !line.is_empty()
                && !older.contains(line)
                && here.contains(line)
                && seen.insert(line)
                && let Some(writer) = writer.filter(|writer| *lumen || *writer != me)
            {
                found.push((line.to_owned(), writer, *lumen));
            }
        }
    }
    found
}

/// The note as who writes it in the chat sees it: title, text, revision and who wrote its lines last. Read as the
/// sender; leaves the transaction acting as the caller.
async fn state(
    tx: &mut RequestTransaction,
    (sender, me): (Uuid, Uuid),
    note: Uuid,
) -> Result<Value, ApiError> {
    act_as(tx, sender).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'updated',updated) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted")
        .bind(note)
        .fetch_optional(tx.connection())
        .await?;
    let versions: Vec<Version> = sqlx::query_as(TURNS)
        .bind(note)
        .bind(LOOK_BACK)
        .bind(LOOK_BYTES)
        .fetch_all(tx.connection())
        .await?;
    act_as(tx, me).await?;
    let mut row = row.ok_or(ENDED)?.0;
    let known = names(tx).await?;
    let found = marks(&versions, row["body"].as_str().unwrap_or(""), me);
    row["marks"] = found
        .into_iter()
        .filter_map(|(line, by, lumen)| {
            let mut mark = json!({"line": line, "by": known.get(&by)?});
            if lumen {
                mark["lumen"] = json!(true);
            }
            Some(mark)
        })
        .collect();
    Ok(row)
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(at): At,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, sender) = writer(&db, &headers, Method::GET, at).await?;
    let me = tx.session.id;
    let found = state(&mut tx, (sender, me), at.2).await?;
    tx.commit().await?;
    Ok(Json(found))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Typed {
    revision: i64,
    body: String,
    /// The text she typed on.
    base: Base,
    operation_id: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Base {
    body: String,
}

/// The header of a note's text: its tags and other facts, which stay the owner's.
fn header(text: &str) -> &str {
    &text[..crate::note_tags::front(text).map_or(0, |front| front.end)]
}

pub(crate) async fn write(
    State(db): State<Database>,
    Path(at): At,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Who may not write is told before the text is read.
    let (tx, _) = writer(&db, request.headers(), Method::PATCH, at).await?;
    tx.commit().await?;
    let (headers, value, _slot) = crate::notes::body(request, MOST).await?;
    let typed: Typed = serde_json::from_value(value).map_err(|_| invalid())?;
    let (mut tx, _) = writer(&db, &headers, Method::PATCH, at).await?;
    let change = Change {
        revision: typed.revision,
        base: &typed.base.body,
        body: &typed.body,
        operation: typed.operation_id,
        lumen: false,
    };
    let sender = save(&mut tx, at, change).await?;
    let me = tx.session.id;
    let found = state(&mut tx, (sender, me), at.2).await?;
    tx.commit().await?;
    wake(at.2);
    Ok(Json(found))
}

/// One change of the text a chat lets be written, by hand or allowed to Lumen.
struct Change<'a> {
    revision: i64,
    /// The text it was made on.
    base: &'a str,
    body: &'a str,
    operation: Uuid,
    /// Whether Lumen wrote it for the person, and not their own hand.
    lumen: bool,
}

/// Puts `change` into the note, the way of every note edit, as the sender and by the caller. Who may is asked here,
/// behind the owner's lock. Answers whose note it is; the transaction goes on as the caller.
async fn save(
    tx: &mut RequestTransaction,
    (chat, message, note): (Uuid, Uuid, Uuid),
    change: Change<'_>,
) -> Result<Uuid, ApiError> {
    let sender = chat_links::writing(tx, chat, message, note)
        .await?
        .ok_or(ENDED)?;
    let me = tx.session.id;
    let owner = Owner(sender, None);
    act_as(tx, sender).await?;
    document_write::lock(tx, &owner).await?;
    act_as(tx, me).await?;
    // Asked again behind that lock, which the end of writing takes too (`chat_links::close`).
    if chat_links::writing(tx, chat, message, note).await? != Some(sender) {
        return Err(ENDED);
    }
    act_as(tx, sender).await?;
    let before: String =
        sqlx::query_scalar("SELECT body FROM documents WHERE id=$1 AND NOT deleted")
            .bind(note)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ENDED)?;
    if me != sender {
        crate::outflow::stamp_foreign(tx.connection(), true).await?;
    }
    // The title is not the writer's to change: said the same on both sides, the merge keeps the current one.
    let edit = Write::parse(
        json!({"revision": change.revision, "title": "-", "body": change.body,
            "base": {"title": "-", "body": change.base}, "operation_id": change.operation}),
        false,
    )?
    .by(me, change.lumen);
    let after = document_write::edit_in(tx, note, &owner, &edit, false).await?;
    if header(after["body"].as_str().unwrap_or("")) != header(&before) {
        return Err(TEXT_ONLY);
    }
    act_as(tx, me).await?;
    Ok(sender)
}

/// The message of the chat this run was asked in that lets its person write `note`.
struct InRun {
    sender: Uuid,
    chat: Uuid,
    message: Uuid,
    number: i64,
    item: i64,
}

async fn in_run(
    tx: &mut RequestTransaction,
    task: Uuid,
    note: Uuid,
) -> Result<Option<InRun>, ApiError> {
    let rows: Vec<(Uuid, Uuid, i64, i64)> = sqlx::query_as(concat!(
        "SELECT m.chat_id,m.id,m.seq,l.position::bigint+1 FROM chat_runs r JOIN chat_messages m ON m.chat_id=r.chat_id JOIN chat_links l ON l.message_id=m.id WHERE r.task_id=lumen_root($1) AND r.user_id=lumen_uid() AND l.how='shared' AND l.kind='note' AND l.resource_id=$2 AND l.writable AND ",
        asked_here!("r.task_id", "r.chat_id"),
        " ORDER BY m.seq DESC LIMIT 20"
    ))
        .bind(task)
        .bind(note)
        .fetch_all(tx.connection())
        .await?;
    for (chat, message, number, item) in rows {
        // Read there as `lumen_chat_read` would (who else reads the answer counts), and written as by hand.
        match crate::chat_tool::lent_item(tx, Some(task), chat, number, item).await {
            Ok(_) => {}
            Err(error) if error.0.is_client_error() => continue,
            Err(error) => return Err(error),
        }
        if let Some(sender) = chat_links::writing(tx, chat, message, note).await? {
            return Ok(Some(InRun {
                sender,
                chat,
                message,
                number,
                item,
            }));
        }
    }
    Ok(None)
}

/// Whether `task` can change `note` through its chat.
pub(crate) async fn writable_in_run(
    tx: &mut RequestTransaction,
    task: Uuid,
    note: Uuid,
) -> Result<bool, ApiError> {
    Ok(in_run(tx, task, note).await?.is_some())
}

/// The note as this run may change it through its chat: what `lumen_notes_read` answers then, with the place in the
/// chat as its source (`chat_tool::lent_source`).
pub(crate) async fn read_in_run(
    call: &mut ToolCall,
    note: Uuid,
) -> Result<Option<Value>, ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(None);
    };
    let tx = &mut call.request;
    let Some(here) = in_run(tx, task, note).await? else {
        return Ok(None);
    };
    let me = tx.session.id;
    act_as(tx, here.sender).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'holds_foreign',$2 OR lumen_document_foreign(d)) FROM documents d WHERE id=$1 AND kind='note' AND NOT deleted")
        .bind(note)
        .bind(here.sender != me)
        .fetch_optional(tx.connection())
        .await?;
    act_as(tx, me).await?;
    Ok(row.map(|row| {
        let mut row = row.0;
        row["chat"] = json!(here.chat);
        row["message"] = json!(here.message);
        row["number"] = json!(here.number);
        row["item"] = json!(here.item);
        row
    }))
}

/// Whether others read what this run answers: then her own rights open no note to it, only the chat does.
pub(crate) async fn others_read(call: &mut ToolCall) -> Result<bool, ApiError> {
    Ok(match call.task_id() {
        Some(task) => crate::project_chat::readers(&mut call.request, task)
            .await?
            .others(),
        None => false,
    })
}

/// The note where the chat's way is the one there is: her own rights do not open it to Lumen, or others read the
/// answer. In the second case a note the chat does not let her write is refused.
pub(crate) async fn only_in_run(
    call: &mut ToolCall,
    note: Uuid,
) -> Result<Option<Value>, ApiError> {
    if others_read(call).await? {
        return read_in_run(call, note).await?.ok_or(NOT_OPEN).map(Some);
    }
    let open: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted)")
        .bind(note)
        .fetch_one(call.request.connection())
        .await?;
    if open {
        return Ok(None);
    }
    read_in_run(call, note).await
}

/// A change Lumen proposes to a note only the chat lets it write (`note` as `read_in_run` answered it): a card for
/// the asking person, never applied by itself.
pub(crate) async fn propose(
    call: &mut ToolCall,
    note: &Value,
    body: String,
    reason: &str,
) -> Result<Value, ApiError> {
    let before = note["body"].as_str().unwrap_or("");
    if header(&body) != header(before) {
        return Err(TEXT_ONLY);
    }
    if body.chars().count() > 200_000 || body.contains('\0') || reason.chars().count() > 2000 {
        return Err(invalid());
    }
    let task = call.task_id().ok_or_else(invalid)?;
    let tx = &mut call.request;
    let task_row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(task)
            .fetch_one(tx.connection())
            .await?;
    let destination = crate::photo_publish::owner(&task_row.0)?;
    let me = tx.session.id;
    // The card shows the note's text, which only she may have been let to see.
    if destination.sql() != Owner(me, None).sql() {
        return Err(ENDED);
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{task}"))
        .execute(tx.connection())
        .await?;
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM proposals WHERE task_id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Änderungsvorschläge pro Auftrag.",
        ));
    }
    let id = Uuid::new_v4();
    let shown = json!({"title": note["title"], "body": before, "revision": note["revision"], "kind": "note",
        "chat": {"chat": note["chat"], "message": note["message"], "note": note["id"]},
        "review": {"reason": reason, "manual": true, "targets": [], "audience_expanded": false}});
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,memory_meta,operation) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,'{}','remember') RETURNING to_jsonb(proposals)")
        .bind(id)
        .bind(task)
        .bind(destination.sql())
        .bind(me)
        .bind(note["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()).ok_or_else(invalid)?)
        .bind(note["revision"].as_i64().ok_or_else(invalid)?)
        .bind(note["title"].as_str().unwrap_or(""))
        .bind(&body)
        .bind(SqlJson(shown))
        .fetch_one(tx.connection())
        .await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(destination.key())
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        tx,
        &destination,
        "proposal.created",
        json!({"id": id, "task_id": task}),
    )
    .await?;
    let mut answer = crate::file_read::public(row.0);
    answer["holds_foreign"] = json!(true);
    for place in ["chat", "number", "item"] {
        answer[place] = note[place].clone();
    }
    Ok(answer)
}

/// Whether a proposal, by its `before`, may be shown: such a card holds the note's text and goes with the right to write
/// it there. Any other proposal may.
pub(crate) async fn card_open(
    tx: &mut RequestTransaction,
    before: &Value,
) -> Result<bool, ApiError> {
    let Some(at) = before.get("chat") else {
        return Ok(true);
    };
    let id = |name: &str| {
        at[name]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)
    };
    let (chat, message, note) = (id("chat")?, id("message")?, id("note")?);
    Ok(chat_links::writing(tx, chat, message, note)
        .await?
        .is_some())
}

/// Her decision on such a card (`proposal_decision::apply`): allowing asks the right again and saves as by hand.
pub(crate) async fn decide(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
    id: Uuid,
    allow: bool,
    automatic: bool,
    visible: &Value,
) -> Result<Value, ApiError> {
    let owner = crate::photo_publish::owner(visible)?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(e, "Keine Schreibberechtigung für diesen Bereich.")
        })?;
    crate::proposal_decision::authorize(db, tx, task, visible, true, false).await?;
    let saved: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('valid',expires>clock_timestamp()) FROM proposals p WHERE id=$1 AND task_id=$2 FOR UPDATE")
        .bind(id)
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    let saved = saved.0;
    if saved["state"] != "pending" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag ist bereits abgeschlossen.",
        ));
    }
    if !allow {
        sqlx::query("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','revoked','at',now())),state='revoked' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(tx, &owner, "proposal.revoked", json!({"id": id})).await?;
        return Ok(json!({"ok": true}));
    }
    if saved["valid"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag ist abgelaufen oder bereits abgeschlossen.",
        ));
    }
    // Never without her, whatever the run may do by itself elsewhere.
    if automatic {
        return Ok(Value::Null);
    }
    let uuid = |value: &Value| {
        value
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)
    };
    let at = (
        uuid(&saved["before"]["chat"]["chat"])?,
        uuid(&saved["before"]["chat"]["message"])?,
        uuid(&saved["document_id"])?,
    );
    let change = Change {
        revision: saved["document_revision"].as_i64().ok_or_else(invalid)?,
        base: saved["before"]["body"].as_str().ok_or_else(invalid)?,
        body: saved["body"].as_str().ok_or_else(invalid)?,
        operation: id,
        lumen: true,
    };
    save(tx, at, change).await?;
    sqlx::query("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','applied','at',now())),state='applied',applied_by=$1 WHERE id=$2")
        .bind(tx.session.id)
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(json!({"ok": true}))
}

struct Watch {
    db: Database,
    headers: HeaderMap,
    at: (Uuid, Uuid, Uuid),
    me: Uuid,
    view: View,
    /// Revision and the others as last told; nothing before the first.
    told: Option<(i64, BTreeSet<Uuid>)>,
    done: bool,
}

/// What a view is told next, and `None` when nothing changed. An error of the request ends the view.
async fn look(s: &mut Watch) -> Result<Option<Value>, ApiError> {
    let others = s.view.others(s.me);
    let (mut tx, sender) = writer(&s.db, &s.headers, Method::GET, s.at).await?;
    act_as(&mut tx, sender).await?;
    let revision: i64 =
        sqlx::query_scalar("SELECT revision::bigint FROM documents WHERE id=$1 AND NOT deleted")
            .bind(s.at.2)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ENDED)?;
    act_as(&mut tx, s.me).await?;
    let now = (revision, others);
    if s.told.as_ref() == Some(&now) {
        return Ok(None);
    }
    let known = names(&mut tx).await?;
    tx.commit().await?;
    let here: Vec<&String> = now.1.iter().filter_map(|p| known.get(p)).collect();
    let said = json!({"revision": revision, "here": here});
    s.told = Some(now);
    Ok(Some(said))
}

pub(crate) async fn live(
    State(db): State<Database>,
    Path(at): At,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let (tx, _) = writer(&db, &headers, Method::GET, at).await?;
    let me = tx.session.id;
    tx.commit().await?;
    let state = Watch {
        db,
        headers,
        at,
        me,
        view: View::new(at.2, me),
        told: None,
        done: false,
    };
    let stream = futures_util::stream::unfold(state, |mut s| async move {
        if s.done {
            return None;
        }
        loop {
            if s.told.is_some() {
                // A closed or overrun wake-up only means: look now.
                let _ = tokio::time::timeout(TICK, s.view.woken.recv()).await;
            }
            match look(&mut s).await {
                Ok(None) => {}
                Ok(Some(said)) => {
                    let event = Event::default().event("state").data(said.to_string());
                    return Some((Ok::<_, Infallible>(event), s));
                }
                // Signed out, or the right is gone: said as the end.
                Err(error) if matches!(error.0.as_u16(), 401 | 403 | 404) => {
                    s.done = true;
                    return Some((Ok(Event::default().event("ended").data("{}")), s));
                }
                // A failing backend closes the stream; the page opens it again.
                Err(_) => return None,
            }
        }
    });
    let mut response = Sse::new(stream)
        .keep_alive(KeepAlive::default())
        .into_response();
    response
        .headers_mut()
        .insert("X-Accel-Buffering", "no".parse().expect("static header"));
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_carry_who_wrote_them_last() {
        let (me, anna, ben) = (Uuid::from_u128(1), Uuid::from_u128(2), Uuid::from_u128(3));
        let versions = [
            (
                Some(me),
                true,
                "- Milch\n- Eier\n- Brot\n- Salz\n- Reis".to_owned(),
            ),
            (
                Some(me),
                false,
                "- Milch\n- Eier\n- Brot\n- Salz".to_owned(),
            ),
            (Some(ben), false, "- Milch\n- Eier\n- Brot".to_owned()),
            (Some(anna), false, "- Milch\n- Eier".to_owned()),
            (None, false, "- Milch".to_owned()),
        ];
        let found = marks(&versions, "- Milch\n- Eier\n- Brot\n- Salz\n- Reis", me);
        // Her own typing carries no name, what Lumen wrote for her does.
        assert_eq!(
            found,
            vec![
                ("- Reis".to_owned(), me, true),
                ("- Brot".to_owned(), ben, false),
                ("- Eier".to_owned(), anna, false)
            ]
        );
        // A line that is gone is marked no more.
        assert!(marks(&versions, "- Milch", me).is_empty());
    }
}
