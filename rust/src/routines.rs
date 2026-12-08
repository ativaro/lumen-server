//! Routine controls share account budget locks with all automatic task producers.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{SignedDuration, Timestamp};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// How much of the answer of a run the history shows; the whole answer is the run's file.
const ANSWER_SHOWN: i32 = 1000;

#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
struct Routine {
    name: String,
    kind: String,
    prompt: String,
    trigger: String,
    interval_minutes: i32,
    cron: String,
    timezone: String,
    service_ids: Vec<Uuid>,
    source_ids: Vec<Uuid>,
    /// „Nur wenn es Neues gibt“ (`routine_jobs::news`). Without the field a saved routine keeps what it has: a
    /// program that does not know it takes nothing away.
    #[serde(skip_serializing_if = "Option::is_none")]
    only_new: Option<bool>,
}
impl Default for Routine {
    fn default() -> Self {
        Self {
            name: String::new(),
            kind: "assistant".into(),
            prompt: String::new(),
            trigger: "interval".into(),
            interval_minutes: 1440,
            cron: "0 9 * * *".into(),
            timezone: "Europe/Zurich".into(),
            service_ids: vec![],
            source_ids: vec![],
            only_new: None,
        }
    }
}
impl Routine {
    fn parse(value: Value, now: Timestamp) -> Result<Self, ApiError> {
        let body: Self = serde_json::from_value(value).map_err(|_| invalid())?;
        if body.name.is_empty()
            || body.name.chars().count() > 100
            || body.prompt.chars().count() > 20000
            || body.kind != "assistant"
            || !(matches!(body.trigger.as_str(), "interval" | "schedule" | "external")
                || crate::routine_jobs::ARRIVALS.contains(&body.trigger.as_str()))
            || !(15..=525600).contains(&body.interval_minutes)
            || body.cron.chars().count() > 100
            || body.timezone.chars().count() > 80
            || body.source_ids.len() > 20
            || body.service_ids.len() > 5
        {
            return Err(invalid());
        }
        let zone = jiff::tz::TimeZone::get(&body.timezone).map_err(|_| invalid())?;
        let cron = crate::routine_clock::cron(&body.cron)?;
        if body.trigger == "schedule" {
            // Every distance of the starts of the next year counts, not only the first: `0,15,16 * * * *` has
            // one of a minute. The end of the computable starts is no error: a plan like `0 9 29 2 *` has few.
            let horizon = now + SignedDuration::from_secs(366 * 86400);
            let mut at = cron
                .find_next_occurrence(&now.to_zoned_datetime(zone), false)
                .map_err(|_| invalid())?;
            for step in 0..2000 {
                let next = match cron.find_next_occurrence(&at, false) {
                    Ok(next) => next,
                    Err(_) if step > 0 => break,
                    Err(_) => return Err(invalid()),
                };
                if at.timestamp().duration_until(next.timestamp()) < SignedDuration::from_secs(900)
                {
                    return Err(ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Mindestens 15 Minuten Abstand wählen.",
                    ));
                }
                at = next;
                if step > 0 && at.timestamp() > horizon {
                    break;
                }
            }
        }
        Ok(body)
    }
    fn value(&self) -> Result<Value, ApiError> {
        serde_json::to_value(self).map_err(|_| invalid())
    }
}

/// A validated routine schedule, without any stored routine or source access.
pub(crate) fn schedule(value: Value, now: Timestamp) -> Result<Value, ApiError> {
    Routine::parse(value, now)?.value()
}

/// code-writes: a Code flow's routine fields and service references under the routine checks.
pub(crate) async fn code_flow_refs(
    tx: &mut RequestTransaction,
    value: Value,
) -> Result<Value, ApiError> {
    let body = Routine::parse(value, Timestamp::now()).map_err(|_| {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Zeitplan oder Quellen ungültig.",
        )
    })?;
    let owner = crate::file_upload::Owner(tx.session.id, None).sql();
    sources(tx, &body, &owner).await
}

fn missing() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Routine nicht gefunden.")
}
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Routine inzwischen geändert. Bitte neu laden.",
    )
}

