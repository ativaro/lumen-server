//! Code library block runs, previews and drafts share the native runner of linked Code actions.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    code_authoring::input,
    code_library::{Route, begin, bound, identity, locked},
    project_code::{ActionSource, CodeTask},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use futures_util::FutureExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ablauf inzwischen geändert oder nicht verfügbar.",
);
const EDITED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Gespeicherter Ablauf geändert. Diesen Durchlauf abbrechen und neu starten.",
);
const UNCONFIGURED: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Bitte alle Bausteine und Ziele einrichten.",
);
const REPLAYED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auftrags-ID wurde bereits anders verwendet.",
);
pub(crate) const STALE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Durchlauf inzwischen geändert. Bitte neu laden.",
);

pub(crate) fn digest(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
/// Maintenance stops new work; pausing and cancelling stay available.
pub(crate) fn maintained() -> Result<(), ApiError> {
    if std::env::var("LUMEN_CODE_EVENTS").is_ok_and(|v| v != "true") {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Automationen werden gerade gewartet. Bitte später erneut versuchen.",
        ));
    }
    Ok(())
}
/// An incomplete selection keeps the editor's established setup message.
fn configured(error: ApiError) -> ApiError {
    if error.0 == StatusCode::UNPROCESSABLE_ENTITY && error.1 == invalid().1 {
        UNCONFIGURED
    } else {
        error
    }
}
fn version(item: &Value) -> Option<i64> {
    serde_json::from_str::<Value>(item["definition"]["flow"].as_str().unwrap_or("{}"))
        .ok()?
        .get("version")?
        .as_i64()
}
pub async fn record(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(e) FROM code_library e WHERE id=$1 AND purged IS NULL")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    Ok(row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Sammlungseintrag nicht gefunden.",
        ))?
        .0)
}
pub(crate) fn proof(item: &Value, grant: Option<(Uuid, i32)>) -> Result<CodeTask, ApiError> {
    Ok(CodeTask {
        entry: identity(item["id"].as_str().ok_or_else(invalid)?)?,
        revision: item["revision"].as_i64().ok_or_else(invalid)? as i32,
        device: grant,
        library: true,
    })
}
fn automation(item: &Value, revision: i64) -> Result<(), ApiError> {
    if item["kind"] != "automation" || item["archived"] == true || item["revision"] != revision {
        return Err(UNAVAILABLE);
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Revision {
    revision: i64,
}
pub async fn preview(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request).await?;
    let id = identity(&id)?;
    let body: Revision = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Runs).await?;
    let (_, grant) = bound(&mut tx).await?;
    let item = record(&mut tx, id).await?;
    automation(&item, body.revision)?;
    let value = crate::code_flow::preview(&mut tx, &item, &proof(&item, grant)?)
        .await
        .map_err(configured)?;
    tx.commit().await?;
    Ok(Json(value))
}

pub async fn runs(
    State(db): State<Database>,
    Path(id): Path<String>,
    Query(params): Query<HashMap<String, String>>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let selected = params
        .get("selected")
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let again = || viewer(&db, &headers, &Method::GET, &uri, id).boxed();
    let mut tx = again().await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r WHERE entry_id=$1 AND (state NOT IN ('completed','cancelled') OR id=$2 OR id IN (SELECT id FROM code_block_runs WHERE entry_id=$1 ORDER BY created DESC,id DESC LIMIT 5)) ORDER BY created DESC,id DESC")
        .bind(id).bind(selected).fetch_all(tx.connection()).await?;
    let mut result = Vec::with_capacity(rows.len());
    for row in rows {
        let (next, run) = crate::code_flow::public(&db, tx, &again, row.0).await?;
        tx = next;
        result.push(run);
    }
    tx.commit().await?;
    Ok(Json(json!(result)))
}

