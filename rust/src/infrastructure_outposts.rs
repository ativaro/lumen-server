//! Außenposten (block 2g, second stage).
//!
//! An outpost is the small program `lumen-outpost` (`rust/outpost`) in another network. It connects
//! to the server from inside, with the token the app showed once, asks for its next job
//! (`POST /api/infrastructure-outposts/{id}/next`, a long poll) and answers it (`…/done`). A system
//! at an outpost is reached only so. The server's guard decides as for any system (an approved
//! reading line or a Lesezugang; a changing line only as a step of a plan someone said yes to);
//! then the job carries the line, the pinned host key and, for a changing line, that plan with its
//! hash, which the outpost checks again (`lumen_outpost::admissible`). The outpost reaches the
//! system with its own SSH key, so no job carries a credential. Jobs wait in
//! `infrastructure_outpost_jobs` between the process that sends one (the API or the worker) and the
//! poll: an outpost that does not take a job within half a minute is not connected, and nothing was
//! sent; the call that sent a job removes it once answered. Revoked, its token is refused at once and
//! its waiting jobs go unsent.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    infrastructure_guides as guides,
    infrastructure_shares::{Need, OWNER_ONLY, enter},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use lumen_outpost::{Answer, Job};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::{Duration, Instant};
use uuid::Uuid;

/// How long an outpost may take to take a job before it counts as not connected.
const TAKE: Duration = Duration::from_secs(30);
/// How long one poll of an outpost waits for a job, and how often it looks.
const POLL: Duration = Duration::from_secs(25);
const LOOK: Duration = Duration::from_millis(400);
/// What is kept of an answer, as at the server's own SSH.
const OUTPUT: usize = 12 * 1024;

const KEY: ApiError = ApiError(
    StatusCode::UNAUTHORIZED,
    "Ungültiger oder widerrufener Außenposten-Schlüssel.",
);
const OTHER_KEY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Außenposten zeigt einen anderen SSH-Schlüssel als bei seiner ersten Verbindung.",
);
pub(crate) const NOT_CONNECTED: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Außenposten ist gerade nicht verbunden oder widerrufen. Nichts wurde gesendet.",
);
const UNCLEAR: ApiError = ApiError(
    StatusCode::GATEWAY_TIMEOUT,
    "Der Außenposten hat den Auftrag angenommen, aber nicht rechtzeitig geantwortet. Ob die Zeile lief, ist unklar.",
);
const NO_OUTPOST: ApiError = ApiError(StatusCode::NOT_FOUND, "Außenposten nicht gefunden.");
const POLLING: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieser Außenposten fragt schon. Ein Außenposten fragt immer nur einmal zugleich.",
);
const FULL: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Zu viele Außenposten fragen gerade. Bitte gleich erneut.",
);
/// At most this many polls wait at once in this process, and this many jobs for one outpost.
const POLLS: usize = 32;
const WAITING: i64 = 20;

/// The outposts whose poll waits right now, in this process: one at a time each.
static POLLING_NOW: std::sync::LazyLock<std::sync::Mutex<std::collections::HashSet<Uuid>>> =
    std::sync::LazyLock::new(Default::default);
static POLL_SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(POLLS);

/// The poll of one outpost, held while it waits; it frees its place when it ends.
struct Polling(Uuid);
impl Drop for Polling {
    fn drop(&mut self) {
        POLLING_NOW
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .remove(&self.0);
    }
}

