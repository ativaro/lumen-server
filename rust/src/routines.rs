//! Routine controls share account budget locks with all automatic task producers.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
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
    /// „Erst nachsehen“ (`look`): the command that says whether a start by the clock has anything to do. Without the
    /// field a saved routine keeps its command; an empty one takes it away.
    #[serde(skip_serializing_if = "Option::is_none")]
    check_command: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    check_claim: Option<String>,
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
            timezone: "UTC".into(),
            service_ids: vec![],
            source_ids: vec![],
            only_new: None,
            senders: None,
            mail_account: None,
            mail_folder: None,
            chat_id: None,
            words: None,
            once: None,
            check_command: None,
            check_claim: None,
        }
    }
}

/// The public pair is stored together so an older server never runs an offline command online.
/// A partial edit that does not mention either field keeps both.
pub(crate) fn check_fields(
    command: Option<&str>,
    claim: Option<&str>,
    previous: &Value,
    trigger: &str,
) -> Result<(String, Option<Value>), ApiError> {
    let old = &previous["check_rule"];
    let timed = matches!(trigger, "interval" | "schedule");
    let command = command
        .or_else(|| old["command"].as_str())
        .or_else(|| previous["check_command"].as_str())
        .unwrap_or("");
    let supplied = claim.is_some();
    let claim = claim.or_else(|| old["claim"].as_str()).unwrap_or("").trim();
    if !timed || command.trim().is_empty() {
        if !claim.is_empty() && supplied {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Nenne zum Prüfsatz auch den Befehl für einen Start nach der Uhr.",
            ));
        }
        return Ok((String::new(), None));
    }
    Ok(if claim.is_empty() {
        (command.to_owned(), None)
    } else {
        (
            String::new(),
            Some(json!({"command":command,"claim":claim})),
        )
    })
}

fn unpack(row: &mut Value) {
    if let Some(rule) = row.as_object_mut().and_then(|r| r.remove("check_rule"))
        && rule.is_object()
    {
        row["check_command"] = rule["command"].clone();
        row["check_claim"] = rule["claim"].clone();
    }
}

/// The command of „Erst nachsehen“ (`look`) for a start `trigger`, as it is stored: blank is none.
pub(crate) fn check_command(mut command: String, trigger: &str) -> Result<String, ApiError> {
    // As long as a run may send one to Lumen's computer (`lumen_computer_run`).
    if command.trim().is_empty() {
        command.clear();
    } else if !matches!(trigger, "interval" | "schedule") {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Vorher nachsehen geht nur bei einem Start nach der Uhr.",
        ));
    } else if command.chars().count() > 100_000 {
        return Err(invalid());
    }
    Ok(command)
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
        body.check_command = body
            .check_command
            .take()
            .map(|command| check_command(command, &body.trigger))
            .transpose()?;
        if body.name.is_empty()
            || body.name.chars().count() > 100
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
pub(crate) fn changed() -> ApiError {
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
    // The mark of the text (`routines.after_foreign`): `None` where the person writes it herself, else whether the run
    // or program that writes it holds what is not hers. Hers takes it away, a foreign one sets it, a clean run keeps it.
    writer: Option<bool>,
) -> Result<Value, ApiError> {
    let mut watched = None;
    let mut prior_mail = None;
    let mut previous = Value::Null;
    let owner = if let Some(id) = id {
        let (old, owner) = writable(tx, id).await?;
        crate::wake::not_here(&old)?;
        previous = old.clone();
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
        if let Some(SqlJson(mut previous)) = previous {
            unpack(&mut previous);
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
                .any(|(key, value)| previous[key] != *value)
            {
                return Err(changed());
            }
            let mut row = public(tx, previous);
            row["can_write"] = json!(true);
            return Ok(row);
        }
    }
    // Set when the routine is made; an edit to a start by the clock takes it back.
    let once = match id {
        Some(_) => Some(crate::routine_jobs::ARRIVALS.contains(&body.trigger.as_str())),
        None => body.once,
    };
    let (command, rule) = check_fields(
        body.check_command.as_deref(),
        body.check_claim.as_deref(),
        &previous,
        &body.trigger,
    )?;
    let (sql, id) = if let Some(id) = id {
        (
            "UPDATE routines SET once=once AND $18,name=$4,kind=$5,prompt=$6,trigger=$7,interval_minutes=$8,cron=$9,timezone=$10,source_ids=$11,service_refs=$12,revision=revision+1,enabled=false,only_new=coalesce($13,only_new),senders=CASE WHEN $7 NOT IN ('mail.received','chat.message') THEN '{}'::text[] WHEN $7<>trigger THEN coalesce($14,'{}'::text[]) ELSE coalesce($14,senders) END,chat_id=$15,words=CASE WHEN $7<>'chat.message' THEN '{}'::text[] ELSE coalesce($16,words) END,mail_account=$17,after_foreign=CASE WHEN coalesce(nullif($6,''),$4)=coalesce(nullif(prompt,''),name) AND $20=check_command AND $21::jsonb IS NOT DISTINCT FROM check_rule THEN after_foreign ELSE $19::boolean IS NOT NULL AND (after_foreign OR $19) END,check_command=$20,check_rule=$21,check_last=CASE WHEN $20=check_command AND $21::jsonb IS NOT DISTINCT FROM check_rule THEN check_last END WHERE id=$1 AND lumen_uid()=$2 AND data_owner=$3::text::lumen_data_owner RETURNING to_jsonb(routines)",
            id,
        )
    } else {
        (
            "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,only_new,senders,chat_id,words,mail_account,once,after_foreign,check_command,check_rule) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10,$11,$12,coalesce($13,false),coalesce($14,'{}'::text[]),$15,coalesce($16,'{}'::text[]),$17,coalesce($18,false),coalesce($19,false),$20,$21) RETURNING to_jsonb(routines)",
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
        .bind(writer)
        .bind(&command)
        .bind(rule.map(SqlJson))
        .fetch_optional(tx.connection())
        .await?
        .ok_or_else(changed)?;
    // Its command runs for her alone, on Lumen's computer, without a watcher.
    if crate::look::wanted(&row.0)
        && !crate::own_computer::hers_unwatched(tx, crate::automation_policy::id(&row.0, "id")?)
            .await?
    {
        return Err(ApiError(StatusCode::FORBIDDEN, crate::look::NOT_ALLOWED));
    }
    let mut row = public(tx, row.0);
    row["can_write"] = json!(true);
    Ok(row)
}

async fn save(db: Database, request: Request, id: Option<Uuid>) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, mut value, _slot) = crate::notes::input(
        &db,
        request,
        crate::task_create::PROMPT_BODY,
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
    let value = save_value(&mut tx, id, body, revision, None, None).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    save(db, request, None).await
}
pub async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    save(db, request, Some(id)).await
}

