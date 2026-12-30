//! Admin-only bridge to the isolated update service (`updater/`): over its local Unix socket, or over TCP where
//! `LUMEN_UPDATER_ADDRESS` names it (a cluster). The backend holds no registry credentials, signing key or Docker
//! socket. The service's persistent maintenance marker blocks writes here and holds everything that would write on
//! its own: the worker, the push sender and what the API files or catches up by itself (`opened`).

mod backup_clock;
mod backups;
mod managed;
mod objects;
use crate::held::Watched as _;
pub use managed::running;
use std::path::PathBuf;
use std::time::Duration;

use axum::Json;
use axum::body::Bytes;
use axum::extract::State;
use axum::http::{HeaderMap, Method, StatusCode};
use axum::response::{IntoResponse, Response};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};

use crate::access::Database;
use crate::api::{ApiError, carried};

/// The maintenance protocol the update service checks before every switch.
pub const PROTOCOL: u32 = 1;
const UNREACHABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Updates sind gerade nicht erreichbar. Bitte später noch einmal versuchen.",
);
const REJECTED: &str = "Das wurde nicht angenommen. Bitte noch einmal versuchen.";
pub(crate) const MAINTENANCE: &str =
    "Lumen installiert gerade ein Update. Bitte gleich noch einmal versuchen.";

fn socket() -> PathBuf {
    std::env::var_os("LUMEN_UPDATER_SOCKET")
        .unwrap_or_else(|| "/run/lumen-updater/control.sock".into())
        .into()
}

pub(crate) fn maintenance() -> bool {
    socket().with_file_name("maintenance").exists()
}