/// Hands one job to an outpost of `owner` and waits for its answer. `Err(NOT_CONNECTED)`: nothing
/// was sent; `Err(UNCLEAR)`: it was taken, whether it ran is not known.
pub(crate) async fn send(owner: Uuid, outpost: Uuid, job: Job) -> Result<Answer, ApiError> {
    let db = Database::process().ok_or(NOT_CONNECTED)?;
    let id: Uuid = job.id.parse().map_err(|_| invalid())?;
    let seconds = job.seconds;
    let mut tx = db.mcp_actor(owner).await?;
    // A job is taken within half a minute or never: older ones, and answers nobody waits for any
    // more, go first. More than a few waiting means the outpost is not keeping up.
    sqlx::query("DELETE FROM infrastructure_outpost_jobs WHERE outpost_id=$1 AND (state='waiting' AND created<clock_timestamp()-interval '30 seconds' OR created<clock_timestamp()-interval '20 minutes')")
        .bind(outpost)
        .execute(tx.connection())
        .await?;
    let queued = sqlx::query("INSERT INTO infrastructure_outpost_jobs(id,outpost_id,user_id,job) SELECT $1,$2,lumen_uid(),$3 WHERE EXISTS(SELECT 1 FROM infrastructure_outposts WHERE id=$2 AND user_id=lumen_uid() AND revoked IS NULL) AND (SELECT count(*) FROM infrastructure_outpost_jobs WHERE outpost_id=$2 AND state='waiting')<$4")
        .bind(id)
        .bind(outpost)
        .bind(SqlJson(&job))
        .bind(WAITING)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if queued != 1 {
        return Err(NOT_CONNECTED);
    }
    tx.commit().await?;
    let begun = Instant::now();
    let mut taken = false;
    loop {
        tokio::time::sleep(LOOK).await;
        let mut tx = db.mcp_actor(owner).await?;
        let row: Option<(String, Option<SqlJson<Value>>)> =
            sqlx::query_as("SELECT state,answer FROM infrastructure_outpost_jobs WHERE id=$1")
                .bind(id)
                .fetch_optional(tx.connection())
                .await?;
        match row {
            // Revoked while it waited.
            None => return Err(if taken { UNCLEAR } else { NOT_CONNECTED }),
            Some((state, Some(SqlJson(answer)))) if state == "done" => {
                gone(&mut tx, id).await?;
                tx.commit().await?;
                return serde_json::from_value(answer).map_err(|_| UNCLEAR);
            }
            Some((state, _)) if state == "waiting" && begun.elapsed() > TAKE => {
                let removed = sqlx::query(
                    "DELETE FROM infrastructure_outpost_jobs WHERE id=$1 AND state='waiting'",
                )
                .bind(id)
                .execute(tx.connection())
                .await?
                .rows_affected();
                tx.commit().await?;
                if removed == 1 {
                    return Err(NOT_CONNECTED);
                }
            }
            Some((state, _)) if state == "taken" => {
                taken = true;
                if begun.elapsed() > TAKE + Duration::from_secs(seconds + 30) {
                    gone(&mut tx, id).await?;
                    tx.commit().await?;
                    return Err(UNCLEAR);
                }
            }
            Some(_) => {}
        }
    }
}