pub async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, mut value, _slot) = crate::notes::input(
        &db,
        request,
        crate::task_create::PROMPT_BODY,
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
    /// Start it without looking first: it looked, there was nothing, and she wants the run anyway.
    #[serde(default)]
    anyway: bool,
    revision: i32,
    idempotency_key: Uuid,
}

pub async fn manual_run(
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
    // The person's own sign-in without a device: an ordinary run of the routine (`routine_jobs::by_hand`). A paired
    // device asks for its own Code run, bound to it, below.
    let Some(device) = crate::task_read::device(&tx) else {
        let (row, _) = writable(&mut tx, id).await?;
        if row["user_id"] != json!(tx.session.id) {
            return Err(missing());
        }
        if row["revision"] != body.revision {
            return Err(changed());
        }
        crate::wake::not_here(&row)?;
        let seen = body.anyway.then_some("");
        let outcome = crate::routine_jobs::by_hand(
            &mut tx,
            &row,
            body.idempotency_key,
            None,
            seen,
            db.origin(),
        )
        .await?;
        let result = match crate::routine_jobs::run_of(outcome)? {
            Some(task) => {
                let task: SqlJson<Value> =
                    sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
                        .bind(task)
                        .fetch_one(tx.connection())
                        .await?;
                crate::task_api::public(task.0)
            }
            None => json!({"looking":true}),
        };
        tx.commit().await?;
        return Ok(Json(result));
    };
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
    // As in a scheduled start, a handed service whose saved data cannot be used does not hold the routine back:
    // the run reads that of it, and checks every service it uses itself.
    let current = match sources(&mut tx, &config, &owner).await {
        Err(error) if crate::service_config::broken(&error) => row["service_refs"].clone(),
        found => found?,
    };
    if current != row["service_refs"] {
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
    let result = crate::task_api::public(task);
    tx.commit().await?;
    Ok(Json(result))
}

pub async fn enable(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Enabled = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    let value = enable_value(&mut tx, id, body, None).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// `seen`: the event up to which it has seen what starts it, where that stays true; else it starts from now.
async fn enable_value(
    tx: &mut RequestTransaction,
    id: Uuid,
    body: Enabled,
    seen: Option<i64>,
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
    // Switched on again, the failures of its looks count anew.
    sqlx::query("UPDATE routines SET enabled=$2,check_last=CASE WHEN enabled THEN check_last ELSE check_last-'failures' END,next_run=$3::text::timestamptz,project_error='',revision=revision+1,last_event=COALESCE($4,(SELECT max(id) FROM events),0) WHERE id=$1")
        .bind(id).bind(body.enabled).bind(next.map(|v|v.to_string())).bind(seen).execute(tx.connection()).await?;
    Ok(json!({"ok":true}))
}

/// The routine, the row it was, the runs stopped here that had started commands on a computer and a look under way:
/// both are called off after the commit.
pub(crate) async fn remove_in(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Vec<Uuid>, Option<SqlJson<Value>>), ApiError> {
    let (row, _) = writable(tx, id).await?;
    let mut look = None;
    // Runs stopped here that had started commands on a computer.
    let mut commands = vec![];
    let user = tx.session.id;
    if row["origin"] == "lumen" {
        crate::wake::stop(tx, id).await?;
    } else {
        // Deleting a routine ends every question of its runs that is still open and every pending continuation, while
        // we still know which runs are hers: it clears tasks.routine_id, and her yes would then no longer ask for the
        // routine. Clock cleanup is separate.
        // Only what the routine itself brought up: its runs, what they woke (which carries its origin) and what went on
        // after her yes to one of these. What she asked herself in such a conversation stays.
        let roots: Vec<Uuid> = sqlx::query_scalar(
            "WITH asking AS (
               SELECT id AS task FROM tasks WHERE actor_id=lumen_uid() AND state='waiting_approval'
               UNION SELECT task_id FROM acts WHERE user_id=lumen_uid() AND state='proposed'
               UNION SELECT task_id FROM assistant_tool_calls WHERE actor_id=lumen_uid() AND decision_state='pending'
               UNION SELECT task_id FROM infrastructure_proposals WHERE user_id=lumen_uid() AND state='pending'
               UNION SELECT task_id FROM vault_use_requests WHERE user_id=lumen_uid() AND state='pending'
               UNION SELECT task_id FROM proposals WHERE state='pending')
             SELECT root.id FROM tasks root WHERE root.routine_id=$1 AND root.actor_id=lumen_uid()
               AND (EXISTS(SELECT 1 FROM tasks t JOIN asking a ON a.task=t.id WHERE t.conversation_id=root.conversation_id)
                 OR EXISTS(SELECT 1 FROM routines w WHERE w.wake_conversation=root.id AND w.ended IS NULL))")
            .bind(id).fetch_all(tx.connection()).await?;
        let token = crate::automation_policy::token(user, id);
        let mut turns = vec![];
        for root in roots {
            turns.extend(crate::code_flow::turns(tx, root).await?);
            let woken: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM tasks WHERE conversation_id=$1 AND actor_id=lumen_uid() AND jsonb_exists(engine_trace->'automation_origin',$2)")
                .bind(root).bind(&token).fetch_all(tx.connection()).await?;
            turns.extend(woken);
        }
        let wakes: Vec<Uuid> = turns
            .iter()
            .map(|turn| crate::wake::allowed_wake(user, *turn))
            .collect();
        crate::wake::end_open(tx, &wakes).await?;
        commands = stop_waiting(tx, &turns).await?;
        decline_open(tx, &turns).await?;
        // Nothing of the routine's own goes on.
        tx.closed.retain(|turn| !turns.contains(turn));
        // A look under way ends with its routine; the clock can no longer find it.
        look = sqlx::query_scalar::<_, Option<SqlJson<Value>>>(
            "DELETE FROM routines WHERE id=$1 RETURNING check_pending",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .flatten();
    }
    Ok((row, commands, look))
}

pub async fn delete(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE).await?;
    let user = tx.session.id;
    let (row, commands, look) = remove_in(&mut tx, id).await?;
    tx.commit().await?;
    for run in commands {
        crate::own_computer::cancelled(user, run).await;
    }
    if let Some(look) = look {
        crate::look::called_off(&row, &look.0).await;
    }
    Ok(Json(json!({"ok":true})))
}

/// A run that still waits ends as with „Durchlauf stoppen“. One that only waits for work is a run that works, and stays
/// as it is, unless something of it or of that work asks her. Returns those that had started commands on a computer.
async fn stop_waiting(tx: &mut RequestTransaction, turns: &[Uuid]) -> Result<Vec<Uuid>, ApiError> {
    let waiting: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT to_jsonb(t) FROM tasks t WHERE t.id=ANY($1) AND t.actor_id=lumen_uid() AND t.state='waiting_approval' AND (NOT ",
        crate::task_read::waits_for_part!("t"),
        " OR EXISTS(SELECT 1 FROM tasks p WHERE p.id IN (SELECT lumen_family(t.id)) AND p.id<>t.id AND p.state='waiting_approval') OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.actor_id=lumen_uid() AND c.decision_state='pending') OR EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.task_id=t.id AND p.user_id=lumen_uid() AND p.state='pending')) ORDER BY t.created,t.id"
    ))
    .bind(turns)
    .fetch_all(tx.connection())
    .await?;
    let mut commands = vec![];
    for SqlJson(run) in waiting {
        let id = run["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        let owner = crate::photo_publish::owner(&run)?;
        if crate::task_control::cancel(tx, &owner, id).await? {
            commands.push(id);
        }
    }
    Ok(commands)
}

/// Declines what these turns still ask her. Of a run that is over that is everything: nothing goes on, her no is all of
/// it. Of one that still works it is the steps it holds, its plans, its requests to the vault and its suggestions, and
/// it works on. What she is just answering is left to that answer.
async fn decline_open(tx: &mut RequestTransaction, turns: &[Uuid]) -> Result<(), ApiError> {
    let over: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM tasks WHERE id=ANY($1) AND state IN ('completed','failed','cancelled','interrupted')")
        .bind(turns)
        .fetch_all(tx.connection())
        .await?;
    // A message stays hers to send after its run ended badly.
    sqlx::query(concat!("UPDATE assistant_tool_calls SET decision_state='declined' WHERE id IN (SELECT c.id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE t.id=ANY($1) AND c.actor_id=lumen_uid() AND c.decision_state='pending' AND ", crate::access::outlives!("$2"), " FOR UPDATE OF c SKIP LOCKED)"))
        .bind(&over)
        .bind(crate::tool_contract::on_yes())
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE vault_use_requests SET state='declined' WHERE id IN (SELECT id FROM vault_use_requests WHERE task_id=ANY($1) AND user_id=lumen_uid() AND state='pending' FOR UPDATE SKIP LOCKED)")
        .bind(turns)
        .execute(tx.connection())
        .await?;
    let revoked: Vec<SqlJson<Value>> = sqlx::query_scalar("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','revoked','at',now())),state='revoked' WHERE id IN (SELECT id FROM proposals WHERE task_id=ANY($1) AND state='pending' FOR UPDATE SKIP LOCKED) RETURNING to_jsonb(proposals)")
        .bind(turns)
        .fetch_all(tx.connection())
        .await?;
    for SqlJson(proposal) in revoked {
        let owner = crate::photo_publish::owner(&proposal)?;
        crate::drive_edit::event(tx, &owner, "proposal.revoked", json!({"id":proposal["id"]}))
            .await?;
    }
    // Held steps and plans of a run (`acts::stopped`), and its notice that it needs her (`acts::over`).
    let asking: Vec<Uuid> = sqlx::query_scalar("SELECT unnest($2::uuid[]) UNION SELECT task_id FROM acts WHERE task_id=ANY($1) AND user_id=lumen_uid() AND state='proposed' UNION SELECT task_id FROM infrastructure_proposals WHERE task_id=ANY($1) AND user_id=lumen_uid() AND state='pending'")
        .bind(turns)
        .bind(&over)
        .fetch_all(tx.connection())
        .await?;
    for run in asking {
        crate::acts::stopped(tx, run).await?;
        crate::acts::over(tx, Some(run)).await?;
    }
    Ok(())
}

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}
/// The start as the person set it: a time of day with its zone, or a distance in minutes. A one-time wake has neither:
/// it is kept as a distance it never uses.
fn start_only(mut row: Value) -> Value {
    let keep: &[&str] = match row["trigger"].as_str() {
        _ if row["once"] == true => &["once"],
        Some("schedule") => &["cron", "timezone"],
        Some("interval") => &["interval_minutes"],
        _ => &[],
    };
    if let Some(row) = row.as_object_mut() {
        for key in ["cron", "timezone", "interval_minutes", "once"] {
            if !keep.contains(&key) {
                row.remove(key);
            }
        }
    }
    row
}
/// What a run of the stored routine is told (`routine_jobs`): its text, and its name where there is none.
fn order(row: &Value) -> &Value {
    match row["prompt"].as_str() {
        Some("") | None => &row["name"],
        _ => &row["prompt"],
    }
}
/// Whether a call starts what stands in the routine: switches it on or runs it once.
fn starts(call: &Value) -> bool {
    call["enabled"] == true || call["run"] == true
}
/// What a call switches on without saying it: the stored routine or wake of a call with `enabled` or `run` true. Her card shows
/// all of it that starts as it stays (`acts::named`): the task text, whole, the start and what it waits for, and what
/// the run is handed. Left out: what is empty and what this start does not look at. `None` also where the call names
/// another version than the stored one.
pub(crate) async fn switched_on(
    tx: &mut RequestTransaction,
    call: &Value,
) -> Result<Option<(Uuid, serde_json::Map<String, Value>)>, ApiError> {
    let id = call["id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
    let (Some(named), Some(id), true) = (call.as_object(), id, starts(call)) else {
        return Ok(None);
    };
    let row: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(SqlJson(mut row)) = row else {
        return Ok(None);
    };
    if row["revision"] != call["revision"] {
        return Ok(None);
    }
    unpack(&mut row);
    let was = row["trigger"].clone();
    for (key, value) in named {
        row[key] = value.clone();
    }
    // A new start is no longer only the next time where it is one by the clock, and drops the senders (`save_value`).
    let moved = row["trigger"] != was;
    let arrives = |trigger: &str| crate::routine_jobs::ARRIVALS.contains(&trigger);
    if moved && !row["trigger"].as_str().is_some_and(arrives) {
        row["once"] = json!(false);
    }
    // A one-time wake is kept as a distance it never uses.
    let no_start = row["once"] == true && row["trigger"] == "interval";
    let mut row = start_only(row);
    // Without a text her card says the name, also where the call itself takes the text away: the name is what runs.
    let bare = row["prompt"].as_str().is_none_or(str::is_empty);
    row["prompt"] = order(&row).clone();
    let trigger = row["trigger"].as_str().unwrap_or_default();
    let looked_at = |key: &str| match key {
        "trigger" => !no_start,
        "only_new" | "check_command" | "check_claim" => matches!(trigger, "interval" | "schedule"),
        "senders" => !moved && matches!(trigger, "mail.received" | "chat.message"),
        "words" => trigger == "chat.message",
        "chat_id" => of_a_chat(trigger),
        "mail_account" => trigger == "mail.received",
        _ => true,
    };
    let stays = [
        "prompt",
        "trigger",
        "cron",
        "timezone",
        "interval_minutes",
        "once",
        "only_new",
        "senders",
        "words",
        "chat_id",
        "mail_account",
        "source_ids",
        "service_refs",
        "check_command",
        "check_claim",
    ]
    .into_iter()
    .filter(|key| (bare && *key == "prompt" || !named.contains_key(*key)) && looked_at(key))
    .filter_map(|key| {
        let value = match &row[key] {
            Value::String(text) if text.is_empty() && key == "check_command" => return None,
            Value::String(text) => json!(text),
            Value::Number(number) => json!(number.to_string()),
            Value::Bool(true) => json!("true"),
            // A handed service is kept with its revision.
            Value::Array(list) if !list.is_empty() => list
                .iter()
                .map(|v| v.get("id").unwrap_or(v).clone())
                .collect(),
            _ => return None,
        };
        Some((key.to_owned(), value))
    })
    .collect();
    Ok(Some((id, stays)))
}
/// Whether a call switches on or runs a routine of the person that is off and carries the mark: its text was written after what
/// is not hers (`routines.after_foreign`). That asks her, whatever the run has read.
pub(crate) async fn marked(tx: &mut RequestTransaction, call: &Value) -> Result<bool, ApiError> {
    let id = call["id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
    let (Some(id), true) = (id, starts(call)) else {
        return Ok(false);
    };
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND origin='person' AND after_foreign AND NOT enabled)")
        .bind(id)
        .fetch_one(tx.connection())
        .await?)
}
fn public(tx: &RequestTransaction, mut value: Value) -> Value {
    // Saving, editing and listing all return the same routine. Never expose a previous
    // observation through one of those replies after a device lost its read rights.
    if !tx.may_show_reads(&value["check_last"]["tools"]) {
        value["check_last"] = Value::Null;
    }
    // Not by index: that would give every row without one an empty `check_last`.
    if let Some(fields) = value.get_mut("check_last").and_then(Value::as_object_mut) {
        fields.remove("tools");
    }
    unpack(&mut value);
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
        for key in [
            "data_owner",
            "owner_user_id",
            "owner_project_id",
            "chain",
            "check_pending",
        ] {
            object.remove(key);
        }
    }
    value
}
#[derive(Deserialize)]
pub struct List {
    #[serde(default)]
    waiting: bool,
}