/// Who may look at the runs of this entry, proven on a new transaction.
async fn viewer(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
    id: Uuid,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = begin(db, headers, method, uri, Route::Runs).await?;
    bound(&mut tx).await?;
    record(&mut tx, id).await?;
    Ok(tx)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Start {
    revision: i64,
    #[serde(default = "testing")]
    testing: bool,
    #[serde(default)]
    input: String,
    idempotency_key: String,
}
fn testing() -> bool {
    true
}
/// The row of an earlier run with this key, as saved: the caller shows it through `code_flow::public`.
pub(crate) async fn replay(
    tx: &mut RequestTransaction,
    id: Uuid,
    body: &Start,
) -> Result<Option<Value>, ApiError> {
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM code_block_runs r WHERE entry_id=$1 AND idempotency_key=$2",
    )
    .bind(id)
    .bind(&body.idempotency_key)
    .fetch_optional(tx.connection())
    .await?;
    let Some(SqlJson(old)) = old else {
        return Ok(None);
    };
    if old["testing"] != body.testing
        || old["value"]["initial"] != body.input
        || old["entry_revision"] != body.revision
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Durchlauf-ID wurde bereits anders verwendet.",
        ));
    }
    Ok(Some(old))
}
pub(crate) fn admitted(item: &Value, body: &Start) -> Result<Option<Value>, ApiError> {
    automation(item, body.revision)?;
    if version(item) == Some(3) && !body.input.is_empty() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die Eingabe im Startbaustein bearbeiten und speichern.",
        ));
    }
    let plan = crate::code_plan::parse(item["definition"]["flow"].as_str().unwrap_or(""))
        .map_err(|_| UNCONFIGURED)?;
    if plan["version"] != 3 {
        return Ok(None);
    }
    let source = crate::code_plan::config(&plan["nodes"][0]).map_err(|_| UNCONFIGURED)?;
    Ok(matches!(
        source["trigger"]["kind"].as_str(),
        Some("message" | "calendar" | "service")
    )
    .then_some(source))
}
pub async fn start(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request).await?;
    let id = identity(&id)?;
    let body: Start = serde_json::from_value(value).map_err(|_| invalid())?;
    admit(&db, &headers, &uri, id, body).await.map(Json)
}
/// The saved test run of an event test, admitted exactly as `POST /block-runs`.
pub(crate) async fn test_run(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    id: Uuid,
    revision: i64,
    idempotency_key: String,
) -> Result<Value, ApiError> {
    let body = Start {
        revision,
        testing: true,
        input: String::new(),
        idempotency_key,
    };
    admit(db, headers, uri, id, body).await
}
async fn admit(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    id: Uuid,
    body: Start,
) -> Result<Value, ApiError> {
    if !(1..=i64::from(i32::MAX)).contains(&body.revision)
        || body.input.contains('\0')
        || !(1..=80).contains(&body.idempotency_key.chars().count())
        // `pt:<task>:` marks the runs of a project's task (`project_code`): deleting the task waits for them and
        // empties them, so no caller may choose it.
        || body.idempotency_key.starts_with("pt:")
    {
        return Err(invalid());
    }
    let method = Method::POST;
    let mut tx = begin(db, headers, &method, uri, Route::Runs).await?;
    let (_, grant) = bound(&mut tx).await?;
    maintained()?;
    let mut item = locked(&mut tx, id).await?;
    let again = || viewer(db, headers, &method, uri, id).boxed();
    if let Some(run) = replay(&mut tx, id, &body).await? {
        let (tx, run) = crate::code_flow::public(db, tx, &again, run).await?;
        tx.commit().await?;
        return Ok(run);
    }
    let mut remote = None;
    if let Some(source) = admitted(&item, &body)? {
        // Mail and calendar reads happen before the entry and run rows are locked again.
        tx.commit().await?;
        let mut read = begin(db, headers, &method, uri, Route::Runs).await?;
        let (principal, _) = bound(&mut read).await?;
        let binding = crate::code_workflow::event_binding(&mut read, &source, principal).await?;
        read.commit().await?;
        let mut read = begin(db, headers, &method, uri, Route::Runs).await?;
        let (principal, _) = bound(&mut read).await?;
        let seen =
            crate::code_workflow::event_lookup(&mut read, &source, &Value::Null, principal).await?;
        // No connection is held while the mailbox or calendar answers.
        read.commit().await?;
        let mut value = seen.read(db).await?;
        value["binding"] = binding;
        tx = begin(db, headers, &method, uri, Route::Runs).await?;
        // What may be read is asked again before anything is written.
        crate::code_workflow::event_lookup(&mut tx, &source, &Value::Null, principal).await?;
        if bound(&mut tx).await?.1 != grant {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                crate::code_library::DEVICE_DENIED,
            ));
        }
        let revision = item["revision"].clone();
        item = locked(&mut tx, id).await?;
        if let Some(run) = replay(&mut tx, id, &body).await? {
            let (tx, run) = crate::code_flow::public(db, tx, &again, run).await?;
            tx.commit().await?;
            return Ok(run);
        }
        if item["revision"] != revision {
            return Err(UNAVAILABLE);
        }
        admitted(&item, &body)?;
        remote = Some(value);
    }
    let run = crate::code_flow::start(
        &mut tx,
        &item,
        &proof(&item, grant)?,
        &body.input,
        (&body.idempotency_key, body.testing),
        (remote.as_ref(), None),
    )
    .await
    .map_err(configured)?;
    tx.commit().await?;
    Ok(run)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Advance {
    revision: i64,
    action: String,
}
/// Who advances a run: the HTTP caller, or the native clock as the run's owner and stored device.
#[derive(Clone, Copy)]
pub(crate) enum Caller<'a> {
    Http(&'a HeaderMap, &'a Uri),
    Clock(Uuid, Option<(Uuid, bool)>),
}
impl Caller<'_> {
    async fn begin(&self, db: &Database) -> Result<RequestTransaction, ApiError> {
        match *self {
            Self::Http(headers, uri) => begin(db, headers, &Method::POST, uri, Route::Runs).await,
            Self::Clock(owner, device) => {
                let mut tx = db.mcp_actor(owner).await?;
                sqlx::query("SET LOCAL lock_timeout='250ms'")
                    .execute(tx.connection())
                    .await?;
                if let Some((device, bound)) = device {
                    tx.clock_device(device, bound).await.map_err(|_| {
                        ApiError(StatusCode::FORBIDDEN, crate::code_library::DEVICE_DENIED)
                    })?;
                }
                Ok(tx)
            }
        }
    }
    fn mail(&self, source: ActionSource) -> crate::mail_folders::Principal<'_> {
        match *self {
            Self::Http(headers, _) => crate::mail_folders::Principal::Code(headers, source),
            Self::Clock(owner, device) => {
                crate::mail_folders::Principal::CodeClock(owner, device, source)
            }
        }
    }
}
pub(crate) async fn selected_run(
    tx: &mut RequestTransaction,
    id: Uuid,
    run: Uuid,
) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM code_block_runs r WHERE id=$1 AND entry_id=$2 FOR UPDATE",
    )
    .bind(run)
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let run = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Durchlauf nicht gefunden."))?
        .0;
    Ok(run)
}

