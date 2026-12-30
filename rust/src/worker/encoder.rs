//! encoder: the resident memory encoder runs inside the native worker, in its processing budget and
//! outside the API cgroup. It serves the private socket `memory-search/model.sock`, because the API
//! and the one-shot `lumen-backend tool`/`task-context` processes all search with one loaded model.
//! Callers prepare the authorized snapshot (`memory_model`); this side only fills vectors for
//! unchanged rows and scores rows whose revision and digest still match. No database access.
use crate::memory_encoder::{DIMENSIONS, Encoder};
use lumen_memory::{Entry, eligible};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Connection, Row, SqliteConnection, sqlite::SqliteConnectOptions};
use std::{
    collections::HashMap,
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, PermissionsExt},
    },
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::UnixStream,
    sync::{Mutex, Notify, Semaphore, watch},
};

use crate::memory_model::{MAX_INPUT, SOCKET, data, now};
/// Concurrent connections; inference itself is one fragment at a time.
const CONNECTIONS: usize = 4;

/// What the service needs from a sentence model; the real one is `memory_encoder::Encoder`.
pub(crate) trait Embed: Send + 'static {
    fn windows(&self, text: &str, start: usize) -> Result<(Vec<i64>, Vec<usize>), String>;
    fn vector(&mut self, tokens: &[i64], offset: usize) -> Result<Vec<f32>, String>;
    fn excerpt(&self, text: &str, position: usize) -> Result<String, String>;
}

impl Embed for Encoder {
    fn windows(&self, text: &str, start: usize) -> Result<(Vec<i64>, Vec<usize>), String> {
        Encoder::windows(self, text, start)
    }
    fn vector(&mut self, tokens: &[i64], offset: usize) -> Result<Vec<f32>, String> {
        Encoder::vector(self, tokens, offset)
    }
    fn excerpt(&self, text: &str, position: usize) -> Result<String, String> {
        Encoder::excerpt(self, text, position)
    }
}

/// `LUMEN_MEMORY_BATCH`: fragments one search or background step may index (default 32, at most 256).
fn batch() -> usize {
    std::env::var("LUMEN_MEMORY_BATCH")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(32usize)
        .clamp(1, 256)
}

fn failed<E: std::fmt::Display>(error: E) -> String {
    error.to_string()
}

/// Resolves once the worker stops; the watch guard never lives across an await.
async fn halted(stopped: &mut watch::Receiver<bool>) {
    let _ = stopped.wait_for(|stop| *stop).await;
}

type Model = Arc<Mutex<Box<dyn Embed>>>;

/// Run one model call on the blocking pool; the fair lock lets searches interleave with indexing.
async fn infer<T: Send + 'static>(
    model: &Model,
    work: impl FnOnce(&mut dyn Embed) -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let mut guard = model.clone().lock_owned().await;
    tokio::task::spawn_blocking(move || work(guard.as_mut()))
        .await
        .map_err(failed)?
}

/// The cache identity of an entry's vectors.
fn digest(entry: &Entry) -> String {
    hex(Sha256::digest(
        format!(
            "{}\0{}\0{}\0{}\n{}",
            crate::memory_model::MODEL_VERSION,
            entry.boundary,
            entry.project,
            entry.title,
            entry.text
        )
        .as_bytes(),
    ))
}
fn body(entry: &Entry) -> String {
    format!("{}\n{}", entry.title, entry.text)
}

fn hex(bytes: impl AsRef<[u8]>) -> String {
    bytes.as_ref().iter().map(|v| format!("{v:02x}")).collect()
}

fn cache_path(data: &Path, boundary: &str, project: &str) -> Result<PathBuf, String> {
    if uuid::Uuid::parse_str(boundary)
        .map(|u| u.to_string())
        .as_deref()
        != Ok(boundary)
        || !["memory", "note"].contains(&project)
    {
        return Err("Invalid search boundary".into());
    }
    let key = hex(Sha256::digest(format!("{boundary}\0{project}").as_bytes()));
    let path = data
        .join("memory-index/accounts")
        .join(boundary)
        .join(format!("{key}.sqlite3"));
    if std::fs::canonicalize(&path).ok().as_ref() != Some(&path)
        || !std::fs::symlink_metadata(&path).is_ok_and(|m| m.is_file())
    {
        return Err("Search snapshot must be prepared by caller".into());
    }
    Ok(path)
}

