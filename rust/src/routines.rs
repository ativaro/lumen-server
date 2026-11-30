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
    /// The prepared routine it came from: '' or `morning_overview` / `evening_overview` (one of
    /// each per person, at a time).
    template: String,
}
impl Default for Routine {
    fn default() -> Self {
        Self {
            name: String::new(),
            kind: "summary".into(),
            prompt: String::new(),
            trigger: "interval".into(),
            interval_minutes: 1440,
            cron: "0 9 * * *".into(),
            timezone: "Europe/Zurich".into(),
            service_ids: vec![],
            source_ids: vec![],
            template: String::new(),
        }
    }
}
impl Routine {
    fn parse(value: Value, now: Timestamp) -> Result<Self, ApiError> {
        let body: Self = serde_json::from_value(value).map_err(|_| invalid())?;
        if body.name.is_empty()
            || body.name.chars().count() > 100
            || body.prompt.chars().count() > 20000
            || !matches!(
                body.kind.as_str(),
                "summary" | "backup_check" | "assistant" | "household_check"
            )
            || !matches!(
                body.trigger.as_str(),
                "interval" | "schedule" | "document.changed" | "file.created" | "external"
            )
            || !(15..=525600).contains(&body.interval_minutes)
            || body.cron.chars().count() > 100
            || body.timezone.chars().count() > 80
            || body.source_ids.len() > 20
            || body.service_ids.len() > 5
            || body.kind == "household_check" && !body.source_ids.is_empty()
            || body.kind != "assistant" && !body.service_ids.is_empty()
            || !body.template_fits()
        {
            return Err(invalid());
        }
        let zone = jiff::tz::TimeZone::get(&body.timezone).map_err(|_| invalid())?;
        let cron = crate::routine_clock::cron(&body.cron)?;
        if body.trigger == "schedule" {
            let first = cron
                .find_next_occurrence(&now.to_zoned_datetime(zone), false)
                .map_err(|_| invalid())?;
            let second = cron
                .find_next_occurrence(&first, false)
                .map_err(|_| invalid())?;
            if first.timestamp().duration_until(second.timestamp()) < SignedDuration::from_secs(900)
            {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Mindestens 15 Minuten Abstand wählen.",
                ));
            }
        }
        Ok(body)
    }
    /// A prepared routine keeps its shape: the Morgen- and the Abendüberblick are scheduled
    /// assistant routines that read with their own tool, without chosen sources or delegated
    /// services.
    fn template_fits(&self) -> bool {
        match self.template.as_str() {
            "" => true,
            "morning_overview" | "evening_overview" => {
                self.kind == "assistant"
                    && self.trigger == "schedule"
                    && self.service_ids.is_empty()
                    && self.source_ids.is_empty()
            }
            _ => false,
        }
    }
    fn value(&self) -> Result<Value, ApiError> {
        serde_json::to_value(self).map_err(|_| invalid())
    }
}

/// A validated routine schedule, without any stored routine or source access.
/// The Lumen tools a prepared routine reads (or, for the Wachdienst, prepares a change awaiting the
/// person's yes) with, although it has no tools of its own.
pub(crate) fn template_tools(template: &str) -> &'static [&'static str] {
    match template {
        "morning_overview" | "evening_overview" => &["lumen_news_since"],
        crate::day_watch::TEMPLATE => &crate::day_watch::TOOLS,
        crate::initiatives::TEMPLATE => &crate::initiatives::TOOLS,
        _ => &[],
    }
}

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
    if body.kind == "backup_check" && owner != crate::file_upload::Owner(tx.session.id, None).sql()
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Sicherungsberichte sind nur für das eigene Konto verfügbar.",
        ));
    }
    if body.kind == "household_check" {
        source_area(tx, "household").await?;
    }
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
    if row.0["template"] == crate::day_watch::TEMPLATE {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Den Wachdienst schaltest du unter Heute → Lumen bleibt dran.",
        ));
    }
    if !matches!(role.as_str(), "manager" | "editor") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Routine ist nur zum Lesen freigegeben.",
        ));
    }
    Ok((row.0, owner))
}

