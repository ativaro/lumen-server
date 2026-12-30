//! Optional local meaning search: callers prepare the authorized snapshot here; the resident
//! encoder in the native worker (`worker::encoder`) fills and scores it, never with DB access.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Connection, QueryBuilder, Row, SqliteConnection, sqlite::SqliteConnectOptions};
use std::{
    collections::HashMap,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use uuid::Uuid;
pub(crate) const SOCKET: (&str, &str) = ("memory-search", "model.sock");
pub(crate) const MAX_INPUT: usize = 16 * 1024 * 1024;
pub(crate) const MODEL_VERSION: &str = "minilm-multilingual-e8f8c211-avx2-int8-mean-v1";
pub(crate) type Scores = HashMap<(Uuid, i64), f64>;
pub(crate) type Excerpts = HashMap<(Uuid, i64), String>;

/// An installed bundle: model, tokenizer and the pinned ONNX Runtime library.
pub(crate) fn available(home: &Path) -> bool {
    crate::memory_encoder::FILES
        .iter()
        .all(|(p, _)| home.join(p).is_file())
}
/// The bundle of the server image; `LUMEN_MEMORY_HOME` points elsewhere (tests, own builds).
pub(crate) fn location() -> PathBuf {
    if let Some(path) = std::env::var_os("LUMEN_MEMORY_HOME") {
        PathBuf::from(path)
    } else {
        PathBuf::from("/opt/lumen-memory")
    }
}
fn home() -> Option<PathBuf> {
    let home = location();
    available(&home)
        .then(|| std::fs::canonicalize(home).ok())
        .flatten()
}
pub(crate) async fn loaded(data: &Path) -> bool {
    tokio::time::timeout(
        Duration::from_millis(250),
        exchange(
            data,
            SOCKET,
            json!({"op":"status"}),
            Duration::from_millis(250),
        ),
    )
    .await
    .ok()
    .and_then(Result::ok)
    .is_some_and(|value| value["loaded"] == true)
}
async fn directory(path: &Path) -> Result<(), ()> {
    tokio::fs::create_dir_all(path).await.map_err(|_| ())?;
    let info = tokio::fs::symlink_metadata(path).await.map_err(|_| ())?;
    if !info.is_dir() || tokio::fs::canonicalize(path).await.map_err(|_| ())? != path {
        return Err(());
    }
    Ok(())
}
async fn prepare(data: &Path, actor: Uuid, kind: &str, entries: &[Value]) -> Result<PathBuf, ()> {
    let root = data.join("memory-index/accounts").join(actor.to_string());
    directory(&root).await?;
    tokio::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700))
        .await
        .map_err(|_| ())?;
    let key: String = Sha256::digest(format!("{actor}\0{kind}").as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect();
    let path = root.join(format!("{key}.sqlite3"));
    match tokio::fs::symlink_metadata(&path).await {
        Ok(info) if !info.is_file() || info.nlink() != 1 => return Err(()),
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(()),
        _ => {}
    }
    let options = SqliteConnectOptions::new()
        .filename(&path)
        .create_if_missing(true)
        .foreign_keys(true)
        .busy_timeout(Duration::from_secs(2))
        .pragma("secure_delete", "ON")
        .pragma("trusted_schema", "OFF")
        .pragma("max_page_count", "65536");
    let mut db = SqliteConnection::connect_with(&options)
        .await
        .map_err(|_| ())?;
    tokio::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))
        .await
        .map_err(|_| ())?;
    sqlx::raw_sql("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,revision TEXT NOT NULL,digest TEXT NOT NULL,complete INT NOT NULL DEFAULT 0); CREATE TABLE IF NOT EXISTS vectors(id TEXT REFERENCES records(id) ON DELETE CASCADE,position INT,vector BLOB NOT NULL,PRIMARY KEY(id,position))").execute(&mut db).await.map_err(|_|())?;
    let mut wanted = HashMap::new();
    for entry in entries {
        let id = entry["id"].as_str().ok_or(())?.to_owned();
        let revision = entry["revision"].as_str().ok_or(())?.to_owned();
        let digest: String = Sha256::digest(
            format!(
                "{MODEL_VERSION}\0{actor}\0\0{}\n{}",
                entry["title"].as_str().ok_or(())?,
                entry["text"].as_str().ok_or(())?
            )
            .as_bytes(),
        )
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect();
        wanted.insert(id, (revision, digest));
    }
    let mut tx = db.begin_with("BEGIN IMMEDIATE").await.map_err(|_| ())?;
    let old = sqlx::query("SELECT id,revision,digest FROM records LIMIT 5001")
        .fetch_all(&mut *tx)
        .await
        .map_err(|_| ())?;
    if old.len() > 5000 {
        return Err(());
    }
    let stale = old
        .iter()
        .filter_map(|r| {
            let id = r.try_get::<String, _>("id").ok()?;
            (wanted.get(&id)
                != Some(&(
                    r.try_get::<String, _>("revision").ok()?,
                    r.try_get::<String, _>("digest").ok()?,
                )))
            .then_some(id)
        })
        .collect::<Vec<_>>();
    for group in stale.chunks(200) {
        let mut query = QueryBuilder::new("DELETE FROM records WHERE id IN (");
        for (i, id) in group.iter().enumerate() {
            if i > 0 {
                query.push(",");
            }
            query.push_bind(id);
        }
        query
            .push(")")
            .build()
            .execute(&mut *tx)
            .await
            .map_err(|_| ())?;
    }
    let rows: Vec<_> = wanted.iter().collect();
    for group in rows.chunks(200) {
        let mut query = QueryBuilder::new("INSERT OR IGNORE INTO records(id,revision,digest) ");
        query.push_values(group, |mut b, (id, (rev, digest))| {
            b.push_bind(id).push_bind(rev).push_bind(digest);
        });
        query.build().execute(&mut *tx).await.map_err(|_| ())?;
    }
    tx.commit().await.map_err(|_| ())?;
    db.close().await.map_err(|_| ())?;
    Ok(root)
}
pub(crate) fn data() -> PathBuf {
    std::env::var_os("LUMEN_DATA")
        .unwrap_or_else(|| ".runtime/data".into())
        .into()
}