async fn sources(
    tx: &mut RequestTransaction,
    body: &Routine,
    owner: &str,
) -> Result<Value, ApiError> {
    let mut ids = body.source_ids.clone();
    ids.sort_unstable();
    ids.dedup();
    if !ids.is_empty() {
        source_area(tx, "notes").await?;
        // No row lock: FOR SHARE applies the UPDATE policy and would hide notes the user may only read.
        // The data-owner locks below fence concurrent consent changes, as for task and run sources.
        let rows:Vec<(Uuid,String)>=sqlx::query_as("SELECT id,data_owner::text FROM documents WHERE id=ANY($1) AND kind='note' AND ai_allowed AND NOT deleted ORDER BY id")
            .bind(&ids).fetch_all(tx.connection()).await?;
        if rows.len() != ids.len() {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Ein gewählter Kontext ist nicht mehr für Lumen freigegeben.",
            ));
        }
        for (_, source) in rows {
            sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
                .bind(&source)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, "Eine Quellenfreigabe wurde entzogen."))?;
            crate::task_read::audience(tx, &source, owner).await?;
        }
    }
    let mut refs = vec![];
    if !body.service_ids.is_empty() {
        source_area(tx, "services").await?;
    }
    for id in &body.service_ids {
        if refs.iter().any(|r: &Value| r["id"] == id.to_string()) {
            continue;
        }
        let (row, cfg) = crate::service_access::owned(tx, *id).await?;
        if cfg["always_on"] != true {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Serveraufträge benötigen ausdrücklich dauerhaft freigegebene Dienste.",
            ));
        }
        let source = crate::file_upload::Owner(
            row["owner_user_id"]
                .as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
            row["owner_project_id"]
                .as_str()
                .map(str::parse)
                .transpose()
                .map_err(|_| invalid())?,
        )
        .sql();
        crate::task_read::audience(tx, &source, owner).await?;
        refs.push(json!({"id":id,"revision":row["revision"]}));
    }
    Ok(json!(refs))
}

async fn source_area(tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
    use crate::access::Device;
    if matches!(tx.session.device, Device::Browser | Device::Worker) {
        return Ok(());
    }
    if let Device::Desktop { id, ref app } = tx.session.device {
        if app != "code" {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        sqlx::query("SELECT lumen_lock_code_area($1,$2)")
            .bind(id)
            .bind(if area == "notes" { "memory" } else { area })
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben.")
            })?;
        return Ok(());
    }
    if !tx.session.capabilities.iter().any(|v| v == area) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    if let Device::Mobile(id) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,$2)")
            .bind(id)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben.")
            })?;
    }
    Ok(())
}

pub(crate) async fn writable(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, String), ApiError> {
    sqlx::query("SELECT lumen_lock_data_owner(data_owner) FROM routines WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, "Die Routine ist nicht mehr freigegeben."))?;
    let row:Option<(SqlJson<Value>,String,String)>=sqlx::query_as("SELECT to_jsonb(r),data_owner::text,lumen_data_role(data_owner) FROM routines r WHERE id=$1 FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let (row, owner, role) = row.ok_or_else(missing)?;
    if !matches!(role.as_str(), "manager" | "editor") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Routine ist nur zum Lesen freigegeben.",
        ));
    }
    Ok((row.0, owner))
}

