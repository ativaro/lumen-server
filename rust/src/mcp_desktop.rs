//! The way to the person's own computer. Nothing listens there: the paired desktop asks
//! (`/bridge/programs/poll`), says what it offers and takes one request at a time; each answer comes
//! back once (`/bridge/programs/reply`). It offers the MCP programs the person entered on it, connected
//! like any other MCP service (the relay `mcp_transport` asks them), and, while its person lets Lumen use
//! this computer, the commands of the `lumen_computer_*` tools (`own_computer` asks). The mailbox lives
//! in the memory of the one API process: nothing is stored, a request is handed out once and never
//! repeated. The desktop's side of this: Lumen Desktop, `native/service/README.md`.
//! one API process (as the chart and Compose run it); several would need a shared mailbox.

use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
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
    sync::{Notify, oneshot},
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
}

/// (person, device)
type Key = (Uuid, Uuid);
static DESKS: LazyLock<Mutex<HashMap<Key, Desk>>> = LazyLock::new(Mutex::default);
static CLOSING: AtomicBool = AtomicBool::new(false);

fn desks() -> MutexGuard<'static, HashMap<Key, Desk>> {
    DESKS.lock().unwrap_or_else(|e| e.into_inner())
}

/// The server stops: open questions are answered now, so that it can.
pub fn close() {
    CLOSING.store(true, Ordering::SeqCst);
    for desk in desks().values() {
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
struct Exchange(Key, String);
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

/// Only a paired desktop itself, with its device token. Offering programs needs no further right of
/// the device: the person chooses and allows each program when connecting it.
async fn paired(db: &Database, headers: &HeaderMap) -> Result<Key, ApiError> {
    let mut tx = db.begin_paired(headers, None).await?;
    let Device::Paired(device) = tx.session.device else {
        return Err(NOT_A_DESKTOP);
    };
    let user = tx.session.id;
    if !desktops(&mut tx).await?.contains_key(&device) {
        return Err(NOT_A_DESKTOP);
    }
    tx.commit().await?;
    Ok((user, device))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Poll {
    programs: Vec<Offer>,
    /// There exactly while the person lets Lumen use this computer.
    computer: Option<Computer>,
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
    headers: &HeaderMap,
    running: &[Uuid],
) -> Result<Vec<String>, ApiError> {
    if running.is_empty() {
        return Ok(Vec::new());
    }
    let mut tx = db.begin_paired(headers, None).await?;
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
    let key = paired(&db, &headers).await?;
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
        desk.arrived.clone()
    };
    let mut stop = cancelled_of(&db, &headers, &running).await?;
    let end = Instant::now() + HOLD;
    let next = loop {
        // Made before the look, so that nothing that arrives in between is missed.
        let notified = arrived.notified();
        let (next, recheck) = desks().get_mut(&key).map_or((None, false), |desk| {
            let at = desk
                .queue
                .iter()
                .position(|r| computer || r.get("computer").is_none());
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
    }
    if stop.is_empty() {
        stop = cancelled_of(&db, &headers, &running).await?;
    }
    // The question may have been open while the computer lost its pairing: nothing goes to it then.
    if let Some(next) = &next
        && let Err(error) = paired(&db, &headers).await
    {
        let waiting = desks()
            .get_mut(&key)
            .and_then(|desk| desk.waiting.remove(next["id"].as_str().unwrap_or_default()));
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
    }
    let mut answer = json!({"request": next});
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
    let key = paired(&db, &headers).await?;
    // The message may take the whole frame; the envelope comes on top.
    let (_, body, slot) = crate::notes::body(request, lumen_engine::frames::LIMIT + 4096).await?;
    drop(slot);
    let body: Reply = serde_json::from_value(body).map_err(|_| invalid())?;
    let waiting = desks()
        .get_mut(&key)
        .and_then(|desk| desk.waiting.remove(&body.id));
    waiting
        .and_then(|waiting| waiting.send(Value::Object(body.message)).ok())
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Diese Antwort wird nicht mehr erwartet.",
        ))?;
    Ok(Json(json!({})))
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