/// The job is answered or given up: it goes.
async fn gone(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("DELETE FROM infrastructure_outpost_jobs WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(())
}

fn bearer(headers: &HeaderMap) -> Result<&str, ApiError> {
    headers
        .get("authorization")
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
        .filter(|token| (32..=200).contains(&token.len()))
        .ok_or(KEY)
}

async fn outpost(
    db: &Database,
    id: Uuid,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    db.infrastructure_outpost(id, bearer(headers)?)
        .await
        .map_err(|error| match error {
            crate::access::Error::Database => ApiError::from(error),
            _ => KEY,
        })
}

/// A public SSH key as `ssh-keygen` writes it: `ssh-ed25519`, the key, an optional comment.
fn public_key(text: &str) -> bool {
    let mut words = text.split(' ');
    words.next() == Some("ssh-ed25519")
        && words.next().is_some_and(|key| {
            (60..=80).contains(&key.len())
                && key
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || "+/=".contains(c))
        })
        && words.all(|word| word.len() <= 100 && word.chars().all(|c| c.is_ascii_graphic()))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Hello {
    public_key: String,
    version: String,
}

/// `POST /api/infrastructure-outposts/{id}/next`: an outpost asks for its next job, with its token
/// as bearer only. Its first connection keeps its SSH key; a later other key is refused. Waits up
/// to 25 seconds; 204 without a job. Like the poll of a desktop it hands out to its caller alone and holds that caller's
/// place, so with no caller it stops (`telemetry::with_the_page`).
pub(crate) async fn next(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(hello): Json<Hello>,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(next_run(db, id, headers, hello)).await
}

async fn next_run(
    db: Database,
    id: Uuid,
    headers: HeaderMap,
    hello: Hello,
) -> Result<Response, ApiError> {
    let key = hello.public_key.trim();
    if !public_key(key) || hello.version.chars().count() > 40 {
        return Err(invalid());
    }
    let mut tx = outpost(&db, id, &headers).await?;
    let owner = tx.session.id;
    let held: String = sqlx::query_scalar("UPDATE infrastructure_outposts SET public_key=CASE WHEN public_key='' THEN $2 ELSE public_key END,version=left($3,40),seen=clock_timestamp() WHERE id=$1 AND user_id=lumen_uid() AND revoked IS NULL RETURNING public_key")
        .bind(id)
        .bind(key)
        .bind(&hello.version)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(KEY)?;
    tx.commit().await?;
    // The token is what lets an outpost in; the key it showed first only keeps a second program
    // with the same token from taking jobs unnoticed (its public half is no secret).
    if held != key {
        return Err(OTHER_KEY);
    }
    let _slot = POLL_SLOTS.try_acquire().map_err(|_| FULL)?;
    if !POLLING_NOW
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .insert(id)
    {
        return Err(POLLING);
    }
    let _polling = Polling(id);
    let begun = Instant::now();
    loop {
        let mut tx = db.mcp_actor(owner).await?;
        let job: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE infrastructure_outpost_jobs SET state='taken',taken=clock_timestamp() WHERE id=(SELECT j.id FROM infrastructure_outpost_jobs j JOIN infrastructure_outposts o ON o.id=j.outpost_id AND o.revoked IS NULL WHERE j.outpost_id=$1 AND j.state='waiting' AND j.created>clock_timestamp()-interval '30 seconds' ORDER BY j.created LIMIT 1 FOR UPDATE OF j SKIP LOCKED) RETURNING job")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        tx.commit().await?;
        if let Some(SqlJson(job)) = job {
            return Ok(([("cache-control", "no-store")], Json(job)).into_response());
        }
        if begun.elapsed() > POLL {
            return Ok(StatusCode::NO_CONTENT.into_response());
        }
        tokio::time::sleep(LOOK).await;
    }
}

/// `POST /api/infrastructure-outposts/{id}/done`: the outpost's answer to a job it took, bounded
/// as the server's own SSH output.
pub(crate) async fn done(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(mut answer): Json<Answer>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = outpost(&db, id, &headers).await?;
    answer.output = answer.output.chars().take(OUTPUT).collect();
    answer.detail = answer.detail.chars().take(500).collect();
    if answer.failure.as_deref().is_some_and(|failure| {
        !matches!(
            failure,
            "refused" | "host_key" | "denied" | "slow" | "unreachable"
        )
    }) {
        answer.failure = Some("unreachable".into());
    }
    let job: Uuid = answer.id.parse().map_err(|_| invalid())?;
    let saved = sqlx::query("UPDATE infrastructure_outpost_jobs SET state='done',answer=$3 WHERE id=$1 AND outpost_id=$2 AND state='taken'")
        .bind(job)
        .bind(id)
        .bind(SqlJson(&answer))
        .execute(tx.connection())
        .await?
        .rows_affected();
    if saved != 1 {
        return Err(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

/// The outposts of the Bestand, for the page: name, whether it is connected, its SSH key to enter on
/// the systems at its site and the systems it reaches. Never its token.
pub(crate) async fn listed(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',o.id,'name',o.name,'public_key',o.public_key,'version',o.version,'created',o.created,'created_name',o.created_name,'seen',o.seen,'connected',coalesce(o.revoked IS NULL AND o.seen>now()-interval '1 minute',false),'revoked',o.revoked,'revoked_name',o.revoked_name,'systems',(SELECT coalesce(jsonb_agg(s.id ORDER BY s.name),'[]'::jsonb) FROM infrastructure_systems s WHERE s.outpost_id=o.id)) FROM infrastructure_outposts o WHERE o.user_id=lumen_uid() ORDER BY o.revoked IS NOT NULL,o.name")
        .fetch_all(tx.connection())
        .await?;
    Ok(json!(rows.into_iter().map(|row| row.0).collect::<Vec<_>>()))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Made {
    name: String,
}

/// `POST /api/infrastructure/outposts`: a new outpost, by whoever manages the Bestand, in the
/// browser. The answer shows its token and `outpost.json` once; only the token's hash is kept: with no
/// caller to receive it no outpost is made, and its name stays free (`telemetry::with_the_page`).
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(create_run(db, request)).await
}

async fn create_run(db: Database, request: Request) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Made = serde_json::from_value(value).map_err(|_| invalid())?;
    let name = body.name.trim();
    if !(1..=80).contains(&name.chars().count()) || name.chars().any(char::is_control) {
        return Err(invalid());
    }
    let origin = db.request_address(&headers).await?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    // Its token is a credential of the Bestand: only the person it belongs to gets one.
    let person = enter(&mut tx, &uri, Need::Manage).await?;
    if person.owner.is_some() {
        return Err(OWNER_ONLY);
    }
    let token = {
        use base64::Engine;
        use ring::rand::SecureRandom;
        let mut bytes = [0; 32];
        ring::rand::SystemRandom::new()
            .fill(&mut bytes)
            .map_err(|_| invalid())?;
        base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
    };
    let id = Uuid::new_v4();
    let made = sqlx::query("INSERT INTO infrastructure_outposts(id,user_id,name,token_hash,created_name) SELECT $1,lumen_uid(),$2,$3,left($4,200) WHERE (SELECT count(*) FROM infrastructure_outposts WHERE user_id=lumen_uid() AND revoked IS NULL)<20 ON CONFLICT(user_id,name) DO NOTHING")
        .bind(id)
        .bind(name)
        .bind(crate::access::digest(&token))
        .bind(&person.name)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if made != 1 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diesen Namen gibt es schon, oder es sind schon 20 Außenposten.",
        ));
    }
    tx.commit().await?;
    Ok((
        [("cache-control", "no-store")],
        Json(json!({"id":id,"name":name,"token":token,"config":{"server":origin,"id":id}})),
    )
        .into_response())
}