async fn save_value(
    tx: &mut RequestTransaction,
    id: Option<Uuid>,
    body: Routine,
    revision: Option<i64>,
    creation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let owner = if let Some(id) = id {
        let (old, owner) = writable(tx, id).await?;
        crate::wake::not_here(&old)?;
        if old["code_plan"].as_object().is_some_and(|v| !v.is_empty()) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diesen Ablauf unter Code & Automation bearbeiten.",
            ));
        }
        if old["revision"].as_i64() != revision || !old["project_item_id"].is_null() {
            return Err(changed());
        }
        owner
    } else {
        crate::file_upload::Owner(tx.session.id, None).sql()
    };
    let refs = sources(tx, &body, &owner).await?;
    let user = tx.session.id;
    if let Some(creation) = creation.filter(|_| id.is_none()) {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("routine-create:{creation}"))
            .execute(tx.connection())
            .await?;
        let previous: Option<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND user_id=lumen_uid() FOR SHARE",
        )
        .bind(creation)
        .fetch_optional(tx.connection())
        .await?;
        if let Some(previous) = previous {
            let mut expected = body.value()?;
            expected
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("service_ids");
            expected["service_refs"] = refs;
            if expected
                .as_object()
                .ok_or_else(invalid)?
                .iter()
                .any(|(key, value)| previous.0[key] != *value)
            {
                return Err(changed());
            }
            let mut row = public(previous.0);
            row["can_write"] = json!(true);
            return Ok(row);
        }
    }
    let (sql, id) = if let Some(id) = id {
        (
            "UPDATE routines SET name=$4,kind=$5,prompt=$6,trigger=$7,interval_minutes=$8,cron=$9,timezone=$10,source_ids=$11,service_refs=$12,revision=revision+1,enabled=false,only_new=coalesce($13,only_new) WHERE id=$1 AND lumen_uid()=$2 AND data_owner=$3::text::lumen_data_owner RETURNING to_jsonb(routines)",
            id,
        )
    } else {
        (
            "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,only_new) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10,$11,$12,coalesce($13,false)) RETURNING to_jsonb(routines)",
            creation.unwrap_or_else(Uuid::new_v4),
        )
    };
    let row: SqlJson<Value> = sqlx::query_scalar(sql)
        .bind(id)
        .bind(user)
        .bind(owner)
        .bind(&body.name)
        .bind(&body.kind)
        .bind(&body.prompt)
        .bind(&body.trigger)
        .bind(body.interval_minutes)
        .bind(&body.cron)
        .bind(&body.timezone)
        .bind(SqlJson(json!(body.source_ids)))
        .bind(SqlJson(refs))
        .bind(body.only_new)
        .fetch_optional(tx.connection())
        .await?
        .ok_or_else(changed)?;
    let mut row = public(row.0);
    row["can_write"] = json!(true);
    Ok(row)
}

async fn save(db: Database, request: Request, id: Option<Uuid>) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, mut value, _slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let revision = if id.is_some() {
        Some(
            value
                .as_object_mut()
                .and_then(|v| v.remove("revision"))
                .and_then(|v| v.as_i64())
                .filter(|v| *v >= 1)
                .ok_or_else(invalid)?,
        )
    } else {
        None
    };
    let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
        .await
        .map_err(|_| invalid())??;
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    let value = save_value(&mut tx, id, body, revision, None).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    save(db, request, None).await
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    save(db, request, Some(id)).await
}

pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
        .await
        .map_err(|_| invalid())??;
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    let value = preview_value(&mut tx, body).await?;
    tx.commit().await?;
    Ok(Json(value))
}
async fn preview_value(tx: &mut RequestTransaction, body: Routine) -> Result<Value, ApiError> {
    let owner = crate::file_upload::Owner(tx.session.id, None).sql();
    let refs = sources(tx, &body, &owner).await?;
    let budget = crate::automation_policy::budget(tx).await?;
    let row = body.value()?;
    let mut now = Timestamp::now();
    let mut dates = vec![];
    for _ in 0..3 {
        // An external event start has no clock.
        let Some(next) = crate::routine_clock::next(&row, now)? else {
            break;
        };
        now = next;
        dates.push(crate::calendar_recurrence::iso(now, jiff::tz::Offset::UTC));
    }
    Ok(
        json!({"next_runs":dates,"kind":body.kind,"writes":false,"service_refs":refs,"daily_budget":budget["limit"],"max_parallel":1,"location":"server"}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Enabled {
    enabled: bool,
    revision: i64,
}

fn source_config(row: &Value) -> Result<Routine, ApiError> {
    let refs = row["service_refs"].as_array().ok_or_else(invalid)?;
    Ok(Routine {
        source_ids: serde_json::from_value(row["source_ids"].clone()).map_err(|_| invalid())?,
        service_ids: refs
            .iter()
            .map(|r| {
                r["id"]
                    .as_str()
                    .and_then(|v| v.parse().ok())
                    .ok_or_else(invalid)
            })
            .collect::<Result<Vec<_>, _>>()?,
        ..Routine::default()
    })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ManualRun {
    revision: i32,
    idempotency_key: Uuid,
}

pub(crate) async fn manual_run(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("code")), "code").await?;
    let body: ManualRun = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("code"))
        .await?;
    let device = crate::task_read::device(&tx).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.",
    ))?;
    let version: i32 = sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,NULL)")
        .bind(device)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(
                e,
                "Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.",
            )
        })?;
    let (row, owner) = writable(&mut tx, id).await?;
    if row["user_id"] != json!(tx.session.id) {
        return Err(missing());
    }
    if row["revision"] != body.revision {
        return Err(changed());
    }
    crate::wake::not_here(&row)?;
    if !row["project_item_id"].is_null()
        || row["code_plan"].as_object().is_none_or(|v| !v.is_empty())
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diesen Ablauf direkt in Code öffnen.",
        ));
    }
    let destination = crate::file_upload::Owner(tx.session.id, None);
    crate::task_create::lock_submission(&mut tx, &destination).await?;
    let config = source_config(&row)?;
    if sources(&mut tx, &config, &owner).await? != row["service_refs"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dienstfreigaben wurden geändert.",
        ));
    }
    let key = format!(
        "cr:{}:{}:{}",
        device.simple(),
        version,
        body.idempotency_key.simple()
    );
    let previous: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE actor_id=lumen_uid() AND idempotency_key=$1",
    )
    .bind(&key)
    .fetch_optional(tx.connection())
    .await?;
    let task = if let Some(previous) = previous {
        if previous.0["routine_id"] != json!(id) || previous.0["routine_revision"] != body.revision
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Durchlauf-ID wurde bereits anders verwendet.",
            ));
        }
        previous.0
    } else {
        let task = crate::task_create::routine(&mut tx, &row, &key, db.origin()).await?;
        sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(task)
            .fetch_one(tx.connection())
            .await?
            .0
    };
    crate::task_control::code_run(&db, &mut tx, &task).await?;
    let result = crate::task_api::public(task, db.origin());
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn enable(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Enabled = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    let value = enable_value(&mut tx, id, body).await?;
    tx.commit().await?;
    Ok(Json(value))
}
async fn enable_value(
    tx: &mut RequestTransaction,
    id: Uuid,
    body: Enabled,
) -> Result<Value, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    let (row, owner) = writable(tx, id).await?;
    if !row["project_item_id"].is_null() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Automation wird in Projekte verwaltet.",
        ));
    }
    if row["revision"].as_i64() != Some(body.revision) {
        return Err(changed());
    }
    // A wake of Lumen's can only be let go on by the person once it was stopped.
    if row["origin"] == "lumen" {
        return crate::wake::resume(tx, &row, body.enabled).await;
    }
    if body.enabled {
        let archived:Vec<bool>=sqlx::query_scalar("SELECT archived FROM code_library WHERE definition->>'routine_id'=$1 ORDER BY id FOR UPDATE").bind(id.to_string()).fetch_all(tx.connection()).await?;
        if archived.iter().any(|v| *v) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.",
            ));
        }
        let cfg = source_config(&row)?;
        if sources(tx, &cfg, &owner).await? != row["service_refs"] {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dienstfreigabe geändert. Bitte die Routine bearbeiten und erneut prüfen.",
            ));
        }
    }
    let next = crate::routine_clock::next(&row, Timestamp::now())?;
    if body.enabled && row["code_plan"]["clock"]["kind"] == "once" && next.is_none() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte eine zukünftige Startzeit wählen.",
        ));
    }
    sqlx::query("UPDATE routines SET enabled=$2,next_run=$3::text::timestamptz,project_error='',revision=revision+1,last_event=(SELECT COALESCE(max(id),0) FROM events) WHERE id=$1")
        .bind(id).bind(body.enabled).bind(next.map(|v|v.to_string())).execute(tx.connection()).await?;
    Ok(json!({"ok":true}))
}