async fn open(path: &Path) -> Result<SqliteConnection, String> {
    let options = SqliteConnectOptions::new()
        .filename(path)
        .create_if_missing(false)
        .foreign_keys(true)
        .busy_timeout(Duration::from_secs(2))
        .pragma("secure_delete", "ON")
        .pragma("trusted_schema", "OFF")
        .pragma("max_page_count", "65536");
    let mut db = SqliteConnection::connect_with(&options)
        .await
        .map_err(failed)?;
    sqlx::raw_sql("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,revision TEXT NOT NULL,digest TEXT NOT NULL,complete INT NOT NULL DEFAULT 0); CREATE TABLE IF NOT EXISTS vectors(id TEXT REFERENCES records(id) ON DELETE CASCADE,position INT,vector BLOB NOT NULL,PRIMARY KEY(id,position))")
        .execute(&mut db)
        .await
        .map_err(failed)?;
    Ok(db)
}

/// Bounded work, committed per fragment; resumes after interruption and never restores revoked rows.
async fn advance(
    db: &mut SqliteConnection,
    entries: &[Entry],
    model: &Model,
    chunks: usize,
) -> Result<usize, String> {
    let mut remaining = chunks;
    for entry in entries {
        let expected = (entry.revision.clone(), digest(entry));
        let row: Option<(String, String, i64)> =
            sqlx::query_as("SELECT revision,digest,complete FROM records WHERE id=?")
                .bind(&entry.id)
                .fetch_optional(&mut *db)
                .await
                .map_err(failed)?;
        let Some((revision, digest, complete)) = row else {
            continue;
        };
        if (revision, digest) != expected || complete != 0 {
            continue;
        }
        let start: i64 = sqlx::query_scalar("SELECT count(*) FROM vectors WHERE id=?")
            .bind(&entry.id)
            .fetch_one(&mut *db)
            .await
            .map_err(failed)?;
        let body = body(entry);
        let (tokens, offsets) = infer(model, move |m| m.windows(&body, start as usize)).await?;
        let tokens = Arc::new(tokens);
        let mut changed = false;
        for (position, offset) in (start..).zip(offsets) {
            if remaining == 0 {
                return Ok(chunks);
            }
            let ids = tokens.clone();
            let vector = infer(model, move |m| m.vector(&ids, offset)).await?;
            let bytes: Vec<u8> = vector.iter().flat_map(|v| v.to_le_bytes()).collect();
            let mut tx = db.begin_with("BEGIN IMMEDIATE").await.map_err(failed)?;
            let current: Option<(String, String)> =
                sqlx::query_as("SELECT revision,digest FROM records WHERE id=?")
                    .bind(&entry.id)
                    .fetch_optional(&mut *tx)
                    .await
                    .map_err(failed)?;
            if current.as_ref() != Some(&expected) {
                changed = true;
                break;
            }
            sqlx::query("INSERT OR REPLACE INTO vectors VALUES (?,?,?)")
                .bind(&entry.id)
                .bind(position)
                .bind(bytes)
                .execute(&mut *tx)
                .await
                .map_err(failed)?;
            tx.commit().await.map_err(failed)?;
            remaining -= 1;
        }
        if !changed {
            sqlx::query("UPDATE records SET complete=1 WHERE id=? AND revision=? AND digest=?")
                .bind(&entry.id)
                .bind(&expected.0)
                .bind(&expected.1)
                .execute(&mut *db)
                .await
                .map_err(failed)?;
        }
    }
    Ok(chunks - remaining)
}

async fn counts(db: &mut SqliteConnection) -> Result<(i64, i64), String> {
    sqlx::query_as("SELECT coalesce(sum(complete),0),count(*) FROM records")
        .fetch_one(db)
        .await
        .map_err(failed)
}

type Key = (String, String);

