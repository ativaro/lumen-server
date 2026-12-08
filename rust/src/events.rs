//! Durable account cursors; each batch rechecks the current session and RLS.
//! PostgreSQL says when to read (migration 287): one listener per process, every open stream waits on it. A
//! notification is only a hint; a stream that hears nothing still looks by itself, so a lost one only costs time.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{
        IntoResponse, Response,
        sse::{Event, Sse},
    },
};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use std::{
    collections::{HashMap, VecDeque},
    convert::Infallible,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use tokio::sync::broadcast::{
    self,
    error::{RecvError, TryRecvError},
};

/// The longest an open stream waits without looking.
pub(crate) const PATIENCE: Duration = Duration::from_secs(15);
/// The shortest time between two looks of one stream.
// every commit with events wakes every open stream, each then reads at most 20 times a second.
// Telling them apart by owner (shared Drive items cross owners) is the next step if a busy server shows it.
const PACE: Duration = Duration::from_millis(50);
/// Events of one read, and sent ids a stream remembers.
const PAGE: usize = 200;
const REMEMBERED: usize = 512;

/// The process's one listener. It passes on the lowest event id of each commit, `i64::MAX` for a change of access
/// and `i64::MIN` when something may have gone unheard.
pub(crate) struct Live {
    tell: broadcast::Sender<i64>,
    listening: Arc<AtomicBool>,
}

impl Live {
    pub(crate) fn start(db: Database) -> Self {
        let (tell, _) = broadcast::channel(256);
        let listening = Arc::new(AtomicBool::new(false));
        let live = Self {
            tell: tell.clone(),
            listening: listening.clone(),
        };
        tokio::spawn(async move {
            loop {
                if let Ok((pool, mut listener)) = db.push_listener().await {
                    listener.eager_reconnect(false);
                    if listener.listen("lumen_events").await.is_ok() {
                        listening.store(true, Ordering::Relaxed);
                        let _ = tell.send(i64::MIN);
                        while let Ok(Some(hint)) = listener.try_recv().await {
                            let _ = tell.send(hint.payload().parse().unwrap_or(i64::MAX));
                        }
                        listening.store(false, Ordering::Relaxed);
                        let _ = tell.send(i64::MIN);
                    }
                    drop(listener);
                    pool.close().await;
                }
                eprintln!("lumen.events.listener.reconnecting");
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
        });
        live
    }
}

/// One open stream's ear and memory. Event ids are taken before their transaction commits, so a later commit can
/// carry a lower id than one already sent: its notification names that id, and the stream reads from there again,
/// leaving out what it has sent. It never reads back past where it started or past what it remembers.
pub(crate) struct Follow {
    heard: broadcast::Receiver<i64>,
    listening: Arc<AtomicBool>,
    looked: Instant,
    low: i64,
    floor: i64,
    sent: VecDeque<i64>,
}

impl Follow {
    /// Listens from now on; call it before the first read, so that nothing falls between the two.
    pub(crate) fn new(live: &Live) -> Self {
        Self {
            heard: live.tell.subscribe(),
            listening: live.listening.clone(),
            looked: Instant::now(),
            low: i64::MAX,
            floor: 0,
            sent: VecDeque::new(),
        }
    }

    /// The stream starts, or starts over, after this id.
    pub(crate) fn begin(&mut self, after: i64) {
        self.floor = after;
        self.sent.clear();
    }

    fn hear(&mut self, low: i64) {
        self.low = self.low.min(low);
    }

    /// Returns when something is announced, at the latest after `patience`; while nothing can be heard, after the
    /// second a stream used to wait anyway.
    pub(crate) async fn wait(&mut self, patience: Duration) {
        // A burst of events is read together, not one look for each.
        tokio::time::sleep(PACE.saturating_sub(self.looked.elapsed())).await;
        let patience = if self.listening.load(Ordering::Relaxed) {
            patience
        } else {
            patience.min(Duration::from_secs(1))
        };
        match tokio::time::timeout(patience, self.heard.recv()).await {
            Ok(Ok(low)) => self.hear(low),
            Ok(Err(RecvError::Lagged(_))) => self.hear(i64::MIN),
            Ok(Err(RecvError::Closed)) | Err(_) => {}
        }
    }

    /// Where the next read starts, for a stream that has sent up to `cursor`, and what it leaves out.
    pub(crate) fn look(&mut self, cursor: i64) -> (i64, Vec<i64>) {
        loop {
            match self.heard.try_recv() {
                Ok(low) => self.hear(low),
                Err(TryRecvError::Lagged(_)) => self.hear(i64::MIN),
                Err(_) => break,
            }
        }
        self.looked = Instant::now();
        let from = self.low.saturating_sub(1).max(self.floor).min(cursor);
        let known = self.sent.iter().copied().filter(|id| *id > from).collect();
        (from, known)
    }

    /// The last look found nothing new: all that was announced until then is dealt with.
    pub(crate) fn settled(&mut self) {
        self.low = i64::MAX;
    }

    pub(crate) fn sent(&mut self, id: i64) {
        self.sent.push_back(id);
        if self.sent.len() > REMEMBERED
            && let Some(old) = self.sent.pop_front()
        {
            self.floor = self.floor.max(old);
        }
    }
}

async fn begin(db: &Database, headers: &HeaderMap) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, &Method::GET, Scope::Profile).await?;
    // Device channels have separate payload and scope contracts.
    if tx.session.device != Device::Browser {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}

fn cursor(raw: Option<&String>) -> Result<i64, ApiError> {
    crate::project_collections::integer(raw.map(String::as_str).unwrap_or("0"))
        .and_then(|n| (n >= 0).then_some(n).ok_or_else(invalid))
}

pub(crate) async fn keys(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    let mut keys: Vec<String> = sqlx::query_scalar("SELECT lumen_data_key(data_owner) FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)")
        .fetch_all(tx.connection()).await?;
    let projects: Vec<String> =
        sqlx::query_scalar("SELECT 'project:'||id::text FROM project_collections ORDER BY id")
            .fetch_all(tx.connection())
            .await?;
    keys.extend(projects);
    Ok(keys)
}

pub(crate) async fn account(
    tx: &mut RequestTransaction,
    kind: &str,
    payload: Value,
) -> Result<(), ApiError> {
    let owner = crate::file_upload::Owner(tx.session.id, None);
    crate::drive_edit::event(tx, &owner, kind, payload).await
}

pub(crate) async fn barrier(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    let keys = keys(tx).await?;
    for key in &keys {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    Ok(keys)
}

async fn rows(
    db: &Database,
    headers: &HeaderMap,
    after: i64,
    known: &[i64],
) -> Result<Vec<Value>, ApiError> {
    let mut tx = begin(db, headers).await?;
    barrier(&mut tx).await?;
    let rows: Vec<SqlJson<Value>> =
        // subject and family are the generated lookup columns of migration 198, not event fields.
        sqlx::query_scalar("SELECT to_jsonb(e)-'subject'-'family' FROM events e WHERE id>$1 AND NOT id=ANY($2) ORDER BY id LIMIT $3")
            .bind(after)
            .bind(known)
            .bind(PAGE as i64)
            .fetch_all(tx.connection())
            .await?;
    tx.commit().await?;
    Ok(rows
        .into_iter()
        .map(|r| crate::file_read::public(r.0))
        .collect())
}

pub(crate) async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Vec<Value>>, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    Ok(Json(
        rows(&db, &headers, cursor(params.get("after"))?, &[]).await?,
    ))
}

struct Stream {
    db: Database,
    headers: HeaderMap,
    cursor: i64,
    pending: VecDeque<Value>,
    checked: Instant,
    wait: bool,
    full: bool,
    done: bool,
    spoke: Option<Instant>,
    follow: Follow,
}

pub(crate) async fn stream(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut after = cursor(params.get("after"))?;
    let last = headers
        .get("Last-Event-ID")
        .map(|h| h.to_str().map(str::to_owned))
        .transpose()
        .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültiger Ereigniscursor."))?;
    let last = crate::project_collections::integer(
        Some(last.as_deref().unwrap_or("0"))
            .filter(|v| !v.contains('.'))
            .ok_or(ApiError(
                StatusCode::BAD_REQUEST,
                "Ungültiger Ereigniscursor.",
            ))?,
    )
    .ok()
    .filter(|v| *v >= 0)
    .ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Ungültiger Ereigniscursor.",
    ))?;
    after = after.max(last);
    let tail = crate::drive_edit::boolean(
        &serde_json::json!({"tail":params.get("tail").map(String::as_str).unwrap_or("false")}),
        "tail",
        Some(false),
    )?;
    let mut follow = Follow::new(db.live());
    let mut tx = begin(&db, &headers).await?;
    if tail && after == 0 {
        barrier(&mut tx).await?;
        after = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
            .fetch_one(tx.connection())
            .await?;
    }
    tx.commit().await?;
    follow.begin(after);
    let state = Stream {
        db,
        headers,
        cursor: after,
        pending: VecDeque::new(),
        checked: Instant::now(),
        wait: false,
        full: false,
        done: false,
        spoke: None,
        follow,
    };
    let stream = futures_util::stream::unfold(state, |mut state| async move {
        if state.done {
            return None;
        }
        loop {
            if state.checked.elapsed() >= Duration::from_millis(500) {
                // Slow readers cannot keep an authorized batch alive after withdrawal.
                state.pending.clear();
            }
            if let Some(row) = state.pending.pop_front() {
                let id = row["id"].as_i64().expect("database event id");
                // A late commit's lower id never moves the client's place back.
                state.cursor = state.cursor.max(id);
                state.follow.sent(id);
                state.wait = state.pending.is_empty() && !state.full;
                state.spoke = Some(Instant::now());
                let event = Event::default()
                    .id(state.cursor.to_string())
                    .data(row.to_string());
                return Some((Ok::<_, Infallible>(event), state));
            }
            if state.wait {
                let quiet = state.spoke.map_or(PATIENCE, |at| at.elapsed());
                state.follow.wait(PATIENCE.saturating_sub(quiet)).await;
            }
            let (after, known) = state.follow.look(state.cursor);
            match rows(&state.db, &state.headers, after, &known).await {
                Ok(rows) => {
                    state.full = rows.len() == PAGE;
                    state.checked = Instant::now();
                    state.pending = rows.into();
                }
                Err(error) => {
                    state.done = true;
                    if error.0.is_client_error() {
                        return Some((Ok(Event::default().event("revoked").data("{}")), state));
                    }
                    // Transient backend failures close the stream; the client resumes its durable cursor.
                    return None;
                }
            }
            if state.pending.is_empty() {
                state.follow.settled();
                state.wait = true;
                // A sign of life at the start and after a quiet while; most wake-ups are for others.
                if state.spoke.is_none_or(|at| at.elapsed() >= PATIENCE) {
                    state.spoke = Some(Instant::now());
                    return Some((Ok(Event::default().comment("keepalive")), state));
                }
            }
        }
    });
    Ok((
        [("X-Accel-Buffering", "no"), ("Cache-Control", "no-store")],
        Sse::new(stream),
    )
        .into_response())
}
