//! Only the status and a request to start the existing full backup cross this directory.
//! Repository contents, credentials, unit names and the restore operation stay on the device.
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs, io,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

use crate::{access::Database, api::ApiError};

pub mod device;

#[derive(Debug, Default, Deserialize, Serialize)]
struct Job {
    running: bool,
    failed: bool,
    finished: Option<u64>,
    last_success: Option<u64>,
    next: Option<u64>,
}

#[derive(Debug, Deserialize, Serialize)]
struct Report {
    generation: uuid::Uuid,
    device: String,
    observed: u64,
    full: Job,
    database: Option<Job>,
    start_failed: bool,
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn read_report(dir: &Path) -> io::Result<Report> {
    serde_json::from_slice(&fs::read(dir.join("status.json"))?).map_err(io::Error::other)
}

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Das Sicherungsgerät ist nicht erreichbar.",
);
const BUSY: ApiError = ApiError(StatusCode::CONFLICT, "Eine Serversicherung läuft bereits.");

fn fresh(report: &Report) -> bool {
    now()
        .checked_sub(report.observed)
        .is_some_and(|age| age <= 90)
}

// Concurrent submissions for one generation publish a single complete request.
fn request_start(dir: &Path, generation: uuid::Uuid) -> Result<(), ApiError> {
    use std::io::Write;
    use std::os::unix::fs::PermissionsExt;
    let mut request =
        tempfile::NamedTempFile::new_in(dir.join("requests")).map_err(|_| UNAVAILABLE)?;
    write!(request, "{generation}").map_err(|_| UNAVAILABLE)?;
    request
        .as_file()
        .set_permissions(fs::Permissions::from_mode(0o644))
        .map_err(|_| UNAVAILABLE)?;
    match request.persist_noclobber(dir.join("requests/start")) {
        Ok(_) => Ok(()),
        Err(e) if e.error.kind() == io::ErrorKind::AlreadyExists => Ok(()),
        Err(_) => Err(UNAVAILABLE),
    }
}

fn inspect(dir: &Path, start: Option<uuid::Uuid>) -> Result<Value, ApiError> {
    let report = read_report(dir).map_err(|_| UNAVAILABLE)?;
    let online = fresh(&report);
    let marker = dir.join("requests/start");
    if let Some(generation) = start {
        if !online {
            return Err(UNAVAILABLE);
        }
        if report.full.running {
            return Err(BUSY);
        }
        if generation != report.generation {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Sicherungsstand hat sich geändert. Bitte erneut prüfen.",
            ));
        }
        if !dir.join("starting").try_exists().map_err(|_| UNAVAILABLE)? {
            request_start(dir, generation)?;
        }
    }
    let requested = start.is_some()
        || marker.try_exists().map_err(|_| UNAVAILABLE)?
        || dir.join("starting").try_exists().map_err(|_| UNAVAILABLE)?;
    Ok(json!({"configured": true, "online": online, "requested": requested, "report": report}))
}

pub(crate) async fn endpoint(
    State(db): State<Database>,
    headers: HeaderMap,
    method: Method,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &method)
        .await?
        .commit()
        .await?;
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Start {
        generation: uuid::Uuid,
    }
    let start = if method == Method::POST {
        Some(
            serde_json::from_slice::<Start>(&body)
                .map_err(|_| crate::api::invalid())?
                .generation,
        )
    } else {
        None
    };
    let Some(dir) = std::env::var_os("LUMEN_SERVER_BACKUP_CONTROL") else {
        return if start.is_some() {
            Err(UNAVAILABLE)
        } else {
            Ok(Json(json!({"configured": false})))
        };
    };
    tokio::task::spawn_blocking(move || inspect(&PathBuf::from(dir), start))
        .await
        .map_err(|_| UNAVAILABLE)?
        .map(Json)
}
