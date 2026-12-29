//! Task state transitions remain fenced by current and originating authorities.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    file_upload::Owner,
    task_create::PROMPT_BODY,
    task_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;
fn denied() -> ApiError {
    ApiError(StatusCode::FORBIDDEN, task_read::DENIED)
}
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(denied)
}

pub async fn reader(
    tx: &mut RequestTransaction,
    origin: &str,
    action: &str,
) -> Result<(), ApiError> {
    if let Some((id, app)) = tx.session.device.app_window() {
        let app = app.to_owned();
        if action != "cancel"
            || !matches!(
                app.as_str(),
                "projects" | "code" | "audio" | "inbox" | "photos"
            )
        {
            return Err(denied());
        }
        crate::task_access::app_reader(tx, id, &app, origin).await
    } else {
        task_read::check_reader_area(tx, origin, "tasks").await
    }
}

/// The stored Inbox context may belong to the first turn of this conversation.
pub(crate) async fn inbox_reference(
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<Option<Value>, ApiError> {
    let mut refs = task["attachments"].clone();
    if !task_read::inbox_context(&refs)?
        && task["conversation_id"] != task["id"]
        && let Some(root) = sqlx::query_scalar::<_, SqlJson<Value>>(
            "SELECT attachments FROM tasks WHERE id=$1 FOR SHARE",
        )
        .bind(uuid(&task["conversation_id"])?)
        .fetch_optional(tx.connection())
        .await?
    {
        refs = root.0;
    }
    if !task_read::inbox_context(&refs)? {
        return Ok(None);
    }
    let reference = refs
        .as_array()
        .ok_or_else(denied)?
        .iter()
        .find(|r| r["kind"] == "inbox")
        .ok_or_else(denied)?;
    Ok(Some(reference.clone()))
}

async fn inbox(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    executing: bool,
) -> Result<bool, ApiError> {
    let Some(reference) = inbox_reference(tx, task).await? else {
        return Ok(false);
    };
    if task["kind"] != "assistant" || task["target"] != "server" || task["tools_enabled"] != true {
        return Err(denied());
    }
    if executing && !reference["device_id"].is_null() {
        if task["tool_device_id"] != reference["device_id"] {
            return Err(denied());
        }
        sqlx::query("SELECT lumen_inbox_analysis_device($1,$2)")
            .bind(uuid(&reference["device_id"])?)
            .bind(
                reference["device_revision"]
                    .as_i64()
                    .and_then(|n| i32::try_from(n).ok())
                    .ok_or_else(denied)?,
            )
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if executing {
        inbox_source(db, tx, &reference["scope"]).await?;
    }
    Ok(true)
}

async fn inbox_source(
    db: &Database,
    tx: &mut RequestTransaction,
    scope: &Value,
) -> Result<(), ApiError> {
    let area = scope["area"].as_str().ok_or_else(denied)?;
    if scope["resource"].is_null() {
        return if area == "drafts" {
            Err(invalid())
        } else {
            Ok(())
        };
    }
    let id = uuid(&scope["resource"])?;
    if area == "mail" {
        return message_reference(tx, id).await;
    }
    if area == "calendar" {
        return crate::calendar_read::detail_guard(
            db,
            tx,
            uuid(&scope["calendar"])?,
            id,
            scope["occurrence"].as_str(),
        )
        .await;
    }
    if area == "rules" {
        let definition: Option<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT definition FROM code_library WHERE id=$1 AND kind='automation' FOR SHARE",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
        let valid = definition
            .and_then(|d| {
                d.0["flow"]
                    .as_str()
                    .and_then(|s| crate::code_plan::parse(s).ok())
            })
            .and_then(|p| crate::code_plan::config(&p["nodes"][0]).ok())
            .is_some_and(|s| matches!(s["trigger"]["kind"].as_str(), Some("message" | "calendar")));
        return if valid {
            Ok(())
        } else {
            Err(ApiError(
                StatusCode::NOT_FOUND,
                "Diese Automation ist keine Inbox-Regel.",
            ))
        };
    }
    let query = match area {
        "drafts" => {
            "SELECT d.id FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id WHERE d.id=$1 AND a.user_id=lumen_uid() AND NOT a.revoked FOR SHARE OF d,a"
        }
        "tasks" => "SELECT id FROM inbox_tasks WHERE id=$1 FOR SHARE",
        "contacts" => "SELECT id FROM inbox_contacts WHERE id=$1 FOR SHARE",
        "accounts" => {
            "SELECT id FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE"
        }
        "preferences" => return Ok(()),
        _ => return Err(denied()),
    };
    let exists: Option<Uuid> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    exists.map(|_| ()).ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Dieser Inbox-Inhalt ist nicht mehr verfügbar.",
    ))
}

