//! MCP programs on the person's own computer, connected like any other MCP service. Nothing listens
//! there: the paired desktop asks (`/bridge/programs/poll`), names the programs the person entered on
//! it and takes one request at a time; each answer comes back once (`/bridge/programs/reply`). The
//! relay (`mcp_transport`) is the only caller. The mailbox lives in the memory of the one API process:
//! nothing is stored, a request is handed out once and never repeated. The desktop's side of this:
//! Lumen Desktop, `native/service/README.md`, „Programs for the Server“.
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
const HOLD: Duration = Duration::from_secs(25);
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
}
impl Desk {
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

/// A request in the mailbox. When its exchange ends, an answer is awaited no longer and a request
/// the desktop has not taken is never handed out.
struct Exchange(Key, String);
impl Exchange {
    fn untaken_and_gone(&self) -> bool {
        desks().get(&self.0).is_some_and(|desk| {
            !desk.asking() && desk.queue.iter().any(|r| r["id"] == self.1.as_str())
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
}

pub(crate) async fn poll(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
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
    let arrived = {
        let mut all = desks();
        let desk = all.entry(key).or_default();
        desk.offers = body.programs;
        desk.asked = Some(Instant::now());
        desk.arrived.clone()
    };
    let end = Instant::now() + HOLD;
    let next = loop {
        // Made before the look, so that nothing that arrives in between is missed.
        let notified = arrived.notified();
        if let Some(next) = desks()
            .get_mut(&key)
            .and_then(|desk| desk.queue.pop_front())
        {
            break Some(next);
        }
        if CLOSING.load(Ordering::SeqCst) || tokio::time::timeout_at(end, notified).await.is_err() {
            break None;
        }
    };
    if let Some(desk) = desks().get_mut(&key) {
        desk.asked = Some(Instant::now());
    }
    // The question may have been open while the computer lost its pairing: nothing goes to it then.
    if let Some(next) = &next
        && let Err(error) = paired(&db, &headers).await
    {
        let waiting = desks()
            .get_mut(&key)
            .and_then(|desk| desk.waiting.remove(next["id"].as_str().unwrap_or_default()));
        if let Some(waiting) = waiting {
            let _ = waiting.send(failure(&next["message"]["id"], -32600, ABSENT));
        }
        return Err(error);
    }
    Ok(Json(json!({"request": next})))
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