/// Freshly authorized id/revision/digest match required, even for cached vectors.
async fn scores(
    db: &mut SqliteConnection,
    entries: &[Entry],
    query: &str,
    model: &Model,
) -> Result<(HashMap<Key, f64>, HashMap<Key, i64>), String> {
    let query = query.chars().take(6000).collect::<String>();
    let needles: Vec<Vec<f32>> = infer(model, move |m| {
        let (tokens, offsets) = m.windows(&query, 0)?;
        offsets.into_iter().map(|o| m.vector(&tokens, o)).collect()
    })
    .await?;
    let (mut scores, mut positions) = (HashMap::new(), HashMap::new());
    for entry in entries {
        let rows = sqlx::query("SELECT v.vector,v.position FROM vectors v JOIN records r ON r.id=v.id WHERE r.id=? AND r.revision=? AND r.digest=? AND r.complete=1 ORDER BY v.position")
            .bind(&entry.id).bind(&entry.revision).bind(digest(entry))
            .fetch_all(&mut *db).await.map_err(failed)?;
        for row in rows {
            let blob: Vec<u8> = row.try_get(0).map_err(failed)?;
            let position: i64 = row.try_get(1).map_err(failed)?;
            let vector: Vec<f32> = blob
                .as_chunks::<4>()
                .0
                .iter()
                .map(|c| f32::from_le_bytes(*c))
                .collect();
            if blob.len() != DIMENSIONS * 4 || !vector.iter().all(|v| v.is_finite()) {
                continue;
            }
            // Dot products in float64, rounded to float32 like numpy's float32 result.
            let score = needles
                .iter()
                .map(|needle| {
                    let dot: f64 = vector
                        .iter()
                        .zip(needle)
                        .map(|(a, b)| f64::from(*a) * f64::from(*b))
                        .sum();
                    f64::from(dot as f32)
                })
                .fold(f64::NEG_INFINITY, f64::max);
            let key = (entry.id.clone(), entry.revision.clone());
            if score > *scores.get(&key).unwrap_or(&-1.0) {
                scores.insert(key.clone(), score);
                positions.insert(key, position);
            }
        }
    }
    Ok((scores, positions))
}

struct Pending {
    path: PathBuf,
    entries: Arc<Vec<Entry>>,
    expires: Instant,
    generation: u64,
}

struct Service {
    home: PathBuf,
    data: PathBuf,
    model: Model,
    chunks: usize,
    started: Instant,
    requests: AtomicU64,
    /// Only one background snapshot; a later search replaces it and resumes the work.
    pending: std::sync::Mutex<Option<Pending>>,
    generation: AtomicU64,
    wake: Notify,
}

impl Service {
    fn new(home: PathBuf, data: PathBuf, model: Box<dyn Embed>, chunks: usize) -> Service {
        Service {
            home,
            data,
            model: Arc::new(Mutex::new(model)),
            chunks,
            started: Instant::now(),
            requests: AtomicU64::new(0),
            pending: std::sync::Mutex::new(None),
            generation: AtomicU64::new(0),
            wake: Notify::new(),
        }
    }

    async fn search(&self, request: &Value) -> Result<Value, String> {
        let text = |key: &str| {
            request[key]
                .as_str()
                .ok_or_else(|| format!("Missing {key}"))
        };
        let query = text("query")?;
        if text("home")? != self.home.to_string_lossy() || query.chars().count() > 6000 {
            return Err("Invalid model or query".into());
        }
        let rows = request["entries"]
            .as_array()
            .filter(|rows| rows.len() <= 5000)
            .ok_or("Search entry budget")?;
        let (boundary, project) = (text("boundary")?, text("project")?);
        let path = cache_path(&self.data, boundary, project)?;
        let entries: Vec<Entry> = rows
            .iter()
            .map(|row| Entry::deserialize(row).map_err(failed))
            .collect::<Result<_, _>>()?;
        if !entries.iter().all(Entry::valid) {
            return Err("Invalid memory entry".into());
        }
        let entries = eligible(entries, boundary, project);
        let mut db = open(&path).await?;
        advance(&mut db, &entries, &self.model, self.chunks).await?;
        let (ready, total) = counts(&mut db).await?;
        let (scores, positions) = scores(&mut db, &entries, query, &self.model).await?;
        db.close().await.map_err(failed)?;
        let by_key: HashMap<Key, &Entry> = entries
            .iter()
            .map(|e| ((e.id.clone(), e.revision.clone()), e))
            .collect();
        let mut ranked: Vec<_> = scores.iter().collect();
        ranked.sort_by(|a, b| b.1.total_cmp(a.1).then_with(|| a.0.cmp(b.0)));
        let mut excerpts = Vec::new();
        for (key, score) in ranked.into_iter().take(12) {
            if *score >= 0.35 {
                let (body, position) = (body(by_key[key]), positions[key] as usize);
                let excerpt = infer(&self.model, move |m| m.excerpt(&body, position)).await?;
                excerpts.push(json!([key.0, key.1, excerpt]));
            }
        }
        let mode = if ready == total { "hybrid" } else { "indexing" };
        if mode == "indexing" {
            let generation = self.generation.fetch_add(1, Ordering::SeqCst) + 1;
            *self.pending.lock().map_err(failed)? = Some(Pending {
                path,
                entries: Arc::new(entries),
                expires: Instant::now() + Duration::from_secs(20),
                generation,
            });
            self.wake.notify_one();
        }
        Ok(json!({
            "ready": ready, "total": total, "mode": mode, "reason": "",
            "scores": scores.iter().map(|((id, rev), score)| json!([id, rev, score])).collect::<Vec<_>>(),
            "excerpts": excerpts,
        }))
    }