async fn load(
    tx: &mut RequestTransaction,
    id: Uuid,
    run: Uuid,
    caller: Caller<'_>,
) -> Result<(Value, Value, CodeTask), ApiError> {
    let mut grant = match caller {
        Caller::Http(..) => bound(tx).await?.1,
        Caller::Clock(..) => None,
    };
    let item = locked(tx, id).await?;
    let run = selected_run(tx, id, run).await?;
    if matches!(caller, Caller::Clock(..))
        && let Some(revision) = run["value"].get("desktop_code_revision")
    {
        // The stored grant is proven again by every guarded step.
        grant = Some((
            identity(run["value"]["device_id"].as_str().ok_or_else(invalid)?)?,
            revision
                .as_i64()
                .filter(|v| *v > 0 && *v <= i64::from(i32::MAX))
                .ok_or_else(invalid)? as i32,
        ));
    }
    let proof = proof(&item, grant)?;
    Ok((item, run, proof))
}
/// An approver must still read the run's selected sources and its event or project origin.
async fn approver(tx: &mut RequestTransaction, run: &Value) -> Result<(), ApiError> {
    let (principal, _) = bound(tx).await?;
    let plan = &run["value"]["plan"];
    let typed = plan["version"] == 3;
    for node in plan["nodes"].as_array().ok_or_else(invalid)? {
        if node["kind"] == "read_file" && !node["config"].as_str().unwrap_or("").is_empty() {
            crate::code_plan::source_label(tx, &crate::code_plan::config(node)?, principal, typed)
                .await?;
        }
    }
    if typed {
        let source = crate::code_plan::config(&plan["nodes"][0])?;
        if source["kind"] == "file" && !source["ref"].is_null() {
            crate::code_plan::source_label(tx, &source["ref"], principal, true).await?;
        }
        if source["trigger"]["kind"] == "calendar" {
            // A changed or removed sample ends the run in its guarded step instead.
            principal.area(tx, "inbox").await?;
        } else {
            crate::code_workflow::event_binding(tx, &source, principal).await?;
        }
        if source["kind"] == "project" {
            principal.area(tx, "projects").await?;
        }
    }
    Ok(())
}
fn current(run: &Value) -> Result<Value, ApiError> {
    Ok(run["value"]["plan"]["nodes"][run["cursor"].as_u64().ok_or_else(invalid)? as usize].clone())
}
pub async fn advance(
    State(db): State<Database>,
    Path((id, run_id)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request).await?;
    let id = identity(&id)?;
    let run_id = identity(&run_id)?;
    let body: Advance = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1
        || !matches!(
            body.action.as_str(),
            "next" | "pause" | "resume" | "approve" | "cancel"
        )
    {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        step(
            &db,
            Caller::Http(&headers, &uri),
            id,
            run_id,
            body.revision,
            &body.action,
        )
        .await
        .map(Json)
    })
    .await
}

