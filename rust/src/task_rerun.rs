//! A retry creates a new task; original answers and immutable source copies stay intact.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    task_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    revision: i64,
    request_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Revision {
    revision: i64,
}

pub(crate) async fn disable(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(crate::access::Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let input: Revision = serde_json::from_value(value).map_err(|_| invalid())?;
    if input.revision < 1 {
        return Err(invalid());
    }
    let mut tx = crate::task_create::begin(&db, &headers).await?;
    let task = current(&mut tx, id, false).await?;
    // The former owner refused a reader before it looked for the automation.
    let writable: bool = sqlx::query_scalar("SELECT coalesce(lumen_data_role((SELECT data_owner FROM tasks WHERE id=$1)) IN ('manager','editor'),false)")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if !writable {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    let routine = task["routine_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Automation nicht gefunden.",
        ))?;
    let version: Option<i32> =
        sqlx::query_scalar("SELECT revision FROM routines WHERE id=$1 FOR UPDATE NOWAIT")
            .bind(routine)
            .fetch_optional(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    let version = version.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Automation nicht gefunden.",
    ))?;
    if i64::from(version) != input.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Automation inzwischen geändert. Bitte neu laden.",
        ));
    }
    // Competing controls may already hold a child row while checking this routine.
    sqlx::query("SELECT id FROM tasks WHERE id=$2 OR (routine_id=$1 AND state NOT IN ('completed','failed','cancelled','interrupted')) ORDER BY id FOR UPDATE NOWAIT")
        .bind(routine).bind(id).fetch_all(tx.connection()).await.map_err(|e|task_read::policy(e,task_read::DENIED))?;
    let task = current(&mut tx, id, false).await?;
    if task["routine_id"] != json!(routine) {
        return Err(conflict());
    }
    crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    let owner = Owner(
        task["data_owner"]["user_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        task["data_owner"]["project_id"]
            .as_str()
            .map(str::parse)
            .transpose()
            .map_err(|_| invalid())?,
    );
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    crate::task_control::original(&db, &mut tx, id, &task, db.origin(), true).await?;
    sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=$1")
        .bind(routine)
        .execute(tx.connection())
        .await?;
    let event = tx.event_payload(json!({"state":"cancelled"}));
    let stopped: Vec<Uuid> = sqlx::query_scalar("WITH stopped AS (UPDATE tasks SET state='cancelled',revision=revision+1,updated=now() WHERE routine_id=$1 AND state NOT IN ('completed','failed','cancelled','interrupted') RETURNING id), said AS (INSERT INTO events(data_owner,kind,payload) SELECT $2::text::lumen_data_owner,'task.changed',$3::jsonb||jsonb_build_object('id',id) FROM stopped) SELECT id FROM stopped")
        .bind(routine).bind(owner.sql()).bind(SqlJson(event)).fetch_all(tx.connection()).await?;
    for run in stopped {
        crate::notification_delivery::settle_approval(&mut tx, run).await?;
        crate::acts::stopped(&mut tx, run).await?;
    }
    crate::drive_edit::event(&mut tx, &owner, "routine.changed", json!({"id":routine})).await?;
    let result =
        crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    tx.commit().await?;
    Ok(Json(result))
}
async fn begin(
    db: &Database,
    headers: &axum::http::HeaderMap,
    bridge: bool,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        Ok(db.begin_device(headers, "tasks").await?)
    } else {
        crate::task_create::begin(db, headers).await
    }
}
fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Zuerst den laufenden Auftrag stoppen und den aktuellen Stand laden.",
    )
}
async fn current(tx: &mut RequestTransaction, id: Uuid, locked: bool) -> Result<Value, ApiError> {
    let query = if locked {
        "SELECT to_jsonb(t) FROM tasks t WHERE id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(t) FROM tasks t WHERE id=$1"
    };
    let row = sqlx::query_scalar::<_, SqlJson<Value>>(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    match row {
        Some(row) => Ok(row.0),
        // Readable but not writable: 403 like the former owner, not a hidden task.
        None if locked => Err(crate::task_control::unwritable(tx, id).await?),
        None => Err(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden.")),
    }
}

pub(crate) async fn rerun(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    // Paired project clients reach this through their project task route.
    let bridge = request.uri().path().starts_with("/bridge/");
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        (!bridge).then_some(crate::access::Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let input: Input = serde_json::from_value(value).map_err(|_| invalid())?;
    if input.revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, bridge).await?;
    let mut before = current(&mut tx, id, false).await?;
    crate::task_library::check(&mut tx, id).await?;
    if let Some(model) = before["model"].as_str().map(str::to_owned) {
        tx.commit().await?;
        if !crate::provider_models::available(&db, &headers, &model, false, false).await? {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Dieses Servermodell ist nicht verfügbar.",
            ));
        }
        tx = begin(&db, &headers, bridge).await?;
        crate::task_library::check(&mut tx, id).await?;
        let checked = current(&mut tx, id, false).await?;
        if before["model"] != checked["model"] {
            return Err(conflict());
        }
        before = checked;
    }
    let key = format!("rerun:{id}:{}", input.request_id);
    let owner = Owner(
        before["data_owner"]["user_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        before["data_owner"]["project_id"]
            .as_str()
            .map(str::parse)
            .transpose()
            .map_err(|_| invalid())?,
    );
    for key in [
        format!("task-user:{}", tx.session.id),
        format!("task-space:{}", owner.key()),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    let old = current(&mut tx, id, true).await?;
    if old["data_owner"] != before["data_owner"] {
        return Err(conflict());
    }
    crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    crate::task_control::original(&db, &mut tx, id, &old, db.origin(), false).await?;
    if old["actor_id"] != json!(tx.session.id) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur eigene Aufträge können erneut ausgeführt werden.",
        ));
    }
    // The text of a woken turn or of a subtask is Lumen's, not the person's: a copy would start a new conversation from
    // it as if she had written it, outside the family that read what it rests on (`lumen_wrote_text`).
    let wake = old["engine_trace"]["woken"] == true
        && old["routine_id"].is_string()
        && matches!(old["state"].as_str(), Some("failed" | "interrupted"))
        && sqlx::query_scalar::<_, bool>("SELECT lumen_root($1)=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !wake && task_read::lumens_text(&mut tx, id).await? {
        return Err(task_read::LUMENS_TEXT);
    }
    if let Some(replay) = sqlx::query_scalar::<_, Uuid>(
        "SELECT id FROM tasks WHERE actor_id=lumen_uid() AND rerun_of=$1 AND idempotency_key=$2",
    )
    .bind(id)
    .bind(&key)
    .fetch_optional(tx.connection())
    .await?
    {
        let result =
            crate::task_api::result(&mut tx, replay, db.origin(), task_read::Columns::Full).await?;
        tx.commit().await?;
        return Ok(Json(result).into_response());
    }
    if old["kind"] == "compose_pdf" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "PDF-Aufträge in Lumen Compose mit der gewünschten Bearbeitung erneut anlegen.",
        ));
    }
    if sqlx::query_scalar::<_, bool>(
        "SELECT EXISTS(SELECT 1 FROM code_native_turns WHERE task_id=$1)",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Coding-Aufträge in Lumen Code mit dem aktuellen Dateistand erneut starten.",
        ));
    }
    if old["revision"] != input.revision
        || !(matches!(
            old["state"].as_str(),
            Some("completed" | "failed" | "cancelled" | "interrupted")
        ) || old["state"] == "paused" && old["routine_id"].is_null())
    {
        return Err(conflict());
    }
    if sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT 1 FROM tasks WHERE rerun_of=$1 AND state NOT IN ('completed','failed','cancelled','interrupted'))").bind(id).fetch_one(tx.connection()).await? { return Err(conflict()); }
    let mut selected = old.clone();
    let routine = if let Some(routine) = old["routine_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
    {
        let row: SqlJson<Value> =
            sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE id=$1 FOR SHARE NOWAIT")
                .bind(routine)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(ApiError(
                    StatusCode::NOT_FOUND,
                    "Die Automation ist nicht mehr verfügbar.",
                ))?;
        if sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state NOT IN ('completed','failed','cancelled','interrupted'))").bind(routine).fetch_one(tx.connection()).await? { return Err(conflict()); }
        selected["kind"] = row.0["kind"].clone();
        selected["prompt"] = if row.0["prompt"].as_str().is_some_and(|s| !s.is_empty()) {
            row.0["prompt"].clone()
        } else {
            row.0["name"].clone()
        };
        selected["context_ids"] = row.0["source_ids"].clone();
        selected["attachments"] = json!([]);
        selected["service_refs"] = row.0["service_refs"].clone();
        Some(row.0)
    } else {
        None
    };
    crate::task_control::original(&db, &mut tx, id, &old, db.origin(), true).await?;
    if wake {
        let row = routine.as_ref().ok_or_else(invalid)?;
        let fresh = crate::routine_jobs::repeat_wake(&mut tx, row, &old, &key, db.origin())
            .await?
            .ok_or_else(conflict)?;
        sqlx::query("UPDATE tasks SET rerun_of=$2,manual_run=true WHERE id=$1")
            .bind(fresh)
            .bind(id)
            .execute(tx.connection())
            .await?;
        crate::outflow::repeated(&mut tx, (id, &old), fresh, false, true).await?;
        return finish(tx, db.origin(), owner, id, &old, fresh).await;
    }
    let mut history = crate::task_api::history_values(&mut tx, id, db.origin()).await?;
    history.pop();
    // Trying again what did not get through quotes what came before cut, as the next turn does
    // (`taskexec_context`): the failed turn itself is not among what the repeat quotes.
    if crate::taskexec_context::unfit(&old)
        && let Some(last) = history.last_mut()
    {
        last["engine_trace"]["unfit"] = json!(true);
    }
    let carries = !history.is_empty() || old["checkpoint"].as_str().is_some_and(|v| !v.is_empty());
    let confirmed = crate::task_create::confirmed_since(&mut tx, id).await?;
    let fresh = crate::task_create::repeat(
        &mut tx,
        &selected,
        &selected["attachments"],
        &key,
        db.origin(),
        // The same kind of start as the original: what Lumen began on its own is repeated as its own, whoever
        // presses „Wiederholen“, and a routine's run is no conversation either way. What nobody watched stays
        // unwatched: a repeat does not turn the text a program wrote into something the person typed. What she typed
        // while her desktop's confirmation was over counts as typed once she has confirmed it (`confirmed_since`).
        if old["asked"] != true || routine.is_some() {
            crate::task_create::Start::Clock
        } else if old["watched"] == true || confirmed {
            crate::task_create::Start::Person
        } else {
            crate::task_create::Start::Unwatched
        },
    )
    .await?;
    // A run of a chat stays one: it stands where the first one did, and where the others read along it still reaches
    // only what they may (`project_chat::readers`).
    sqlx::query("INSERT INTO chat_runs(task_id,chat_id,user_id,message_id,about) SELECT $1,chat_id,user_id,message_id,about FROM chat_runs WHERE task_id=$2 AND user_id=lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL")
        .bind(fresh)
        .bind(id)
        .execute(tx.connection())
        .await?;
    if let Some(scope) = crate::project_chat::lookup(&mut tx, id).await? {
        let refs: Vec<crate::task_sources::Source> =
            serde_json::from_value(selected["attachments"].clone()).map_err(|_| invalid())?;
        crate::project_chat::inputs(&mut tx, id, db.origin(), &refs).await?;
        crate::project_chat::inherit(&mut tx, fresh, &scope, &refs, db.origin(), true).await?;
    }
    crate::infrastructure::inherit(&mut tx, id, fresh).await?;
    crate::outflow::repeated(
        &mut tx,
        (id, &old),
        fresh,
        routine.is_none(),
        carries || old["engine_trace"]["arrived"].is_object(),
    )
    .await?;
    let title = routine
        .as_ref()
        .map_or(&old["title"], |r| &r["name"])
        .as_str()
        .ok_or_else(invalid)?;
    sqlx::query("UPDATE tasks SET rerun_of=$1,title=$2,checkpoint=$3,history_snapshot=$4,routine_id=$5,routine_revision=$6,manual_run=$7 WHERE id=$8")
        .bind(id).bind(title).bind(old["checkpoint"].as_str().ok_or_else(invalid)?).bind(SqlJson(json!(history)))
        .bind(routine.as_ref().and_then(|r|r["id"].as_str()).and_then(|v|v.parse::<Uuid>().ok()))
        .bind(routine.as_ref().and_then(|r|r["revision"].as_i64()).map(|v|v as i32)).bind(routine.is_some()).bind(fresh).execute(tx.connection()).await?;
    finish(tx, db.origin(), owner, id, &old, fresh).await
}