pub(crate) fn now() -> f64 {
    let now = rustix::time::clock_gettime(rustix::time::ClockId::Monotonic);
    now.tv_sec as f64 + now.tv_nsec as f64 / 1e9
}

pub(crate) async fn exchange(
    data: &Path,
    (folder, socket): (&str, &str),
    request: Value,
    wait: Duration,
) -> Result<Value, ()> {
    use std::os::fd::AsRawFd;
    let directory = data.join(folder);
    let expires = now() + wait.as_secs_f64();
    let info = tokio::fs::symlink_metadata(&directory)
        .await
        .map_err(|_| ())?;
    if !info.is_dir()
        || info.uid() != rustix::process::getuid().as_raw()
        || info.mode() & 0o777 != 0o700
    {
        return Err(());
    }
    let fd = rustix::fs::open(
        &directory,
        rustix::fs::OFlags::RDONLY
            | rustix::fs::OFlags::DIRECTORY
            | rustix::fs::OFlags::NOFOLLOW
            | rustix::fs::OFlags::CLOEXEC,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| ())?;
    let mut client =
        tokio::net::UnixStream::connect(format!("/proc/self/fd/{}/{socket}", fd.as_raw_fd()))
            .await
            .map_err(|_| ())?;
    if client.peer_cred().map_err(|_| ())?.uid() != rustix::process::getuid().as_raw() {
        return Err(());
    }
    let mut request = request;
    request["expires"] = json!(expires);
    let payload = serde_json::to_vec(&request).map_err(|_| ())?;
    if payload.len() > MAX_INPUT {
        return Err(());
    }
    client
        .write_all(&(payload.len() as u32).to_be_bytes())
        .await
        .map_err(|_| ())?;
    client.write_all(&payload).await.map_err(|_| ())?;
    let size = client.read_u32().await.map_err(|_| ())? as usize;
    if size == 0 || size > MAX_INPUT {
        return Err(());
    }
    let mut result = vec![0; size];
    client.read_exact(&mut result).await.map_err(|_| ())?;
    serde_json::from_slice(&result).map_err(|_| ())
}

pub(crate) async fn retrieve(
    actor: Uuid,
    kind: &str,
    query: &str,
    entries: Vec<Value>,
) -> (Scores, Excerpts, String) {
    let Ok(data) = tokio::fs::canonicalize(data()).await else {
        return (Scores::new(), Excerpts::new(), "unavailable".into());
    };
    let root = data.join("memory-index/accounts").join(actor.to_string());
    let result=async {
        let home=home().ok_or("not_installed")?;
        prepare(&data,actor,kind,&entries).await.map_err(|_|"unavailable")?;
        let request=json!({"op":"search","home":home,"boundary":actor.to_string(),"project":kind,"query":query,"entries":entries});
        let result=tokio::time::timeout(Duration::from_secs(3),exchange(&data, SOCKET, request, Duration::from_secs(3))).await.map_err(|_|"unavailable")?.map_err(|_|"unavailable")?;
        if !result["scores"].is_array(){return Err("unavailable");}
        Ok(result)
    }.await.unwrap_or_else(|reason|json!({"mode":"text","reason":reason,"scores":[]}));
    let mut scores = HashMap::new();
    let mut excerpts = HashMap::new();
    for item in result["scores"].as_array().into_iter().flatten() {
        if let (Some(id), Some(rev), Some(score)) = (
            item[0].as_str().and_then(|v| Uuid::parse_str(v).ok()),
            item[1].as_str().and_then(|v| v.parse().ok()),
            item[2].as_f64(),
        ) {
            scores.insert((id, rev), score);
        }
    }
    for item in result["excerpts"].as_array().into_iter().flatten() {
        if let (Some(id), Some(rev), Some(text)) = (
            item[0].as_str().and_then(|v| Uuid::parse_str(v).ok()),
            item[1].as_str().and_then(|v| v.parse().ok()),
            item[2].as_str(),
        ) {
            excerpts.insert((id, rev), text.chars().take(1600).collect());
        }
    }
    let status: serde_json::Map<String, Value> = ["mode", "reason", "ready", "total"]
        .into_iter()
        .filter_map(|key| {
            result
                .get(key)
                .cloned()
                .map(|value| (key.to_owned(), value))
        })
        .collect();
    if tokio::fs::canonicalize(&root).await.ok().as_ref() == Some(&root)
        && let Ok(mut file) = tempfile::NamedTempFile::new_in(&root)
    {
        use std::io::Write;
        if serde_json::to_writer(&mut file, &status).is_ok() && file.flush().is_ok() {
            let _ = file.persist(root.join("status.json"));
        }
    }
    let mode = result["reason"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| result["mode"].as_str())
        .unwrap_or("text")
        .to_owned();
    (scores, excerpts, mode)
}
