//! Durable native batch orchestration; the existing offline decoder remains unchanged.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    photo_import_copy::{self, id},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::{
    io::{Read, Write},
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt},
    process::Command,
};
use uuid::Uuid;
const FAILED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Bildverarbeitung ist fehlgeschlagen. Das Original bleibt erhalten.",
);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    task: Uuid,
    generation: i32,
}
pub(crate) fn root() -> Result<PathBuf, ApiError> {
    use std::os::unix::fs::DirBuilderExt;
    let path = std::env::var_os("LUMEN_DATA")
        .map_or_else(|| PathBuf::from(".runtime/data"), PathBuf::from)
        .join("photo-jobs");
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&path)
        .map_err(crate::file_write::io_error)?;
    path.canonicalize().map_err(crate::file_write::io_error)
}
async fn check(
    db: &Database,
    task: &Value,
    source: Option<Uuid>,
    progress: Option<&str>,
) -> Result<(), ApiError> {
    db.photo_import_heartbeat(
        id(task, "id")?,
        task["generation"].as_i64().ok_or_else(invalid)? as i32,
        id(task, "actor_id")?,
        source,
        progress,
    )
    .await
}
pub(crate) async fn summary(tx: &mut RequestTransaction, task: &Value) -> Result<String, ApiError> {
    let identity = id(task, "photo_import_id")?;
    let counts:Json<Value>=sqlx::query_scalar("SELECT coalesce(jsonb_object_agg(state,n),'{}'::jsonb) FROM (SELECT state,count(*) AS n FROM photo_import_items WHERE import_id=$1 GROUP BY state) x").bind(identity).fetch_one(tx.connection()).await?;
    let pending:i64=sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT count(DISTINCT i.file_id) FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=$2 AND {} AND p.file_id IS NULL",crate::photo_catalog::ELIGIBLE))).bind(crate::photo_catalog::mimes()).bind(identity).fetch_one(tx.connection()).await?;
    let n = |k: &str| counts.0[k].as_i64().unwrap_or(0);
    Ok(format!(
        "Fotoimport: {} übernommen, {} bereits vorhanden, {} übersprungen, {} fehlgeschlagen; {pending} Vorschauen noch offen. Der Importbericht bleibt in Lumen Fotos verfügbar.",
        n("imported"),
        n("duplicate"),
        n("skipped"),
        n("failed")
    ))
}
async fn codec(
    db: &Database,
    task: &Value,
    file: Uuid,
    dir: &Path,
    mime: &str,
) -> Result<Value, ApiError> {
    let mut cmd = Command::new(std::env::current_exe().map_err(|_| FAILED)?);
    cmd.arg("photo-codec")
        .arg(dir)
        .arg(std::process::id().to_string())
        .arg("preview")
        .arg(mime)
        .env_clear();
    for key in [
        "LUMEN_CODEC_PYTHON",
        "LUMEN_PHOTO_AI_PYTHON",
        "LUMEN_PHOTO_BIN",
    ] {
        let value = std::env::var_os(key).ok_or(FAILED)?;
        if !Path::new(&value).is_absolute() {
            return Err(FAILED);
        }
        cmd.env(key, value);
    }
    let mut child = cmd
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| FAILED)?;
    let stdout = child.stdout.take().ok_or(FAILED)?;
    let mut lines = tokio::io::BufReader::new(stdout);
    let mut data = None;
    let work = async {
        loop {
            let mut line = Vec::new();
            // Take caps allocation even when a decoder produces an unterminated line.
            let mut bounded = (&mut lines).take(32769);
            let read = bounded.read_until(b'\n', &mut line);
            tokio::pin!(read);
            let mut heartbeat = tokio::time::interval(Duration::from_secs(2));
            let n = loop {
                tokio::select! {n=&mut read=>break n.map_err(|_|FAILED)?,_=heartbeat.tick()=>check(db,task,Some(file),None).await?,}
            };
            if n == 0 {
                break;
            }
            if line.len() > 32768 || !line.ends_with(b"\n") {
                return Err(FAILED);
            }
            if let Some(raw) = line.strip_prefix(b"result:") {
                if data.is_some() {
                    return Err(FAILED);
                }
                data = Some(serde_json::from_slice(raw).map_err(|_| FAILED)?);
            }
        }
        if !child.wait().await.map_err(|_| FAILED)?.success() {
            return Err(FAILED);
        }
        data.ok_or(FAILED)
    };
    let result = tokio::time::timeout(
        Duration::from_secs(if mime.starts_with("video/") {
            1085
        } else {
            275
        }),
        work,
    )
    .await
    .map_err(|_| FAILED)
    .and_then(|v| v);
    if result.is_err() {
        let _ = child.kill().await;
    }
    result
}
async fn preview(db: &Database, task: &Value, file: Uuid) -> Result<(), ApiError> {
    let (mut tx, current) = db
        .begin_photo_publication(
            id(task, "id")?,
            task["generation"].as_i64().ok_or_else(invalid)? as i32,
            None,
        )
        .await?;
    let row:Json<Value>=sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT to_jsonb(f) FROM files f WHERE id=$2 AND data_owner=(SELECT data_owner FROM tasks WHERE id=$3) AND {}",crate::photo_catalog::ELIGIBLE))).bind(crate::photo_catalog::mimes()).bind(file).bind(id(task,"id")?).fetch_optional(tx.connection()).await?.ok_or(crate::access::Error::Scope)?;
    let location = tx.file_storage(file).await?;
    tx.commit().await?;
    let _slot = db.pdf_read_slot().await?.ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.",
    ))?;
    let directory = tempfile::Builder::new()
        .prefix(&format!("{}-", id(task, "id")?))
        .tempdir_in(root()?)
        .map_err(crate::file_write::io_error)?;
    let output = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(directory.path().join("original"))
        .map_err(crate::file_write::io_error)?;
    let object = crate::file_storage::Object::open(location, false).await?;
    let transfer = crate::file_copy::verified(object, &row.0, Some(output), true);
    tokio::pin!(transfer);
    let mut heartbeat = tokio::time::interval(Duration::from_secs(2));
    loop {
        tokio::select! {result=&mut transfer=>{result?;break;},_=heartbeat.tick()=>check(db,&current,Some(file),None).await?,}
    }
    let mime = row.0["mime"].as_str().ok_or(FAILED)?;
    let mut metadata = codec(db, &current, file, directory.path(), mime).await?;
    let playback = mime.starts_with("video/");
    if playback {
        let report = std::fs::File::open(directory.path().join("preview-source.json"))
            .map_err(|_| FAILED)?;
        if !report.metadata().map_err(|_| FAILED)?.is_file()
            || report.metadata().map_err(|_| FAILED)?.len() > 32768
        {
            return Err(FAILED);
        }
        let report: Value = serde_json::from_reader(report.take(32769)).map_err(|_| FAILED)?;
        for key in ["duration_ms", "video_codec"] {
            metadata[key] = report[key].clone();
        }
    }
    check(db, &current, Some(file), None).await?;
    for entry in std::fs::read_dir(directory.path()).map_err(|_| FAILED)? {
        let entry = entry.map_err(|_| FAILED)?;
        if !matches!(
            entry.file_name().to_str(),
            Some("thumbnail.webp" | "preview.webp" | "playback.mp4")
        ) {
            if !entry.file_type().map_err(|_| FAILED)?.is_file() {
                return Err(FAILED);
            }
            std::fs::remove_file(entry.path()).map_err(|_| FAILED)?;
        }
    }
    crate::photo_publish::import_preview(
        db,
        id(task, "id")?,
        task["generation"].as_i64().ok_or_else(invalid)? as i32,
        file,
        directory.path().to_owned(),
        metadata,
        playback,
    )
    .await
}
async fn process(input: Input) -> Result<Value, ApiError> {
    if input.generation < 1
        || rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent)
    {
        return Err(invalid());
    }
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let (mut tx, task) = db
        .begin_photo_publication(input.task, input.generation, None)
        .await?;
    if task["kind"] != "photo_import" {
        return Err(invalid());
    }
    let identity = id(&task, "photo_import_id")?;
    let positions:Vec<i32>=sqlx::query_scalar("SELECT position FROM photo_import_items WHERE import_id=$1 AND state IN ('pending','failed') ORDER BY position LIMIT 10000").bind(identity).fetch_all(tx.connection()).await?;
    photo_import_copy::manifest(&mut tx, &task, !positions.is_empty()).await?;
    tx.commit().await?;
    for (index, position) in positions.iter().enumerate() {
        check(
            &db,
            &task,
            None,
            Some(&format!("Fotoimport: {} / {}", index + 1, positions.len())),
        )
        .await?;
        if let Err(error) =
            photo_import_copy::copy(&db, input.task, input.generation, *position).await
        {
            check(&db, &task, None, None).await?;
            if matches!(error.0.as_u16(), 401 | 403 | 404) {
                return Err(error);
            }
            let (mut tx, _) = db
                .begin_photo_publication(input.task, input.generation, None)
                .await?;
            sqlx::query("UPDATE photo_import_items SET state='failed',error=$1 WHERE import_id=$2 AND position=$3 AND state IN ('pending','failed')").bind(error.1).bind(identity).bind(position).execute(tx.connection()).await?;
            tx.commit().await?;
        }
    }
    let (mut tx, _) = db
        .begin_photo_publication(input.task, input.generation, None)
        .await?;
    let pending:Vec<Uuid>=sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT DISTINCT i.file_id FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=$2 AND {} AND p.file_id IS NULL LIMIT 10000",crate::photo_catalog::ELIGIBLE))).bind(crate::photo_catalog::mimes()).bind(identity).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    for file in pending {
        check(
            &db,
            &task,
            Some(file),
            Some("Vorschau wird speicherschonend vorbereitet …"),
        )
        .await?;
        if preview(&db, &task, file).await.is_err() {
            check(&db, &task, None, None).await?;
            let (mut tx, _) = db
                .begin_photo_publication(input.task, input.generation, None)
                .await?;
            sqlx::query("UPDATE photo_import_items SET error='Original übernommen, Vorschau fehlgeschlagen. Import fortsetzen versucht die Vorschau erneut.' WHERE import_id=$1 AND file_id=$2").bind(identity).bind(file).execute(tx.connection()).await?;
            tx.commit().await?;
        }
    }
    let (mut tx, task) = db
        .begin_photo_publication(input.task, input.generation, None)
        .await?;
    let result = summary(&mut tx, &task).await?;
    tx.commit().await?;
    db.close().await;
    Ok(json!({"summary":result}))
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "Native import parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = if raw.len() > 8192 {
        Err(invalid())
    } else {
        match serde_json::from_slice(&raw) {
            Ok(input) => process(input).await,
            Err(_) => Err(invalid()),
        }
    };
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