pub async fn original(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    task: &Value,
    origin: &str,
    executing: bool,
) -> Result<(), ApiError> {
    bound(db, tx, id, task, origin, executing).await.map(drop)
}

/// taskexec: the same fences; `true` when an app, device or saved automation owns the task,
/// whose own guard then replaces the generic conversation receipt checks.
pub(crate) async fn bound(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    task: &Value,
    origin: &str,
    executing: bool,
) -> Result<bool, ApiError> {
    if executing
        && let Some(device) = task["tool_device_id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
    {
        // Bearer requests already hold their device row; do not wait in the opposite order.
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        let active: Option<Uuid> = sqlx::query_scalar(
            "SELECT id FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE NOWAIT",
        )
        .bind(device)
        .bind(tx.session.id)
        .fetch_optional(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        if active.is_none() {
            return Err(denied());
        }
    }
    if inbox(db, tx, task, executing).await? || inbox_analysis(tx, task, executing).await? {
        return Ok(true);
    }
    let code: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,$2)")
        .bind(id)
        .bind(executing)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if code {
        return Ok(true);
    }
    // The worker rechecks the stored proof of the job; a request also proves its own session.
    let request = !matches!(tx.session.device, Device::Worker);
    let pdf: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT lumen_lock_compose_pdf_task($1,$2,$3,$4)")
            .bind(id)
            .bind(origin)
            .bind(request)
            .bind(request.then(|| tx.session.csrf.clone()))
            .fetch_one(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if pdf.is_some() {
        return Ok(true);
    }
    let audio: Option<i32> = sqlx::query_scalar("SELECT lumen_audio_task($1,true)")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if audio.is_some() {
        task_read::audio_sources(tx, id).await?;
        return Ok(true);
    }
    let device = match tx.session.device {
        Device::Desktop { id, ref app } if app == "compose" => Some(id),
        _ => None,
    };
    let bound: bool = sqlx::query_scalar("SELECT lumen_lock_desktop_task($1,$2,$3,$4,$5)")
        .bind(id)
        .bind(origin)
        .bind(request)
        .bind(device)
        .bind(device.map(|_| tx.session.csrf.clone()))
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if bound {
        return Ok(true);
    }
    let plan: bool = sqlx::query_scalar("SELECT lumen_lock_code_plan_task($1)")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if plan {
        return Ok(true);
    }
    let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if tool {
        return Ok(true);
    }
    // A saved Code routine run or a Code block run (also through its retries) owns the task.
    // A plain retry stays a conversation turn and keeps the generic receipt checks.
    let code = code_run(db, tx, task).await?;
    let project: bool = sqlx::query_scalar("SELECT lumen_lock_project_chat_task($1,$2)")
        .bind(id)
        .bind(origin)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    Ok(code || project)
}

pub(crate) async fn manual(tx: &mut RequestTransaction, task: &Value) -> Result<bool, ApiError> {
    let key = task["idempotency_key"].as_str().unwrap_or("");
    if key.starts_with("cr:") {
        let parts = key.split(':').collect::<Vec<_>>();
        if parts.len() != 4 {
            return Err(denied());
        }
        let device: Uuid = parts[1].parse().map_err(|_| denied())?;
        let revision: i32 = parts[2]
            .parse()
            .ok()
            .filter(|v| *v > 0)
            .ok_or_else(denied)?;
        let _: Uuid = parts[3].parse().map_err(|_| denied())?;
        if task["tool_device_id"] != device.to_string() {
            return Err(denied());
        }
        sqlx::query("SELECT lumen_lock_code_workflow_device($1,$2)")
            .bind(device)
            .bind(revision)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
        let routine: SqlJson<Value> = sqlx::query_scalar(
            "SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND user_id=$2 FOR SHARE",
        )
        .bind(uuid(&task["routine_id"])?)
        .bind(uuid(&task["actor_id"])?)
        .fetch_optional(tx.connection())
        .await?
        .ok_or_else(denied)?;
        let row = routine.0;
        if row["revision"] != task["routine_revision"]
            || task["manual_run"] != true
            || task["kind"] != row["kind"]
            || task["prompt"]
                != if row["prompt"].as_str().is_some_and(|v| !v.is_empty()) {
                    row["prompt"].clone()
                } else {
                    row["name"].clone()
                }
            || task["context_ids"] != row["source_ids"]
            || task["service_refs"] != row["service_refs"]
            || task["target"] != "server"
            || task["tools_enabled"] != false
            || !task["parent_id"].is_null()
            || task["attachments"] != json!([])
            || !task["media_file"].is_null()
            || !task["photo_import_id"].is_null()
        {
            return Err(denied());
        }
        if row["service_refs"] != json!([]) {
            sqlx::query("SELECT lumen_lock_code_area($1,'services')")
                .bind(device)
                .execute(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
        }
        return Ok(true);
    }
    Ok(false)
}

/// `true` when a saved Code routine run or a Code block run owns the task.
pub(crate) async fn code_run(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<bool, ApiError> {
    if manual(tx, task).await? {
        return Ok(true);
    }
    crate::code_workflow::control_task(db, tx, task).await
}

/// A task the caller may read but not change answers 403, as the former owner did; an invisible one 404.
pub async fn unwritable(tx: &mut RequestTransaction, id: Uuid) -> Result<ApiError, ApiError> {
    let visible: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1)")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    Ok(if visible {
        ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        )
    } else {
        ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden.")
    })
}