async fn list_value(tx: &mut RequestTransaction, waiting: bool) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(concat!("SELECT to_jsonb(r)||jsonb_build_object('can_write',lumen_data_role(r.data_owner) IN ('manager','editor'),'looking',r.check_pending IS NOT NULL AND NOT jsonb_exists(r.check_pending,'after'),'waiting',coalesce(jsonb_exists(r.check_pending,'after'),false),'code_entry_id',(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=r.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1),'event_key',EXISTS(SELECT 1 FROM routine_event_inputs i WHERE i.routine_id=r.id),'event_last',(SELECT jsonb_build_object('at',i.last_at,'event',i.last_event,'outcome',i.last_outcome) FROM routine_event_inputs i WHERE i.routine_id=r.id AND i.last_at IS NOT NULL),'last_run',(SELECT jsonb_build_object('state',t.state,'created',t.created,'waits_for_part',",crate::task_read::waits_for_part!("t"),") FROM tasks t WHERE t.routine_id=r.id ORDER BY t.created DESC,t.id DESC LIMIT 1))||CASE WHEN r.chat_id IS NOT NULL AND r.user_id=lumen_uid() AND lumen_chat_since(r.chat_id) IS NULL THEN jsonb_build_object('project_error','Chat nicht mehr erreichbar') ELSE '{}'::jsonb END FROM routines r WHERE ended IS NULL OR ($1 AND user_id=lumen_uid() AND check_rule IS NOT NULL AND check_last->>'open' IS NOT NULL) ORDER BY created,id"))
        .bind(waiting).fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter()
            .map(|v| {
                let unreadable = crate::routine_clock::schedule_unreadable(&v.0);
                let mut row = public(tx, v.0);
                row["schedule_invalid"] = json!(unreadable);
                row
            })
            .collect::<Vec<_>>()
    ))
}
pub async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(query): Query<List>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let result = list_value(&mut tx, query.waiting).await?;
    tx.commit().await?;
    Ok(Json(result))
}
/// A history entry describes opens, never whether the model finished with the material.
/// Count a thing once, even if the run and a part both opened it. A later success
/// resolves a failed open. A message or a meeting only says which chat has news.
async fn report(tx: &mut RequestTransaction, run: &Value, en: bool) -> Result<Value, ApiError> {
    let task = crate::automation_policy::id(run, "id")?;
    let data = match crate::routine_jobs::arrivals(tx, run, None).await {
        // Too much to count in time: the run stays listed, without numbers.
        Err(error) if error.1 == crate::routine_jobs::SLOW.1 => Value::Null,
        read => read?,
    };
    let mut items = std::collections::HashMap::new();
    let inbox = crate::task_read::device(tx).is_none()
        || tx.session.capabilities.iter().any(|c| c == "inbox");
    for event in data["neu"].as_array().into_iter().flatten() {
        let kind = match event["art"].as_str() {
            Some("mail.received") if inbox => "mail",
            Some("file.created" | "file.updated") => "file",
            Some("document.changed") => "note",
            Some("chat.message" | "meeting.ended") => "chat",
            _ => continue,
        };
        if let Some(id) = event["id"].as_str() {
            items.insert((kind, id), None);
        }
    }
    let reads:Vec<(String,String,bool)>=sqlx::query_as(concat!(
        "WITH RECURSIVE attempts AS (
            SELECT id,rerun_of FROM tasks WHERE id=$1
            UNION SELECT t.id,t.rerun_of FROM attempts a JOIN tasks t ON t.id=a.rerun_of
         ), receipts AS (
            SELECT CASE WHEN c.name='lumen_inbox_read' AND c.arguments->>'area'='mail' THEN 'mail'
                      WHEN c.name='lumen_notes_read' THEN 'note'
                      WHEN c.name IN ('lumen_files_read','lumen_files_describe') THEN 'file' END AS kind,
                   coalesce(c.arguments->>'id',c.arguments->>'resource',c.result->>'id') AS item,
                   c.state='completed' AS opened
              FROM attempts a",
              crate::taskexec_resume::attempt_calls!("a.id"),
             "WHERE c.actor_id=lumen_uid() AND c.state IN ('completed','failed')
         )
         SELECT kind,item,bool_or(opened) FROM receipts WHERE kind IS NOT NULL AND item IS NOT NULL GROUP BY kind,item"))
        .bind(task).fetch_all(tx.connection()).await?;
    for (kind, id, opened) in &reads {
        if let Some(state) = items.get_mut(&(kind.as_str(), id.as_str())) {
            *state = Some(*opened);
        }
    }
    let mut lines = Vec::new();
    for kind in ["mail", "file", "note", "chat"] {
        let selected = items.iter().filter(|((k, _), _)| *k == kind);
        let total = selected.clone().count();
        let count = selected.filter(|(_, state)| **state == Some(true)).count();
        let sentence = match (kind, total) {
            (_, 0) => continue,
            ("mail", 1) => format!("Lumen hat {count} von 1 Mail geöffnet."),
            ("mail", _) => format!("Lumen hat {count} von {total} Mails geöffnet."),
            ("file", 1) => format!("Lumen hat {count} von 1 Datei geöffnet."),
            ("file", _) => format!("Lumen hat {count} von {total} Dateien geöffnet."),
            ("note", 1) => format!("Lumen hat {count} von 1 Notiz geöffnet."),
            ("note", _) => format!("Lumen hat {count} von {total} Notizen geöffnet."),
            (_, 1) => "Neues in 1 Chat.".to_owned(),
            _ => format!("Neues in {total} Chats."),
        };
        lines.push(crate::english::say(en, &sentence));
    }
    let failed = items.values().filter(|s| **s == Some(false)).count();
    if failed > 0 {
        lines.push(crate::english::say(
            en,
            &format!("Nicht zu öffnen: {failed}"),
        ));
    }
    // What the sweep has taken is not open any more; a range too slow to read still is.
    if (data.is_null() || data["neu"].as_array().is_some_and(|new| !new.is_empty()))
        && (matches!(run["state"].as_str(), Some("failed"|"interrupted")) || run["state"]=="cancelled" && run["error"]!="")
        && !sqlx::query_scalar::<_,bool>("WITH RECURSIVE tries AS (
            SELECT id FROM tasks WHERE id=$1 UNION SELECT t.id FROM tries r JOIN tasks t ON t.rerun_of=r.id
        ) SELECT EXISTS(SELECT 1 FROM tries r JOIN tasks t ON t.id=r.id
            WHERE t.dismissed OR t.conversation_deleted OR t.state='completed' OR t.state='cancelled' AND t.error='')")
        .bind(task).fetch_one(tx.connection()).await? {
        lines.push(crate::english::say(en,"Die neuen Sachen bleiben offen."));
    }
    Ok(json!(lines))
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
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(concat!("SELECT jsonb_build_object('waits_for_part',",crate::task_read::waits_for_part!("t"),",'id',id,'state',state,'error',error,'created',created,'artifact_id',artifact_id,'result',left(result,$2),'result_cut',char_length(result)>$2)
        ||CASE WHEN actor_id=lumen_uid() AND engine_trace ? 'check' THEN jsonb_build_object('check',engine_trace->'check') ELSE '{}'::jsonb END
        ||CASE WHEN actor_id=lumen_uid() AND state IN ('failed','interrupted') THEN jsonb_build_object('retry_revision',revision) ELSE '{}'::jsonb END
        ||CASE WHEN actor_id=lumen_uid() AND engine_trace ? 'arrived' THEN jsonb_build_object('arrived',engine_trace->'arrived','arrival_source',engine_trace->'arrival_source') ELSE '{}'::jsonb END||CASE WHEN engine_trace->>'shortened'='true' THEN jsonb_build_object('engine_trace',jsonb_build_object('shortened',true)) WHEN engine_trace#>>'{provider,state}'='setup' THEN jsonb_build_object('engine_trace',jsonb_build_object('provider',engine_trace->'provider')) ELSE '{}'::jsonb END FROM tasks t WHERE routine_id=$1 ORDER BY created DESC,id DESC LIMIT 30"))
        .bind(id).bind(ANSWER_SHOWN).fetch_all(tx.connection()).await?;
    let mut runs = json!(
        rows.into_iter()
            .map(|v| public(tx, v.0))
            .collect::<Vec<_>>()
    );
    let (en, zone) = crate::look::reader(tx).await?;
    for run in runs.as_array_mut().into_iter().flatten() {
        crate::look::show(tx, run, en, &zone);
        if run["arrived"].is_object() {
            let lines = report(tx, run, en).await?;
            let fields = run.as_object_mut().ok_or_else(invalid)?;
            fields.remove("arrived");
            fields.remove("arrival_source");
            fields.insert("arrivals".into(), lines);
        }
    }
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
                    if let Some(fields) = run.as_object_mut() {
                        fields.remove("arrivals");
                    }
                }
            }
        }
    }
    Ok(())
}
pub async fn history(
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
        return list_value(&mut call.request, false).await;
    }
    let owners = call.file_owners().await?;
    if call.name == "lumen_routines_list" {
        crate::code_source::fields(&call.arguments, &[])?;
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'kind',kind,'trigger',trigger,'enabled',enabled,'next_run',next_run,'revision',revision,'origin',origin,'conversation_id',wake_conversation,'cron',cron,'timezone',timezone,'interval_minutes',interval_minutes,'once',once,'source_ids',source_ids,'only_new',only_new,'senders',senders,'words',words)||CASE WHEN awaits IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('awaits',awaits) END||CASE WHEN mail_account IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('mail_account',mail_account) END||CASE WHEN chat_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('chat_id',chat_id) END||CASE WHEN after_foreign THEN '{}'::jsonb WHEN check_rule IS NOT NULL THEN jsonb_build_object('check_rule',check_rule) WHEN check_command<>'' THEN jsonb_build_object('check_command',check_command) ELSE '{}'::jsonb END||CASE WHEN check_last IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('check_last',check_last-'since'-'missing'-'open'-'tools') END||coalesce((SELECT jsonb_build_object('quiet',jsonb_build_object('until',a.step->>'until','through',a.step->'except','allowed',a.state='done')) FROM acts a WHERE a.user_id=lumen_uid() AND a.kind='quiet' AND a.state IN ('done','proposed') AND a.step->>'wake'=routines.id::text ORDER BY a.created DESC LIMIT 1),'{}'::jsonb) FROM routines WHERE ended IS NULL AND ($1::text[] IS NULL OR data_owner::text=ANY($1)) ORDER BY created,id LIMIT 100")
            .bind(owners).fetch_all(call.request.connection()).await?;
        return Ok(json!(
            rows.into_iter()
                .map(|v| start_only(public(&call.request, v.0)))
                .collect::<Vec<_>>()
        ));
    }
    if call.name == "lumen_routine_history"
        && let Some(offset) = call.arguments.get("arrival_offset")
    {
        crate::code_source::fields(&call.arguments, &["arrival_offset"])?;
        let offset = offset.as_i64().filter(|n| *n >= 0).ok_or_else(invalid)?;
        let trace:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('created',created,'arrived',engine_trace->'arrived','arrival_source',engine_trace->'arrival_source')
             FROM tasks WHERE id=(SELECT lumen_root($1)) AND actor_id=lumen_uid() AND engine_trace ? 'arrived'
                AND ($2::text[] IS NULL OR data_owner::text=ANY($2))")
            .bind(call.task_id()).bind(owners).fetch_optional(call.request.connection()).await?.ok_or_else(invalid)?;
        return crate::routine_jobs::arrivals(&mut call.request, &trace.0, Some(offset)).await;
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
    let mut answer = json!({"runs": runs});
    // A run has the text of its own routine as its order. Naming one asks for that text too: an edit replaces it whole.
    if call.arguments["id"].is_string() {
        let (prompt, command, claim): (String, String, Option<String>) =
            sqlx::query_as("SELECT prompt,coalesce(check_rule->>'command',check_command),check_rule->>'claim' FROM routines WHERE id=$1")
                .bind(id)
                .fetch_one(call.request.connection())
                .await?;
        answer["prompt"] = json!(prompt);
        if let Some(claim) = claim {
            answer["check_claim"] = json!(claim);
        }
        if !command.is_empty() {
            answer["check_command"] = json!(command);
        }
    }
    Ok(answer)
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

const TIME_OR_DISTANCE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Eine Uhrzeit (cron) gehört zum Auslöser schedule, ein Abstand (interval_minutes) zum Auslöser interval; wer den Auslöser dorthin wechselt, nennt sie.",
);