/// Waits until Lumen has opened after an update or a recovery. What writes on its own in the API waits here, as the
/// worker and the push sender do, so that a way back loses nothing.
pub(crate) async fn opened() {
    while maintenance() {
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}

/// The 503 every write gets while an update or a recovery runs; reads stay available.
pub fn held(method: &Method, path: &str) -> Option<Response> {
    if !maintenance()
        || matches!(*method, Method::GET | Method::HEAD | Method::OPTIONS)
        || path.starts_with("/api/server-updates")
    {
        return None;
    }
    let mut response = ApiError(StatusCode::SERVICE_UNAVAILABLE, MAINTENANCE).into_response();
    let headers = response.headers_mut();
    headers.insert("retry-after", "30".parse().expect("constant header"));
    // The answer does not wait for the body, and the connection ends with what was left unread: say so.
    headers.insert("connection", "close".parse().expect("constant header"));
    Some(response)
}

/// Where the update service of a cluster listens; without an address it is reached on its socket.
fn service_address() -> Option<String> {
    std::env::var("LUMEN_UPDATER_ADDRESS")
        .ok()
        .filter(|address| !address.is_empty())
}

/// Whether this installation has an update service at all; one that it has may be silent for a moment.
pub(crate) fn has_service() -> bool {
    service_address().is_some() || socket().exists()
}

/// What is sent to the update service and its one line of answer.
async fn ask(
    mut stream: impl AsyncRead + AsyncWrite + Unpin,
    request: &[u8],
    limit: u64,
) -> Option<Value> {
    stream.write_all(request).await.ok()?;
    let mut answer = Vec::new();
    BufReader::new(stream.take(limit))
        .read_until(b'\n', &mut answer)
        .await
        .ok()?;
    serde_json::from_slice(&answer).ok()
}

pub(crate) fn local_installation() -> bool {
    service_address().is_none() && !managed_installation()
}

pub(crate) fn backup_service() -> bool {
    !managed_installation() && has_service()
}

pub(crate) fn restoring() -> bool {
    std::fs::read(socket().with_file_name("setup-restore")).is_ok_and(|v| v == b"running")
}

pub(crate) async fn exchange(body: Value) -> Result<Value, ApiError> {
    let backup = body["action"] == "backup";
    let answer = tokio::time::timeout(Duration::from_secs(if backup { 120 } else { 10 }), async {
        let mut line = serde_json::to_vec(&body).ok()?;
        line.push(b'\n');
        match service_address() {
            // Over the network the service asks who calls: its word first, on a line of its own.
            Some(address) => {
                let word = crate::server_key::updater_token()?;
                let request = [format!("{word}\n").into_bytes(), line].concat();
                ask(
                    tokio::net::TcpStream::connect(address).await.ok()?,
                    &request,
                    if backup { u64::MAX } else { 262_144 },
                )
                .await
            }
            // A local backup response may include every name missing from the selected snapshot.
            None => {
                ask(
                    tokio::net::UnixStream::connect(socket()).await.ok()?,
                    &line,
                    if backup { u64::MAX } else { 262_144 },
                )
                .await
            }
        }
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

pub async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = crate::backups_admin::admin(&db, &headers, &Method::GET).await?;
    let owner = tx.session.id;
    tx.commit().await?;
    let mut value = read_status().await?;
    // What runs here is known without an offer too. Not in `read_status`: the notice to the administrators reads that.
    name_build(&mut value, running());
    if value["planning"] == true {
        let calls = crate::livekit::conversations().await;
        let mut tx = db.worker_transaction().await?;
        value["active"] = json!(active(&mut tx, calls).await?);
        // Only the administrator's own paired computers, never other users' names or inventory.
        value["devices"]=json!(sqlx::query_scalar::<_,sqlx::types::Json<Value>>("SELECT jsonb_build_object('name',name,'version',inventory->>'lumen','seen',inventory_seen) FROM devices WHERE user_id=$1 AND kind='desktop' AND NOT removed AND NOT revoked AND disconnected_at IS NULL ORDER BY name")
            .bind(owner).fetch_all(&mut *tx).await?);
        tx.commit().await?;
    }
    Ok(Json(value))
}

/// The commit of this program in an answer to the person, as `revision`; nothing where the build does not know it.
pub fn name_build(answer: &mut Value, revision: Option<&str>) {
    if let Some(revision) = revision {
        answer["revision"] = json!(revision);
    }
}

pub(crate) fn cluster_installation() -> bool {
    service_address().is_some() || managed_installation()
}

/// A cluster whose offers are pushed in (`managed`): one without the update service.
fn managed_installation() -> bool {
    service_address().is_none()
        && manager(
            std::env::var("LUMEN_DEPLOYMENT_MANAGER").ok(),
            std::env::var_os("KUBERNETES_SERVICE_HOST").is_some(),
        ) == "helm"
}

async fn read_status() -> Result<Value, ApiError> {
    if managed_installation() {
        return managed::request(None).await;
    }
    if !has_service() {
        return Ok(json!({"available":false,"manager":"docker"}));
    }
    exchange(json!({"action":"status"})).await
}

/// A switch must wait for the current write, including its temporary file.
/// Leave the next photo queued once a booked window is open or an operation
/// holds the service, before it can set the maintenance marker. Until the
/// window opens, and while the service only looks for a version or loads it,
/// nothing switches and photo work goes on.
pub(crate) async fn hold_photos() -> bool {
    maintenance()
        || restoring()
        || read_status().await.is_ok_and(|status| {
            let now = jiff::Timestamp::now().as_second();
            status["plan"]["start"]
                .as_i64()
                .is_some_and(|start| start <= now)
                || status["busy"] == true
                    && !matches!(status["phase"].as_str(), Some("checking" | "downloading"))
        })
}

/// Who updates an installation without the Docker update service: a Kubernetes pod (the kubelet
/// sets KUBERNETES_SERVICE_HOST in every container) stays with its cluster manager.
fn manager(explicit: Option<String>, kubernetes: bool) -> String {
    explicit.unwrap_or_else(|| if kubernetes { "helm" } else { "docker" }.into())
}

#[derive(Deserialize, serde::Serialize)]
#[serde(tag = "action", deny_unknown_fields, rename_all = "lowercase")]
enum Action {
    Check {},
    Download {},
    Install {
        sequence: u64,
    },
    Rollback {
        sequence: u64,
    },
    Schedule {
        offer: String,
        start: Option<i64>,
        confirmed: bool,
    },
    Cancel {
        id: String,
    },
}

pub async fn action(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    let body: Action = serde_json::from_slice(&body).map_err(|_| crate::api::invalid())?;
    match &body {
        Action::Install { sequence } | Action::Rollback { sequence }
            if *sequence == 0 || *sequence > i64::MAX as u64 =>
        {
            return Err(crate::api::invalid());
        }
        Action::Schedule {
            offer, confirmed, ..
        } if !confirmed || offer.is_empty() || offer.len() > 64 => {
            return Err(crate::api::invalid());
        }
        Action::Cancel { id } if id.is_empty() || id.len() > 48 => {
            return Err(crate::api::invalid());
        }
        _ => (),
    }
    if managed_installation() {
        return managed::request(Some(body)).await.map(Json);
    }
    // A legacy manager has no booking interface. New services only accept the
    // unconfirmed command from the operator on the host.
    if matches!(body, Action::Install { .. }) && read_status().await?["planning"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte das Update bestätigen.",
        ));
    }
    Ok(Json(exchange(json!(body)).await?))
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
    zone: Option<String>,
}

pub async fn policy(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &Method::PUT)
        .await?
        .commit()
        .await?;
    let body: Policy = serde_json::from_slice(&body).map_err(|_| crate::api::invalid())?;
    if managed_installation() || body.hour > 23 {
        return Err(crate::api::invalid());
    }
    let mode = match body.mode {
        Mode::Notify => "notify",
        Mode::Download => "download",
        Mode::Automatic => "automatic",
    };
    let mut request = json!({"action": "policy", "mode": mode, "hour": body.hour});
    if let Some(zone) = body.zone {
        jiff::tz::TimeZone::get(&zone).map_err(|_| crate::api::invalid())?;
        request["zone"] = json!(zone);
    }
    Ok(Json(exchange(request).await?))
}

