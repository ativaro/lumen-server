//! The way to the person's own computer. Nothing listens there: the paired desktop asks
//! (`/bridge/programs/poll`), says what it offers and takes one request at a time; each answer comes
//! back once (`/bridge/programs/reply`). It offers the MCP programs the person entered on it, connected
//! like any other MCP service (the relay `mcp_transport` asks them), and, while its person lets Lumen use
//! this computer, the commands of the `lumen_computer_*` tools (`own_computer` asks). While she lets Lumen
//! use the model of this computer, it also takes model requests (`own_model` asks) and answers each in
//! parts; only her own key of the desktop offers, takes and answers those, since a program that holds the
//! device token alone could pose as her model and steer her runs. The mailbox lives
//! in the memory of the one API process: nothing is stored, a request is handed out once and never
//! repeated. The desktop's side of this: Lumen Desktop, `native/service/README.md`.
//! one API process (as the chart and Compose run it); several would need a shared mailbox.

use crate::{
    access::{Database, RequestTransaction, Scope, paired_hash},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use base64::Engine as _;
use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, VecDeque},
    sync::{
        Arc, LazyLock, Mutex, MutexGuard,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tokio::{
    sync::{Notify, mpsc, oneshot},
    time::Instant,
};
use uuid::Uuid;

/// The kind of a saved connection to such a program. A release without programs does not know it and
/// offers it to no run, instead of failing every run of the person on a connection without an address.
pub(crate) const KIND: &str = "desktop_mcp";
/// A desktop asks again at once; after a longer silence it is not there.
const SEEN: Duration = Duration::from_secs(60);
/// How long a question stays open while nothing waits (the desktop gives up after 40 seconds).
pub(crate) const HOLD: Duration = Duration::from_secs(25);
/// The most programs one desktop offers.
const PROGRAMS: usize = 16;
/// While it answers a model request a desktop says a word at least every five seconds: this long without one and it
/// is not there.
pub(crate) const GONE: Duration = Duration::from_secs(15);
/// The most one part of a model's answer carries, before its base64.
const PART: usize = 512 * 1024;
/// How long her key, once looked up, passes for the parts of an answer that follow.
const LOOKED_UP: Duration = Duration::from_secs(5);
/// When this server started: until a desktop can have asked again, hearing nothing of it says nothing.
static STARTED: LazyLock<Instant> = LazyLock::new(Instant::now);
const UNEXPECTED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Antwort wird nicht mehr erwartet.",
);
const ABSENT: &str = "Der Rechner mit diesem Programm ist gerade nicht verbunden, oder das Programm ist dort nicht mehr eingetragen. Nichts wurde gesendet.";
const UNCLEAR: &str = "Die Antwort vom Rechner fehlt. Der Ausgang ist unklar.";
const NOT_A_DESKTOP: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nur ein verbundener Desktop bietet Programme an.",
);

/// One program as its desktop names it.
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Offer {
    id: String,
    name: String,
}
impl Offer {
    fn valid(&self) -> bool {
        self.id.len() == 32
            && self
                .id
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
            && (1..=64).contains(&self.name.chars().count())
            && !self.name.chars().any(char::is_control)
    }
}