pub async fn change(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    // Read although nothing in it counts: a server that closes with bytes unread resets the connection, and the answer,
    // a task with all its words, is then cut off on its way.
    _sent: axum::body::Bytes,
) -> Result<Json<Value>, ApiError> {
    let action = uri.path().rsplit('/').next().ok_or_else(invalid)?;
    if !["cancel", "pause", "dismiss"].contains(&action) {
        return Err(invalid());
    }
    let tx = if uri.path().starts_with("/bridge/") {
        db.begin_device(&headers, "tasks").await?
    } else {
        db.begin(&headers, &Method::POST, Scope::Profile).await?
    };
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    change_in(&db, tx, id, action).await
}

/// The task as it is, held for a change by this request: its writer lock, its row and its data owner.
async fn held(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Owner), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("desktop-task:{id}"))
        .execute(tx.connection())
        .await?;
    let value: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(SqlJson(task)) = value else {
        return Err(unwritable(tx, id).await?);
    };
    crate::task_api::result(tx, id, db.origin(), task_read::Columns::Full).await?;
    let owner = Owner(
        uuid(&task["data_owner"]["user_id"])?,
        task["data_owner"]["project_id"]
            .as_str()
            .map(str::parse::<Uuid>)
            .transpose()
            .map_err(|_| denied())?,
    );
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    Ok((task, owner))
}