/// `DELETE /api/infrastructure/outposts/{id}`: revoked at once, by whoever manages the Bestand. Its
/// token is refused from the next poll on and its waiting jobs go unsent; it is never taken again.
pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let person = enter(&mut tx, &uri, Need::Manage).await?;
    let gone = sqlx::query("UPDATE infrastructure_outposts SET revoked=now(),revoked_name=left($2,200) WHERE id=$1 AND user_id=lumen_uid() AND revoked IS NULL")
        .bind(id)
        .bind(&person.name)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if gone != 1 {
        return Err(NO_OUTPOST);
    }
    sqlx::query("DELETE FROM infrastructure_outpost_jobs WHERE outpost_id=$1 AND state='waiting'")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Where {
    hostname: String,
    port: u16,
}

/// An outpost of the caller's own Bestand that is not revoked and has connected once: its SSH key.
pub(crate) async fn usable(tx: &mut RequestTransaction, id: Uuid) -> Result<String, ApiError> {
    let key: Option<String> = sqlx::query_scalar("SELECT public_key FROM infrastructure_outposts WHERE id=$1 AND user_id=lumen_uid() AND revoked IS NULL")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    match key {
        Some(key) if !key.is_empty() => Ok(key),
        Some(_) => Err(ApiError(
            StatusCode::CONFLICT,
            "Der Außenposten hat sich noch nie verbunden. Starte zuerst das Programm am Standort.",
        )),
        None => Err(NO_OUTPOST),
    }
}

/// `POST /api/infrastructure/outposts/{id}/scan`: the host key a system at the outpost's site shows,
/// read by the outpost, for the person who enters the system to compare. Nothing is kept.
pub(crate) async fn scan(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Where = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    if enter(&mut tx, &uri, Need::Manage).await?.owner.is_some() {
        return Err(OWNER_ONLY);
    }
    crate::coderun::targets::address(
        &json!({"hostname":body.hostname,"port":body.port,"user":"lumen"}),
    )
    .map_err(|_| invalid())?;
    usable(&mut tx, id).await?;
    let owner = tx.session.id;
    tx.commit().await?;
    let job = Job {
        id: Uuid::new_v4().to_string(),
        system: Uuid::nil().to_string(),
        host: body.hostname.clone(),
        port: body.port,
        user: "lumen".into(),
        host_key: String::new(),
        line: String::new(),
        kind: "scan".into(),
        plan: None,
        seconds: 20,
        whole: false,
    };
    let answer = send(owner, id, job).await?;
    let mut keys: Vec<String> = answer
        .output
        .lines()
        .filter_map(|line| {
            let mut words = line.split_ascii_whitespace().skip(1);
            crate::coderun::targets::host_key(&format!("{} {}", words.next()?, words.next()?))
        })
        .collect();
    keys.sort_by_key(|key| match key.split(' ').next() {
        Some("ssh-ed25519") => 0,
        Some("ssh-rsa") => 2,
        _ => 1,
    });
    let key = keys.into_iter().next().ok_or(ApiError(
        StatusCode::BAD_GATEWAY,
        "Das System hat dem Außenposten keinen brauchbaren SSH-Host-Schlüssel gezeigt. Prüfe Adresse und Port.",
    ))?;
    Ok(Json(
        json!({"host_key":key,"fingerprint":crate::coderun::targets::fingerprint(&key)}),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_outpost_shows_one_ed25519_key_and_nothing_else() {
        assert!(public_key(
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv6dq1F0Cd0rVb2b8Gm9fQe1u2Z9mBDpWdQe3xJx3sZ lumen-outpost"
        ));
        assert!(!public_key("ssh-rsa AAAAB3NzaC1yc2E lumen"));
        assert!(!public_key(
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv6dq1F0Cd0rVb2b8Gm9fQe1u2Z9mBDpWdQe3xJx3sZ\nx"
        ));
    }
}