/// The Abendüberblick comes before the person's one quiet time: at a time inside it, it would never
/// be told that evening (`routine_jobs` leaves such a run out).
async fn before_quiet(
    tx: &mut RequestTransaction,
    cron: &str,
    timezone: &str,
) -> Result<(), ApiError> {
    let zone = jiff::tz::TimeZone::get(timezone).map_err(|_| invalid())?;
    let first = crate::routine_clock::cron(cron)?
        .find_next_occurrence(&Timestamp::now().to_zoned_datetime(zone), false)
        .map_err(|_| invalid())?;
    if crate::notification_delivery::after_quiet(tx, first.timestamp())
        .await?
        .is_some()
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der Abendüberblick liegt in deiner Ruhezeit. Wähle eine Uhrzeit davor.",
        ));
    }
    Ok(())
}

async fn save_value(
    tx: &mut RequestTransaction,
    id: Option<Uuid>,
    mut body: Routine,
    revision: Option<i64>,
    creation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let owner = if let Some(id) = id {
        let (old, owner) = writable(tx, id).await?;
        if old["code_plan"].as_object().is_some_and(|v| !v.is_empty()) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diesen Ablauf unter Code & Automation bearbeiten.",
            ));
        }
        if old["revision"].as_i64() != revision
            || !old["project_item_id"].is_null()
            || old["watch_project"] == true
        {
            return Err(changed());
        }
        // The prepared routine an edit started from stays what it is.
        body.template = old["template"].as_str().unwrap_or_default().to_owned();
        if !body.template_fits() {
            return Err(invalid());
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
    if id.is_none() && !body.template.is_empty() {
        let exists: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM routines WHERE user_id=lumen_uid() AND template=$1)",
        )
        .bind(&body.template)
        .fetch_one(tx.connection())
        .await?;
        if exists {
            return Err(ApiError(
                StatusCode::CONFLICT,
                if body.template == "evening_overview" {
                    "Du hast schon einen Abendüberblick. Du findest ihn unter Heute und unter Routinen."
                } else {
                    "Du hast schon einen Morgenüberblick. Du findest ihn unter Heute und unter Routinen."
                },
            ));
        }
    }
    if body.template == "evening_overview" {
        before_quiet(tx, &body.cron, &body.timezone).await?;
    }
    let (sql, id) = if let Some(id) = id {
        (
            "UPDATE routines SET name=$4,kind=$5,prompt=$6,trigger=$7,interval_minutes=$8,cron=$9,timezone=$10,source_ids=$11,service_refs=$12,revision=revision+1,enabled=false WHERE id=$1 AND lumen_uid()=$2 AND data_owner=$3::text::lumen_data_owner AND template=$13 RETURNING to_jsonb(routines)",
            id,
        )
    } else {
        (
            "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,template) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) RETURNING to_jsonb(routines)",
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
        .bind(&body.template)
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
    let budget = crate::project_watch::budget(tx).await?;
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
        json!({"next_runs":dates,"kind":body.kind,"writes":false,"service_refs":refs,"daily_budget":if body.kind=="assistant"{budget["limit"].clone()}else{Value::Null},"max_parallel":1,"location":"server"}),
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
        kind: row["kind"].as_str().ok_or_else(invalid)?.into(),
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
    if !row["project_item_id"].is_null()
        || row["watch_project"] == true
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
    let principal = crate::code_content::Principal {
        device: Some(device),
        bound: true,
    };
    if config.kind == "backup_check" {
        principal.area(&mut tx, "backup").await?;
    }
    if config.kind == "household_check" {
        principal.area(&mut tx, "household").await?;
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
    if !row["project_item_id"].is_null() || row["watch_project"] == true {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Automation wird in Projekte verwaltet.",
        ));
    }
    if row["revision"].as_i64() != Some(body.revision) {
        return Err(changed());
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
    if body.enabled && row["template"] == "evening_overview" {
        before_quiet(
            tx,
            row["cron"].as_str().unwrap_or_default(),
            row["timezone"].as_str().unwrap_or_default(),
        )
        .await?;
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
    if !row["project_item_id"].is_null() || row["watch_project"] == true {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Automation wird in Projekte verwaltet.",
        ));
    }
    sqlx::query("DELETE FROM routines WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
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
    for key in ["created", "updated", "next_run", "next_review_at", "due"] {
        if let Some(time) = value[key].as_str().and_then(|v| v.parse().ok()) {
            value[key] = json!(crate::calendar_recurrence::iso(time, jiff::tz::Offset::UTC));
        }
    }
    if let Some(object) = value.as_object_mut() {
        for key in ["data_owner", "owner_user_id", "owner_project_id"] {
            object.remove(key);
        }
    }
    value
}
pub(crate) async fn list_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('can_write',lumen_data_role(r.data_owner) IN ('manager','editor'),'code_entry_id',(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=r.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1),'event_key',EXISTS(SELECT 1 FROM routine_event_inputs i WHERE i.routine_id=r.id),'event_last',(SELECT jsonb_build_object('at',i.last_at,'event',i.last_event,'outcome',i.last_outcome) FROM routine_event_inputs i WHERE i.routine_id=r.id AND i.last_at IS NOT NULL),'last_run',(SELECT jsonb_build_object('state',t.state,'created',t.created) FROM tasks t WHERE t.routine_id=r.id ORDER BY t.created DESC,t.id DESC LIMIT 1),'notice',(SELECT jsonb_build_object('id',n.id,'title',n.title,'body',n.body,'updated',n.updated) FROM notifications n WHERE r.template<>'' AND n.user_id=lumen_uid() AND n.source_key='routine:'||r.id AND NOT n.archived)) FROM routines r WHERE project_item_id IS NULL AND NOT watch_project AND template<>'day_watch' ORDER BY created,id")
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
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state',state,'error',error,'created',created,'artifact_id',artifact_id) FROM tasks WHERE routine_id=$1 ORDER BY created DESC,id DESC LIMIT 30")
        .bind(id).fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
}
pub(crate) async fn history(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let result = history_value(&mut tx, id, None).await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn findings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = findings_value(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}
async fn findings_value(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('key',key,'title',title,'detail',detail,'due',due,'updated',updated) FROM routine_findings WHERE routine_id=$1 AND active AND NOT EXISTS(SELECT 1 FROM routines WHERE id=routine_id AND watch_project) ORDER BY due NULLS LAST,key")
        .bind(id).fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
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
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'kind',kind,'trigger',trigger,'enabled',enabled,'next_run',next_run,'revision',revision) FROM routines WHERE ($1::text[] IS NULL OR data_owner::text=ANY($1)) ORDER BY created,id LIMIT 100")
            .bind(owners).fetch_all(call.request.connection()).await?;
        return Ok(json!(
            rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
        ));
    }
    crate::code_source::fields(&call.arguments, &["id"])?;
    let id = call.arguments["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if call.name == "lumen_server_routine_history" {
        let allowed: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND project_item_id IS NULL AND NOT watch_project)")
            .bind(id).fetch_one(call.request.connection()).await?;
        if !allowed {
            return Err(ApiError(StatusCode::NOT_FOUND, "Routine nicht gefunden."));
        }
        let runs = history_value(&mut call.request, id, None).await?;
        let findings = findings_value(&mut call.request, id).await?;
        return Ok(json!({"runs": runs, "findings": findings}));
    }
    history_value(&mut call.request, id, owners).await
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
                ]
            } else {
                &["name", "prompt", "cron", "timezone"]
            },
        )?;
        // A prepared routine may also wait for a change or for an event from outside; the preview is about a schedule.
        let start = match value.get("trigger").map(|v| v.as_str()) {
            None => "schedule",
            Some(Some(v @ ("schedule" | "external" | "document.changed" | "file.created"))) => v,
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
    let value = crate::project_watch::budget(&mut tx).await?;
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
    let before = crate::project_watch::budget(&mut tx).await?;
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
        sqlx::query("UPDATE routines SET next_run=now() WHERE id IN (SELECT id FROM routines WHERE user_id=lumen_uid() AND enabled AND next_run IN ($1::text::timestamptz,$2::text::timestamptz) FOR UPDATE SKIP LOCKED)")
            .bind(before["resumes_at"].as_str()).bind(before["priority_resumes_at"].as_str())
            .execute(tx.connection()).await?;
    }
    let value = crate::project_watch::budget(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}
