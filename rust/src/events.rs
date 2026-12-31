//! Durable account cursors; each batch rechecks the current session and RLS.
//! PostgreSQL says when to read (migration 287): one listener per process, every open stream waits on it. A
//! notification is only a hint; a stream that hears nothing still looks by itself, so a lost one only costs time.
//! It also says whom a commit can concern (migration 306): only their streams look at once.
//! The notification is not sent by the writer's own commit but by the hint sender a few milliseconds after it
//! (migration 307, `hints.rs`): a commit that notifies holds PostgreSQL's one notification lock until its log flush.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, hang_up, heard},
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
        Arc, Mutex, OnceLock, Weak,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use tokio::sync::Notify;

/// The longest an open stream waits without looking.
pub(crate) const PATIENCE: Duration = Duration::from_secs(15);
/// The shortest time between two looks of one stream.
// a commit wakes the streams of those it can concern, each then reads at most 20 times a second. Project
// events and shared Drive items name nobody and still wake all; name their readers too if a busy server shows it.
const PACE: Duration = Duration::from_millis(50);
/// Events of one read, and sent ids a stream remembers.
const PAGE: usize = 200;
const REMEMBERED: usize = 512;

/// What one stream has been told since it last looked: the lowest and highest announced id, and whether what it has
/// examined must be looked at again. It folds, so a stream that is busy reading misses nothing however much comes.
struct Heard {
    low: i64,
    high: i64,
    again: bool,
}

impl Default for Heard {
    fn default() -> Self {
        Self {
            low: i64::MAX,
            high: 0,
            again: false,
        }
    }
}

#[derive(Default)]
struct Ear {
    heard: Mutex<Heard>,
    ring: Notify,
    /// Whose stream this is; while unknown, everything rings.
    who: OnceLock<String>,
}

#[derive(Default)]
struct Room {
    /// The highest id announced to this process.
    newest: i64,
    ears: Vec<Weak<Ear>>,
}

impl Room {
    /// `low` is the lowest event id of a commit, `i64::MAX` for a change of access and `i64::MIN` when something
    /// may have gone unheard. `whom` lists the accounts a commit can concern; empty, it may concern anybody.
    fn tell(&mut self, low: i64, whom: &str) {
        if low < i64::MAX {
            self.newest = self.newest.max(low);
        }
        self.ears.retain(|ear| {
            let Some(ear) = ear.upgrade() else {
                return false;
            };
            let mut heard = ear.heard.lock().expect("event ear");
            match low {
                i64::MAX => heard.again = true,
                i64::MIN => (heard.low, heard.again) = (low, true),
                _ => (heard.low, heard.high) = (heard.low.min(low), heard.high.max(low)),
            }
            // Everybody keeps what was announced, so their next look covers it; only the concerned look now.
            if whom.is_empty() || ear.who.get().is_none_or(|who| whom.contains(who.as_str())) {
                ear.ring.notify_one();
            }
            true
        });
    }
}

/// The process's one listener; it tells every open stream.
pub(crate) struct Live {
    room: Arc<Mutex<Room>>,
    listening: Arc<AtomicBool>,
}