#[derive(Default)]
struct Desk {
    /// The whole list of the last question, and when it was last open.
    offers: Vec<Offer>,
    asked: Option<Instant>,
    /// Requests the desktop has not taken yet, and who waits for which answer.
    queue: VecDeque<Value>,
    waiting: HashMap<String, oneshot::Sender<Value>>,
    arrived: Arc<Notify>,
    /// The last question said that its person lets Lumen use this computer.
    computer: bool,
    /// What it then listed as still running, and when that question arrived.
    listed: Option<(Timestamp, Vec<Uuid>)>,
    /// A task of this person was cancelled: the open question is answered now, so that it hears of it.
    recheck: bool,
    /// When a question last offered the model of this computer (`model: true`); `model: false` takes that back.
    model: Option<Instant>,
    /// Whether a question since the start said anything about the model.
    told: bool,
    /// The model requests whose answer is still under way, by their id.
    answers: HashMap<String, Answer>,
    /// The hash of her key of this desktop as last looked up, and when.
    key: Option<(String, Instant)>,
    /// A poll must RETURN after the request, then a new authenticated poll must start.
    /// A cached 'computer' flag or an already in-flight poll cannot confirm anything.
    confirmations: Vec<(Option<Instant>, oneshot::Sender<bool>)>,
}
impl Desk {
    fn refresh(&mut self) -> oneshot::Receiver<bool> {
        let (tx, rx) = oneshot::channel();
        self.confirmations.retain(|(_, tx)| !tx.is_closed());
        self.confirmations.push((None, tx));
        self.arrived.notify_one();
        rx
    }
    fn returned(&mut self) {
        let now = Instant::now();
        for (at, _) in &mut self.confirmations {
            at.get_or_insert(now);
        }
    }
    fn received(&mut self, started: Instant, enabled: bool) {
        let pending = std::mem::take(&mut self.confirmations);
        for (at, tx) in pending {
            if !enabled || at.is_some_and(|t| t < started) {
                let _ = tx.send(enabled);
            } else if !tx.is_closed() {
                self.confirmations.push((at, tx));
            }
        }
    }
    fn asking(&self) -> bool {
        self.asked.is_some_and(|at| at.elapsed() < SEEN)
    }
    fn offer(&self, id: &str) -> Option<&Offer> {
        self.offers.iter().find(|offer| offer.id == id)
    }
    fn offering(&self) -> bool {
        self.model.is_some_and(|at| at.elapsed() < SEEN)
    }
    /// Ends every model request: whoever waits for one hears that nothing more comes.
    fn end_answers(&mut self) {
        self.answers.clear();
        self.queue.retain(|r| r.get("model").is_none());
    }
}

/// One model request and who waits for its answer.
struct Answer {
    /// The number the next part has to carry.
    next: u32,
    /// Whether a part has named the status.
    began: bool,
    to: mpsc::Sender<Word>,
}

/// What the computer says back to a model request, in order. The channel closes where nothing more can come: she
/// switched it off, the server stops.
pub(crate) enum Word {
    /// It took the request.
    Taken,
    Said(Said),
    /// The computer is no longer hers.
    Revoked,
}

/// One part of an answer, checked. An empty one says only that the computer is still there.
pub(crate) struct Said {
    pub head: Option<Head>,
    pub data: Bytes,
    pub end: bool,
    pub trouble: Option<Trouble>,
}
pub(crate) struct Head {
    pub status: u16,
    pub kind: Option<String>,
    pub retry_after: Option<u32>,
}
/// What keeps the desktop itself from answering.
#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Trouble {
    Off,
    Unreachable,
    Broken,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Part {
    n: u32,
    status: Option<u16>,
    #[serde(rename = "type")]
    kind: Option<String>,
    retry_after: Option<u32>,
    data: Option<String>,
    end: Option<bool>,
    error: Option<Trouble>,
}
impl Part {
    /// This part as agreed: the status once, with or before the first data, and an error on its own. `began`: whether
    /// an earlier part has named the status.
    fn said(self, began: bool) -> Option<Said> {
        let alone = self.status.is_none()
            && self.kind.is_none()
            && self.retry_after.is_none()
            && self.data.is_none()
            && self.end.is_none();
        if self.error.is_some() && !alone
            || self
                .status
                .is_some_and(|status| began || !(100..600).contains(&status))
            || self.status.is_none() && self.retry_after.is_some()
            || self
                .kind
                .as_ref()
                .is_some_and(|kind| kind.chars().count() > 200)
            || self.end == Some(false)
        {
            return None;
        }
        let data = match &self.data {
            Some(data) => base64::engine::general_purpose::STANDARD
                .decode(data)
                .ok()
                .filter(|data| data.len() <= PART)?,
            None => Vec::new(),
        };
        let end = self.end.is_some();
        if !began && self.status.is_none() && (end || !data.is_empty()) {
            return None;
        }
        Some(Said {
            head: self.status.map(|status| Head {
                status,
                kind: self.kind,
                retry_after: self.retry_after,
            }),
            data: data.into(),
            end,
            trouble: self.error,
        })
    }
}