    fn status(&self) -> Value {
        let peak = std::fs::read_to_string("/proc/self/status")
            .ok()
            .and_then(|s| {
                s.lines()
                    .find_map(|l| l.strip_prefix("VmHWM:"))
                    .and_then(|v| v.trim().trim_end_matches("kB").trim().parse::<f64>().ok())
            })
            .unwrap_or(0.0);
        json!({
            "loaded": true,
            "background_indexing": self.pending.lock().is_ok_and(|p| p.is_some()),
            "pid": std::process::id(),
            "model_loads": 1,
            "requests": self.requests.load(Ordering::SeqCst),
            "uptime_seconds": (self.started.elapsed().as_secs_f64() * 1000.0).round() / 1000.0,
            "peak_rss_mib": (peak / 1024.0 * 10.0).round() / 10.0,
        })
    }

    /// Continue the pending snapshot in bounded steps until it is complete or 20 s old.
    async fn background(self: Arc<Self>, mut stopped: watch::Receiver<bool>) {
        while !*stopped.borrow() {
            let job = self.pending.lock().ok().and_then(|p| {
                p.as_ref()
                    .map(|p| (p.path.clone(), p.entries.clone(), p.expires, p.generation))
            });
            let Some((path, entries, expires, generation)) = job else {
                tokio::select! {
                    _ = self.wake.notified() => continue,
                    _ = halted(&mut stopped) => return,
                }
            };
            let done = Instant::now() >= expires
                || async {
                    let mut db = open(&path).await?;
                    advance(&mut db, &entries, &self.model, self.chunks).await?;
                    let (ready, total) = counts(&mut db).await?;
                    db.close().await.map_err(failed)?;
                    Ok::<_, String>(ready == total)
                }
                .await
                .unwrap_or(true);
            if done
                && let Ok(mut pending) = self.pending.lock()
                && pending.as_ref().is_some_and(|p| p.generation == generation)
            {
                *pending = None;
            }
        }
    }

    async fn answer(&self, mut client: UnixStream) {
        let deadline = tokio::time::Instant::now() + Duration::from_secs(3);
        let uid = rustix::process::getuid().as_raw();
        if client.peer_cred().map(|c| c.uid() != uid).unwrap_or(true) {
            return;
        }
        let result = tokio::time::timeout_at(deadline, async {
            let (request, wait) = read_request(&mut client).await?;
            if wait.is_zero() {
                return Err("Expired search request".into());
            }
            match request["op"].as_str() {
                Some("status") => Ok(self.status()),
                Some("search") => {
                    let result = self.search(&request).await;
                    self.requests.fetch_add(1, Ordering::SeqCst);
                    result
                }
                _ => Err("Unknown search request".into()),
            }
        })
        .await
        .unwrap_or_else(|_| Err("Search IPC deadline".into()))
        .unwrap_or_else(|_| json!({"mode":"text","reason":"unavailable","scores":[]}));
        let _ = tokio::time::timeout_at(deadline, respond(&mut client, &result)).await;
    }
}

