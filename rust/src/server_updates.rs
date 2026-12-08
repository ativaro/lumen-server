//! Admin-only bridge to the isolated update service (`updater/`) over its local Unix socket.
//! The backend holds no registry credentials, signing key or Docker socket. The service's
//! persistent maintenance marker blocks writes here and holds the worker before it starts jobs.

use std::path::PathBuf;
use std::time::Duration;

use axum::Json;
use axum::body::Bytes;
use axum::extract::State;
use axum::http::{HeaderMap, Method, StatusCode};
use axum::response::{IntoResponse, Response};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};

use crate::access::Database;
use crate::api::{ApiError, carried};

/// The maintenance protocol the update service checks before every switch.
pub const PROTOCOL: u32 = 1;
const UNREACHABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Update-Dienst ist nicht erreichbar. Host-Einrichtung prüfen.",
);
const REJECTED: &str = "Der Updater hat den Auftrag abgewiesen.";
pub(crate) const MAINTENANCE: &str =
    "Lumen wird aktualisiert. Bitte anschließend erneut versuchen.";

/// What `deploy/container/compose.yaml` brought, one sentence per revision of it. The update service runs the compose
/// file it was built with, so an update through it can leave an installation behind. A change of that file that an
/// installation should get adds a sentence here and raises LUMEN_SETTINGS_REVISION there.
const SETTINGS: [&str; 1] = [
    "Nach einem Absturz startet der Serverdienst allein neu, ohne dass Aufgaben und Code die Verbindung verlieren.",
];

/// What the running installation lacks; `revision` is the number its compose file set, if it set one.
fn missing_settings(revision: Option<String>) -> &'static [&'static str] {
    let revision = revision.and_then(|r| r.parse::<usize>().ok()).unwrap_or(0);
    SETTINGS.get(revision..).unwrap_or_default()
}

fn socket() -> PathBuf {
    std::env::var_os("LUMEN_UPDATER_SOCKET")
        .unwrap_or_else(|| "/run/lumen-updater/control.sock".into())
        .into()
}

pub(crate) fn maintenance() -> bool {
    socket().with_file_name("maintenance").exists()
}

/// The 503 every write gets while an update or a recovery runs; reads stay available.
pub(crate) fn held(method: &Method, path: &str) -> Option<Response> {
    if !maintenance()
        || matches!(*method, Method::GET | Method::HEAD | Method::OPTIONS)
        || path.starts_with("/api/server-updates")
    {
        return None;
    }
    let mut response = ApiError(StatusCode::SERVICE_UNAVAILABLE, MAINTENANCE).into_response();
    response
        .headers_mut()
        .insert("retry-after", "30".parse().expect("constant header"));
    Some(response)
}

async fn exchange(body: Value) -> Result<Value, ApiError> {
    let answer = tokio::time::timeout(Duration::from_secs(10), async {
        let stream = tokio::net::UnixStream::connect(socket()).await.ok()?;
        let (read, mut write) = stream.into_split();
        let mut line = serde_json::to_vec(&body).ok()?;
        line.push(b'\n');
        write.write_all(&line).await.ok()?;
        let mut answer = Vec::new();
        BufReader::new(read.take(262_144))
            .read_until(b'\n', &mut answer)
            .await
            .ok()?;
        serde_json::from_slice::<Value>(&answer).ok()
    })
    .await
    .ok()
    .flatten()
    .ok_or(UNREACHABLE)?;
    if answer["ok"] != json!(true) {
        let detail = answer["error"].as_str().unwrap_or(REJECTED);
        return Err(carried(StatusCode::CONFLICT, detail, REJECTED));
    }
    answer.get("data").cloned().ok_or(UNREACHABLE)
}