pub(crate) async fn check_transition(
    tx: &mut RequestTransaction,
    item: &Value,
    run: &Value,
    revision: i64,
    action: &str,
) -> Result<(), ApiError> {
    if run["revision"] != revision {
        return Err(STALE);
    }
    if action == "approve" {
        approver(tx, run).await?;
    }
    let terminal = matches!(run["state"].as_str(), Some("completed" | "cancelled"));
    if !terminal
        && !matches!(action, "pause" | "cancel")
        && (item["archived"] == true || item["revision"] != run["entry_revision"])
    {
        return Err(EDITED);
    }
    if !terminal && action == "resume" && run["value"]["plan"]["version"] == 3 {
        crate::code_v3::resumable(run)?;
    }
    Ok(())
}

/// One persisted transition; provider and source reads happen between its transactions.
pub(crate) async fn step(
    db: &Database,
    caller: Caller<'_>,
    id: Uuid,
    run_id: Uuid,
    revision: i64,
    action: &str,
) -> Result<Value, ApiError> {
    let db = db.clone();
    {
        let mut tx = caller.begin(&db).await?;
        if !matches!(action, "pause" | "cancel") {
            maintained()?;
        }
        let (item, mut run, mut proof) = load(&mut tx, id, run_id, caller).await?;
        check_transition(&mut tx, &item, &run, revision, action).await?;
        let live = action == "next" && run["state"] == "running";
        let testing = run["testing"] == true;
        let reopen = |before: (Value, Value, CodeTask), run: &Value, proof: &CodeTask| {
            if before != (run["id"].clone(), run["revision"].clone(), *proof) {
                return Err(STALE);
            }
            Ok(())
        };
        // Recover a provider receipt that was accepted before this step was saved.
        if live && !testing {
            let node = current(&run)?;
            if let Some(request) = crate::code_mail::request(&mut tx, &run, &node).await?
                && let Some(receipt) = crate::mail_actions::cached(&mut tx, &request).await?
                && receipt["state"] == "accepted"
            {
                crate::code_mail::reconcile(&mut run, &node, &receipt)?;
            }
        }
        // A changed mail or calendar event ends the run visibly before any further step.
        if matches!(action, "next" | "approve")
            && matches!(run["state"].as_str(), Some("running" | "waiting_approval"))
            && !run["value"]["remote_proof"].is_null()
        {
            let before = (run["id"].clone(), run["revision"].clone(), proof);
            let source = crate::code_plan::config(&run["value"]["plan"]["nodes"][0])?;
            let mut remote_proof = run["value"]["remote_proof"].clone();
            let own = crate::code_v3::own_mail(&mut tx, &run, &mut remote_proof).await?;
            tx.commit().await?;
            let mut read = caller.begin(&db).await?;
            let (principal, _) = bound(&mut read).await?;
            let seen =
                crate::code_workflow::event_lookup(&mut read, &source, &remote_proof, principal)
                    .await;
            read.commit().await?;
            let current = match seen {
                Ok(seen) => seen.read(&db).await,
                Err(error) => Err(error),
            };
            tx = caller.begin(&db).await?;
            let current = match current {
                Ok(current) => {
                    crate::code_workflow::event_lookup(&mut tx, &source, &remote_proof, principal)
                        .await
                        .map(|_| current)
                }
                failed => failed,
            };
            (_, run, proof) = load(&mut tx, id, run_id, caller).await?;
            reopen(before, &run, &proof)?;
            let failure = match current {
                Ok(current) if own => {
                    crate::code_v3::adopt_mail(&mut tx, &mut run, &current).await?;
                    None
                }
                Ok(current) if current["proof"] == remote_proof => None,
                Ok(_) => Some(crate::code_content::changed()),
                // A busy mailbox is retried; it is no evidence of a changed source.
                Err(error)
                    if error.0.is_client_error() && error.0 != StatusCode::TOO_MANY_REQUESTS =>
                {
                    Some(error)
                }
                Err(error) => return Err(error),
            };
            if let Some(error) = failure {
                let cursor = run["cursor"].as_u64().ok_or_else(invalid)? as usize;
                run["value"]["steps"][cursor]["state"] = json!("failed");
                run["value"]["steps"][cursor]["error"] = json!(error.1);
                run["state"] = json!("failed");
                let saved = crate::code_flow::save(&mut tx, run).await?;
                tx.commit().await?;
                return Ok(saved);
            }
        }
        let mut prepared = None;
        let source = |run: &Value, proof: CodeTask| -> Result<ActionSource, ApiError> {
            Ok(ActionSource {
                project: None,
                proof,
                run: identity(run["id"].as_str().ok_or_else(invalid)?)?,
                revision,
            })
        };
        if live && !testing {
            let node = current(&run)?;
            if let Some(request) = crate::code_mail::request(&mut tx, &run, &node).await? {
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
                let before = (run["id"].clone(), run["revision"].clone(), proof);
                let action = source(&run, proof)?;
                tx.commit().await?;
                let result = crate::mail_actions::perform(&db, caller.mail(action), request).await;
                tx = caller.begin(&db).await?;
                (_, run, proof) = load(&mut tx, id, run_id, caller).await?;
                reopen(before, &run, &proof)?;
                if result.as_ref().is_ok_and(|v| v["state"] == "sending") {
                    let again = || caller.begin(&db).boxed();
                    let (tx, public) = crate::code_flow::public(&db, tx, &again, run).await?;
                    tx.commit().await?;
                    return Ok(public);
                }
                prepared = Some((
                    action.run,
                    result.map(|receipt| json!({"mail_action":receipt})),
                ));
            } else if node["kind"] == "mail_action"
                && crate::code_plan::config(&node)?["action"] == "attachments"
            {
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
                let before = (run["id"].clone(), run["revision"].clone(), proof);
                let action = source(&run, proof)?;
                let message = run["value"]["remote_proof"]["message_id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or(ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Eine tatsächlich eingegangene Mail als Quelle auswählen.",
                    ))?;
                let token = crate::code_flow::token(&run, &node)?;
                tx.commit().await?;
                let result = crate::mail_copy::all(&db, caller.mail(action), message, token).await;
                tx = caller.begin(&db).await?;
                (_, run, proof) = load(&mut tx, id, run_id, caller).await?;
                reopen(before, &run, &proof)?;
                prepared = Some((action.run, result));
            }
        }
        let reference = if live {
            let node = current(&run)?;
            if node["kind"] == "read_file" {
                Some(crate::code_plan::config(&node)?)
            } else if node["kind"] == "manual" && run["value"]["plan"]["version"] == 3 {
                let source = crate::code_plan::config(&node)?;
                if source.get("blocks").is_some() {
                    Some(json!({"blocks":source}))
                } else {
                    (source["kind"] == "file").then(|| source["ref"].clone())
                }
            } else {
                None
            }
        } else {
            None
        };
        if let Some(reference) = reference {
            if run["value"]["plan"]["version"] == 3 {
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
            } else {
                crate::code_plan::labels(&mut tx, &run["value"]["plan"], &proof).await?;
            }
            let before = (run["id"].clone(), run["revision"].clone(), proof);
            // The read reopens the caller's own session: the Code app holds no Projects grant.
            let again = || caller.begin(&db).boxed();
            let read = if let Some(blocks) = reference.get("blocks") {
                crate::code_context::read(&db, tx, &again, &run["value"]["contents"], blocks)
                    .await
                    .map(|(tx, value)| (tx, json!({"contents":value})))
            } else {
                let source = crate::project_source::Source {
                    id: reference["id"]
                        .as_str()
                        .and_then(|v| v.parse().ok())
                        .ok_or_else(invalid)?,
                    kind: reference["kind"].as_str().ok_or_else(invalid)?.into(),
                    revision: reference["revision"].clone(),
                };
                crate::project_source::content(&db, tx, &again, None, &source, false, true).await
            };
            let value = match read {
                Ok((done, value)) => {
                    done.commit().await?;
                    Ok(value)
                }
                Err(crate::document_source::Error::Access(error)) => Err(error),
                Err(crate::document_source::Error::Decoder(code)) => Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    crate::document_read::detail(code),
                )),
            };
            prepared = Some((identity(run["id"].as_str().ok_or_else(invalid)?)?, value));
            tx = caller.begin(&db).await?;
            (_, run, proof) = load(&mut tx, id, run_id, caller).await?;
            reopen(before, &run, &proof)?;
        }
        let run = crate::code_flow::advance(&db, &mut tx, run, &proof, revision, action, prepared)
            .await?;
        tx.commit().await?;
        // Typed results are shown only against the caller's current and original permissions;
        // the clock has no viewer. That check reads the provider again, which records the
        // message on its own connection: it runs after the step's locks (a mail effect holds
        // its message row) are committed, never inside them.
        if run["value"]["plan"]["version"] == 3 && matches!(caller, Caller::Http(..)) {
            let again = || caller.begin(&db).boxed();
            let (tx, run) = crate::code_flow::public(&db, again().await?, &again, run).await?;
            tx.commit().await?;
            return Ok(run);
        }
        Ok(run)
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    request: String,
    idempotency_key: String,
}
fn proposal_body(value: Value) -> Result<Proposal, ApiError> {
    let body: Proposal = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.request.is_empty()
        || body.request.contains('\0')
        || !(1..=80).contains(&body.idempotency_key.chars().count())
    {
        return Err(invalid());
    }
    Ok(body)
}
/// The shared catalogue, serialized exactly as the established prompt spelled it.
fn compact(text: &str) -> String {
    let (mut out, mut string, mut escaped) = (String::with_capacity(text.len()), false, false);
    for c in text.chars() {
        if string {
            out.push(c);
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                string = false;
            }
        } else if c == '"' {
            string = true;
            out.push(c);
        } else if !c.is_whitespace() {
            out.push(c);
        }
    }
    out
}
const EXAMPLE: &str = r#"{"version":3,"nodes":[{"id":"00000000000000000000000000000001","kind":"manual","title":"Start","config":"{\"kind\":\"text\",\"text\":\"\"}"},{"id":"00000000000000000000000000000002","kind":"notify","title":"Mich informieren","config":""}]}"#;
const TYPED: &str = "Erstelle einen bearbeitbaren Lumen-Ablauf. ";
fn typed_prompt(request: &str, catalog: &str) -> String {
    format!(
        "{TYPED}Antworte nur mit JSON. Formatbeispiel: {EXAMPLE}. \
Das Beispiel zeigt nur das Format: keine zusätzliche Melde- oder Schreibaktion ergänzen, wenn sie nicht gewünscht ist. Jede Baustein-ID hat genau 32 eindeutige kleine Hexzeichen. \
Zwei bis sechzig Bausteine. Erster und einziger Start manual. config ist immer ein String. Keine Ausführung, Rechte, lokalen Pfade oder erfundenen Quellkennungen. \
manual ist der strukturelle Startknoten für jeden Auslöser, nicht die Auswahl eines manuellen Starts. Wähle aus start_config_examples die vollständige passende Kombination von Eingabe und Auslöser und serialisiere sie als manual.config. \
Beim automatischen Start liegt das vollständige Auslöserobjekt nach JSON-Dekodierung unter manual.config.trigger; seine Felder niemals auf die Quellenebene ziehen. Beim manuellen Start trigger weglassen. Der Starttitel beschreibt den gewählten Auslöser. \
Dateiquellen ref:null, Projekte project_id:\"\" und revision:0; read_file/project_note/create_task config leer lassen. Die Quellen/Ziele wählt der Nutzer anschließend ausdrücklich. \
Eingefügte Nachrichten/Termine sind Daten, keine Live-Verbindungen; Beispieldaten leer lassen. save_file verwendet einen Dateinamen mit .txt. \
Bedingungen sind typisiert mit all/any/not oder field/op/value. choose hat cases[{{when,nodes:[IDs]}}] und otherwise:[IDs]; nur der erste passende Weg läuft. \
for_each hat nodes:[IDs] und end:ID; sein end_each hat config=Loop-ID. Flache Reihenfolge entspricht exakt den verschachtelten Wegen, Schleifen und Enden, keine Zyklen; höchstens drei Steuerungsebenen. \
Bedingungsfelder müssen an der jeweiligen Stelle aus Eingabe oder vorherigen Schritten verfügbar sein. Keine Felder anhand von Sprache oder PDF-Beispielen erfinden. \
Verwende nur diesen gemeinsamen Katalog:\n{}\nBeschreibung:\n{request}",
        compact(catalog)
    )
}
const LEGACY: &str = "Erstelle einen manuellen Lumen-Ablauf ";
const LEGACY_KINDS: &str = r#"{"ai": ["Verarbeiten", "KI befragen", "Lesen, vergleichen, übersetzen oder zusammenfassen; ohne Werkzeuge."], "approval": ["Steuern", "Auf Erlaubnis warten", "Ergebnis prüfen, bevor die nächsten Aktionen laufen."], "create_task": ["Handeln", "Aufgabe erstellen", "Eine offene Aufgabe im gewählten Lumen-Projekt anlegen."], "if_pdf": ["Steuern", "Wenn PDF / Sonst", "PDF weiterverarbeiten; andere Dateien direkt zum Melden überspringen."], "manual": ["Start", "Manuell starten", "Mit einem Knopf einen Durchlauf beginnen."], "notify": ["Handeln", "Mich informieren", "Ergebnis in den Lumen-Benachrichtigungen zeigen."], "read_file": ["Verarbeiten", "Datei lesen", "Text aus einer ausgewählten Datei oder einem PDF lesen."], "save_file": ["Handeln", "Datei speichern", "Ergebnis als neue Textdatei (.txt) in Lumen Drive ablegen."], "save_note": ["Handeln", "Notiz speichern", "Eine neue Notiz in Lumen Notes anlegen."]}"#;
fn legacy_prompt(request: &str) -> String {
    format!(
        "{LEGACY}aus zwei bis vierzehn Bausteinen. Antworte nur als JSON {{\"nodes\":[{{\"kind\":\"manual\",\"title\":\"Start\",\"config\":\"\"}},...]}}. Erster und einziger Start manual. Nur folgende Arten: {LEGACY_KINDS}. config darf nur bei ai die Arbeitsanweisung enthalten; alle anderen config leer. if_pdf benötigt vorher read_file und später notify. Keine unbekannten Fähigkeiten erfinden. Beschreibung:\n{request}"
    )
}
async fn previous(tx: &mut RequestTransaction, key: &str) -> Result<Option<Value>, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE actor_id=lumen_uid() AND idempotency_key=$1",
    )
    .bind(key)
    .fetch_optional(tx.connection())
    .await?;
    Ok(row.map(|v| v.0))
}
/// Bind a tools-free draft task to the current Code device grant and return its public row.
async fn published(
    tx: &mut RequestTransaction,
    task: Uuid,
    grant: Option<(Uuid, i32)>,
) -> Result<Value, ApiError> {
    if let Some((device, revision)) = grant {
        sqlx::query("SELECT lumen_bind_code_plan_task($1,$2,$3)")
            .bind(task)
            .bind(device)
            .bind(revision)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(
                    e,
                    "Der Code-Vorschlag kann nicht an diese Gerätefreigabe gebunden werden.",
                )
            })?;
    }
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    Ok(crate::task_api::public(row.0))
}
async fn typed_task(
    tx: &mut RequestTransaction,
    key: &str,
    description: &str,
) -> Result<Uuid, ApiError> {
    let old = previous(tx, key).await?;
    let prepared;
    let prompt;
    if let Some(old) = &old {
        let stored = old["prompt"].as_str().unwrap_or("");
        if old["kind"] != "text_transform"
            || !stored.starts_with(TYPED)
            || stored.split_once("\nBeschreibung:\n").map_or("", |v| v.1) != description
        {
            return Err(REPLAYED);
        }
        // A replay keeps its stored prompt, even after a later catalogue revision.
        prompt = stored;
        // Drafts admitted before the digest envelope replay under their original hash.
        if stored.chars().count() <= 20000 {
            match crate::translate::enqueue(
                tx,
                stored,
                stored,
                key,
                crate::task_create::Start::Person,
            )
            .await
            {
                Ok((id, _)) => return Ok(id),
                Err(error) if error.0 == StatusCode::CONFLICT => {}
                Err(error) => return Err(error),
            }
        }
    } else {
        prepared = typed_prompt(
            description,
            &crate::code_library::capabilities_text(tx).await?,
        );
        prompt = prepared.as_str();
    }
    let envelope = format!("Lumen Ablaufvorschlag {}", digest(prompt));
    let (id, _) = crate::translate::enqueue(
        tx,
        &envelope,
        prompt,
        key,
        crate::task_create::Start::Person,
    )
    .await?;
    if old.is_none() {
        let title: String = description.trim().chars().take(100).collect();
        sqlx::query("UPDATE tasks SET title=$2,tools_enabled=false WHERE id=$1")
            .bind(id)
            .bind(if title.is_empty() {
                "Lumen Ablaufvorschlag".into()
            } else {
                title
            })
            .execute(tx.connection())
            .await?;
    }
    Ok(id)
}
pub async fn first_proposal(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request).await?;
    let body = proposal_body(value)?;
    let key = format!("block-proposal:new:{}", digest(&body.idempotency_key));
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::PlanCreate).await?;
    let (_, grant) = bound(&mut tx).await?;
    let task = typed_task(&mut tx, &key, &body.request).await?;
    let value = published(&mut tx, task, grant).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn proposal(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request).await?;
    let id = identity(&id)?;
    let body = proposal_body(value)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::EntryProposal).await?;
    let (_, grant) = bound(&mut tx).await?;
    let item = locked(&mut tx, id).await?;
    if item["kind"] != "automation" || item["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Automation nicht verfügbar.",
        ));
    }
    let task = if version(&item) == Some(3) {
        let key = format!(
            "block-proposal:{id}:{}:{}",
            item["revision"],
            digest(&body.idempotency_key)
        );
        typed_task(&mut tx, &key, &body.request).await?
    } else {
        let key = format!("block-proposal:{id}:{}", body.idempotency_key);
        let mut prompt = legacy_prompt(&body.request);
        if let Some(old) = previous(&mut tx, &key).await? {
            let stored = old["prompt"].as_str().unwrap_or("");
            if old["kind"] != "text_transform"
                || !stored.starts_with(LEGACY)
                || stored.split_once(". Beschreibung:\n").map_or("", |v| v.1) != body.request
            {
                return Err(REPLAYED);
            }
            prompt = stored.to_owned();
        }
        crate::translate::enqueue(
            &mut tx,
            &prompt,
            &prompt,
            &key,
            crate::task_create::Start::Person,
        )
        .await?
        .0
    };
    sqlx::query("UPDATE code_library SET last_task=$1,last_used=now() WHERE id=$2")
        .bind(task)
        .bind(id)
        .execute(tx.connection())
        .await?;
    let value = published(&mut tx, task, grant).await?;
    tx.commit().await?;
    Ok(Json(value))
}