async fn finish(
    mut tx: RequestTransaction,
    server: &str,
    owner: Owner,
    id: Uuid,
    old: &Value,
    fresh: Uuid,
) -> Result<Response, ApiError> {
    if old["routine_id"].is_string() && old["engine_trace"]["arrived"].is_object() {
        // A new instruction can be shorter. The old event data is still data.
        let trace = &old["engine_trace"];
        let mut range =
            json!({"arrived":trace["arrived"],"arrival_source":trace["arrival_source"]});
        if trace["woken"] != true {
            let from = trace["event_from"].as_u64().ok_or_else(invalid)?;
            let input = old["prompt"]
                .as_str()
                .ok_or_else(invalid)?
                .chars()
                .skip(from as usize)
                .collect::<String>();
            range["event_from"]=json!(sqlx::query_scalar::<_,i32>("UPDATE tasks SET prompt=prompt||$2 WHERE id=$1 RETURNING char_length(prompt)-char_length($2)").bind(fresh).bind(input).fetch_one(tx.connection()).await?);
        }
        crate::outflow::stated(&mut tx, fresh, range).await?;
    }
    crate::drive_edit::event(
        &mut tx,
        &owner,
        "task.rerun",
        json!({"id":fresh,"previous":id}),
    )
    .await?;
    let result = crate::task_api::result(&mut tx, fresh, server, task_read::Columns::Full).await?;
    tx.commit().await?;
    Ok(Json(result).into_response())
}