pub(super) async fn read_request(client: &mut UnixStream) -> Result<(Value, Duration), String> {
    let size = client.read_u32().await.map_err(failed)? as usize;
    if size == 0 || size > MAX_INPUT {
        return Err("Search frame exceeds budget".to_owned());
    }
    let mut raw = vec![0; size];
    client.read_exact(&mut raw).await.map_err(failed)?;
    let request: Value = serde_json::from_slice(&raw).map_err(failed)?;
    let expires = request["expires"]
        .as_f64()
        .ok_or("Missing search deadline")?;
    let wait = Duration::try_from_secs_f64((expires - now()).max(0.0))
        .map_err(|_| "Invalid search deadline")?;
    Ok((request, wait))
}

pub(super) async fn respond(client: &mut UnixStream, result: &Value) -> std::io::Result<()> {
    let payload = serde_json::to_vec(result)?;
    if payload.len() <= MAX_INPUT {
        client.write_u32(payload.len() as u32).await?;
        client.write_all(&payload).await?;
    }
    Ok(())
}

/// The private IPC directory: created 0700; setgid inherited from a data volume grants nothing.
fn directory(data: &Path, folder: &str) -> Result<PathBuf, String> {
    use std::os::unix::fs::DirBuilderExt;
    let path = data.join(folder);
    match std::fs::DirBuilder::new().mode(0o700).create(&path) {
        Err(error) if error.kind() != std::io::ErrorKind::AlreadyExists => {
            return Err(failed(error));
        }
        _ => {}
    }
    let info = std::fs::symlink_metadata(&path).map_err(failed)?;
    if !info.is_dir()
        || info.uid() != rustix::process::getuid().as_raw()
        || info.mode() & 0o7777 & !0o2000 != 0o700
    {
        return Err("Search IPC directory must be private and owned".into());
    }
    Ok(path)
}

/// Only one worker replica may own a given search socket and its resident model.
pub(super) struct Socket {
    pub listener: tokio::net::UnixListener,
    _lock: std::os::fd::OwnedFd,
    path: PathBuf,
    inode: u64,
}