pub async fn change_in(
    db: &Database,
    mut tx: RequestTransaction,
    id: Uuid,
    action: &str,
) -> Result<Json<Value>, ApiError> {
    reader(&mut tx, db.origin(), action).await?;
    // Before `held`: the wake's row first, then the turn, the order `wake::allowed` takes them in.
    if action == "cancel" {
        crate::wake::stopped(&mut tx, id).await?;
    }
    let (task, owner) = held(db, &mut tx, id).await?;
    original(db, &mut tx, id, &task, db.origin(), action != "dismiss").await?;
    let terminal = matches!(
        task["state"].as_str(),
        Some("completed" | "failed" | "cancelled" | "interrupted")
    );
    // Cancelling also ends the commands this task started, on Lumen's computer and on the person's.
    let mut ran = false;
    let output = if action == "dismiss" {
        if !terminal {
            return Err(ApiError(StatusCode::CONFLICT, "Auftrag ist noch aktiv."));
        }
        sqlx::query("UPDATE tasks SET dismissed=true WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        json!({"ok":true})
    } else {
        if action == "cancel" {
            if !terminal {
                // What an earlier turn had prepared goes back to it: only the stop of one run does that.
                crate::acts::hand_back(&mut tx, id).await?;
                ran = cancel(&mut tx, &owner, id).await?;
            }
        } else {
            sqlx::query("UPDATE tasks SET state=CASE WHEN state IN ('queued','waiting_device') THEN 'paused' ELSE 'pause_requested' END,revision=revision+1 WHERE id=$1 AND state IN ('queued','running','device_running','waiting_device')").bind(id).execute(tx.connection()).await?;
            crate::drive_edit::event(&mut tx, &owner, "task.changed", json!({"id":id})).await?;
        }
        crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?
    };
    reader(&mut tx, db.origin(), action).await?;
    original(db, &mut tx, id, &task, db.origin(), action != "dismiss").await?;
    tx.commit().await?;
    if ran {
        crate::own_computer::cancelled(uuid(&task["actor_id"])?, id).await;
    }
    Ok(Json(output))
}

/// Ends a run that still goes on as stopped: its wait notice is done and what it had prepared reads as declined. `true`
/// where it had started commands on a computer: the caller ends those once it committed (`own_computer::cancelled`).
/// Who may stop it is the caller's to check (`change_in`, `routines::delete`).
pub(crate) async fn cancel(
    tx: &mut RequestTransaction,
    owner: &Owner,
    id: Uuid,
) -> Result<bool, ApiError> {
    let changed = sqlx::query("UPDATE tasks SET state='cancelled',revision=revision+1,updated=now() WHERE id=$1 AND state NOT IN ('completed','cancelled','failed','interrupted')")
        .bind(id)
        .execute(tx.connection())
        .await?;
    if changed.rows_affected() == 0 {
        return Ok(false);
    }
    crate::notification_delivery::settle_approval(tx, id).await?;
    crate::acts::stopped(tx, id).await?;
    let ran = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id IN (SELECT lumen_family($1)) AND name IN ('lumen_computer_run','lumen_computer_hand_over'))")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    crate::drive_edit::event(
        tx,
        owner,
        "task.changed",
        json!({"id":id,"state":"cancelled"}),
    )
    .await?;
    Ok(ran)
}

/// What stops with a run of hers: the cards that wait for her (also those of its subtasks, which end with it, not those
/// that go back to an earlier question, `acts::hand_back`), the wakes her permissions left in its conversation and whether it started commands on a computer.
pub(crate) async fn ends(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(i64, i64, bool), ApiError> {
    let wakes = crate::wake::left_behind(tx, id).await?;
    Ok(sqlx::query_as("SELECT (SELECT count(*) FROM acts WHERE user_id=lumen_uid() AND state='proposed' AND expires>clock_timestamp() AND (task_id=$1 OR lumen_root(task_id)=$1) AND NOT (task_id=$1 AND EXISTS(SELECT 1 FROM assistant_tool_calls c JOIN tasks o ON o.id=lumen_root(c.task_id) WHERE c.id=acts.id AND o.id<>$1 AND o.state<>'cancelled')))+(SELECT count(*) FROM assistant_tool_calls WHERE actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() AND (task_id=$1 OR lumen_root(task_id)=$1)),(SELECT count(*) FROM routines WHERE id=ANY($2) AND ended IS NULL),EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id IN (SELECT lumen_family($1)) AND name IN ('lumen_computer_run','lumen_computer_hand_over'))")
        .bind(id)
        .bind(wakes)
        .fetch_one(tx.connection())
        .await?)
}

/// Before any card: a run stops only a task of hers that is in her list, still runs and is not the asking run itself
/// or a part of it. Returns that task.
async fn prepare_stop(call: &mut ToolCall) -> Result<(Uuid, (i64, i64, bool)), ApiError> {
    // Only a run stops here: a paired program has its own cancel, and no run of its own to leave out.
    let own = call.task_id().ok_or_else(denied)?;
    let id = call.arguments["task"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if call.arguments["action"] != "cancel"
        || ["entry_id", "run_id", "revision", "step"]
            .iter()
            .any(|field| !call.arguments[*field].is_null())
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Mit task geht nur action cancel, ohne andere Angaben.",
        ));
    }
    let found: Option<(bool, bool)> = sqlx::query_as(concat!("SELECT state NOT IN ('completed','cancelled','failed','interrupted'),id IN (SELECT lumen_family(lumen_root($2))) FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND NOT dismissed AND ", task_read::listed!("tasks"), " AND data_owner IN ", task_read::shown_to!("$3")))
        .bind(id)
        .bind(own)
        .bind(&call.destination)
        .fetch_optional(call.request.connection())
        .await?;
    match found {
        None => Err(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden.")),
        Some((_, true)) => Err(ApiError(
            StatusCode::CONFLICT,
            "Das ist dieser Auftrag selbst. Lumen stoppt nicht seinen eigenen Lauf.",
        )),
        Some((false, _)) => Err(ApiError(
            StatusCode::CONFLICT,
            "Der Auftrag läuft nicht mehr. Es gibt nichts zu stoppen.",
        )),
        Some(_) => Ok((id, ends(&mut call.request, id).await?)),
    }
}

