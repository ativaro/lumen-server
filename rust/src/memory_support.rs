//! Memory search status and the admin setup of the pinned, hash-verified search bundle.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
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
    time::{Duration, Instant},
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
/// Bundle state for the status and setup routes; no model is loaded in the API process.
fn support(target: &Path) -> Value {
    json!({"ready":crate::memory_model::available(target),"supported":crate::memory_install::supported(),"ram_mib":crate::memory_install::RAM_MIB,"model_bytes":crate::memory_install::MODEL_BYTES})
}
/// encoder: native, hash-verified setup; the admin grant is rechecked while it downloads.
async fn install(db: &Database, headers: &HeaderMap, target: &Path) -> Result<Value, ApiError> {
    let tx = db.begin(headers, &Method::POST, Scope::Profile).await?;
    if !tx.session.admin {
        return Err(crate::access::Error::Scope.into());
    }
    tokio::fs::create_dir_all(target)
        .await
        .map_err(|_| FAILED)?;
    let scratch = tempfile::Builder::new()
        .prefix(".setup-")
        .tempdir_in(target)
        .map_err(|_| FAILED)?;
    tx.commit().await?;
    let work = crate::memory_install::install(target, scratch.path());
    tokio::pin!(work);
    let started = Instant::now();
    let result = loop {
        tokio::select! {
            result=&mut work=>break result,
            _=tokio::time::sleep(Duration::from_millis(500))=>{
                if started.elapsed()>Duration::from_secs(600) {return Err(ApiError(StatusCode::GATEWAY_TIMEOUT,"Die Einrichtung hat ihr Zeitlimit erreicht. Textsuche bleibt verfügbar."));}
                let tx=db.begin(headers,&Method::GET,Scope::Profile).await?;
                if !tx.session.admin {return Err(crate::access::Error::Scope.into());}
                tx.commit().await?;
            }
        }
    };
    match result {
        Ok(()) => Ok(support(target)),
        Err(crate::memory_install::Failure::Refused) => Err(ApiError(
            StatusCode::CONFLICT,
            "Die Suchumgebung ist nicht installierbar oder wird bereits eingerichtet. Textsuche bleibt verfügbar.",
        )),
        Err(crate::memory_install::Failure::Failed) => Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Die Suchumgebung konnte nicht eingerichtet werden. Textsuche bleibt verfügbar.",
        )),
    }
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
    let (actor, admin) = (tx.session.id, tx.session.admin);
    tx.commit().await?;
    let mut value = search(actor).await?;
    let supported = value.as_object_mut().and_then(|v| v.remove("supported"));
    value["can_install"] = json!(admin && supported == Some(json!(true)));
    Ok(Json(value))
}

/// The memory search of one account as Settings → Lokale Suche shows it; also read by `lumen_about`.
pub(crate) async fn search(actor: uuid::Uuid) -> Result<Value, ApiError> {
    let data = data()?;
    let support = support(&crate::memory_model::location(&data));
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
        json!({"mode":mode,"ready":ready,"total":total,"ram_mib":support["ram_mib"],"model_bytes":support["model_bytes"],"model_loaded":loaded,"supported":support["supported"]}),
    )
}
pub(crate) async fn setup(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    if !tx.session.admin {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    let target = crate::memory_model::location(&data()?);
    if crate::memory_model::available(&target) {
        return Ok(Json(json!({"ready":true})));
    }
    let result = install(&db, &headers, &target).await?;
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
