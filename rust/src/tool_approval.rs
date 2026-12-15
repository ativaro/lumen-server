//! The person's yes that a tool call waits for, recorded on its receipt: once per run before commands and file
//! transfers on her computer, where a yes is needed (`own_computer::admit`), and for each message to a chat before
//! it is sent (`chat_tool`), and once per ambiguous internal write after a worker loss.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Entscheidung ist abgelaufen oder der Auftrag hat sich geändert.",
);
/// At most 500 characters each, or the worker's call replaces the text (`worker::clock::internal`).
const ASKED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Noch nicht ausgeführt: Niemand schaut zu, und dieser Lauf oder sein Gespräch hat Fremdes gelesen. Die Person wird jetzt um ihre Erlaubnis für diesen Lauf gefragt, der Lauf wartet bis zu sieben Tage. Beende diesen Schritt. Nach ihrer Erlaubnis mache denselben Aufruf erneut; sie gilt für alle weiteren Befehle und Dateiübertragungen dieses Laufs. lumen_computer_status und lumen_computer_stop brauchen keines.",
);
const REFUSED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nicht ausgeführt: Die Person hat den Rechner für diesen Lauf nicht erlaubt (abgelehnt oder nicht beantwortet). Starte in diesem Lauf keinen Befehl dort, übertrage keine Datei dorthin oder von dort und frage nicht erneut. Sag ihr, dass es nicht getan wurde.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Answer {
    allow: bool,
    repeat: Option<Uuid>,
}