/// `lumen_code_control` with a `task`: the app's stop button, from a run.
pub(crate) async fn stop_by_run(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    crate::acts::staged(
        db,
        call,
        operation,
        |_, call| Box::pin(prepare_stop(call)),
        |call, (id, affected)| finish_stop(db, call, id, affected),
    )
    .await
}

async fn finish_stop(
    db: &Database,
    mut call: ToolCall,
    id: Uuid,
    affected: (i64, i64, bool),
) -> Result<Value, ApiError> {
    let (waiting, wakes, commands) = affected;
    call.note(json!({"stands":true})).await?;
    if let Some(task) = call.task_id().filter(|_| !call.allowed()) {
        crate::access::leased(&mut call.request, task).await?;
    }
    let Json(task) = change_in(db, call.into_request(), id, "cancel").await?;
    // It ended by itself between the check and the stop. As with the stop button its wakes are ended all the same.
    if task["state"] != "cancelled" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Auftrag war schon zu Ende, bevor er gestoppt wurde. Wecker, die er hinterlassen hatte, sind trotzdem beendet.",
        ));
    }
    Ok(
        json!({"stopped":id,"ended":{"waiting_cards":waiting,"wakes":wakes,"computer_commands":commands}}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Say {
    text: String,
    key: String,
}
const SAID_CLOSED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieser Auftrag nimmt keine Nachricht mehr an.",
);

/// Dazwischenreden: what the person writes while a run of theirs works. It is kept at the run (`tasks.said`), and the
/// run reads it before its next model step (`taskexec_said`). Only from the person's own browser, so no program can put
/// words into a run that someone watches; the same key a second time is the same message.
pub async fn say(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, PROMPT_BODY, Some(Scope::Profile), "tasks").await?;
    let Say { text, key } = serde_json::from_value(value).map_err(|_| invalid())?;
    if text.trim().is_empty() || !(1..=128).contains(&key.chars().count()) {
        return Err(invalid());
    }
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    if !matches!(tx.session.device, Device::Browser) {
        return Err(denied());
    }
    reader(&mut tx, db.origin(), "say").await?;
    let (task, owner) = held(&db, &mut tx, id).await?;
    original(&db, &mut tx, id, &task, db.origin(), true).await?;
    // The run reads this with the rights of the person who started it: nobody else may add to it.
    if uuid(&task["actor_id"])? != tx.session.id {
        return Err(denied());
    }
    let earlier = task["said"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|said| said["key"] == key.as_str());
    if let Some(earlier) = earlier {
        if earlier["text"] != text.as_str() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Wiederholschlüssel gehört zu einer anderen Nachricht.",
            ));
        }
    } else {
        // A run another one waits for answers that run, not the person; a Code turn has its own way.
        let others: bool = sqlx::query_scalar(
            "SELECT lumen_awaited(t) OR EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id) FROM tasks t WHERE t.id=$1",
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
        let open = matches!(
            task["state"].as_str(),
            Some("queued" | "running" | "waiting_approval")
        );
        if !open || others || task["kind"] != "assistant" || task["target"] != "server" {
            return Err(SAID_CLOSED);
        }
        sqlx::query("UPDATE tasks SET said=said||jsonb_build_array(jsonb_build_object('key',$2::text,'text',$3::text,'at',now())) WHERE id=$1")
            .bind(id)
            .bind(&key)
            .bind(&text)
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(&mut tx, &owner, "task.changed", json!({"id":id})).await?;
    }
    let output =
        crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    reader(&mut tx, db.origin(), "say").await?;
    original(&db, &mut tx, id, &task, db.origin(), true).await?;
    tx.commit().await?;
    Ok(Json(output))
}