impl Drop for Socket {
    fn drop(&mut self) {
        if std::fs::metadata(&self.path).is_ok_and(|m| m.ino() == self.inode) {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

struct Reservation {
    path: PathBuf,
    descriptor: std::os::fd::OwnedFd,
    lock: std::os::fd::OwnedFd,
}

fn reserve(data: &Path, (folder, socket): (&str, &str)) -> Result<Option<Reservation>, String> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, open, openat};
    let root = directory(data, folder)?;
    let descriptor = open(
        &root,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(failed)?;
    let lock = openat(
        &descriptor,
        "model.lock",
        OFlags::CREATE | OFlags::RDWR | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )
    .map_err(failed)?;
    if flock(&lock, FlockOperation::NonBlockingLockExclusive).is_err() {
        return Ok(None);
    }
    let path = root.join(socket);
    if let Ok(info) = std::fs::symlink_metadata(&path) {
        use std::os::unix::fs::FileTypeExt;
        if !info.file_type().is_socket() || info.uid() != rustix::process::getuid().as_raw() {
            return Err("Unexpected search socket".into());
        }
        std::fs::remove_file(&path).map_err(failed)?;
    }
    Ok(Some(Reservation {
        path,
        descriptor,
        lock,
    }))
}

impl Reservation {
    fn bind(self) -> Result<Socket, String> {
        let Self {
            path,
            descriptor,
            lock,
        } = self;
        let socket = path.file_name().unwrap().to_string_lossy();
        // Resolve the private directory by fd, including long configured data paths.
        let listener = tokio::net::UnixListener::bind(format!(
            "/proc/self/fd/{}/{socket}",
            descriptor.as_raw_fd()
        ))
        .map_err(failed)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).map_err(failed)?;
        let inode = std::fs::metadata(&path).map_err(failed)?.ino();
        Ok(Socket {
            listener,
            _lock: lock,
            path,
            inode,
        })
    }
}

pub(super) fn bind(data: &Path, names: (&str, &str)) -> Result<Option<Socket>, String> {
    reserve(data, names)?.map(Reservation::bind).transpose()
}

/// Hold the installation's model lock, load the model and serve until stopped. A lock held by
/// another worker replica returns before the model is loaded.
async fn serve(home: PathBuf, data: PathBuf, stopped: watch::Receiver<bool>) -> Result<(), String> {
    let Some(reservation) = reserve(&data, SOCKET)? else {
        return Ok(());
    };
    let (source, threads) = (home.clone(), crate::memory_encoder::threads());
    let model = tokio::task::spawn_blocking(move || crate::memory_encoder::load(&source, threads))
        .await
        .map_err(failed)??;
    // Until loading finishes, readers must immediately fall back to literal search.
    let socket = reservation.bind()?;
    let service = Arc::new(Service::new(home, data, Box::new(model), batch()));
    let background = tokio::spawn(service.clone().background(stopped.clone()));
    let permits = Arc::new(Semaphore::new(CONNECTIONS));
    let mut halt = stopped;
    loop {
        let Ok(permit) = permits.clone().acquire_owned().await else {
            break;
        };
        tokio::select! {
            accepted = socket.listener.accept() => {
                let Ok((client, _)) = accepted else { continue };
                let service = service.clone();
                tokio::spawn(async move {
                    service.answer(client).await;
                    drop(permit);
                });
            }
            _ = halted(&mut halt) => break,
        }
    }
    let _ = background.await;
    Ok(())
}

pub(crate) async fn supervise(mut stopped: watch::Receiver<bool>) {
    while !*stopped.borrow() {
        let ready = match std::fs::canonicalize(data()) {
            Ok(data) => {
                let home = crate::memory_model::location();
                match std::fs::canonicalize(&home) {
                    Ok(home) if crate::memory_model::available(&home) => Some((home, data)),
                    _ => None,
                }
            }
            Err(_) => None,
        };
        let mut pause = Duration::from_secs(1);
        if let Some((home, data)) = ready
            && !crate::memory_model::loaded(&data).await
        {
            if let Err(error) = serve(home, data, stopped.clone()).await {
                eprintln!("lumen-backend memory encoder: {error}");
            }
            // A failed load or a lock held by another replica is retried, not spun on.
            pause = Duration::from_secs(30);
        }
        tokio::select! {
            _ = tokio::time::sleep(pause) => {}
            _ = halted(&mut stopped) => break,
        }
    }
}

#[cfg(test)]
#[path = "../../shared/memory/tests/retrieval/measure.rs"]
mod measure;

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    /// Deterministic stand-in: one fragment per text; the vector selects the text's first byte.
    struct Fake(Arc<AtomicUsize>);
    impl Embed for Fake {
        fn windows(&self, text: &str, start: usize) -> Result<(Vec<i64>, Vec<usize>), String> {
            let first = i64::from(text.bytes().next().unwrap_or(0));
            Ok((vec![first], if start == 0 { vec![0] } else { vec![] }))
        }
        fn vector(&mut self, tokens: &[i64], _: usize) -> Result<Vec<f32>, String> {
            self.0.fetch_add(1, Ordering::SeqCst);
            let mut vector = vec![0f32; DIMENSIONS];
            vector[tokens[0] as usize % DIMENSIONS] = 1.0;
            Ok(vector)
        }
        fn excerpt(&self, text: &str, _: usize) -> Result<String, String> {
            Ok(text.to_owned())
        }
    }

    fn row(id: &str, title: &str, boundary: &str) -> Value {
        json!({"id":id,"title":title,"text":"Body","revision":"1","boundary":boundary,"kind":"note","allowed":true,"updated":1.0})
    }

    async fn prepared(data: &Path, boundary: &str, rows: &[Value]) -> PathBuf {
        let key = hex(Sha256::digest(format!("{boundary}\0note").as_bytes()));
        let directory = data.join("memory-index/accounts").join(boundary);
        std::fs::create_dir_all(&directory).unwrap();
        let path = directory.join(format!("{key}.sqlite3"));
        let options = SqliteConnectOptions::new()
            .filename(&path)
            .create_if_missing(true);
        SqliteConnection::connect_with(&options)
            .await
            .unwrap()
            .close()
            .await
            .unwrap();
        let mut db = open(&path).await.unwrap();
        for value in rows {
            let entry = Entry::deserialize(value).unwrap();
            sqlx::query("INSERT INTO records(id,revision,digest) VALUES (?,?,?)")
                .bind(&entry.id)
                .bind(&entry.revision)
                .bind(digest(&entry))
                .execute(&mut db)
                .await
                .unwrap();
        }
        db.close().await.unwrap();
        path
    }