pub(crate) async fn delete(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE).await?;
    let (row, _) = writable(&mut tx, id).await?;
    if !row["project_item_id"].is_null() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Automation wird in Projekte verwaltet.",
        ));
    }
    if row["origin"] == "lumen" {
        crate::wake::stop(&mut tx, id).await?;
    } else {
        sqlx::query("DELETE FROM routines WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}
fn public(mut value: Value) -> Value {
    // A wake that waits for a computer or a command has no next run: its next_run only paces the looking.
    if !value["awaits"].is_null() {
        value["next_run"] = Value::Null;
    }
    for key in ["created", "updated", "next_run", "due"] {
        if let Some(time) = value[key].as_str().and_then(|v| v.parse().ok()) {
            value[key] = json!(crate::calendar_recurrence::iso(time, jiff::tz::Offset::UTC));
        }
    }
    if let Some(object) = value.as_object_mut() {
        for key in ["data_owner", "owner_user_id", "owner_project_id", "chain"] {
            object.remove(key);
        }
    }
    value
}
pub(crate) async fn list_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('can_write',lumen_data_role(r.data_owner) IN ('manager','editor'),'code_entry_id',(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=r.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1),'event_key',EXISTS(SELECT 1 FROM routine_event_inputs i WHERE i.routine_id=r.id),'event_last',(SELECT jsonb_build_object('at',i.last_at,'event',i.last_event,'outcome',i.last_outcome) FROM routine_event_inputs i WHERE i.routine_id=r.id AND i.last_at IS NOT NULL),'last_run',(SELECT jsonb_build_object('state',t.state,'created',t.created) FROM tasks t WHERE t.routine_id=r.id ORDER BY t.created DESC,t.id DESC LIMIT 1)) FROM routines r WHERE project_item_id IS NULL AND ended IS NULL ORDER BY created,id")
        .fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter()
            .map(|v| {
                let unreadable = crate::routine_clock::schedule_unreadable(&v.0);
                let mut row = public(v.0);
                row["schedule_invalid"] = json!(unreadable);
                row
            })
            .collect::<Vec<_>>()
    ))
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let result = list_value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn history_value(
    tx: &mut RequestTransaction,
    id: Uuid,
    owners: Option<Vec<String>>,
) -> Result<Value, ApiError> {
    let allowed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND ($2::text[] IS NULL OR data_owner::text=ANY($2)))")
        .bind(id).bind(owners).fetch_one(tx.connection()).await?;
    if !allowed {
        return Err(ApiError(StatusCode::NOT_FOUND, "Routine nicht gefunden."));
    }
    // The answer of a run is its result; a longer one stays whole in the file (`artifact_id`).
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state',state,'error',error,'created',created,'artifact_id',artifact_id,'result',left(result,$2),'result_cut',char_length(result)>$2) FROM tasks WHERE routine_id=$1 ORDER BY created DESC,id DESC LIMIT 30")
        .bind(id).bind(ANSWER_SHOWN).fetch_all(tx.connection()).await?;
    let mut runs = json!(rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>());
    withhold(tx, &mut runs).await?;
    Ok(runs)
}
/// A device reads the answer of a run only where it could read the run as a task (`task_read::result_area`):
/// a run in an Inbox conversation also needs the `inbox` capability. The run stays listed without it.
async fn withhold(tx: &mut RequestTransaction, runs: &mut Value) -> Result<(), ApiError> {
    if crate::task_read::device(tx).is_none()
        || tx.session.capabilities.iter().any(|area| area == "inbox")
    {
        return Ok(());
    }
    let ids: Vec<Uuid> = runs
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|run| run["id"].as_str()?.parse().ok())
        .collect();
    let rows:Vec<(Uuid,SqlJson<Value>,SqlJson<Value>)>=sqlx::query_as("SELECT t.id,t.attachments,c.attachments FROM tasks t JOIN tasks c ON c.id=t.conversation_id WHERE t.id=ANY($1)")
        .bind(&ids).fetch_all(tx.connection()).await?;
    for (id, own, root) in rows {
        let inbox = |refs: &Value| crate::task_read::inbox_context(refs).unwrap_or(true);
        if inbox(&own.0) || inbox(&root.0) {
            for run in runs.as_array_mut().into_iter().flatten() {
                if run["id"] == json!(id) {
                    run["result"] = json!("");
                    run["result_cut"] = json!(false);
                }
            }
        }
    }
    Ok(())
}
pub(crate) async fn history(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let result = history_value(&mut tx, id, None).await?;
    // The same reader of task answers as the list of tasks and a task's details.
    crate::task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn tool(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    if call.name == "lumen_server_routines" {
        crate::code_source::fields(&call.arguments, &[])?;
        return list_value(&mut call.request).await;
    }
    let owners = call.file_owners().await?;
    if call.name == "lumen_routines_list" {
        crate::code_source::fields(&call.arguments, &[])?;
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'kind',kind,'trigger',trigger,'enabled',enabled,'next_run',next_run,'revision',revision,'origin',origin,'conversation_id',wake_conversation)||CASE WHEN awaits IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('awaits',awaits) END FROM routines WHERE ended IS NULL AND ($1::text[] IS NULL OR data_owner::text=ANY($1)) ORDER BY created,id LIMIT 100")
            .bind(owners).fetch_all(call.request.connection()).await?;
        return Ok(json!(
            rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
        ));
    }
    crate::code_source::fields(&call.arguments, &["id"])?;
    let id = match call.arguments["id"].as_str() {
        Some(id) => id.parse().map_err(|_| invalid())?,
        // Without an id the history is that of the routine this run belongs to: what the earlier
        // runs answered, so that a recurring run need not tell the person the same twice.
        None if call.name == "lumen_routine_history" => {
            let own: Option<Option<Uuid>> =
                sqlx::query_scalar("SELECT routine_id FROM tasks WHERE id=$1")
                    .bind(call.task_id())
                    .fetch_optional(call.request.connection())
                    .await?;
            own.flatten().ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Dieser Lauf gehört zu keiner Routine.",
            ))?
        }
        None => return Err(invalid()),
    };
    if call.name == "lumen_server_routine_history" {
        let allowed: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND project_item_id IS NULL)",
        )
        .bind(id)
        .fetch_one(call.request.connection())
        .await?;
        if !allowed {
            return Err(ApiError(StatusCode::NOT_FOUND, "Routine nicht gefunden."));
        }
        let runs = history_value(&mut call.request, id, None).await?;
        return Ok(json!({"runs": runs}));
    }
    let mut runs = history_value(&mut call.request, id, owners).await?;
    told(&mut call.request, &mut runs).await?;
    Ok(runs)
}
/// What each run told the person: the notices of the run, cut like its answer. Only the run's own
/// tool adds it (the person's notices, read with her rights), so that a recurring run can see what
/// she already got and need not report it twice.
async fn told(tx: &mut RequestTransaction, runs: &mut Value) -> Result<(), ApiError> {
    let ids: Vec<Uuid> = runs
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|run| run["id"].as_str()?.parse().ok())
        .collect();
    let rows:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT task_id,jsonb_agg(jsonb_build_object('title',title,'text',left(body,$2),'text_cut',char_length(body)>$2) ORDER BY created,id) FROM notifications WHERE task_id=ANY($1) AND user_id=lumen_uid() GROUP BY task_id")
        .bind(&ids).bind(ANSWER_SHOWN).fetch_all(tx.connection()).await?;
    for run in runs.as_array_mut().into_iter().flatten() {
        let told = rows
            .iter()
            .find(|(task, _)| run["id"] == json!(task))
            .map_or_else(|| json!([]), |(_, told)| told.0.clone());
        run["told"] = told;
    }
    Ok(())
}