async fn message_reference(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    let available:Option<Uuid>=sqlx::query_scalar("SELECT m.id FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id WHERE m.id=$1 AND a.user_id=lumen_uid() AND NOT a.revoked FOR SHARE OF m,a").bind(id).fetch_optional(tx.connection()).await?;
    if available.is_none() {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Originalnachricht nicht gefunden.",
        ));
    }
    let missing:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_message_states m JOIN inbox_sync_state s ON s.account_id=m.account_id WHERE m.id=$1 AND s.discovered IS NOT NULL AND NOT s.folders_truncated AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(s.folders) f WHERE f->>'id'=m.folder))").bind(id).fetch_one(tx.connection()).await?;
    if missing {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Dieser Mailordner ist nicht mehr vorhanden.",
        ));
    }
    let state:Option<(bool,bool)>=sqlx::query_as("SELECT s.validity::text IS DISTINCT FROM m.validity::text,s.uids IS NOT NULL AND NOT s.uids ? m.uid::text FROM inbox_message_states m JOIN inbox_sync_folders s ON s.account_id=m.account_id AND s.folder=m.folder WHERE m.id=$1 AND (s.checked_at IS NULL OR m.updated<=s.checked_at) AND (s.validity IS NOT NULL OR s.checked_at IS NOT NULL)").bind(id).fetch_optional(tx.connection()).await?;
    if state.is_some_and(|v| v.0) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Mailordner wurde erneuert. Bitte die Nachrichtenliste aktualisieren.",
        ));
    }
    if state.is_some_and(|v| v.1) {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Nachricht ist nicht mehr im Postfach vorhanden.",
        ));
    }
    Ok(())
}

pub async fn inbox_analysis(
    tx: &mut RequestTransaction,
    task: &Value,
    executing: bool,
) -> Result<bool, ApiError> {
    let proof: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(a) FROM inbox_mail_analyses a WHERE task_id=$1")
            .bind(uuid(&task["id"])?)
            .fetch_optional(tx.connection())
            .await?;
    let Some(proof) = proof else { return Ok(false) };
    let proof = proof.0;
    if task["kind"] != "text_transform"
        || task["target"] != "server"
        || task["tools_enabled"] != false
        || task["context_ids"] != json!([])
        || task["attachments"] != json!([])
        || task["service_refs"] != json!([])
        || !task["media_file"].is_null()
    {
        return Err(denied());
    }
    message_reference(tx, uuid(&proof["message_id"])?).await?;
    if !proof["original_device"].is_null() {
        let revision = proof["device_revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(denied)?;
        sqlx::query("SELECT lumen_inbox_analysis_device($1,$2)")
            .bind(uuid(&proof["original_device"])?)
            .bind(revision)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    if executing && proof["automatic"] == true {
        let allowed:Option<i32>=sqlx::query_scalar("SELECT 1 FROM inbox_preferences WHERE revision=$1 AND CASE WHEN $2='summary' THEN payload->>'notify_mail'='true' AND payload->>'mail_notice_mode'='relevant' ELSE payload->>'auto_analyze'='true' END FOR SHARE")
            .bind(proof["preference_revision"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(denied)?).bind(proof["purpose"].as_str().ok_or_else(denied)?).fetch_optional(tx.connection()).await?;
        if allowed.is_none() {
            return Err(denied());
        }
    }
    Ok(true)
}