pub(crate) async fn control_tool(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    if call.name == "lumen_routine_edit" {
        return change(call, db.origin()).await;
    }
    let mut value = call.arguments.clone();
    if call.name == "lumen_server_routine_enable" {
        let id = value
            .as_object_mut()
            .and_then(|v| v.remove("id"))
            .and_then(|v| v.as_str().and_then(|s| s.parse::<Uuid>().ok()))
            .ok_or_else(invalid)?;
        // A model on the paired desktop cannot let a wake of Lumen's go on: the person does, in the list or by asking
        // in a conversation here (`lumen_routine_edit`).
        crate::wake::not_here(&writable(&mut call.request, id).await?.0)?;
        let body = serde_json::from_value(value).map_err(|_| invalid())?;
        return enable_value(&mut call.request, id, body, None).await;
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
                    "interval_minutes",
                    "cron",
                    "timezone",
                    "source_ids",
                    "only_new",
                    "senders",
                    "chat_id",
                    "words",
                    "mail_account",
                    "mail_folder",
                    "check_command",
                    "check_claim",
                ]
            } else {
                &["name", "prompt", "cron", "timezone"]
            },
        )?;
        // A prepared routine may also wait for a change or for an event from outside; the preview is about a schedule.
        let start = match value.get("trigger").map(|v| v.as_str()) {
            None => "schedule",
            Some(Some(v))
                if matches!(v, "schedule" | "interval" | "external")
                    || crate::routine_jobs::ARRIVALS.contains(&v) =>
            {
                v
            }
            Some(_) => return Err(invalid()),
        }
        .to_owned();
        // As for a change: a distance belongs to `interval` alone, and that start has no time of day.
        let distance = value.get("interval_minutes").is_some();
        if distance != (start == "interval") || distance && value.get("cron").is_some() {
            return Err(TIME_OR_DISTANCE);
        }
        value["kind"] = json!("assistant");
        value["trigger"] = json!(start);
    }
    // As `lumen_routine_edit`: what the call does not name stays.
    if let Some(id) = identity {
        let named = value.as_object().cloned().ok_or_else(invalid)?;
        let (row, owner) = writable(&mut call.request, id).await?;
        let own = named.contains_key("service_ids");
        value = standing(&mut call.request, &row, &owner, own).await?;
        for (key, new) in named {
            value[&key] = new;
        }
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
    let foreign = writes_foreign(call).await?;
    save_value(
        &mut call.request,
        identity,
        body,
        revision,
        creation,
        Some(foreign),
    )
    .await
}