/// (person, device)
type Key = (Uuid, Uuid);
static DESKS: LazyLock<Mutex<HashMap<Key, Desk>>> = LazyLock::new(Mutex::default);
static CLOSING: AtomicBool = AtomicBool::new(false);

fn desks() -> MutexGuard<'static, HashMap<Key, Desk>> {
    DESKS.lock().unwrap_or_else(|e| e.into_inner())
}

/// The server starts.
pub(crate) fn started() {
    LazyLock::force(&STARTED);
}

/// The server stops: open questions and model requests are answered now, so that it can.
pub fn close() {
    CLOSING.store(true, Ordering::SeqCst);
    for desk in desks().values_mut() {
        desk.end_answers();
        desk.arrived.notify_waiters();
    }
}

/// A JSON-RPC error: `-32600` says that nothing was sent, `-32000` that the outcome is unclear.
fn failure(id: &Value, code: i64, text: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": text}})
}

/// The program a connection reaches: one entry on one paired desktop of one person.
#[derive(Clone)]
pub(crate) struct Program {
    user: Uuid,
    pub device: Uuid,
    id: String,
}

/// A task of this person was cancelled. The computers she lets Lumen use ask again at once and learn
/// which of their commands that ends (`cancelled_of`).
pub(crate) fn recheck(user: Uuid) {
    for ((owner, _), desk) in desks().iter_mut() {
        if *owner == user && desk.computer {
            desk.recheck = true;
            desk.arrived.notify_waiters();
        }
    }
}

/// Ask the existing desktop pollers to read their local switches again, concurrently.
/// `Some(false)`: a computer says that its person does not let Lumen use it. `None`: no answer (not
/// connected, too late, the server stops), so nothing may be passed on now, but nothing was refused.
pub(crate) async fn confirm(user: Uuid, devices: &[Uuid]) -> Option<bool> {
    if devices.is_empty() || CLOSING.load(Ordering::SeqCst) {
        return None;
    }
    let replies = {
        let mut all = desks();
        let mut replies = Vec::new();
        let mut absent = false;
        for device in devices {
            match all.get_mut(&(user, *device)).filter(|d| d.asking()) {
                Some(desk) if desk.computer => replies.push(desk.refresh()),
                Some(_) => return Some(false),
                None => absent = true,
            }
        }
        if absent {
            return None;
        }
        replies
    };
    tokio::time::timeout(HOLD, async {
        for reply in replies {
            match reply.await {
                Ok(true) => {}
                Ok(false) => return Some(false),
                Err(_) => return None,
            }
        }
        let current = desks();
        let now = |id: &Uuid| current.get(&(user, *id));
        if devices
            .iter()
            .any(|id| now(id).is_some_and(|desk| !desk.computer))
        {
            return Some(false);
        }
        (!CLOSING.load(Ordering::SeqCst)
            && devices.iter().all(|id| now(id).is_some_and(Desk::asking)))
        .then_some(true)
    })
    .await
    .unwrap_or(None)
}

/// Why an exchange with the person's computer brought no answer.
#[derive(Debug, PartialEq)]
pub(crate) enum Silence {
    /// It is not there, or Lumen may not use it: nothing was sent.
    Absent,
    /// It took the request and did not answer: the outcome is unclear.
    Unclear,
}