    fn service(data: &Path, calls: Arc<AtomicUsize>) -> Service {
        Service::new(
            data.join("bundle"),
            data.to_owned(),
            Box::new(Fake(calls)),
            2,
        )
    }

    fn request(data: &Path, boundary: &str, query: &str, rows: &[Value]) -> Value {
        json!({"op":"search","home":data.join("bundle"),"boundary":boundary,"project":"note","query":query,"entries":rows})
    }

    fn scored(result: &Value) -> std::collections::BTreeMap<String, f64> {
        result["scores"]
            .as_array()
            .unwrap()
            .iter()
            .map(|s| (s[0].as_str().unwrap().to_owned(), s[2].as_f64().unwrap()))
            .collect()
    }

    #[tokio::test]
    async fn bounded_indexing_scores_only_current_rows_and_resumes_in_background() {
        let root = tempfile::tempdir().unwrap();
        let data = root.path();
        let boundary = uuid::Uuid::new_v4().to_string();
        let rows: Vec<_> = ["Alpha", "Beta", "Gamma"]
            .iter()
            .enumerate()
            .map(|(i, t)| row(&i.to_string(), t, &boundary))
            .collect();
        let path = prepared(data, &boundary, &rows).await;
        let calls = Arc::new(AtomicUsize::new(0));
        let service = Arc::new(service(data, calls.clone()));
        let first = service
            .search(&request(data, &boundary, "A", &rows))
            .await
            .unwrap();
        assert_eq!(first["ready"], 2);
        assert_eq!(first["mode"], "indexing");
        assert_eq!(
            scored(&first),
            [("0".into(), 1.0), ("1".into(), 0.0)].into()
        );
        assert_eq!(first["excerpts"], json!([["0", "1", "Alpha\nBody"]]));
        let (stop, stopped) = watch::channel(false);
        let background = tokio::spawn(service.clone().background(stopped));
        let deadline = Instant::now() + Duration::from_secs(5);
        while service.pending.lock().unwrap().is_some() && Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        let mut db = open(&path).await.unwrap();
        assert_eq!(counts(&mut db).await.unwrap(), (3, 3));
        // A revoked row (its record removed by the caller) is neither refilled nor scored.
        sqlx::query("DELETE FROM records WHERE id='1'")
            .execute(&mut db)
            .await
            .unwrap();
        db.close().await.unwrap();
        let again = service
            .search(&request(data, &boundary, "B", &rows))
            .await
            .unwrap();
        assert_eq!(
            scored(&again),
            [("0".into(), 0.0), ("2".into(), 0.0)].into()
        );
        assert_eq!(again["mode"], "hybrid");
        // Three records and two queries: every vector was computed once.
        assert_eq!(calls.load(Ordering::SeqCst), 5);
        assert_eq!(service.status()["background_indexing"], false);
        stop.send(true).unwrap();
        background.await.unwrap();
    }

    #[tokio::test]
    async fn invalid_requests_fail_closed() {
        let root = tempfile::tempdir().unwrap();
        let data = root.path();
        let boundary = uuid::Uuid::new_v4().to_string();
        let rows = vec![row("0", "Alpha", &boundary)];
        prepared(data, &boundary, &rows).await;
        let service = service(data, Default::default());
        let entry = |extra: Value| {
            let mut value = row("0", "T", &boundary);
            value
                .as_object_mut()
                .unwrap()
                .extend(extra.as_object().unwrap().clone());
            vec![value]
        };
        for request in [
            request(data, "../escape", "A", &rows),
            request(data, &boundary.to_uppercase(), "A", &rows),
            request(data, &uuid::Uuid::new_v4().to_string(), "A", &rows),
            request(data, &boundary, &"x".repeat(6001), &rows),
            request(data, &boundary, "A", &entry(json!({"kind":"secret"}))),
            request(data, &boundary, "A", &entry(json!({"extra":1}))),
            request(
                data,
                &boundary,
                "A",
                &entry(json!({"title":"x".repeat(501)})),
            ),
            json!({"op":"search","home":"/elsewhere","boundary":boundary,"project":"note","query":"A","entries":rows}),
        ] {
            assert!(service.search(&request).await.is_err(), "{request}");
        }
        assert!(
            service
                .search(&request(data, &boundary, "A", &rows))
                .await
                .is_ok()
        );
    }

