//! Native access checks around the existing isolated, pinned encoder installer.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{Connection, SqliteConnection, sqlite::SqliteConnectOptions};
use std::{
    io::{Read, Seek},
    path::{Path, PathBuf},
    process::Stdio,
    time::{Duration, Instant},
};
use tokio::process::Command;

const FAILED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die lokale Suchumgebung ist vorübergehend nicht verfügbar.",
);
fn data() -> Result<PathBuf, ApiError> {
    let path = std::env::var_os("LUMEN_DATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(".runtime/data"));
    if path.is_absolute() {
        Ok(path)
    } else {
        Ok(std::env::current_dir().map_err(|_| FAILED)?.join(path))
    }
}
async fn library(
    db: &Database,
    headers: &HeaderMap,
    operation: &str,
    target: &Path,
) -> Result<Value, ApiError> {
    let authority = if operation == "install" {
        let tx = db.begin(headers, &Method::POST, Scope::Profile).await?;
        if !tx.session.admin {
            return Err(crate::access::Error::Scope.into());
        }
        Some(tx)
    } else {
        None
    };
    let python = std::env::var_os("LUMEN_MEMORY_SETUP_PYTHON").unwrap_or_else(|| "python3".into());
    let worker = std::env::var_os("LUMEN_MEMORY_SETUP_WORKER")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/app/server/memory_support_worker.py"));
    if !worker.is_absolute() {
        return Err(FAILED);
    }
    let scratch = if operation == "install" {
        tokio::fs::create_dir_all(target)
            .await
            .map_err(|_| FAILED)?;
        tempfile::Builder::new()
            .prefix(".setup-")
            .tempdir_in(target)
            .map_err(|_| FAILED)?
    } else {
        tempfile::tempdir().map_err(|_| FAILED)?
    };
    let mut output = tempfile::tempfile().map_err(|_| FAILED)?;
    let mut command = Command::new(python);
    command
        .args(["-I"])
        .arg(worker)
        .arg(operation)
        .arg(target)
        .env_clear()
        .env("PATH", "/usr/local/bin:/usr/bin:/bin")
        .env("LANG", "C.UTF-8")
        .env("HOME", scratch.path())
        .env("TMPDIR", scratch.path())
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .stdin(Stdio::null())
        .stdout(output.try_clone().map_err(|_| FAILED)?)
        .stderr(Stdio::null())
        .kill_on_drop(true);
    command.process_group(0);
    let mut child = command.spawn().map_err(|_| FAILED)?;
    let mut group = crate::process_group::Group(Some(
        rustix::process::Pid::from_raw(child.id().ok_or(FAILED)? as i32).ok_or(FAILED)?,
    ));
    if let Some(authority) = authority {
        authority.commit().await?;
    }
    let started = Instant::now();
    let deadline = Duration::from_secs(if operation == "install" { 600 } else { 3 });
    let status = loop {
        tokio::select! {
            status=child.wait()=>break status.map_err(|_|FAILED)?,
            _=tokio::time::sleep(Duration::from_millis(500))=>{
                if started.elapsed()>deadline {return Err(ApiError(StatusCode::GATEWAY_TIMEOUT,"Die Einrichtung hat ihr Zeitlimit erreicht. Textsuche bleibt verfügbar."));}
                if operation=="install" {
                    let tx=db.begin(headers,&Method::GET,Scope::Profile).await?;
                    if !tx.session.admin {return Err(crate::access::Error::Scope.into());}
                    tx.commit().await?;
                }
            }
        }
    };
    group.stop().map_err(|_| FAILED)?;
    if !status.success() {
        return Err(FAILED);
    }
    output.rewind().map_err(|_| FAILED)?;
    let mut raw = Vec::new();
    output
        .take(2049)
        .read_to_end(&mut raw)
        .map_err(|_| FAILED)?;
    if raw.len() > 2048 {
        return Err(FAILED);
    }
    let result: Value = serde_json::from_slice(&raw).map_err(|_| FAILED)?;
    if let Some(code) = result["status"].as_u64() {
        if !matches!(code, 409 | 502) {
            return Err(FAILED);
        }
        let detail = if code == 409 {
            "Die Suchumgebung ist nicht installierbar oder wird bereits eingerichtet. Textsuche bleibt verfügbar."
        } else {
            "Die Suchumgebung konnte nicht eingerichtet werden. Textsuche bleibt verfügbar."
        };
        return Err(ApiError(
            StatusCode::from_u16(code as u16).map_err(|_| FAILED)?,
            detail,
        ));
    }
    if !result["ready"].is_boolean()
        || !result["supported"].is_boolean()
        || result["model_bytes"]
            .as_u64()
            .is_none_or(|v| v > 1024 * 1024 * 1024)
        || result["ram_mib"].as_u64().is_none_or(|v| v > 32768)
    {
        return Err(FAILED);
    }
    Ok(result)
}
async fn count(root: &Path) -> Result<(i64, i64), ApiError> {
    let mut entries = match tokio::fs::read_dir(root).await {
        Ok(value) => value,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok((0, 0)),
        Err(_) => return Err(FAILED),
    };
    if tokio::fs::canonicalize(root).await.map_err(|_| FAILED)? != root {
        return Err(FAILED);
    }
    let (mut ready, mut total, mut files) = (0, 0, 0);
    while let Some(entry) = entries.next_entry().await.map_err(|_| FAILED)? {
        if entry.path().extension().is_none_or(|v| v != "sqlite3") {
            continue;
        }
        files += 1;
        if files > 128 || !entry.file_type().await.map_err(|_| FAILED)?.is_file() {
            return Err(FAILED);
        }
        let options = SqliteConnectOptions::new()
            .filename(entry.path())
            .read_only(true)
            .busy_timeout(Duration::from_millis(50))
            .pragma("trusted_schema", "OFF");
        let mut connection = SqliteConnection::connect_with(&options)
            .await
            .map_err(|_| FAILED)?;
        let row: (i64, i64) =
            sqlx::query_as("SELECT coalesce(sum(complete),0),count(*) FROM records")
                .fetch_one(&mut connection)
                .await
                .map_err(|_| FAILED)?;
        connection.close().await.map_err(|_| FAILED)?;
        ready += row.0;
        total += row.1;
    }
    Ok((ready, total))
}
pub(crate) async fn status(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let (actor, admin) = (tx.session.id, tx.session.admin);
    tx.commit().await?;
    let data = data()?;
    let support = library(
        &db,
        &headers,
        "status",
        &crate::memory_model::location(&data),
    )
    .await?;
    let loaded = crate::memory_model::loaded(&data).await;
    let mut mode = if support["ready"] != true {
        "not_installed"
    } else if loaded {
        "ready"
    } else {
        "unavailable"
    };
    let root = data.join("memory-index/accounts").join(actor.to_string());
    let (mut ready, mut total) = (0, 0);
    if mode == "ready" {
        match tokio::time::timeout(Duration::from_secs(1), count(&root)).await {
            Ok(Ok(values)) => {
                (ready, total) = values;
                if total > 0 {
                    mode = if ready == total { "hybrid" } else { "indexing" };
                }
            }
            _ => mode = "unavailable",
        }
        if let Ok(file) = tokio::fs::File::open(root.join("status.json")).await {
            use tokio::io::AsyncReadExt;
            let mut bytes = Vec::new();
            if file.take(4097).read_to_end(&mut bytes).await.is_ok()
                && bytes.len() <= 4096
                && let Ok(value) = serde_json::from_slice::<Value>(&bytes)
            {
                mode = match value["reason"].as_str() {
                    Some("unavailable") => "unavailable",
                    Some("capacity") => "capacity",
                    Some("busy") => "busy",
                    _ => mode,
                };
            }
        }
    }
    Ok(Json(
        json!({"mode":mode,"ready":ready,"total":total,"ram_mib":support["ram_mib"],"model_bytes":support["model_bytes"],"model_loaded":loaded,"can_install":admin && support["supported"]==true}),
    ))
}
pub(crate) async fn setup(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    if !tx.session.admin {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    let target = crate::memory_model::location(&data()?);
    let status = library(&db, &headers, "status", &target).await?;
    if status["ready"] == true {
        return Ok(Json(json!({"ready":true})));
    }
    let result = library(&db, &headers, "install", &target).await?;
    if result["ready"] != true {
        return Err(invalid());
    }
    let tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    if !tx.session.admin {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok(Json(json!({"ready":true})))
}
