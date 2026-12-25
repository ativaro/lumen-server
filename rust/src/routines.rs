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
use jiff::Timestamp;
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
    /// „Nur Mail von …“ for a start on `mail.received` (`routine_jobs::ordinary`): pieces of the sender line. Without
    /// the field a saved routine keeps its list; an empty one takes it away.
    #[serde(skip_serializing_if = "Option::is_none")]
    senders: Option<Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    mail_account: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    mail_folder: Option<String>,
    /// „Wenn in einem Chat geschrieben wird“ (`chat.message`): the one chat the start watches. Saving checks that the
    /// person is in it (`chat_checked`). Without the field a saved routine keeps its chat.
    #[serde(skip_serializing_if = "Option::is_none")]
    chat_id: Option<Uuid>,
    /// Words of the message a start on `chat.message` is narrowed to, any of them, any letter case; none: every message.
    #[serde(skip_serializing_if = "Option::is_none")]
    words: Option<Vec<String>>,
    /// „Nur beim nächsten Mal“: a start on news that ends with its first run. Set when the routine is made.
    #[serde(skip_serializing_if = "Option::is_none")]
    once: Option<bool>,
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
            senders: None,
            mail_account: None,
            mail_folder: None,
            chat_id: None,
            words: None,
            once: None,
        }
    }
}

/// So many pieces of the sender line a start on mail may name, and so long each may be.
const SENDERS: usize = 10;
const SENDER: usize = 100;

