//! Memory search status. The search bundle ships with the server image (`/opt/lumen-memory`).
use crate::{
    access::{Database, Scope},
    api::ApiError,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::{Connection, SqliteConnection, sqlite::SqliteConnectOptions};
use std::{
    path::{Path, PathBuf},
    time::Duration,
};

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
/// Bundle state for the status route; no model is loaded in the API process.
fn support(target: &Path) -> Value {
    json!({"ready":crate::memory_model::available(target),"ram_mib":crate::memory_install::RAM_MIB,"model_bytes":crate::memory_install::MODEL_BYTES})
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
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let actor = tx.session.id;
    tx.commit().await?;
    Ok(Json(search(actor).await?))
}

/// The memory search of one account as Settings → Bedeutungssuche shows it; also read by `lumen_about`.
pub(crate) async fn search(actor: uuid::Uuid) -> Result<Value, ApiError> {
    let data = data()?;
    let support = support(&crate::memory_model::location());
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
    Ok(
        json!({"mode":mode,"ready":ready,"total":total,"ram_mib":support["ram_mib"],"model_bytes":support["model_bytes"],"model_loaded":loaded}),
    )
}