pub(crate) async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &Method::GET)
        .await?
        .commit()
        .await?;
    if !socket().exists() {
        let manager = manager(
            std::env::var("LUMEN_DEPLOYMENT_MANAGER").ok(),
            std::env::var_os("KUBERNETES_SERVICE_HOST").is_some(),
        );
        return Ok(Json(json!({"available": false, "manager": manager})));
    }
    // Said by the application, not the update service: an old service stays old.
    let mut status = exchange(json!({"action": "status"})).await?;
    let missing = missing_settings(std::env::var("LUMEN_SETTINGS_REVISION").ok());
    if let Some(status) = status.as_object_mut().filter(|_| !missing.is_empty()) {
        status.insert("settings_missing".into(), json!(missing));
    }
    Ok(Json(status))
}

/// Who updates an installation without the Docker update service: a Kubernetes pod (the kubelet
/// sets KUBERNETES_SERVICE_HOST in every container) stays with its cluster manager.
fn manager(explicit: Option<String>, kubernetes: bool) -> String {
    explicit.unwrap_or_else(|| if kubernetes { "helm" } else { "docker" }.into())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "lowercase")]
enum Step {
    Check,
    Download,
    Install,
    Rollback,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Action {
    action: Step,
    #[serde(default)]
    sequence: Option<u64>,
}

pub(crate) async fn action(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    let body: Action = serde_json::from_slice(&body).map_err(|_| crate::api::invalid())?;
    if body.sequence.is_some_and(|s| s == 0 || s > i64::MAX as u64) {
        return Err(crate::api::invalid());
    }
    let (name, chosen) = match body.action {
        Step::Check => ("check", false),
        Step::Download => ("download", false),
        Step::Install => ("install", true),
        Step::Rollback => ("rollback", true),
    };
    if chosen != body.sequence.is_some() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Installation und Rückwechsel benötigen die gewählte Versionsnummer.",
        ));
    }
    let mut request = json!({"action": name});
    if let Some(sequence) = body.sequence {
        request["sequence"] = json!(sequence);
    }
    Ok(Json(exchange(request).await?))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "lowercase")]
enum Mode {
    Notify,
    Download,
    Automatic,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Policy {
    mode: Mode,
    hour: u8,
}

pub(crate) async fn policy(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &Method::PUT)
        .await?
        .commit()
        .await?;
    let body: Policy = serde_json::from_slice(&body).map_err(|_| crate::api::invalid())?;
    if body.hour > 23 {
        return Err(crate::api::invalid());
    }
    let mode = match body.mode {
        Mode::Notify => "notify",
        Mode::Download => "download",
        Mode::Automatic => "automatic",
    };
    Ok(Json(
        exchange(json!({"action": "policy", "mode": mode, "hour": body.hour})).await?,
    ))
}

/// The worker's clock: one durable notice per release in each active administrator's inbox,
/// with their own delivery preferences. A newer release or an installed one settles older notices.
pub(crate) async fn notify_administrators(db: &Database) -> Result<(), ApiError> {
    if !socket().exists() {
        return Ok(());
    }
    let Ok(status) = exchange(json!({"action": "status"})).await else {
        return Ok(());
    };
    let Some(candidate) = status.get("candidate").filter(|c| c.is_object()) else {
        return Ok(());
    };
    let sequence = candidate["sequence"]
        .as_u64()
        .ok_or_else(crate::api::invalid)?;
    let version = candidate["version"].as_str().unwrap_or_default();
    let key = format!("server-update:{sequence}");
    let installed = status["current"]["sequence"].as_u64() == Some(sequence);
    let held = status["held_sequence"].as_u64() == Some(sequence);
    // The administrator's own way back is no disturbance: nothing to report about the version left.
    let chosen = held && status["held_by_choice"].as_bool() == Some(true);
    let mut tx = db.worker_transaction().await?;
    let admins: Vec<uuid::Uuid> = sqlx::query_scalar("SELECT id FROM users WHERE admin AND active")
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    for user in admins {
        let mut tx = db.worker_actor(user).await?;
        sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=$1 AND source_key LIKE 'server-update:%' AND source_key!=$2 AND NOT resolved")
            .bind(user).bind(&key).execute(tx.connection()).await?;
        if installed || chosen {
            sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=$1 AND source_key=$2 AND NOT resolved")
                .bind(user).bind(&key).execute(tx.connection()).await?;
        } else {
            let title = format!(
                "{}{version}",
                if held {
                    "Update angehalten: "
                } else {
                    "Neue Lumen-Version: "
                }
            );
            let body = format!(
                "Details unter Einstellungen → Server → Updates. {}",
                if held {
                    "Der bisherige Stand bleibt aktiv; diese Version wird nicht automatisch erneut installiert."
                } else {
                    "Vor der Installation werden Daten und Schlüssel gesichert."
                }
            );
            let delivery = crate::notification_delivery::settings(&mut tx).await?;
            crate::notification_delivery::publish(
                &mut tx,
                crate::notification_delivery::Notice {
                    task_id: None,
                    title: &title,
                    body: &body,
                    kind: if held { "problem" } else { "message" },
                    key: &key,
                    origin: json!({}),
                    attention: held,
                    proactive: false,
                    visible: jiff::Timestamp::now(),
                },
                &delivery,
            )
            .await?;
        }
        tx.commit().await?;
    }
    Ok(())
}