/// One request to the computer itself, answered by it within `wait`. Handed out only to a question
/// that says Lumen may use this computer.
pub(crate) async fn ask_computer(
    user: Uuid,
    device: Uuid,
    request: Value,
    wait: Duration,
) -> Result<Value, Silence> {
    let key = (user, device);
    let id = Uuid::new_v4().simple().to_string();
    let (answer, mut answered) = oneshot::channel();
    {
        let mut all = desks();
        let desk = all
            .get_mut(&key)
            .filter(|desk| desk.asking() && desk.computer)
            .ok_or(Silence::Absent)?;
        desk.queue.push_back(json!({"id": id, "computer": request}));
        desk.waiting.insert(id.clone(), answer);
        desk.arrived.notify_one();
    }
    let exchange = Exchange(key, id);
    let end = Instant::now() + wait;
    loop {
        match tokio::time::timeout(Duration::from_secs(1), &mut answered).await {
            // A reply is an object; `null` says that the request never left the Server.
            Ok(Ok(Value::Null)) => return Err(Silence::Absent),
            Ok(Ok(message)) => return Ok(message),
            Ok(Err(_)) => return Err(Silence::Unclear),
            Err(_) if exchange.untaken_and_gone() => return Err(Silence::Absent),
            Err(_) if Instant::now() >= end || CLOSING.load(Ordering::SeqCst) => {
                return Err(if exchange.untaken() {
                    Silence::Absent
                } else {
                    Silence::Unclear
                });
            }
            Err(_) => {}
        }
    }
}

/// A request in the mailbox. When its exchange ends, an answer is awaited no longer and a request
/// the desktop has not taken is never handed out.
pub(crate) struct Exchange(Key, String);
impl Exchange {
    fn untaken(&self) -> bool {
        desks()
            .get(&self.0)
            .is_some_and(|desk| desk.queue.iter().any(|r| r["id"] == self.1.as_str()))
    }
    /// Nobody will take it: its desktop is silent, or no longer lets Lumen use the computer.
    fn untaken_and_gone(&self) -> bool {
        desks().get(&self.0).is_some_and(|desk| {
            desk.queue.iter().any(|r| {
                r["id"] == self.1.as_str()
                    && (!desk.asking() || (!desk.computer && r.get("computer").is_some()))
            })
        })
    }
}
impl Drop for Exchange {
    fn drop(&mut self) {
        if let Some(desk) = desks().get_mut(&self.0) {
            desk.queue.retain(|r| r["id"] != self.1.as_str());
            desk.waiting.remove(&self.1);
            desk.answers.remove(&self.1);
        }
    }
}

impl Program {
    /// The program of a saved connection of this person; `None` for a connection to an address.
    pub fn of(user: Uuid, cfg: &Value) -> Option<Self> {
        (cfg["kind"] == KIND)
            .then(|| Self::saved(user, &cfg["program"]))
            .flatten()
    }
    /// The `program` entry such a connection saves, as its public metadata repeats it.
    pub fn saved(user: Uuid, program: &Value) -> Option<Self> {
        Some(Self {
            user,
            device: program["device"].as_str()?.parse().ok()?,
            id: program["id"].as_str()?.to_owned(),
        })
    }
    /// The name its desktop gave it in its last question, if it named it since this server started.
    pub fn offered(&self) -> Option<String> {
        let all = desks();
        let desk = all.get(&(self.user, self.device))?;
        desk.offer(&self.id).map(|offer| offer.name.clone())
    }
    /// Whether its desktop is asking now and names it.
    pub fn connected(&self) -> bool {
        desks()
            .get(&(self.user, self.device))
            .is_some_and(|desk| desk.asking() && desk.offer(&self.id).is_some())
    }
    /// The answer of a computer that is not there.
    pub fn absent(&self, message: &Value) -> Value {
        failure(&message["id"], -32600, ABSENT)
    }

    /// One JSON-RPC request to the program, answered under its own id.
    pub async fn ask(&self, message: Value) -> Value {
        let id = message["id"].clone();
        let absent = self.absent(&message);
        let key = (self.user, self.device);
        let request = Uuid::new_v4().simple().to_string();
        let (answer, mut answered) = oneshot::channel();
        {
            let mut all = desks();
            let Some(desk) = all
                .get_mut(&key)
                .filter(|desk| desk.asking() && desk.offer(&self.id).is_some())
            else {
                return absent;
            };
            desk.queue
                .push_back(json!({"id": request, "program": self.id, "message": message}));
            desk.waiting.insert(request.clone(), answer);
            desk.arrived.notify_one();
        }
        let exchange = Exchange(key, request);
        loop {
            match tokio::time::timeout(Duration::from_secs(1), &mut answered).await {
                Ok(Ok(message)) => return message,
                Ok(Err(_)) => return failure(&id, -32000, UNCLEAR),
                Err(_) if exchange.untaken_and_gone() => return absent,
                Err(_) => {}
            }
        }
    }
}