/// The pieces of the sender line a start on mail is narrowed to (an address, `@firma.de`, a name), as the person or
/// Lumen wrote them: trimmed, empty ones left out. An empty list is no narrowing. A routine and a wake read the same.
pub(crate) fn senders(list: &[String]) -> Result<Vec<String>, ApiError> {
    pieces(
        list,
        "Höchstens 10 Absender mit je höchstens 100 Zeichen, ohne Steuerzeichen.",
    )
}
/// The same for the words a start on a chat message is narrowed to.
pub(crate) fn words(list: &[String]) -> Result<Vec<String>, ApiError> {
    pieces(
        list,
        "Höchstens 10 Stichworte mit je höchstens 100 Zeichen, ohne Steuerzeichen.",
    )
}
fn pieces(list: &[String], refusal: &'static str) -> Result<Vec<String>, ApiError> {
    let list: Vec<String> = list
        .iter()
        .map(|s| s.trim().to_owned())
        .filter(|s| !s.is_empty())
        .collect();
    if list.len() > SENDERS
        || list.iter().any(|s| {
            s.chars().count() > SENDER
                || s.chars().any(|c| c.is_control() || crate::wake::hidden(c))
        })
    {
        return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, refusal));
    }
    Ok(list)
}
/// Senders narrow the start on new mail and the start on a chat message, and no other.
pub(crate) fn senders_fit(list: &[String], trigger: &str) -> Result<(), ApiError> {
    if list.is_empty() || matches!(trigger, "mail.received" | "chat.message") {
        return Ok(());
    }
    Err(ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Absender gehören nur zu den Starts „Wenn neue Mail kommt“ (mail.received) und „Wenn in einem Chat geschrieben wird“ (chat.message).",
    ))
}
/// The starts that watch one chat: something written there, a meeting with a transcript that ended there.
pub(crate) fn of_a_chat(trigger: &str) -> bool {
    matches!(trigger, "chat.message" | "meeting.ended")
}
/// The chat belongs to the starts that watch one, words to the start on a chat message alone.
pub(crate) fn chat_fit(words: &[String], chat: bool, trigger: &str) -> Result<(), ApiError> {
    if trigger == "chat.message" || words.is_empty() && (!chat || of_a_chat(trigger)) {
        return Ok(());
    }
    Err(ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Ein Chat gehört nur zu den Starts chat.message und meeting.ended, Stichworte nur zu chat.message.",
    ))
}
/// The chat a start on `chat.message` watches: the person has to be in it, the rule of every way into a chat. The chat the
/// start already watches (`had`) is not asked again: who left it can still rename or end the start, which gets no news.
pub(crate) async fn chat_checked(
    tx: &mut RequestTransaction,
    chat: Option<Uuid>,
    had: Option<Uuid>,
) -> Result<Uuid, ApiError> {
    let chat = chat.ok_or(ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Zu diesem Start gehört ein Chat.",
    ))?;
    if had != Some(chat) {
        crate::chat::room(tx, chat).await?;
    }
    Ok(chat)
}
impl Routine {
    fn parse(value: Value, now: Timestamp) -> Result<Self, ApiError> {
        let mut body: Self = serde_json::from_value(value).map_err(|_| invalid())?;
        if let Some(list) = &body.senders {
            let list = senders(list)?;
            senders_fit(&list, &body.trigger)?;
            body.senders = Some(list);
        }
        if let Some(list) = &body.words {
            body.words = Some(words(list)?);
        }
        chat_fit(
            body.words.as_deref().unwrap_or_default(),
            body.chat_id.is_some(),
            &body.trigger,
        )?;
        // A time has its next one anyway: only a start on news can be for the next time alone.
        if body.once == Some(true)
            && !crate::routine_jobs::ARRIVALS.contains(&body.trigger.as_str())
        {
            return Err(invalid());
        }
        if body.name.is_empty()
            || body.name.chars().count() > 100
            || body.prompt.chars().count() > 20000
            || body.kind != "assistant"
            || !(matches!(body.trigger.as_str(), "interval" | "schedule" | "external")
                || crate::routine_jobs::ARRIVALS.contains(&body.trigger.as_str()))
            || !(1..=525600).contains(&body.interval_minutes)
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
            // A plan that never happens (`0 0 30 2 *`) is no plan. A plan with few starts (`0 9 29 2 *`) is one.
            cron.find_next_occurrence(&now.to_zoned_datetime(zone), false)
                .map_err(|_| invalid())?;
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

/// Only INBOX currently produces arrival events. An omitted selection keeps the existing
/// filter. An explicit empty selection removes it. Disconnecting the account never does.
pub(crate) async fn mail_scope(
    tx: &mut RequestTransaction,
    trigger: &str,
    account: Option<&str>,
    folder: Option<&str>,
    previous: Option<Uuid>,
) -> Result<Option<Uuid>, ApiError> {
    let selected = match account {
        None if trigger == "mail.received" => previous,
        None | Some("") => None,
        Some(value) => Some(value.parse().map_err(|_| invalid())?),
    };
    if selected.is_some() && trigger != "mail.received"
        || folder.is_some_and(|f| !f.is_empty() && (f != "INBOX" || selected.is_none()))
    {
        return Err(invalid());
    }
    if let Some(id) = selected {
        crate::inbox_messages::account(tx, id).await?;
    }
    Ok(selected)
}

async fn save_value(
    tx: &mut RequestTransaction,
    id: Option<Uuid>,
    body: Routine,
    revision: Option<i64>,
    creation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let mut watched = None;
    let mut prior_mail = None;
    let owner = if let Some(id) = id {
        let (old, owner) = writable(tx, id).await?;
        crate::wake::not_here(&old)?;
        prior_mail = old["mail_account"].as_str().and_then(|s| s.parse().ok());
        watched = old["chat_id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
        if old["revision"].as_i64() != revision {
            return Err(changed());
        }
        owner
    } else {
        crate::file_upload::Owner(tx.session.id, None).sql()
    };
    let refs = sources(tx, &body, &owner).await?;
    // Only a chat the person is in can be watched, and only by the start that watches a chat.
    let chat = if of_a_chat(&body.trigger) {
        Some(chat_checked(tx, body.chat_id.or(watched), watched).await?)
    } else {
        None
    };
    let user = tx.session.id;
    let mail = mail_scope(
        tx,
        &body.trigger,
        body.mail_account.as_deref(),
        body.mail_folder.as_deref(),
        prior_mail,
    )
    .await?;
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
            expected["mail_account"] = json!(mail);
            expected
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("mail_folder");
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
    // Set when the routine is made; an edit to a start by the clock takes it back.
    let once = match id {
        Some(_) => Some(crate::routine_jobs::ARRIVALS.contains(&body.trigger.as_str())),
        None => body.once,
    };
    let (sql, id) = if let Some(id) = id {
        (
            "UPDATE routines SET once=once AND $18,name=$4,kind=$5,prompt=$6,trigger=$7,interval_minutes=$8,cron=$9,timezone=$10,source_ids=$11,service_refs=$12,revision=revision+1,enabled=false,only_new=coalesce($13,only_new),senders=CASE WHEN $7 NOT IN ('mail.received','chat.message') THEN '{}'::text[] WHEN $7<>trigger THEN coalesce($14,'{}'::text[]) ELSE coalesce($14,senders) END,chat_id=$15,words=CASE WHEN $7<>'chat.message' THEN '{}'::text[] ELSE coalesce($16,words) END,mail_account=$17 WHERE id=$1 AND lumen_uid()=$2 AND data_owner=$3::text::lumen_data_owner RETURNING to_jsonb(routines)",
            id,
        )
    } else {
        (
            "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,only_new,senders,chat_id,words,mail_account,once) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10,$11,$12,coalesce($13,false),coalesce($14,'{}'::text[]),$15,coalesce($16,'{}'::text[]),$17,coalesce($18,false)) RETURNING to_jsonb(routines)",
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
        .bind(&body.senders)
        .bind(chat)
        .bind(&body.words)
        .bind(mail)
        .bind(once)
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
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    zone_named(&mut tx, &mut value, id).await?;
    let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
        .await
        .map_err(|_| invalid())??;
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
    let (headers, mut value, _slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    zone_named(&mut tx, &mut value, None).await?;
    let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
        .await
        .map_err(|_| invalid())??;
    let value = preview_value(&mut tx, body).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// No zone named: the routine edited keeps its own, a new one gets the person's.
async fn zone_named(
    tx: &mut RequestTransaction,
    value: &mut Value,
    id: Option<Uuid>,
) -> Result<(), ApiError> {
    if value["timezone"].as_str().unwrap_or_default().is_empty() {
        value["timezone"] = match id {
            Some(id) => writable(tx, id).await?.0["timezone"].clone(),
            None => json!(crate::notification_delivery::settings(tx).await?.zone()),
        };
    }
    Ok(())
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
    if value["mail_account"].is_string() {
        value["mail_folder"] = json!("INBOX");
    } else if let Some(obj) = value.as_object_mut() {
        obj.remove("mail_account");
    }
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
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('can_write',lumen_data_role(r.data_owner) IN ('manager','editor'),'code_entry_id',(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=r.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1),'event_key',EXISTS(SELECT 1 FROM routine_event_inputs i WHERE i.routine_id=r.id),'event_last',(SELECT jsonb_build_object('at',i.last_at,'event',i.last_event,'outcome',i.last_outcome) FROM routine_event_inputs i WHERE i.routine_id=r.id AND i.last_at IS NOT NULL),'last_run',(SELECT jsonb_build_object('state',t.state,'created',t.created) FROM tasks t WHERE t.routine_id=r.id ORDER BY t.created DESC,t.id DESC LIMIT 1))||CASE WHEN r.chat_id IS NOT NULL AND r.user_id=lumen_uid() AND lumen_chat_since(r.chat_id) IS NULL THEN jsonb_build_object('project_error','Chat nicht mehr erreichbar') ELSE '{}'::jsonb END FROM routines r WHERE ended IS NULL ORDER BY created,id")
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
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'kind',kind,'trigger',trigger,'enabled',enabled,'next_run',next_run,'revision',revision,'origin',origin,'conversation_id',wake_conversation)||CASE WHEN awaits IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('awaits',awaits) END||CASE WHEN mail_account IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('mail_account',mail_account) END||CASE WHEN chat_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('chat_id',chat_id,'senders',senders,'words',words) END||coalesce((SELECT jsonb_build_object('quiet',jsonb_build_object('until',a.step->>'until','through',a.step->'except','allowed',a.state='done')) FROM acts a WHERE a.user_id=lumen_uid() AND a.kind='quiet' AND a.state IN ('done','proposed') AND a.step->>'wake'=routines.id::text ORDER BY a.created DESC LIMIT 1),'{}'::jsonb) FROM routines WHERE ended IS NULL AND ($1::text[] IS NULL OR data_owner::text=ANY($1)) ORDER BY created,id LIMIT 100")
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
        let allowed: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1)")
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
                    "senders",
                    "chat_id",
                    "words",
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
    zone_named(&mut call.request, &mut value, identity).await?;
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
    /// Tokens of the automatic runs in the last 24 hours.
    limit: i64,
}

pub(crate) async fn change_budget(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Budget = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 || !(1..=1_000_000_000_000).contains(&body.limit) {
        return Err(invalid());
    }
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let before = crate::automation_policy::budget(&mut tx).await?;
    if body.limit > before["max_limit"].as_i64().ok_or_else(invalid)? {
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
    sqlx::query("INSERT INTO automatic_model_preferences(user_id,daily_tokens) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET daily_tokens=excluded.daily_tokens,revision=automatic_model_preferences.revision+1")
        .bind(body.limit).execute(tx.connection()).await?;
    if body.limit > before["limit"].as_i64().ok_or_else(invalid)? {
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

#[cfg(test)]
mod tests {
    use super::*;

    /// `ApiError` has no `Debug`: a refusal shows as its text.
    fn ok<T>(result: Result<T, ApiError>) -> T {
        result.unwrap_or_else(|e| panic!("refused: {}", e.1))
    }

    fn words(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| (*s).to_owned()).collect()
    }

    #[test]
    fn the_pieces_of_a_sender_are_trimmed_and_empty_ones_are_no_piece() {
        assert_eq!(
            ok(senders(&words(&[" @firma.de ", "", "  ", "Rechnung"]))),
            ["@firma.de", "Rechnung"]
        );
        // Nothing left is no narrowing at all: it must never become a piece that every mail has.
        assert!(ok(senders(&words(&["", " "]))).is_empty());
        assert!(ok(senders(&[])).is_empty());
    }

    #[test]
    fn too_many_or_too_long_or_hidden_pieces_are_refused() {
        assert!(senders(&vec!["a@b.de".to_owned(); SENDERS]).is_ok());
        assert!(senders(&vec!["a@b.de".to_owned(); SENDERS + 1]).is_err());
        assert!(senders(&["x".repeat(SENDER)]).is_ok());
        assert!(senders(&["x".repeat(SENDER + 1)]).is_err());
        // Counted without the empty ones, and after trimming.
        assert!(senders(&[format!(" {} ", "x".repeat(SENDER))]).is_ok());
        for hidden in ["a\nb", "a\u{202e}b", "a\u{200b}b", "a\u{0}b"] {
            assert!(senders(&[hidden.to_owned()]).is_err(), "{hidden:?}");
        }
    }

    #[test]
    fn a_narrowing_belongs_to_new_mail_and_a_chat_message_alone() {
        let list = words(&["@firma.de"]);
        assert!(senders_fit(&list, "mail.received").is_ok());
        assert!(senders_fit(&list, "chat.message").is_ok());
        for other in [
            "schedule",
            "interval",
            "external",
            "document.changed",
            "file.created",
        ] {
            assert!(senders_fit(&list, other).is_err(), "{other}");
            assert!(senders_fit(&[], other).is_ok(), "{other}");
        }
    }

    #[test]
    fn the_words_of_a_chat_start_are_pieces_like_the_senders_and_belong_to_it_alone() {
        let list = |pieces: &[&str]| super::words(&words(pieces));
        assert_eq!(
            ok(list(&[" Rechnung ", "", "dringend"])),
            ["Rechnung", "dringend"]
        );
        assert!(ok(list(&["", " "])).is_empty());
        assert!(list(&["x"; SENDERS + 1]).is_err());
        assert!(list(&["a\nb"]).is_err());
        assert!(chat_fit(&words(&["a"]), true, "chat.message").is_ok());
        assert!(chat_fit(&[], false, "mail.received").is_ok());
        for other in [
            "mail.received",
            "schedule",
            "interval",
            "external",
            "document.changed",
        ] {
            assert!(chat_fit(&words(&["a"]), false, other).is_err(), "{other}");
            assert!(chat_fit(&[], true, other).is_err(), "{other}");
        }
    }

    #[test]
    fn a_routine_body_reads_its_chat_and_its_words_and_keeps_them_unset_when_absent() {
        let now = Timestamp::now();
        let chat = "5b9a0f0e-5f0e-4f6e-8c3a-0123456789ab";
        let body = |extra: Value| {
            let mut value = json!({"name":"Chat","prompt":"Lies mit.","trigger":"chat.message"});
            value
                .as_object_mut()
                .unwrap()
                .extend(extra.as_object().unwrap().clone());
            Routine::parse(value, now)
        };
        // A program that does not know the fields takes nothing away: they are not written back either.
        let bare = ok(body(json!({})));
        assert!(
            ok(bare.value()).get("chat_id").is_none() && ok(bare.value()).get("words").is_none()
        );
        let named = ok(body(
            json!({"chat_id":chat,"words":[" Termin ", ""],"senders":["Ben"]}),
        ));
        assert_eq!(ok(named.value())["chat_id"], json!(chat));
        assert_eq!(ok(named.value())["words"], json!(["Termin"]));
        assert_eq!(ok(named.value())["senders"], json!(["Ben"]));
        // Another start has no chat and no words.
        assert!(body(json!({"chat_id":chat,"trigger":"mail.received"})).is_err());
        assert!(body(json!({"words":["a"],"trigger":"schedule"})).is_err());
        assert!(body(json!({"chat_id":"kein-chat"})).is_err());
    }

    #[test]
    fn a_routine_body_reads_its_senders_and_keeps_them_unset_when_absent() {
        let now = Timestamp::now();
        let body = |extra: Value| {
            let mut value =
                json!({"name":"Rechnungen","prompt":"Sieh nach.","trigger":"mail.received"});
            value
                .as_object_mut()
                .unwrap()
                .extend(extra.as_object().unwrap().clone());
            Routine::parse(value, now)
        };
        // Without the field a program that does not know it takes nothing away: it is not written back either.
        assert!(ok(ok(body(json!({}))).value()).get("senders").is_none());
        let named = ok(body(json!({"senders":[" @firma.de ", ""]})));
        assert_eq!(ok(named.value())["senders"], json!(["@firma.de"]));
        let none = ok(body(json!({"senders":[]})));
        assert_eq!(ok(none.value())["senders"], json!([]));
        assert!(body(json!({"senders":["a"],"trigger":"schedule"})).is_err());
        assert!(body(json!({"senders":"a"})).is_err());
    }
}