/// Only a worker loss establishes this boundary. Lock the previous receipt before looking
/// for a decision, so two listeners cannot reserve the same permission. The reservation
/// and the new start receipt commit together, before the normal tool path can run.
pub(crate) async fn repeat(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
    call: Uuid,
    name: &str,
    arguments: &Value,
) -> Result<Option<&'static str>, ApiError> {
    let previous: Option<Uuid> = sqlx::query_scalar(
        "SELECT c.id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
         WHERE t.id=$1 AND t.generation=$2 AND t.actor_id=lumen_uid() AND t.state='running'
           AND c.actor_id=t.actor_id AND c.data_owner=t.data_owner AND c.name=$3 AND c.state='completed'
           AND jsonb_exists(t.engine_trace#>'{resume,before_restart}',c.id::text)
         ORDER BY c.created DESC,c.id DESC LIMIT 1 FOR UPDATE OF c")
        .bind(task).bind(generation).bind(name).fetch_optional(tx.connection()).await?;
    let Some(previous) = previous else {
        return Ok(None);
    };
    let decision: Option<(Uuid, bool)> = sqlx::query_as(
        "SELECT c.id, c.decision_state='queued' AND c.decision_generation+1=$2
            AND c.decision_expires>clock_timestamp() AND c.arguments=$5
            AND NOT jsonb_exists(c.confirmation,'used')
         FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
         WHERE t.id=$1 AND c.actor_id=lumen_uid() AND c.data_owner=t.data_owner AND c.name=$3
           AND c.confirmation->>'repeat'=$4 AND c.state='failed'
           AND (NOT jsonb_exists(c.confirmation,'used') OR c.arguments=$5)
         ORDER BY c.created DESC,c.id DESC LIMIT 1 FOR UPDATE OF c",
    )
    .bind(task)
    .bind(generation)
    .bind(name)
    .bind(previous.to_string())
    .bind(SqlJson(arguments))
    .fetch_optional(tx.connection())
    .await?;
    if let Some((id, true)) = decision {
        let used=sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('used',$2::uuid)
             WHERE id=$1 AND decision_expires>clock_timestamp() AND NOT jsonb_exists(confirmation,'used')")
            .bind(id).bind(call).execute(tx.connection()).await?;
        if used.rows_affected() != 1 {
            return Err(CHANGED);
        }
        return Ok(None);
    }
    let text = if decision.is_some() {
        "Nicht ausgeführt. Für diese weitere Änderung gibt es keine gültige einmalige Erlaubnis. Nicht erneut versuchen."
    } else {
        "Noch nicht ausgeführt. Nach der Unterbrechung könnte dies eine Wiederholung sein. Der Auftrag wartet auf eine einmalige Entscheidung. Beende diesen Schritt."
    };
    if decision.is_none() {
        let plan = json!({"repeat": previous, "name":name, "title": "Weitere Änderung nach einer Unterbrechung"});
        request(tx, task, generation, call, &plan).await?;
    }
    let changed = sqlx::query(
        "UPDATE assistant_tool_calls SET state='failed',error=$2,result=jsonb_build_object('error',$2::text),finished=now()
         WHERE id=$1 AND actor_id=lumen_uid() AND state='started'")
        .bind(call).bind(text).execute(tx.connection()).await?;
    if changed.rows_affected() != 1 {
        return Err(CHANGED);
    }
    Ok(Some(text))
}

/// What keeps this command or transfer from starting, if anything. Her yes holds for the whole run, whatever it
/// does there; a run is asked once. The call that asks records the request on its own receipt and ends refused, so that the run, once
/// continued, makes the call again (a completed receipt would count as already done).
pub(crate) async fn computer(
    call: &mut ToolCall,
    receipt: Uuid,
    computer: Uuid,
    name: &str,
) -> Result<Option<ApiError>, ApiError> {
    let task = call.run().ok_or(crate::access::Error::Scope)?.0;
    let states: Vec<String> = sqlx::query_scalar("SELECT decision_state FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND name IN ('lumen_computer_run','lumen_files_transfer') AND jsonb_exists(confirmation,'device') AND decision_state IS NOT NULL")
        .bind(task)
        .fetch_all(call.request.connection())
        .await?;
    let any = |wanted: &str| states.iter().any(|state| state == wanted);
    if any("queued") {
        return Ok(None);
    }
    if any("declined") || any("expired") {
        return Ok(Some(REFUSED));
    }
    if !any("pending") {
        let (title, body) = if call.name == "lumen_files_transfer" {
            (
                format!("Datei von oder zu „{name}“ übertragen"),
                crate::file_transfer::described(&call.arguments),
            )
        } else {
            (
                format!("Befehl auf „{name}“ ausführen"),
                call.arguments["command"].clone(),
            )
        };
        let plan = json!({"title":format!("{title}. Deine Erlaubnis gilt für alle weiteren Befehle dieses Auftrags und seine Dateiübertragungen dort."),
            "body":body,"device":computer,"name":name});
        ask(call, receipt, &plan).await?;
    }
    Ok(Some(ASKED))
}

/// Records on the call's own receipt that it asks the person: `plan` is what she is shown. The run then waits.
pub(crate) async fn ask(call: &mut ToolCall, receipt: Uuid, plan: &Value) -> Result<(), ApiError> {
    let (task, generation) = call.run().ok_or(crate::access::Error::Scope)?;
    request(&mut call.request, task, generation, receipt, plan).await
}

async fn request(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
    receipt: Uuid,
    plan: &Value,
) -> Result<(), ApiError> {
    let count=sqlx::query("UPDATE assistant_tool_calls SET confirmation=$1,decision_state='pending',decision_generation=$2,decision_expires=clock_timestamp()+make_interval(days=>$3) WHERE id=$4 AND task_id=$5 AND actor_id=lumen_uid() AND state='started' AND confirmation IS NULL")
        .bind(SqlJson(plan)).bind(generation).bind(crate::service_calls::RUN_WAITS_DAYS).bind(receipt).bind(task).execute(tx.connection()).await?.rows_affected();
    if count != 1 {
        return Err(CHANGED);
    }
    Ok(())
}

pub(crate) async fn pending(
    tx: &mut RequestTransaction,
    task: Uuid,
    show_repeat: bool,
) -> Result<Vec<SqlJson<Value>>, ApiError> {
    // One at a time. For the computer one answer settles every request of the run, a message to a chat only itself.
    Ok(sqlx::query_scalar("SELECT jsonb_build_object('kind','tool','id',c.id,'tool',c.name,'title',confirmation->>'title',
        'body',CASE WHEN jsonb_exists(confirmation,'repeat') THEN c.arguments::text ELSE confirmation->>'body' END,
        'device',confirmation->>'device','device_name',confirmation->>'name','chat',confirmation->>'chat') || CASE WHEN jsonb_exists(confirmation,'repeat') THEN jsonb_build_object('repeat',confirmation->>'repeat') ELSE '{}'::jsonb END
        FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
        WHERE c.task_id=$1 AND c.actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() AND t.state='waiting_approval' AND t.generation=decision_generation AND ($2 OR NOT jsonb_exists(confirmation,'repeat')) ORDER BY c.created,c.id LIMIT 1").bind(task).bind(show_repeat).fetch_all(tx.connection()).await?)
}

pub(crate) async fn listing(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::proposal_api::begin(&db, &headers, &Method::GET).await?;
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    let show_repeat =
        uri.query() == Some("repeat=true") && tx.session.device == crate::access::Device::Browser;
    let list = pending(&mut tx, task, show_repeat).await?;
    if let Some(row) = list.first().filter(|r| r.0["repeat"].is_string()) {
        let current:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval'")
            .bind(task).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
        crate::task_control::original(&db, &mut tx, task, &current.0, db.origin(), true).await?;
        crate::access::confirmation_authority(
            &mut tx,
            task,
            current.0["generation"].as_i64().ok_or(CHANGED)? as i32,
            row.0["tool"].as_str().ok_or(CHANGED)?,
        )
        .await?;
    }
    tx.commit().await?;
    Ok(Json(json!(
        list.into_iter().map(|x| x.0).collect::<Vec<_>>()
    )))
}

pub(crate) async fn reply(
    State(db): State<Database>,
    Path((task, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
    Json(answer): Json<Answer>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_approvals::receiver(
        &db,
        &headers,
        &Method::POST,
        uri.path().starts_with("/bridge/"),
    )
    .await?;
    // A paired desktop locks its own row for each of its requests and then reads her tasks, or answers this very
    // request. Every answer takes the row of the asked desktop first, before `result_area` shares the task, or the
    // two (or two answers) wait for each other. The recorded preview that names the desktop never changes.
    let target: Option<Option<Uuid>> = sqlx::query_scalar("SELECT (confirmation->>'device')::uuid FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid()")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?;
    if let Some(target) = target.flatten() {
        let user = tx.session.id;
        sqlx::query("SELECT id FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE")
            .bind(target)
            .bind(user)
            .execute(tx.registry().await?)
            .await?;
        tx.actor_role().await?;
    }
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    // Both replies can hold a shared lock on the task here. A second reply must not
    // wait on the receipt while the first one needs the task exclusively to resume.
    let (plan,generation,name):(SqlJson<Value>,i32,String)=sqlx::query_as("SELECT confirmation,decision_generation,name FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() FOR UPDATE SKIP LOCKED")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval' AND generation=$2 FOR UPDATE")
        .bind(task).bind(generation).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    crate::task_control::original(&db, &mut tx, task, &row.0, db.origin(), true).await?;
    let repeat = plan.0.get("repeat");
    if repeat != answer.repeat.map(|v| json!(v)).as_ref()
        || (repeat.is_some() && tx.session.device != crate::access::Device::Browser)
    {
        return Err(CHANGED);
    }
    let outcome = if answer.allow {
        let source =
            crate::access::confirmation_authority(&mut tx, task, generation, &name).await?;
        if let Some(chat) = plan.0["chat"].as_str() {
            // Exactly the text she was shown, sent with her yes.
            let chat = chat.parse().map_err(|_| invalid())?;
            let text = plan.0["body"].as_str().ok_or_else(invalid)?;
            crate::chat::deliver(&mut tx, chat, text, id).await?;
        } else if repeat.is_none() {
            let target = serde_json::from_value(plan.0["device"].clone()).map_err(|_| invalid())?;
            crate::ops_tools::permitted_target(&source, target)?;
            crate::ops_tools::permitted_target(&tx.session, target)?;
        }
        // The stored word of a yes (migration 272).
        "queued"
    } else {
        "declined"
    };
    let stored = sqlx::query(
        "UPDATE assistant_tool_calls SET decision_state=$2 WHERE task_id=$1 AND actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() AND CASE WHEN $4 THEN jsonb_exists(confirmation,'device') ELSE id=$3 END",
    )
    .bind(task)
    .bind(outcome)
    .bind(id)
    .bind(plan.0["device"].is_string())
    .execute(tx.connection())
    .await?;
    if stored.rows_affected() == 0 {
        return Err(CHANGED);
    }
    crate::service_decision::resume(
        &mut tx,
        &json!({"task_id":task,"task_generation":generation}),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"state":outcome})))
}

pub(crate) async fn expire(db: &Database) -> Result<usize, ApiError> {
    let mut worker = db.worker_transaction().await?;
    let due:Vec<(Uuid,Uuid)>=sqlx::query_as("SELECT c.id,c.actor_id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE decision_state='pending' AND (decision_expires<=clock_timestamp() OR t.state IN ('completed','failed','cancelled','interrupted')) ORDER BY decision_expires,c.id LIMIT 100").fetch_all(&mut *worker).await?;
    worker.commit().await?;
    let mut count = 0;
    for (id, actor) in due {
        let mut tx = db.mcp_actor(actor).await?;
        let closed:Option<(Uuid,i32)>=sqlx::query_as("UPDATE assistant_tool_calls c SET decision_state='expired' FROM tasks t WHERE c.id=$1 AND t.id=c.task_id AND c.actor_id=lumen_uid() AND c.decision_state='pending' AND (c.decision_expires<=clock_timestamp() OR t.state IN ('completed','failed','cancelled','interrupted')) RETURNING c.task_id,c.decision_generation")
            .bind(id).fetch_optional(tx.connection()).await?;
        if let Some((task, generation)) = closed {
            crate::service_decision::resume(
                &mut tx,
                &json!({"task_id":task,"task_generation":generation}),
            )
            .await?;
            count += 1;
        }
        tx.commit().await?;
    }
    Ok(count)
}