/// A model request for this computer, queued for the next question that may take it; what comes back until the
/// exchange is dropped. `None`: it does not offer its model. Just after a start of the server nothing is known yet,
/// and the request waits for the first question.
pub(crate) fn ask_model(
    user: Uuid,
    device: Uuid,
    call: Value,
) -> Option<(Exchange, mpsc::Receiver<Word>)> {
    if CLOSING.load(Ordering::SeqCst) {
        return None;
    }
    let key = (user, device);
    let young = STARTED.elapsed() < SEEN;
    let mut all = desks();
    if !all
        .get(&key)
        .map_or(young, |desk| desk.offering() || young && !desk.told)
    {
        return None;
    }
    let id = Uuid::new_v4().simple().to_string();
    let (to, from) = mpsc::channel(4);
    let desk = all.entry(key).or_default();
    let mut request = json!({"id": id});
    request["model"] = call;
    desk.queue.push_back(request);
    desk.answers.insert(
        id.clone(),
        Answer {
            next: 0,
            began: false,
            to,
        },
    );
    // Every open question looks: the one that may not take it must not be the only one woken.
    desk.arrived.notify_waiters();
    Some((Exchange(key, id), from))
}

/// The person's computers as the choice of a model shows them: those that offer theirs now, and those one of her
/// saved connections names.
pub(crate) async fn model_computers(
    tx: &mut RequestTransaction,
    named: &[Uuid],
) -> Result<Vec<Value>, ApiError> {
    let user = tx.session.id;
    let own = desktops(tx).await?;
    let all = desks();
    let mut list: Vec<(String, Uuid, bool)> = own
        .into_iter()
        .filter_map(|(device, name)| {
            let reachable = all.get(&(user, device)).is_some_and(Desk::offering);
            (reachable || named.contains(&device)).then_some((name, device, reachable))
        })
        .collect();
    list.sort();
    Ok(list
        .into_iter()
        .map(|(name, device, reachable)| {
            json!({"device": device, "name": name, "reachable": reachable})
        })
        .collect())
}

/// `desktops`, asked only when one of these saved accesses is a program (`origin` desktop://), so
/// that accounts without programs ask nothing more.
pub(crate) async fn desktops_of(
    tx: &mut RequestTransaction,
    rows: &[Value],
) -> Result<HashMap<Uuid, String>, ApiError> {
    if rows.iter().any(|row| {
        row["origin"]
            .as_str()
            .is_some_and(|origin| origin.starts_with("desktop://"))
    }) {
        return desktops(tx).await;
    }
    Ok(HashMap::new())
}

/// Of each of the person's paired desktops: whether it is there now (it asked within `SEEN`) and whether it
/// said that Lumen may use it. Known only to the process that holds the mailbox.
pub(crate) async fn reach(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let own = desktops(tx).await?;
    let all = desks();
    Ok(Value::Object(
        own.into_keys()
            .map(|device| {
                let desk = all.get(&(user, device)).filter(|desk| desk.asking());
                let state = json!({"reachable":desk.is_some(),"lumen_may_use":desk.is_some_and(|desk| desk.computer)});
                (device.to_string(), state)
            })
            .collect(),
    ))
}

/// The commands that still run on this computer, as it listed them after `since`. `None` while that is
/// not known: it is not there, Lumen may not use it, or it has not asked since.
pub(crate) fn running_since(user: Uuid, device: Uuid, since: Timestamp) -> Option<Vec<Uuid>> {
    let all = desks();
    let desk = all
        .get(&(user, device))
        .filter(|desk| desk.asking() && desk.computer)?;
    let (at, running) = desk.listed.as_ref()?;
    (*at > since).then(|| running.clone())
}