/// Whether what a call writes may hold what is not the person's: its run has read such content, or it has no run (a
/// program on a paired computer).
pub(crate) async fn writes_foreign(call: &mut ToolCall) -> Result<bool, ApiError> {
    match call.task_id() {
        Some(task) => crate::outflow::foreign(&mut call.request, task).await,
        None => Ok(true),
    }
}

/// What stands of a routine, as a change of single fields writes it back.
async fn standing(
    tx: &mut RequestTransaction,
    row: &Value,
    owner: &str,
    own_services: bool,
) -> Result<Value, ApiError> {
    // Saving writes the services with their revisions of now: what changed there since is for her to look at,
    // not to be taken over by a change made in passing.
    let services = Routine {
        source_ids: vec![],
        ..source_config(row)?
    };
    if !own_services && sources(tx, &services, owner).await? != row["service_refs"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dienstfreigabe dieser Routine hat sich geändert. Die Person muss die Routine unter Routinen selbst ansehen und speichern.",
        ));
    }
    let mut value = json!({"service_ids": services.service_ids});
    for key in [
        "name",
        "kind",
        "prompt",
        "trigger",
        "interval_minutes",
        "cron",
        "timezone",
        "source_ids",
    ] {
        value[key] = row[key].clone();
    }
    Ok(value)
}