pub(crate) async fn control_tool(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let mut value = call.arguments.clone();
    if call.name == "lumen_server_routine_enable" {
        let id = value
            .as_object_mut()
            .and_then(|v| v.remove("id"))
            .and_then(|v| v.as_str().and_then(|s| s.parse::<Uuid>().ok()))
            .ok_or_else(invalid)?;
        // A model on the paired desktop cannot let a wake of Lumen's go on: only the person does, in the list.
        crate::wake::not_here(&writable(&mut call.request, id).await?.0)?;
        let body = serde_json::from_value(value).map_err(|_| invalid())?;
        return enable_value(&mut call.request, id, body).await;
    }
    let mut identity = None;
    let mut revision = None;
    if call.name == "lumen_server_routine_edit" {
        identity = Some(
            value
                .as_object_mut()
                .and_then(|v| v.remove("id"))
                .and_then(|v| v.as_str().and_then(|s| s.parse::<Uuid>().ok()))
                .ok_or_else(invalid)?,
        );
        revision = Some(
            value
                .as_object_mut()
                .and_then(|v| v.remove("revision"))
                .and_then(|v| v.as_i64())
                .filter(|v| *v >= 1)
                .ok_or_else(invalid)?,
        );
    }
    if matches!(
        call.name.as_str(),
        "lumen_routine_preview" | "lumen_routine_prepare"
    ) {
        crate::code_source::fields(
            &value,
            if call.name == "lumen_routine_prepare" {
                &[
                    "name",
                    "prompt",
                    "trigger",
                    "cron",
                    "timezone",
                    "source_ids",
                    "only_new",
                ]
            } else {
                &["name", "prompt", "cron", "timezone"]
            },
        )?;
        // A prepared routine may also wait for a change or for an event from outside; the preview is about a schedule.
        let start = match value.get("trigger").map(|v| v.as_str()) {
            None => "schedule",
            Some(Some(v))
                if matches!(v, "schedule" | "external")
                    || crate::routine_jobs::ARRIVALS.contains(&v) =>
            {
                v
            }
            Some(_) => return Err(invalid()),
        }
        .to_owned();
        value["kind"] = json!("assistant");
        value["trigger"] = json!(start);
    }
    let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
        .await
        .map_err(|_| invalid())??;
    if call.name == "lumen_routine_prepare" {
        sources(&mut call.request, &body, &call.destination).await?;
    }
    if matches!(
        call.name.as_str(),
        "lumen_routine_preview" | "lumen_server_routine_preview"
    ) {
        return preview_value(&mut call.request, body).await;
    }
    let creation = if identity.is_none() {
        Some(Uuid::new_v5(
            &Uuid::NAMESPACE_URL,
            format!(
                "lumen:routine:{}:{}",
                call.request.session.id,
                operation.ok_or_else(invalid)?
            )
            .as_bytes(),
        ))
    } else {
        None
    };
    save_value(&mut call.request, identity, body, revision, creation).await
}