/// The person's paired desktops that are not revoked, by name.
pub(crate) async fn desktops(
    tx: &mut RequestTransaction,
) -> Result<HashMap<Uuid, String>, ApiError> {
    let user = tx.session.id;
    // Device rows are server-owned.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let rows: Vec<(Uuid, String)> = sqlx::query_as("SELECT d.id,d.name FROM devices d JOIN users u ON u.id=d.user_id WHERE d.user_id=$1 AND d.kind='desktop' AND NOT d.revoked AND u.active")
        .bind(user)
        .fetch_all(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(rows.into_iter().collect())
}

/// Only a paired desktop itself, with the device token or the person's own key of it. `true`: it showed her key, not
/// the device token alone, which every program on the computer may hold. Needs no further right of the device: the
/// person chooses and allows each program when connecting it, and her computer and its model with a switch of her own
/// there. Looked up without a lock (`Database::desktop_line`): an upload of the same desktop holds nothing up here.
async fn paired(db: &Database, headers: &HeaderMap) -> Result<(Key, bool), ApiError> {
    let (user, device, seated) = db.desktop_line(headers).await?.ok_or(NOT_A_DESKTOP)?;
    if seated && let Ok(hash) = paired_hash(headers) {
        desks().entry((user, device)).or_default().key = Some((hash, Instant::now()));
    }
    Ok(((user, device), seated))
}

/// The desktop whose key this is, while an answer of it is under way and the key was looked up just now: a part comes
/// up to four times a second, and the database is asked once every five seconds.
fn looked_up(headers: &HeaderMap) -> Option<Key> {
    let hash = paired_hash(headers).ok()?;
    desks()
        .iter()
        .find(|(_, desk)| {
            !desk.answers.is_empty()
                && desk
                    .key
                    .as_ref()
                    .is_some_and(|(known, at)| *known == hash && at.elapsed() < LOOKED_UP)
        })
        .map(|(key, _)| *key)
}

/// Her key is refused: what that desktop was answering ends at once.
fn revoked(headers: &HeaderMap, error: &ApiError) {
    let Ok(hash) = paired_hash(headers) else {
        return;
    };
    if !matches!(error.0, StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN) {
        return;
    }
    for desk in desks().values_mut() {
        if desk.key.as_ref().is_some_and(|(known, _)| *known == hash) {
            desk.key = None;
            for answer in desk.answers.values() {
                let _ = answer.to.try_send(Word::Revoked);
            }
            desk.end_answers();
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Poll {
    programs: Vec<Offer>,
    /// There exactly while the person lets Lumen use this computer.
    computer: Option<Computer>,
    /// `true`: she lets Lumen use the model of this computer, and this question takes model requests; `false`: no
    /// longer. Left out: nothing is said, as with the device token.
    model: Option<bool>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Computer {
    /// The commands that still run there, by the tool call that started each.
    running: Vec<Uuid>,
}

/// Of these commands, those whose task the person cancelled.
async fn cancelled_of(
    db: &Database,
    user: Uuid,
    running: &[Uuid],
) -> Result<Vec<String>, ApiError> {
    if running.is_empty() {
        return Ok(Vec::new());
    }
    let mut tx = db.mcp_actor(user).await?;
    let found: Vec<Uuid> = sqlx::query_scalar("SELECT c.id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=ANY($1) AND c.actor_id=lumen_uid() AND t.state='cancelled'")
        .bind(running)
        .fetch_all(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(found.iter().map(|id| id.simple().to_string()).collect())
}

/// `POST /bridge/programs/poll`: the open question of a desktop. It hands out each request once, to its caller alone, so
/// with no caller it stops (`telemetry::with_the_page`) instead of taking a request for nobody.
pub(crate) async fn poll(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(poll_run(db, request)).await
}

async fn poll_run(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    let started = Instant::now();
    let headers = request.headers().clone();
    let (key, seated) = paired(&db, &headers).await?;
    let (_, body, slot) = crate::notes::body(request, 16384).await?;
    drop(slot);
    let body: Poll = serde_json::from_value(body).map_err(|_| invalid())?;
    let mut ids = std::collections::HashSet::new();
    if body.programs.len() > PROGRAMS
        || !body
            .programs
            .iter()
            .all(|offer| offer.valid() && ids.insert(offer.id.as_str()))
    {
        return Err(invalid());
    }
    if body.model.is_some() && !seated {
        return Err(NOT_A_DESKTOP);
    }
    let offering = body.model == Some(true);
    let computer = body.computer.is_some();
    let running = body.computer.map(|c| c.running).unwrap_or_default();
    let arrived = {
        let mut all = desks();
        let desk = all.entry(key).or_default();
        desk.offers = body.programs;
        desk.computer = computer;
        desk.received(started, computer);
        desk.listed = computer.then(|| (Timestamp::now(), running.clone()));
        desk.recheck = false;
        desk.asked = Some(Instant::now());
        match body.model {
            Some(true) => desk.model = desk.asked,
            Some(false) => {
                desk.model = None;
                desk.end_answers();
            }
            None => {}
        }
        desk.told |= body.model.is_some();
        desk.arrived.clone()
    };
    let mut stop = cancelled_of(&db, key.0, &running).await?;
    let end = Instant::now() + HOLD;
    let next = loop {
        // Made before the look, so that nothing that arrives in between is missed.
        let notified = arrived.notified();
        let (next, recheck) = desks().get_mut(&key).map_or((None, false), |desk| {
            // A model request goes only to a question with her key that offers the model.
            let at = desk.queue.iter().position(|r| {
                (computer || r.get("computer").is_none()) && (offering || r.get("model").is_none())
            });
            (
                at.and_then(|at| desk.queue.remove(at)),
                desk.recheck
                    || desk
                        .confirmations
                        .iter()
                        .any(|(at, tx)| at.is_none() && !tx.is_closed()),
            )
        });
        if next.is_some() {
            break next;
        }
        if !stop.is_empty()
            || recheck
            || CLOSING.load(Ordering::SeqCst)
            || tokio::time::timeout_at(end, notified).await.is_err()
        {
            break None;
        }
    };
    if let Some(desk) = desks().get_mut(&key) {
        desk.asked = Some(Instant::now());
        // Not where another question has taken the offer back meanwhile.
        if offering && desk.model.is_some() {
            desk.model = desk.asked;
        }
    }
    if stop.is_empty() {
        stop = cancelled_of(&db, key.0, &running).await?;
    }
    // The question may have been open while the computer lost its pairing: nothing goes to it then.
    if let Some(next) = &next
        && let Err(error) = paired(&db, &headers).await
    {
        let waiting = desks().get_mut(&key).and_then(|desk| {
            let id = next["id"].as_str().unwrap_or_default();
            desk.answers.remove(id);
            desk.waiting.remove(id)
        });
        if let Some(waiting) = waiting {
            let _ = waiting.send(if next.get("computer").is_some() {
                Value::Null
            } else {
                failure(&next["message"]["id"], -32600, ABSENT)
            });
        }
        return Err(error);
    }
    if let Some(desk) = desks().get_mut(&key) {
        desk.returned();
        let id = next.as_ref().and_then(|next| next["id"].as_str());
        if let Some(answer) = id.and_then(|id| desk.answers.get(id)) {
            let _ = answer.to.try_send(Word::Taken);
        }
    }
    let mut answer = json!({});
    // Moved, not copied: a model request may be large.
    answer["request"] = next.unwrap_or(Value::Null);
    if !stop.is_empty() {
        answer["stop"] = json!(stop);
    }
    Ok(Json(answer))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    id: String,
    message: serde_json::Map<String, Value>,
}

pub(crate) async fn reply(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let (key, seated) = match looked_up(&headers) {
        Some(key) => (key, true),
        None => paired(&db, &headers)
            .await
            .inspect_err(|error| revoked(&headers, error))?,
    };
    // The message may take the whole frame; the envelope comes on top.
    let limit = lumen_engine::frames::LIMIT + 4096;
    // A part of a model's answer takes no place for bodies: it is small and comes often.
    let answering = seated
        && desks()
            .get(&key)
            .is_some_and(|desk| !desk.answers.is_empty());
    let body = if answering {
        crate::notes::object(request, limit).await?.1
    } else {
        let (_, body, slot) = crate::notes::body(request, limit).await?;
        drop(slot);
        body
    };
    let body: Reply = serde_json::from_value(body).map_err(|_| invalid())?;
    if desks()
        .get(&key)
        .is_some_and(|desk| desk.answers.contains_key(&body.id))
    {
        if !seated {
            return Err(NOT_A_DESKTOP);
        }
        pass_on(key, &body.id, body.message).await?;
        return Ok(Json(json!({})));
    }
    let waiting = desks()
        .get_mut(&key)
        .and_then(|desk| desk.waiting.remove(&body.id));
    waiting
        .and_then(|waiting| waiting.send(Value::Object(body.message)).ok())
        .ok_or(UNEXPECTED)?;
    Ok(Json(json!({})))
}

/// A part of a model's answer to whoever waits for it: in order and as agreed, or the exchange is over.
async fn pass_on(
    key: Key,
    id: &str,
    message: serde_json::Map<String, Value>,
) -> Result<(), ApiError> {
    let (to, said) = {
        let mut all = desks();
        let desk = all.get_mut(&key).ok_or(UNEXPECTED)?;
        let answer = desk.answers.get_mut(id).ok_or(UNEXPECTED)?;
        let said = serde_json::from_value::<Part>(Value::Object(message))
            .map_err(|_| invalid())
            .and_then(|part| match part.n == answer.next {
                true => part.said(answer.began).ok_or_else(invalid),
                false => Err(UNEXPECTED),
            });
        let to = answer.to.clone();
        match &said {
            Ok(said) if !said.end && said.trouble.is_none() => {
                answer.next += 1;
                answer.began |= said.head.is_some();
            }
            // Its last part, or one that is not as agreed.
            _ => {
                desk.answers.remove(id);
                // Switched off there: the offer is gone now, not only with the desktop's next question.
                if matches!(&said, Ok(said) if matches!(said.trouble, Some(Trouble::Off))) {
                    desk.model = None;
                }
            }
        }
        (to, said?)
    };
    // Whoever reads slowly slows the desktop down; a run that has gone takes nothing.
    to.send_timeout(Word::Said(said), GONE)
        .await
        .map_err(|_| UNEXPECTED)
}

/// `GET /api/services/mcp/programs`: what the person's desktops offer, as each last said it.
pub(crate) async fn listing(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    let user = tx.session.id;
    let mut computers: Vec<(Uuid, String)> = desktops(&mut tx).await?.into_iter().collect();
    tx.commit().await?;
    computers.sort_by(|a, b| (&a.1, a.0).cmp(&(&b.1, b.0)));
    let all = desks();
    let offered: Vec<Value> = computers
        .into_iter()
        .filter_map(|(device, name)| {
            let desk = all.get(&(user, device)).filter(|desk| !desk.offers.is_empty())?;
            Some(json!({"device": device, "device_name": name, "connected": desk.asking(), "programs": desk.offers}))
        })
        .collect();
    Ok(Json(json!(offered)))
}

#[cfg(test)]
mod delivery_tests {
    use super::*;
    #[tokio::test]
    async fn only_a_new_poll_can_confirm_and_off_always_wins() {
        let mut desk = Desk::default();
        let stale = Instant::now();
        let mut pending = desk.refresh();
        desk.received(Instant::now(), true);
        assert!(pending.try_recv().is_err());
        desk.returned();
        desk.received(stale, true);
        assert!(pending.try_recv().is_err());
        desk.received(Instant::now() + Duration::from_millis(1), true);
        assert!(pending.try_recv().unwrap());
        let mut next = desk.refresh();
        desk.received(stale, false);
        assert!(!next.try_recv().unwrap());
        assert!(desk.confirmations.is_empty());
        // A computer that is not there has said nothing; one that asks with the switch off says no.
        let (user, off) = (Uuid::new_v4(), Uuid::new_v4());
        assert_eq!(confirm(user, &[off]).await, None);
        desks().entry((user, off)).or_default().asked = Some(Instant::now());
        assert_eq!(confirm(user, &[off]).await, Some(false));
        assert_eq!(confirm(user, &[Uuid::new_v4(), off]).await, Some(false));
    }
}