/// `lumen_routine_edit`: only what the call names changes, `null` or an empty value takes it away. The two functions
/// behind `lumen_server_routine_edit` and `…_enable` do it, in the one transaction of the call: saving switches a routine
/// off, so one that was on is switched on again, with its next start counted anew and every check of switching on.
/// A wake of Lumen's, from any conversation, it only ends or lets go on, as the person can in her list.
async fn change(call: &mut ToolCall, server: &str) -> Result<Value, ApiError> {
    let mut named = call.arguments.as_object().cloned().ok_or_else(invalid)?;
    let id: Uuid = named
        .remove("id")
        .and_then(|v| v.as_str()?.parse().ok())
        .ok_or_else(invalid)?;
    let revision = named
        .remove("revision")
        .and_then(|v| v.as_i64())
        .ok_or_else(invalid)?;
    let enabled = named.remove("enabled").and_then(|v| v.as_bool());
    let end = named.remove("end").and_then(|v| v.as_bool()) == Some(true);
    let run = named.remove("run").and_then(|v| v.as_bool()) == Some(true);
    let anyway = named.remove("anyway").and_then(|v| v.as_bool()) == Some(true);
    if (run || anyway) && (!run || enabled.is_some() || end || !named.is_empty()) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "run startet die Routine einmal und steht allein.",
        ));
    }
    // As the list: a run others read reaches only what they may see too.
    let owners = call.file_owners().await?;
    let task = call.task_id();
    // The same call is one start by hand.
    let key = call.receipt().unwrap_or_else(Uuid::new_v4);
    let (foreign, allowed) = (writes_foreign(call).await?, call.allowed());
    // Her card showed it: switched on, run once, or written anew.
    let mut seen = enabled == Some(true) || run;
    let (mut started, mut looking) = (None, false);
    let tx = &mut call.request;
    let (row, owner) = writable(tx, id).await?;
    if owners.is_some_and(|owners| !owners.contains(&owner)) {
        return Err(missing());
    }
    if !row["ended"].is_null() {
        return Err(ApiError(StatusCode::NOT_FOUND, "Wecken nicht gefunden."));
    }
    if row["revision"].as_i64() != Some(revision) {
        return Err(changed());
    }
    if end {
        if row["origin"] != "lumen" || enabled.is_some() || !named.is_empty() {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "end beendet nur ein Wecken und steht allein. Eine Routine pausierst du mit enabled false.",
            ));
        }
        crate::wake::stop(tx, id).await?;
    } else if run {
        crate::wake::not_here(&row)?;
        // From inside its own chain a routine does not start itself again.
        let parent: Option<SqlJson<Vec<String>>> = sqlx::query_scalar(
            "SELECT coalesce(engine_trace->'automation_origin','[]') FROM tasks WHERE id=$1",
        )
        .bind(task)
        .fetch_optional(tx.connection())
        .await?;
        let parent = parent.map_or_else(Vec::new, |value| value.0);
        let seen = anyway.then_some("");
        let outcome =
            crate::routine_jobs::by_hand(tx, &row, key, Some(&parent), seen, server).await?;
        started = crate::routine_jobs::run_of(outcome)?;
        looking = started.is_none();
    } else if named.is_empty() {
        // Nothing to save: only on or off, and pausing asks for no source.
        let enabled = enabled.ok_or(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Nenne, was sich an der Routine ändern soll.",
        ))?;
        if row["enabled"] != enabled {
            enable_value(tx, id, Enabled { enabled, revision }, None).await?;
        }
    } else {
        // The text and the time of a wake change in its own conversation only (`lumen_wake`).
        crate::wake::not_here(&row)?;
        let mut value = standing(tx, &row, &owner, false).await?;
        let (time, distance) = (
            named.contains_key("cron"),
            named.contains_key("interval_minutes"),
        );
        for (key, new) in named {
            value[&key] = match new {
                Value::Null if matches!(key.as_str(), "source_ids" | "senders" | "words") => {
                    json!([])
                }
                Value::Null => json!(""),
                new => new,
            };
        }
        // A time or a distance the start does not look at would be told as done and change nothing, and a start she
        // changes to without one would run at a time nobody named.
        let other = value["trigger"] != row["trigger"];
        if [(time, "schedule"), (distance, "interval")]
            .into_iter()
            .any(|(given, start)| {
                let starts = value["trigger"] == start;
                given && !starts || other && starts && !given
            })
        {
            return Err(TIME_OR_DISTANCE);
        }
        // No zone left: the person's, as for a new routine.
        zone_named(tx, &mut value, None).await?;
        let body = tokio::task::spawn_blocking(move || Routine::parse(value, Timestamp::now()))
            .await
            .map_err(|_| invalid())??;
        let saved = save_value(tx, Some(id), body, Some(revision), None, Some(foreign)).await?;
        // Her card shows a new order as the call says it: a new text, or the new name of a routine without one. A text
        // taken away leaves the name to run, which such a card does not show as the task.
        let bare = saved["prompt"].as_str().is_none_or(str::is_empty);
        let text =
            order(&saved) != order(&row) && !(bare && call.arguments.get("prompt").is_some());
        // The command of a look is part of the text: what was unseen of either stays unseen until both were shown.
        let mut prior = row.clone();
        unpack(&mut prior);
        let command = saved["check_command"] != prior["check_command"]
            || saved["check_claim"] != prior["check_claim"];
        seen |= (text || command)
            && (row["after_foreign"] != true || text && (command || saved["check_command"] == ""));
        if enabled.unwrap_or(row["enabled"] == true) {
            let revision = saved["revision"].as_i64().ok_or_else(invalid)?;
            let on = Enabled {
                enabled: true,
                revision,
            };
            // It was on and waits for the same things: what came since its last run is still to come.
            let same = ["trigger", "chat_id", "mail_account", "only_new"]
                .iter()
                .all(|key| saved[*key] == row[*key]);
            let seen = row["last_event"]
                .as_i64()
                .filter(|_| row["enabled"] == true && same);
            enable_value(tx, id, on, seen).await?;
        }
    }
    // Her yes on the card that showed the text: she has seen exactly it. A wake says for good how it was set.
    if allowed && seen {
        sqlx::query("UPDATE routines SET after_foreign=false WHERE id=$1 AND origin='person'")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    // The run of this very routine goes on under the version it made itself, or the next change she allowed finds its
    // authority gone (`access::task_authority`). Only a run that held the version just changed.
    sqlx::query("UPDATE tasks SET routine_revision=(SELECT revision FROM routines WHERE id=$2) WHERE id=(SELECT lumen_root($1)) AND routine_id=$2 AND routine_revision=$3::bigint")
        .bind(task)
        .bind(id)
        .bind(revision)
        .execute(tx.connection())
        .await?;
    // Where the routine stands now, without its text: that may rest on what others wrote, and this tool reads none.
    let current = writable(tx, id).await?.0;
    let row = public(tx, current);
    let mut answer = json!({});
    for key in [
        "id",
        "name",
        "revision",
        "enabled",
        "trigger",
        "cron",
        "timezone",
        "interval_minutes",
        "once",
    ] {
        answer[key] = row[key].clone();
    }
    if row["enabled"] == true && matches!(row["trigger"].as_str(), Some("schedule" | "interval")) {
        answer["next_run"] = row["next_run"].clone();
    }
    if end {
        answer["ended"] = json!(true);
    }
    if let Some(started) = started {
        answer["run"] = json!(started);
    }
    if looking {
        answer["looking"] = json!(true);
    }
    Ok(start_only(answer))
}

pub async fn read_budget(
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

pub async fn change_budget(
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
        // And whatever a look has already found (`look::begin`), wherever the budget's time has moved since: what still
        // has to wait for something else is put back by that.
        sqlx::query("UPDATE routines SET next_run=now(),check_pending=check_pending||CASE WHEN jsonb_exists(check_pending,'after') THEN jsonb_build_object('after',now()) ELSE '{}'::jsonb END WHERE id IN (SELECT id FROM routines WHERE user_id=lumen_uid() AND enabled AND (next_run=$1::text::timestamptz OR next_run IS NOT NULL AND jsonb_exists(check_pending,'after')) FOR UPDATE SKIP LOCKED)")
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