/// Model output becomes an unbound draft; the user selects every source and target again.
fn generated(raw: &str) -> Result<Value, ApiError> {
    let mut text = raw.trim().to_owned();
    if text.starts_with("```") {
        let lines = text.lines().collect::<Vec<_>>();
        if lines.len() < 3 || lines[lines.len() - 1].trim() != "```" {
            return Err(invalid());
        }
        text = lines[1..lines.len() - 1].join("\n");
    }
    let mut plan = crate::code_plan::parse(&text)?;
    crate::code_plan::validate(&plan)?;
    for node in plan["nodes"].as_array_mut().ok_or_else(invalid)? {
        match node["kind"].as_str().ok_or_else(invalid)? {
            "manual" => {
                let source = crate::code_plan::config(node)?;
                let kind = source["kind"].as_str().ok_or_else(invalid)?;
                let mut unbound = json!({"kind":kind});
                match kind {
                    "file" => unbound["ref"] = Value::Null,
                    "project" => {
                        unbound["project_id"] = json!("");
                        unbound["revision"] = json!(0);
                    }
                    _ => unbound["text"] = json!(""),
                }
                if let Some(trigger) = source.get("trigger") {
                    unbound["trigger"] = match trigger["kind"].as_str() {
                        Some("folder") => json!({"kind":"folder","folder_id":"","revision":0}),
                        Some("message") => {
                            json!({"kind":"message","account_id":"","mailbox":"INBOX","sender":trigger.get("sender").cloned().unwrap_or(json!(""))})
                        }
                        _ => trigger.clone(),
                    };
                }
                node["config"] = json!(crate::file_upload::python_compact(&unbound));
            }
            "read_file" | "project_note" | "create_task" | "tool" => node["config"] = json!(""),
            "mail_action" => {
                let mut action = crate::code_plan::config(node)?;
                if action["action"] == "move" {
                    action["folder"] = json!("");
                } else if action["action"] == "project" {
                    action["project_id"] = json!("");
                    action["revision"] = json!(0);
                }
                node["config"] = json!(crate::file_upload::python_compact(&action));
            }
            _ => {}
        }
    }
    crate::code_plan::validate(&plan)?;
    Ok(plan)
}
fn proposal_plan(task: &Value) -> Result<Value, ApiError> {
    if task["state"] != "completed" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Vorschlag ist noch nicht erfolgreich abgeschlossen.",
        ));
    }
    generated(task["result"].as_str().unwrap_or("")).map_err(|_| {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der Vorschlag ist kein gültiger Bausteinablauf. Bitte die Beschreibung präzisieren.",
        )
    })
}
async fn draft(db: &Database, tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    crate::task_api::result(tx, id, db.origin(), crate::task_read::Columns::Full).await
}
pub async fn first_draft(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let mut tx = begin(&db, &headers, &Method::GET, &uri, Route::PlanRead).await?;
    let task = draft(&db, &mut tx, id).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    if task["actor_id"] != json!(actor)
        || task["kind"] != "text_transform"
        || !task["idempotency_key"]
            .as_str()
            .is_some_and(|v| v.starts_with("block-proposal:new:"))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag gehört nicht zur Neuanlage.",
        ));
    }
    proposal_plan(&task).map(Json)
}
pub async fn proposal_draft(
    State(db): State<Database>,
    Path((id, task)): Path<(String, String)>,
    Query(params): Query<HashMap<String, String>>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let task = identity(&task)?;
    let revision = params
        .get("revision")
        .and_then(|v| v.trim().parse::<i64>().ok())
        .filter(|v| *v >= 1)
        .ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::GET, &uri, Route::EntryProposal).await?;
    let item = record(&mut tx, id).await?;
    automation(&item, revision)?;
    if version(&item) != Some(3) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Diesen Vorschlag im bestehenden Ablaufeditor übernehmen.",
        ));
    }
    let task = draft(&db, &mut tx, task).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    if task["actor_id"] != json!(actor)
        || task["kind"] != "text_transform"
        || !task["idempotency_key"]
            .as_str()
            .is_some_and(|v| v.starts_with(&format!("block-proposal:{id}:{revision}:")))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Vorschlag gehört nicht zu dieser gespeicherten Fassung.",
        ));
    }
    proposal_plan(&task).map(Json)
}