impl Live {
    pub(crate) fn start(db: Database) -> Self {
        let room = Arc::new(Mutex::new(Room::default()));
        let listening = Arc::new(AtomicBool::new(false));
        let live = Self {
            room: room.clone(),
            listening: listening.clone(),
        };
        tokio::spawn(async move {
            let tell = |low, whom: &str| room.lock().expect("event room").tell(low, whom);
            loop {
                if let Ok((pool, mut listener)) = db.push_listener().await {
                    if listener.listen("lumen_events").await.is_ok() {
                        listening.store(true, Ordering::Relaxed);
                        tell(i64::MIN, "");
                        while let Ok(Some(hint)) = heard(&mut listener).await {
                            let said = hint.payload();
                            let (low, whom) = said.split_once(' ').unwrap_or((said, ""));
                            tell(low.parse().unwrap_or(i64::MAX), whom);
                        }
                        listening.store(false, Ordering::Relaxed);
                        tell(i64::MIN, "");
                    }
                    drop(listener);
                    hang_up(pool).await;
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
    ear: Arc<Ear>,
    listening: Arc<AtomicBool>,
    looked: Instant,
    low: i64,
    /// The highest id announced so far, and how far the last empty read had looked: up to there nothing is this
    /// stream's, so it is not examined again. Without this every look goes through all of others' events since this
    /// stream's last own one, each under the row rules.
    // a notification names the lowest id of its commit; one large insert is read again until the next
    // commit. Name the highest too if that ever shows.
    high: i64,
    seen: i64,
    floor: i64,
    sent: VecDeque<i64>,
}

impl Follow {
    /// Listens from now on; call it before the first read, so that nothing falls between the two.
    pub(crate) fn new(live: &Live) -> Self {
        let ear = Arc::new(Ear::default());
        // What was announced before this stream listened is committed before its first read.
        let high = {
            let mut room = live.room.lock().expect("event room");
            room.ears.push(Arc::downgrade(&ear));
            room.newest
        };
        Self {
            ear,
            listening: live.listening.clone(),
            looked: Instant::now(),
            low: i64::MAX,
            high,
            seen: 0,
            floor: 0,
            sent: VecDeque::new(),
        }
    }

    /// This is that account's stream: a commit that cannot concern it does not wake it.
    pub(crate) fn of(&self, account: uuid::Uuid) {
        let _ = self.ear.who.set(account.to_string());
    }

    /// The stream starts, or starts over, after this id.
    pub(crate) fn begin(&mut self, after: i64) {
        self.floor = after;
        self.sent.clear();
    }

    fn take(&mut self) {
        let heard = std::mem::take(&mut *self.ear.heard.lock().expect("event ear"));
        // Access changed or something went unheard: what could not be seen before may be there now.
        if heard.again {
            self.seen = 0;
        }
        self.low = self.low.min(heard.low);
        self.high = self.high.max(heard.high);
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
        // What came while the stream was not waiting has left its ring behind.
        let _ = tokio::time::timeout(patience, self.ear.ring.notified()).await;
    }

    /// Where the next read starts, for a stream that has sent up to `cursor`, and what it leaves out.
    pub(crate) fn look(&mut self, cursor: i64) -> (i64, Vec<i64>) {
        self.take();
        self.looked = Instant::now();
        // While nothing can be heard, a late commit would go unnoticed below `seen`: then from the stream's place.
        let examined = if self.listening.load(Ordering::Relaxed) {
            self.seen.max(cursor)
        } else {
            cursor
        };
        let from = self.low.saturating_sub(1).max(self.floor).min(examined);
        let known = self.sent.iter().copied().filter(|id| *id > from).collect();
        (from, known)
    }

    /// The last look found nothing new: all that was announced until then is dealt with.
    pub(crate) fn settled(&mut self) {
        self.low = i64::MAX;
        // `high` was heard before that read began, so the read went past it.
        self.seen = self.seen.max(self.high);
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

pub async fn account(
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

pub async fn list(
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

pub async fn stream(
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
    follow.of(tx.session.id);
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::tcp::{OwnedReadHalf, OwnedWriteHalf},
    };

    #[test]
    fn what_was_examined_is_not_read_again_and_a_late_commit_still_is() {
        let live = Live {
            room: Default::default(),
            listening: Arc::new(AtomicBool::new(true)),
        };
        let tell = |id| live.room.lock().unwrap().tell(id, "");
        tell(20); // before the stream listens
        let mut follow = Follow::new(&live);
        follow.begin(10);
        let mut look = |heard: &[i64]| {
            heard.iter().for_each(|id| tell(*id));
            let from = follow.look(10).0;
            follow.settled(); // nothing of this stream's was there
            from
        };
        assert_eq!(look(&[]), 10); // the first read: from the stream's place
        assert_eq!(look(&[50]), 20); // it had passed what was announced before
        assert_eq!(look(&[]), 50); // somebody else's events are not examined again
        assert_eq!(look(&[30]), 29); // a commit that comes late
        let burst: Vec<i64> = (60..20_000).chain([40]).chain(20_000..20_010).collect();
        assert_eq!(look(&burst), 39); // however much came meanwhile, the lowest is kept
        assert_eq!(look(&[i64::MAX]), 10); // access changed
        assert_eq!(look(&[i64::MIN]), 10); // something went unheard
        live.listening.store(false, Ordering::Relaxed);
        assert_eq!(look(&[]), 10); // deaf: from the stream's place, as before
    }

    #[test]
    fn a_commit_wakes_only_whom_it_can_concern_and_the_others_still_read_it_later() {
        use futures_util::FutureExt;
        let live = Live {
            room: Default::default(),
            listening: Arc::new(AtomicBool::new(true)),
        };
        let (anna, ben) = (uuid::Uuid::new_v4(), uuid::Uuid::new_v4());
        let mut follows = [Follow::new(&live), Follow::new(&live), Follow::new(&live)];
        follows[0].of(anna);
        follows[1].of(ben); // the third has no account yet
        let tell = |id, whom: &str| live.room.lock().unwrap().tell(id, whom);
        let rang = |follows: &[Follow; 3]| {
            follows
                .each_ref()
                .map(|follow| follow.ear.ring.notified().now_or_never().is_some())
        };
        tell(20, &anna.to_string());
        assert_eq!(rang(&follows), [true, false, true]);
        tell(21, &format!("{} {anna}", uuid::Uuid::new_v4()));
        assert_eq!(rang(&follows), [true, false, true]);
        tell(22, ""); // a project or shared Drive event
        assert_eq!(rang(&follows), [true, true, true]);
        tell(i64::MAX, ""); // access changed
        assert_eq!(rang(&follows), [true, true, true]);
        tell(30, &anna.to_string());
        follows[1].begin(10);
        follows[1].look(10);
        follows[1].settled();
        assert_eq!(follows[1].look(10).0, 30); // not woken, yet it knows how far its look went
    }

    /// Carries one direction between a client and PostgreSQL. Once `cut` has moved, what was open stays open and
    /// nothing more comes through, as where a network was cut and the database forgot the session meanwhile.
    async fn carry(
        mut from: OwnedReadHalf,
        mut to: OwnedWriteHalf,
        cut: Arc<AtomicUsize>,
        born: usize,
    ) {
        let mut piece = [0; 8192];
        while let Ok(length @ 1..) = from.read(&mut piece).await {
            if cut.load(Ordering::SeqCst) != born {
                std::future::pending::<()>().await; // neither end is closed
            }
            if to.write_all(&piece[..length]).await.is_err() {
                break;
            }
        }
    }

    async fn until(what: &str, met: impl Fn() -> bool) {
        tokio::time::timeout(Duration::from_secs(20), async {
            while !met() {
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
        })
        .await
        .expect(what);
    }

    /// A listener only reads. Cut off long enough, it would wait for ever on a session the database gave up.
    #[tokio::test]
    async fn a_listener_that_no_longer_hears_is_noticed_and_listens_anew() {
        let Ok(url) = std::env::var("LUMEN_TEST_DATABASE_URL") else {
            eprintln!("LUMEN_TEST_DATABASE_URL is not set: skipped");
            return;
        };
        let server = url
            .rsplit_once('@')
            .unwrap()
            .1
            .split('/')
            .next()
            .unwrap()
            .to_owned();
        let direct = sqlx::PgPool::connect(&url).await.unwrap();
        // The role a database handle insists on, made as the first migration makes it.
        sqlx::raw_sql("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='lumen_app') THEN CREATE ROLE lumen_app NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$")
            .execute(&direct)
            .await
            .unwrap();
        let cut = Arc::new(AtomicUsize::new(0));
        let proxy = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let through = url.replacen(&server, &proxy.local_addr().unwrap().to_string(), 1);
        let cuts = cut.clone();
        tokio::spawn(async move {
            loop {
                let client = proxy.accept().await.unwrap().0.into_split();
                let server = tokio::net::TcpStream::connect(&server)
                    .await
                    .unwrap()
                    .into_split();
                let born = cuts.load(Ordering::SeqCst);
                tokio::spawn(carry(client.0, server.1, cuts.clone(), born));
                tokio::spawn(carry(server.0, client.1, cuts.clone(), born));
            }
        });
        let live = Live::start(
            Database::connect(&through, "http://testserver")
                .await
                .unwrap(),
        );
        let listening = || live.listening.load(Ordering::Relaxed);
        until("it listens", listening).await;
        let follow = Follow::new(&live);
        cut.fetch_add(1, Ordering::SeqCst);
        until("the silence is noticed", || {
            !listening() && follow.ear.heard.lock().unwrap().again
        })
        .await;
        // The stream looks and takes what it was told. Then something is announced that nobody hears.
        *follow.ear.heard.lock().unwrap() = Heard::default();
        let announce = async |id: &str| {
            sqlx::query("SELECT pg_notify('lumen_events',$1)")
                .bind(id)
                .execute(&direct)
                .await
                .unwrap();
        };
        announce("5").await;
        until("it listens anew", listening).await;
        // Nothing is lost: the stream is told to read again from where it started.
        until("the stream reads again", || {
            follow.ear.heard.lock().unwrap().low == i64::MIN
        })
        .await;
        assert_eq!(follow.ear.heard.lock().unwrap().high, 0);
        announce("7").await;
        until("it hears again", || {
            follow.ear.heard.lock().unwrap().high == 7
        })
        .await;
    }
}