pub(crate) async fn read_budget(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    let value = crate::automation_policy::budget(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Budget {
    revision: i32,
    daily_limit: i32,
}

pub(crate) async fn change_budget(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Budget = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 || !(1..=4096).contains(&body.daily_limit) {
        return Err(invalid());
    }
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let before = crate::automation_policy::budget(&mut tx).await?;
    if i64::from(body.daily_limit) > before["max_limit"].as_i64().ok_or_else(invalid)? {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Das KI-Budget überschreitet die Grenze dieses Servers.",
        ));
    }
    if before["revision"].as_i64() != Some(i64::from(body.revision)) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das KI-Budget wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    sqlx::query("INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET daily_limit=excluded.daily_limit,revision=automatic_model_preferences.revision+1")
        .bind(body.daily_limit).execute(tx.connection()).await?;
    if i64::from(body.daily_limit) > before["daily_limit"].as_i64().ok_or_else(invalid)? {
        sqlx::query("UPDATE code_block_runs SET value=value-'model_wait_until',revision=revision+1,updated=now() WHERE id IN (SELECT id FROM code_block_runs WHERE owner_id=lumen_uid() AND value ? 'model_wait_until' FOR UPDATE SKIP LOCKED)")
            .execute(tx.connection()).await?;
        sqlx::query("UPDATE routines SET next_run=now() WHERE id IN (SELECT id FROM routines WHERE user_id=lumen_uid() AND enabled AND next_run=$1::text::timestamptz FOR UPDATE SKIP LOCKED)")
            .bind(before["resumes_at"].as_str())
            .execute(tx.connection()).await?;
    }
    let value = crate::automation_policy::budget(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}