    #[test]
    fn only_a_private_owned_ipc_directory_is_used() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("memory-search");
        assert!(directory(root.path(), SOCKET.0).is_ok());
        assert_eq!(std::fs::metadata(&path).unwrap().mode() & 0o7777, 0o700);
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o750)).unwrap();
        assert!(directory(root.path(), SOCKET.0).is_err());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o2700)).unwrap();
        assert!(directory(root.path(), SOCKET.0).is_ok());
    }

    /// The search with the real model over the shared crate's invented retrieval set, through this
    /// service and `Ranking::ordered` as `memory_retrieval` uses them, against floors measured on the
    /// set; prints the word, fused and meaning-only numbers. Runs with `LUMEN_TEST_MEMORY_HOME`
    /// pointing at a bundle (model/ and runtime/); `scripts/test-server.sh` sets it when one is installed.
    /// With the model, per half: Recall@5, MRR@5, exact and compound Recall@5 at least, wrong entries
    /// in the first five per answered query and per question no entry answers at most. Measured on
    /// 30.11.2026 (related words of `Ranking`, the set with compound queries), 0.02 and 0.1 of slack:
    /// tuned 0.941, 0.819, 1.000, 0.875, 2.27, 2.24; held out 0.974, 0.861, 1.000, 1.000,
    /// 2.61, 1.76. Without related words: 0.935, 0.803, 1.000, 0.750, 2.25, 2.24 and 0.974, 0.847,
    /// 1.000, 1.000, 2.59, 1.76.
    const FLOORS: [(f64, f64, f64, f64, f64, f64); 2] = [
        (0.92, 0.79, 0.98, 0.85, 2.37, 2.34),
        (0.95, 0.84, 0.98, 0.98, 2.71, 1.86),
    ];

    #[tokio::test]
    async fn retrieval_with_the_model_meets_its_floors() {
        let Some(home) = std::env::var_os("LUMEN_TEST_MEMORY_HOME")
            .filter(|h| !h.is_empty())
            .map(PathBuf::from)
        else {
            return;
        };
        let model = crate::memory_encoder::load(&home, crate::memory_encoder::threads()).unwrap();
        let root = tempfile::tempdir().unwrap();
        let data = root.path();
        let service = Service::new(home.clone(), data.to_owned(), Box::new(model), usize::MAX);
        for ((name, json), (recall, mrr, exact, compound, wrong, none)) in
            measure::SETS.into_iter().zip(FLOORS)
        {
            let set = measure::Set::load(json);
            let boundary = uuid::Uuid::new_v4().to_string();
            let rows: Vec<_> = set
                .entries
                .iter()
                .map(|e| json!({"id":e.id,"title":e.title,"text":e.text,"revision":e.revision,"boundary":boundary,"kind":e.kind,"allowed":true,"updated":e.updated}))
                .collect();
            prepared(data, &boundary, &rows).await;
            let mut scores = Vec::new();
            for q in &set.queries {
                let request = json!({"op":"search","home":home,"boundary":boundary,"project":"note","query":q.query,"entries":rows});
                let result = service.search(&request).await.unwrap();
                assert_eq!(result["mode"], "hybrid");
                scores.push(scored(&result).into_iter().collect::<HashMap<_, _>>());
            }
            let word = measure::measure(&set, |_, r| r.ordered(None, &[], true));
            let fused = measure::measure(&set, |i, r| r.ordered(Some(&scores[i]), &[], true));
            let meaning = measure::measure(&set, |i, r| measure::by_score(r, &scores[i]));
            eprintln!(
                "{}\n{}\n{}",
                measure::report(&format!("Wortsuche, {name}"), &word),
                measure::report(&format!("mit Modell (verschmolzen), {name}"), &fused),
                measure::report(&format!("nur Modell (ab 0,35), {name}"), &meaning)
            );
            assert!(fused["all"].recall() >= recall, "{name}");
            assert!(fused["all"].mrr() >= mrr, "{name}");
            assert!(fused["exact"].recall() >= exact, "{name}");
            assert!(fused["compound"].recall() >= compound, "{name}");
            assert!(fused["all"].wrong() <= wrong, "{name}");
            assert!(fused["no-match"].wrong() <= none, "{name}");
        }
    }
}