/// The worker's clock: one durable notice per release in each active administrator's inbox,
/// with their own delivery preferences. A newer release or an installed one settles older notices.
pub(crate) async fn notify_administrators(db: &Database) -> Result<(), ApiError> {
    let status = read_status().await;
    if !managed_installation() {
        backups::notify(db, status.as_ref().is_ok_and(|s| s["available"] != false)).await?;
    }
    let Ok(status) = status else {
        return Ok(());
    };
    let candidate = status.get("candidate").filter(|c| c.is_object());
    // A cluster without the update service has no offer left (way back, install from elsewhere), and neither has a
    // service without a channel once the offer handed in has run out: nobody brings a new one. Settle their notices.
    if candidate.is_none() && status["manager"] != "helm" && status["channel"] != false {
        return Ok(());
    }
    let sequence = match candidate {
        Some(c) => c["sequence"].as_u64().ok_or_else(crate::api::invalid)?,
        None => 0,
    };
    let version = candidate
        .and_then(|c| c["version"].as_str())
        .unwrap_or_default();
    // Installed daily, Lumen tries again tomorrow by itself. An hour picked by hand ends the daily one.
    let missed = status["mode"] != "automatic"
        && (status["phase"] == "missed"
            || (status["outcome"] == "missed" && status["plan"].is_null()));
    let key = if missed {
        format!(
            "server-update:{sequence}:{}",
            status["last_plan"]["id"].as_str().unwrap_or_default()
        )
    } else {
        format!("server-update:{sequence}")
    };
    // In a cluster a failed switch stays a problem also while the new version runs. The compose update service
    // says "failed" after any check that did not get through, with the installed version as its offer.
    let installed = candidate.is_none()
        || (status["current"]["sequence"].as_u64() == Some(sequence)
            && !(status["manager"] == "helm" && status["phase"] == "failed"));
    let held = missed
        || (status["manager"] == "helm" && status["phase"] == "failed")
        || status["held_sequence"].as_u64() == Some(sequence);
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
            // A cluster names a version by its commit, which tells a person nothing.
            let named = candidate
                .and_then(|c| c["revision"].as_str())
                .zip(version.rsplit(' ').next())
                .is_none_or(|(revision, last)| !revision.starts_with(last));
            let title = format!(
                "{}{}",
                if missed {
                    "Update nicht installiert"
                } else if held {
                    "Update angehalten"
                } else {
                    "Neue Lumen-Version"
                },
                if named && !version.is_empty() {
                    format!(": {version}")
                } else {
                    String::new()
                }
            );
            let body = format!(
                "Details unter Einstellungen → Verwaltung → Serverupdates. {}",
                if missed && status["reason"].is_object() {
                    "Auf der Seite steht, warum."
                } else if missed {
                    "Die gewählte Zeit ist vorbei. Installiere das Update, wenn es dir passt."
                } else if held && status["manager"] == "helm" {
                    "Das Update wurde nicht bestätigt. Wer deinen Server betreut, sollte nachsehen."
                } else if held {
                    "Diese Version wird nicht von selbst noch einmal installiert."
                } else if status["manager"] == "kubernetes" {
                    "Lumen kopiert die Datenbank auf demselben Datenbankserver. Dateien werden nicht mitgesichert."
                } else {
                    "Lumen ist dabei kurz nicht erreichbar. Vorher sichert Lumen, was es für den Weg zurück braucht."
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

/// What runs right now and a restart would cut off. What waits for a person or for a computer to take it over, is paused
/// or has failed does not count, and a state that a crash could leave behind counts only while it is fresh, so that no
/// stale row holds an update for good. A step of a code run with a model call is a task; a delay waits in the database.
const ACTIVE: &str = "SELECT \
    (SELECT count(*) FROM tasks WHERE state IN ('running','device_running','pause_requested')) \
  + (SELECT count(*) FROM procrastinate_jobs WHERE status='doing') \
  + (SELECT count(*) FROM routines WHERE check_pending->>'after' IS NULL \
        AND coalesce(check_pending->>'sent',check_pending->>'attempted')::timestamptz>=clock_timestamp()-make_interval(secs=>$1)) \
  + (SELECT count(*) FROM code_block_runs b JOIN users u ON u.id=b.owner_id WHERE u.active AND b.state='running' \
        AND b.value->'plan'->>'version'='3' AND b.value->'steps'->b.cursor->>'task_id' IS NULL \
        AND b.value->'steps'->b.cursor->>'until' IS NULL \
        AND coalesce((b.value->>'model_wait_until')::timestamptz<=clock_timestamp(),true) \
        AND b.updated>clock_timestamp()-interval '15 minutes') \
  + (SELECT count(*) FROM chat_meetings WHERE ended IS NULL AND id=ANY($2)) \
  + (SELECT count(*) FROM drive_uploads WHERE NOT completed AND updated>clock_timestamp()-interval '30 minutes') \
  + (SELECT count(*) FROM devices WHERE NOT revoked AND backup_state='running' AND backup_seen>clock_timestamp()-interval '15 minutes') \
  + (SELECT count(*) FROM infrastructure_proposals WHERE state='executing' AND started>clock_timestamp()-interval '12 minutes') \
  + (SELECT count(*) FROM acts WHERE state IN ('executing','undoing') AND coalesce(decided,created)>clock_timestamp()-interval '8 minutes') \
  + (SELECT count(*) FROM service_calls WHERE state='executing' AND started>clock_timestamp()-interval '2 minutes') \
  + (SELECT count(*) FROM vault_use_requests WHERE state='executing' AND started>clock_timestamp()-interval '2 minutes')";

/// The number the update service waits for, and the page shows: `ACTIVE` and the meeting recordings still handed in.
/// Check the room service before borrowing a database connection.
async fn active(
    connection: &mut sqlx::PgConnection,
    calls: Vec<uuid::Uuid>,
) -> Result<i64, sqlx::Error> {
    let stored: i64 = sqlx::query_scalar(ACTIVE)
        .bind(crate::look::standstill().as_secs_f64())
        .bind(calls)
        .fetch_one(connection)
        .await?;
    Ok(stored + crate::meeting_recording::running() as i64)
}

async fn probe_active() -> Result<i64, Box<dyn std::error::Error>> {
    let url = std::env::var("LUMEN_DATABASE_URL")?;
    let origin = std::env::var("LUMEN_ORIGIN")?;
    let db = Database::connect(&url, &origin)
        .await
        .map_err(|_| "Database initialization failed")?;
    let calls = crate::livekit::conversations().await;
    let mut tx = db
        .worker_transaction()
        .await
        .map_err(|_| "Database transaction failed")?;
    let running = active(&mut tx, calls).await?;
    tx.commit().await?;
    db.close().await;
    Ok(running)
}

/// `lumen-backend update-probe protocol|health|active`, run by the update service inside the
/// API container: the maintenance protocol, the native API's own status answer, and the number
/// of things running that must finish before a switch.
pub async fn probe(arguments: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    match arguments {
        [what] if what == "server-history" => {
            println!("{}", crate::code_runtime::history::archived())
        }
        [what] if what == "server-backup" => backups::command().await?,
        [what] if what == "server-objects" => objects::command(None).await?,
        [what, one] if what == "server-objects" => objects::command(Some(one)).await?,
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
                .watched()
                .send()
                .await?;
            if response.status() != reqwest::StatusCode::OK {
                return Err("API status is not ready".into());
            }
            serde_json::from_slice::<Value>(&response.bytes().await?)?;
            // Older releases check health silently. Identify a release that can
            // still manage private connections before the updater opens it.
            println!("server-remote");
        }
        [what] if what == "active" => println!("{}", probe_active().await?),
        [what] if what == "capacity" => crate::inbox_bridge::pool::command().await?,
        [what] if what == "bridges" => println!("{}", crate::inbox_bridge::update_check().await?),
        [what] if what == "managed" => managed::command().await?,
        _ => {
            return Err(
                "Usage: lumen-backend update-probe protocol|health|active|managed|bridges|capacity"
                    .into(),
            );
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{manager, name_build};
    use serde_json::json;

    #[test]
    fn the_running_build_is_named_also_without_an_offer() {
        let mut answer = json!({"available":false,"manager":"helm"});
        name_build(&mut answer, None);
        assert_eq!(answer, json!({"available":false,"manager":"helm"}));
        name_build(&mut answer, Some("abc"));
        assert_eq!(
            answer,
            json!({"available":false,"manager":"helm","revision":"abc"})
        );
    }

    #[test]
    fn a_cluster_installation_is_never_offered_the_docker_updater() {
        assert_eq!(manager(None, false), "docker");
        assert_eq!(manager(None, true), "helm");
        assert_eq!(manager(Some("docker".into()), true), "docker");
    }
}