/// `lumen-backend update-probe protocol|health|active`, run by the update service inside the
/// API container: the maintenance protocol, the native API's own status answer, and the number
/// of running tasks and jobs that must finish before a switch.
pub async fn probe(arguments: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    match arguments {
        [what] if what == "protocol" => println!("{PROTOCOL}"),
        [what] if what == "health" => {
            let listen =
                std::env::var("LUMEN_RUST_LISTEN").unwrap_or_else(|_| "127.0.0.1:8090".into());
            let port = listen.rsplit_once(':').map_or("8090", |(_, port)| port);
            let response = reqwest::Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(10))
                .build()?
                .get(format!("http://127.0.0.1:{port}/api/status"))
                .send()
                .await?;
            if response.status() != reqwest::StatusCode::OK {
                return Err("API status is not ready".into());
            }
            serde_json::from_slice::<Value>(&response.bytes().await?)?;
        }
        [what] if what == "active" => {
            let url = std::env::var("LUMEN_DATABASE_URL")?;
            let origin = std::env::var("LUMEN_ORIGIN")?;
            let db = Database::connect(&url, &origin)
                .await
                .map_err(|_| "Database initialization failed")?;
            let mut tx = db
                .worker_transaction()
                .await
                .map_err(|_| "Database transaction failed")?;
            let running: i64 = sqlx::query_scalar("SELECT (SELECT count(*) FROM tasks WHERE state IN ('running','device_running','pause_requested')) + (SELECT count(*) FROM procrastinate_jobs WHERE status='doing')")
                .fetch_one(&mut *tx)
                .await?;
            tx.commit().await?;
            db.close().await;
            println!("{running}");
        }
        _ => return Err("Usage: lumen-backend update-probe protocol|health|active".into()),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{SETTINGS, manager, missing_settings};

    #[test]
    fn a_changed_compose_file_needs_a_settings_revision() {
        let compose = include_str!("../../deploy/container/compose.yaml");
        let shipped = format!("LUMEN_SETTINGS_REVISION: \"{}\"\n", SETTINGS.len());
        assert!(compose.contains(&shipped), "{shipped}");
        let digest: String = ring::digest::digest(&ring::digest::SHA256, compose.as_bytes())
            .as_ref()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        assert_eq!(
            digest, "8fa00ae13ae362430089825931ba69c39b0345dd36d131844c356487235883b9",
            "deploy/container/compose.yaml changed. An update through the update service does not bring it: \
             add a sentence to SETTINGS and raise LUMEN_SETTINGS_REVISION (not for a comment), then record the \
             new checksum here."
        );
        assert_eq!(missing_settings(None).len(), SETTINGS.len());
        assert_eq!(missing_settings(Some("x".into())).len(), SETTINGS.len());
        assert!(missing_settings(Some(SETTINGS.len().to_string())).is_empty());
        assert!(missing_settings(Some("999".into())).is_empty());
    }

    #[test]
    fn a_cluster_installation_is_never_offered_the_docker_updater() {
        assert_eq!(manager(None, false), "docker");
        assert_eq!(manager(None, true), "helm");
        assert_eq!(manager(Some("docker".into()), true), "docker");
    }
}
