//! Wachdienst („Lumen bleibt dran“, Schritt 2): a prepared routine that looks every 15 minutes
//! outside the quiet hours of Lumen Notification. A look only counts what is new since the last
//! one, without a model; only then one model run reads with `lumen_news_since` and decides under
//! the skill `lumen-day-watch` (the one place of the rule) whether a notice is worth it. It may
//! prepare a calendar change that waits for the person's yes; it changes nothing itself.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    automation_policy as policy,
    file_upload::Owner,
    notification_delivery::{self as delivery, Mode, Notice},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{SignedDuration, Timestamp, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::sync::LazyLock;
use uuid::Uuid;

pub(crate) const TEMPLATE: &str = "day_watch";
/// What a Wachdienst run may use: read, and prepare a calendar change that only the person's
/// yes applies (the existing calendar proposals).
pub(crate) const TOOLS: [&str; 4] = [
    "lumen_news_since",
    "lumen_inbox_read",
    "lumen_inbox_calendar_propose",
    "lumen_inbox_calendar_edit",
];
const MINUTES: i32 = 15;
/// The areas a notice is about: those of `lumen_news_since`, and an instruction Lumen refused.
const AREAS: [&str; 9] = [
    "mail",
    "calendar",
    "tasks",
    "notes",
    "projects",
    "household",
    "infrastructure",
    "runs",
    "safety",
];

/// The rule of a Wachdienst run: the skill text without its front matter.
static SKILL: LazyLock<&'static str> = LazyLock::new(|| {
    let text = include_str!("../../server/skills/lumen-day-watch/SKILL.md");
    text.splitn(3, "---\n").nth(2).unwrap_or(text).trim()
});

/// The answer a Wachdienst run returns.
pub(crate) static SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    let text = |max: usize| json!({"type":"string","minLength":1,"maxLength":max});
    json!({"title":"DayWatch","type":"object","additionalProperties":false,"required":["notices","silent"],
        "properties":{
            "notices":{"type":"array","maxItems":5,"items":{"type":"object","additionalProperties":false,
                "required":["kind","area","title","body","why","rules","proposal"],
                "properties":{"kind":{"type":"string","enum":["hint","suggestion"]},"area":{"type":"string","enum":AREAS},
                    "title":text(120),"body":text(700),
                    "why":{"type":"array","minItems":1,"maxItems":4,"items":text(200)},
                    "rules":{"type":"array","maxItems":2,"items":text(200)},
                    "proposal":{"anyOf":[{"type":"string","format":"uuid"},{"type":"null"}]}}}},
            "silent":{"type":"array","maxItems":12,"items":{"type":"object","additionalProperties":false,
                "required":["what","why"],"properties":{"what":text(160),"why":text(200)}}}}})
});

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Answer {
    notices: Vec<Told>,
    silent: Vec<Silent>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Told {
    kind: String,
    area: String,
    title: String,
    body: String,
    why: Vec<String>,
    rules: Vec<String>,
    proposal: Option<Uuid>,
}
#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Silent {
    what: String,
    why: String,
}
fn fits(text: &str, max: usize) -> bool {
    !text.trim().is_empty() && text.chars().count() <= max && !text.contains('\0')
}
impl Answer {
    fn parse(text: &str) -> Result<Self, ApiError> {
        let answer: Self = serde_json::from_str(text).map_err(|_| invalid())?;
        let told = answer.notices.len() <= 5
            && answer.notices.iter().all(|n| {
                matches!(n.kind.as_str(), "hint" | "suggestion")
                    && AREAS.contains(&n.area.as_str())
                    && fits(&n.title, 120)
                    && fits(&n.body, 700)
                    && (1..=4).contains(&n.why.len())
                    && n.why.iter().all(|w| fits(w, 200))
                    && n.rules.len() <= 2
                    && n.rules.iter().all(|r| fits(r, 200))
            });
        let silent = answer.silent.len() <= 12
            && answer
                .silent
                .iter()
                .all(|s| fits(&s.what, 160) && fits(&s.why, 200));
        if !(told && silent) {
            return Err(invalid());
        }
        Ok(answer)
    }
}

fn utc(time: Timestamp) -> String {
    crate::calendar_recurrence::iso(time, jiff::tz::Offset::UTC)
}

/// The day in the zone of Lumen Notification: its zone and when it began.
fn day(prefs: &delivery::Delivery, now: Timestamp) -> Result<(TimeZone, Timestamp), ApiError> {
    let zone = TimeZone::get(prefs.quiet().2).map_err(|_| invalid())?;
    let today = now.to_zoned_datetime(zone.clone()).date();
    let start = today
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp();
    Ok((zone, start))
}

/// The Wachdienst keeps the one quiet time of Lumen Notification: the clock reads its hours and
/// zone instead of the routine's own.
pub(crate) async fn quiet(tx: &mut RequestTransaction, row: &mut Value) -> Result<(), ApiError> {
    let prefs = delivery::settings(tx).await?;
    let (from, until, zone) = prefs.quiet();
    row["quiet_start"] = json!(from);
    row["quiet_end"] = json!(until);
    row["timezone"] = json!(zone);
    Ok(())
}

/// What is new since `since`, per area, counted without a model. New is what reaches the person
/// from outside or becomes due: mail, calendar changes, tasks due today, house events, findings,
/// failed runs. Notes and projects change mostly by the person's own hand and start no run; a run
/// still reads them.
pub(crate) async fn fresh(
    tx: &mut RequestTransaction,
    since: Timestamp,
    now: Timestamp,
    zone: &TimeZone,
) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let today = now.to_zoned_datetime(zone.clone()).date();
    let start = today
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp();
    let SqlJson(counts): SqlJson<Value> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object(",
        "'mail',(SELECT count(*) FROM inbox_message_states m WHERE m.owner_id=lumen_uid() AND m.created>$1::text::timestamptz AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=m.account_id AND NOT a.revoked)),",
        "'calendar',(SELECT count(*) FROM inbox_calendar_events e WHERE e.updated>$1::text::timestamptz AND e.ends_at>now()),",
        "'tasks',(SELECT count(*) FROM inbox_tasks WHERE owner_id=lumen_uid() AND NOT done AND NOT trashed AND due<=$3::date AND (updated>$1::text::timestamptz OR due=$3::date AND $1::text::timestamptz<$2::text::timestamptz))",
        "+(SELECT count(*) FROM project_items i JOIN project_collections c ON c.id=i.project_id WHERE i.kind='manual' AND NOT i.done AND NOT i.archived AND NOT c.archived AND i.due<=$3::date AND (i.updated>$1::text::timestamptz OR i.due=$3::date AND $1::text::timestamptz<$2::text::timestamptz)),",
        "'household',(SELECT count(*) FROM routine_events e JOIN routines r ON r.id=e.routine_id WHERE r.user_id=lumen_uid() AND e.at>$1::text::timestamptz),",
        "'infrastructure',(SELECT count(*) FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND f.kind='finding' AND f.severity IN ('notice','important') AND f.created>$1::text::timestamptz),",
        "'runs',(SELECT count(*) FROM tasks t WHERE t.actor_id=lumen_uid() AND t.state IN ('failed','interrupted') AND NOT t.dismissed AND t.updated>$1::text::timestamptz AND NOT EXISTS(SELECT 1 FROM routines r WHERE r.id=t.routine_id AND r.template='day_watch')))"))
        .bind(since.to_string())
        .bind(start.to_string())
        .bind(today.to_string())
        .fetch_one(tx.connection())
        .await?;
    Ok(counts)
}

fn total(counts: &Value) -> i64 {
    counts
        .as_object()
        .map_or(0, |areas| areas.values().filter_map(Value::as_i64).sum())
}

/// One look at `now`, before any model: `None` when nothing is new or the model budget holds it
/// (recorded either way), else the look and the moment its run reads from. The moment is the last
/// look that was read to its end, or the last Morgenüberblick when that is later.
pub(crate) async fn look(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<Option<(i64, Timestamp)>, ApiError> {
    let id = policy::id(row, "id")?;
    let zone = crate::routine_clock::zone(row)?;
    let last: Option<String> = sqlx::query_scalar("SELECT greatest((SELECT max(l.at) FROM day_watch_looks l LEFT JOIN tasks t ON t.id=l.task_id WHERE l.routine_id=$1 AND l.held='' AND (l.task_id IS NULL OR t.state='completed')),(SELECT max(t.created) FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE r.user_id=lumen_uid() AND r.template='morning_overview' AND t.state='completed'))::text")
        .bind(id).fetch_one(tx.connection()).await?;
    let earliest = now - SignedDuration::from_hours(30 * 24);
    let since = match last {
        Some(text) => text.parse::<Timestamp>().map_err(|_| invalid())?,
        None => now - SignedDuration::from_mins(i64::from(MINUTES)),
    }
    .max(earliest);
    let counts = fresh(tx, since, now, &zone).await?;
    sqlx::query("DELETE FROM day_watch_looks WHERE routine_id=$1 AND at<now()-interval '8 days'")
        .bind(id)
        .execute(tx.connection())
        .await?;
    let found = total(&counts);
    let admitted = found > 0 && policy::admitted(tx, row, now).await?;
    let held = if found > 0 && !admitted { "budget" } else { "" };
    let look: i64 = sqlx::query_scalar("INSERT INTO day_watch_looks(routine_id,since,fresh,areas,held) VALUES($1,$2::text::timestamptz,$3,$4,$5) RETURNING id")
        .bind(id).bind(since.to_string()).bind(found as i32).bind(SqlJson(&counts)).bind(held)
        .fetch_one(tx.connection()).await?;
    Ok(admitted.then_some((look, since)))
}

/// The run a look started; a look whose run was already queued under its key is forgotten, so
/// the next look reads its news again.
pub(crate) async fn started(
    tx: &mut RequestTransaction,
    look: i64,
    task: Option<Uuid>,
) -> Result<(), ApiError> {
    sqlx::query(match task {
        Some(_) => "UPDATE day_watch_looks SET task_id=$2 WHERE id=$1",
        None => "DELETE FROM day_watch_looks WHERE id=$1 AND $2::uuid IS NULL",
    })
    .bind(look)
    .bind(task)
    .execute(tx.connection())
    .await?;
    Ok(())
}

/// The text the request of a run carries: the moment it reads from.
pub(crate) fn request(since: Timestamp) -> String {
    format!("\n\nNeu seit: {}", utc(since))
}

/// The rules the person confirmed from „Nicht mehr“: memories learned from a Wachdienst notice.
async fn learned(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',d.id,'revision',d.revision,'title',d.title,'body',d.body,'source',d.memory_meta->>'source','updated',d.updated) FROM documents d WHERE d.kind='memory' AND NOT d.deleted AND d.confirmed AND EXISTS(SELECT 1 FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE t.id=d.source_task AND r.template='day_watch' AND r.user_id=lumen_uid()) ORDER BY d.updated,d.id LIMIT 50")
        .fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// The system text of a run: the skill, the time and the rules the person confirmed.
pub(crate) async fn system(tx: &mut RequestTransaction) -> Result<String, ApiError> {
    let rules = learned(tx).await?;
    let rules = if rules.is_empty() {
        "(none yet)".to_owned()
    } else {
        rules
            .iter()
            .map(|rule| format!("- {}", rule["body"].as_str().unwrap_or_default()))
            .collect::<Vec<_>>()
            .join("\n")
    };
    Ok(format!(
        "\nCurrent UTC time: {}.\n{}\n\nRules the person confirmed for the Wachdienst (their own words; follow them):\n{rules}",
        utc(Timestamp::now()),
        *SKILL
    ))
}

/// A proposal the run names counts only when this run prepared it and it still waits for a yes.
async fn prepared(
    tx: &mut RequestTransaction,
    task: Uuid,
    proposal: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    Ok(sqlx::query_scalar("SELECT p.id FROM calendar_proposals p WHERE p.id=$1 AND p.user_id=lumen_uid() AND p.state='pending' AND p.expires>now() AND EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=$2 AND c.state='completed' AND c.name IN ('lumen_inbox_calendar_propose','lumen_inbox_calendar_edit') AND c.result->>'id'=$1::text)")
        .bind(proposal).bind(task).fetch_optional(tx.connection()).await?)
}

/// After the run completed: each notice the model chose, with its reasons. Notices push while the
/// day's push budget lasts and the person lets proactive notices push; the rest wait silently in
/// Lumen for the next Morgenüberblick.
pub(crate) async fn finish(
    tx: &mut RequestTransaction,
    task: &Value,
    routine: &Value,
    result: &str,
    owner: &Owner,
) -> Result<(), ApiError> {
    let answer = Answer::parse(result)?;
    let task_id = policy::id(task, "id")?;
    let now = Timestamp::now();
    let prefs = delivery::settings(tx).await?;
    let (_, start) = day(&prefs, now)?;
    let allowed: bool = sqlx::query_scalar("SELECT coalesce((SELECT proactive_push FROM notification_preferences WHERE user_id=lumen_uid()),false)")
        .fetch_one(tx.connection()).await?;
    let budget = routine["push_budget"].as_i64().ok_or_else(invalid)?;
    let mut pushed: i64 = sqlx::query_scalar("SELECT count(*) FROM notifications WHERE user_id=lumen_uid() AND source_key LIKE 'day-watch:%' AND created>=$1::text::timestamptz AND origin->>'push'='true'")
        .bind(start.to_string()).fetch_one(tx.connection()).await?;
    for (index, told) in answer.notices.iter().enumerate() {
        let proposal = match told.proposal {
            Some(id) if told.kind == "suggestion" => prepared(tx, task_id, id).await?,
            _ => None,
        };
        let kind = if told.kind == "suggestion" {
            "suggestion"
        } else {
            "message"
        };
        let push = allowed && pushed < budget;
        let origin = json!({"kind":"day_watch","id":task_id,"type":told.kind,"area":told.area,"why":told.why,
            "rules":told.rules,"proposal":proposal,"push":push,"held":allowed && !push});
        let mut chosen = prefs.clone();
        chosen.modes.insert(
            kind.into(),
            if push { Mode::Immediate } else { Mode::Inbox },
        );
        delivery::publish_in(
            tx,
            Notice {
                task_id: Some(task_id),
                title: told.title.trim(),
                body: told.body.trim(),
                kind,
                key: &format!("day-watch:{task_id}:{index}"),
                origin,
                attention: proposal.is_some(),
                proactive: true,
                visible: now,
            },
            &chosen,
            owner,
        )
        .await?;
        pushed += i64::from(push);
    }
    // What stayed quiet is kept with the run for the honest count of the day; the run itself is
    // no card of its own in the task list.
    sqlx::query("UPDATE tasks SET dismissed=true,engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{day_watch}',$2) WHERE id=$1")
        .bind(task_id).bind(SqlJson(json!({"silent":answer.silent,"told":answer.notices.len()})))
        .execute(tx.connection()).await?;
    Ok(())
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}

/// The day of the Wachdienst for Heute: its switch, budgets, quiet time, rules, notices and the
/// honest count of what it saw.
async fn state(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let now = Timestamp::now();
    let prefs = delivery::settings(tx).await?;
    let (from, until, zone) = prefs.quiet();
    let (_, start) = day(&prefs, now)?;
    let routine: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision,'enabled',enabled,'next_run',next_run,'push_budget',push_budget) FROM routines WHERE user_id=lumen_uid() AND template='day_watch'")
        .fetch_optional(tx.connection()).await?;
    let routine = routine.map(|row| row.0);
    let id = routine
        .as_ref()
        .and_then(|row| row["id"].as_str())
        .and_then(|id| id.parse::<Uuid>().ok());
    let SqlJson(counted): SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('looks',count(*),'quiet',count(*) FILTER (WHERE fresh=0),'seen',coalesce(sum(fresh) FILTER (WHERE held=''),0),'runs',count(task_id),'held',count(*) FILTER (WHERE held<>''),'last',max(at)) FROM day_watch_looks WHERE routine_id=$1 AND at>=$2::text::timestamptz")
        .bind(id).bind(start.to_string()).fetch_one(tx.connection()).await?;
    let notices: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(n)||jsonb_build_object('proposal_state',(SELECT p.state FROM calendar_proposals p WHERE p.id::text=n.origin->>'proposal'),'rule_state',(SELECT r.state FROM proposals r WHERE r.id::text=n.origin->>'rule_proposal')) FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key LIKE 'day-watch:%' AND n.created>=$1::text::timestamptz AND NOT n.archived ORDER BY n.created,n.id LIMIT 100")
        .bind(start.to_string()).fetch_all(tx.connection()).await?;
    let notices: Vec<Value> = notices
        .into_iter()
        .map(crate::notifications::public)
        .collect();
    // Vorhaben stand in the same list: their open decisions (whatever day they came) and what they
    // reported today.
    let initiatives: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(n) FROM notifications n WHERE n.user_id=lumen_uid() AND NOT n.archived AND n.origin ? 'initiative' AND ((n.source_key LIKE 'initiative-decision:%' AND NOT n.resolved) OR (n.source_key NOT LIKE 'initiative-decision:%' AND n.updated>=$1::text::timestamptz)) ORDER BY n.updated DESC,n.id LIMIT 50")
        .bind(start.to_string()).fetch_all(tx.connection()).await?;
    let silent: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT s FROM day_watch_looks l JOIN tasks t ON t.id=l.task_id, jsonb_array_elements(coalesce(t.engine_trace->'day_watch'->'silent','[]'::jsonb)) s WHERE l.routine_id=$1 AND l.at>=$2::text::timestamptz ORDER BY l.at LIMIT 60")
        .bind(id).bind(start.to_string()).fetch_all(tx.connection()).await?;
    let SqlJson(cost): SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('input',coalesce(sum((u.value->>'input')::bigint),0),'output',coalesce(sum((u.value->>'output')::bigint),0),'reasoning',coalesce(sum((u.value->>'reasoning')::bigint),0),'cache_read',coalesce(sum((u.value->>'cache_read')::bigint),0)) FROM day_watch_looks l JOIN tasks t ON t.id=l.task_id, jsonb_each(coalesce(t.engine_trace->'watch_usage','{}'::jsonb)) u WHERE l.routine_id=$1 AND l.at>=$2::text::timestamptz AND jsonb_typeof(u.value)='object'")
        .bind(id).bind(start.to_string()).fetch_one(tx.connection()).await?;
    let preference: Option<(i32, bool)> = sqlx::query_as(
        "SELECT revision,proactive_push FROM notification_preferences WHERE user_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?;
    let (revision, push) = preference.unwrap_or((0, false));
    let budget = crate::project_watch::budget(tx).await?;
    Ok(json!({
        "routine": routine,
        "quiet": {"from": from, "until": until, "timezone": zone},
        "proactive_push": push,
        "preferences_revision": revision,
        "today": counted,
        "cost": cost,
        "model_budget": {"remaining": budget["remaining"], "limit": budget["limit"]},
        "levels": levels(),
        "learned": learned(tx).await?,
        "notices": notices,
        "initiatives": initiatives.into_iter().map(crate::notifications::public).collect::<Vec<_>>(),
        "silent": silent.into_iter().map(|row| row.0).collect::<Vec<_>>(),
    }))
}

/// Per area what Lumen may do there in this step: read everywhere, change the calendar only with
/// the person's yes (calendar proposals). Acting without asking comes with the next step.
fn levels() -> Value {
    json!(
        AREAS[..8]
            .iter()
            .map(|area| json!({"area":area,"level":if *area=="calendar" {"confirm"} else {"read"}}))
            .collect::<Vec<_>>()
    )
}

pub(crate) async fn read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = state(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    #[serde(default)]
    enabled: Option<bool>,
    #[serde(default)]
    push_budget: Option<i16>,
}

/// Switch the Wachdienst on or off and set its push budget. The first switch creates the one
/// prepared routine of the person.
pub(crate) async fn change(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.push_budget.is_some_and(|v| !(0..=50).contains(&v))
        || body.enabled.is_none() && body.push_budget.is_none()
    {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let prefs = delivery::settings(&mut tx).await?;
    let zone = prefs.quiet().2.to_owned();
    let exists: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM routines WHERE user_id=lumen_uid() AND template='day_watch' FOR UPDATE",
    )
    .fetch_optional(tx.connection())
    .await?;
    let id = match exists {
        Some(id) => id,
        None => {
            let id = Uuid::new_v4();
            sqlx::query("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,quiet_start,quiet_end,template) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,'Wachdienst','assistant','','interval',$3,'',$4,0,0,'day_watch')")
                .bind(id).bind(Owner(tx.session.id, None).sql()).bind(MINUTES).bind(zone)
                .execute(tx.connection()).await?;
            id
        }
    };
    if let Some(budget) = body.push_budget {
        sqlx::query("UPDATE routines SET push_budget=$2 WHERE id=$1")
            .bind(id)
            .bind(budget)
            .execute(tx.connection())
            .await?;
    }
    if let Some(enabled) = body.enabled {
        // A new switch starts a fresh run: what an older revision was doing publishes nothing.
        sqlx::query("UPDATE routines SET enabled=$2,next_run=now(),revision=revision+1,last_event=(SELECT COALESCE(max(id),0) FROM events) WHERE id=$1 AND enabled<>$2")
            .bind(id).bind(enabled).execute(tx.connection()).await?;
    }
    crate::events::account(&mut tx, "routine.changed", json!({"id":id})).await?;
    let value = state(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    text: String,
}

/// „Nicht mehr“ at a notice: a proposal for a rule in the existing memory. The person confirms it
/// there (or here) like every other learning proposal; only a confirmed rule reaches the next run.
pub(crate) async fn rule(
    State(db): State<Database>,
    Path(id): Path<i64>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Rule = serde_json::from_value(value).map_err(|_| invalid())?;
    let text = body.text.trim();
    if !fits(text, 200) {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let notice = crate::notifications::owned(&mut tx, id, true).await?;
    let task = notice["task_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .filter(|_| notice["origin"]["kind"] == "day_watch")
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Diese Meldung stammt nicht vom Wachdienst.",
        ))?;
    if notice["origin"]["rule_proposal"].is_string() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zu dieser Meldung liegt schon ein Vorschlag im Gedächtnis.",
        ));
    }
    let title: String = notice["title"]
        .as_str()
        .unwrap_or_default()
        .chars()
        .take(120)
        .collect();
    let proposal = crate::memory_proposals::create(
        &mut tx,
        task,
        crate::memory_proposals::Proposal {
            operation: "remember".into(),
            memory_meta: Some(crate::memory_sync::Metadata {
                kind: "preference".into(),
                source: format!("Wachdienst: „Nicht mehr“ an „{title}“"),
                verification: "user".into(),
                ..Default::default()
            }),
            document_id: None,
            document_revision: 0,
            title: text.chars().take(200).collect(),
            body: text.to_owned(),
            reason: String::new(),
            manual_review: false,
            related_notes: vec![],
        },
    )
    .await?;
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE notifications SET origin=origin||jsonb_build_object('rule_proposal',$2::text,'rule',$3::text),resolved=true,read=true,state_revision=state_revision+1 WHERE id=$1 AND user_id=lumen_uid() RETURNING to_jsonb(notifications)")
        .bind(id).bind(proposal["id"].as_str().ok_or_else(invalid)?).bind(text)
        .fetch_one(tx.connection()).await?;
    crate::events::account(&mut tx, "notification.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"proposal":proposal,"notice":crate::notifications::public(row)}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Helpful {
    helpful: bool,
}

/// „Hilfreich“ at a notice: kept with the notice for the person's view; it grants nothing.
pub(crate) async fn helpful(
    State(db): State<Database>,
    Path(id): Path<i64>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 1024, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Helpful = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &method).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE notifications SET origin=origin||jsonb_build_object('helpful',$2),read=true,state_revision=state_revision+1 WHERE id=$1 AND user_id=lumen_uid() AND origin->>'kind'='day_watch' RETURNING to_jsonb(notifications)")
        .bind(id).bind(body.helpful).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Meldung nicht gefunden."))?;
    crate::events::account(&mut tx, "notification.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(Json(crate::notifications::public(row)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_answer_holds_bounded_notices_and_quiet_items() {
        let good = r#"{"notices":[{"kind":"hint","area":"calendar","title":"Zwei Termine überschneiden sich","body":"Der Zahnarzt liegt jetzt in der Abstimmung.","why":["Kalender: Zahnarzt verschoben"],"rules":["Verschobene Termine nur im Morgenüberblick nennen."],"proposal":null}],"silent":[{"what":"Newsletter","why":"Werbung"}]}"#;
        let answer = Answer::parse(good).ok().unwrap();
        assert_eq!(answer.notices.len(), 1);
        for bad in [
            r#"{"notices":[{"kind":"done","area":"calendar","title":"x","body":"y","why":["z"],"rules":[],"proposal":null}],"silent":[]}"#,
            r#"{"notices":[{"kind":"hint","area":"weather","title":"x","body":"y","why":["z"],"rules":[],"proposal":null}],"silent":[]}"#,
            r#"{"notices":[{"kind":"hint","area":"mail","title":"x","body":"y","why":[],"rules":[],"proposal":null}],"silent":[]}"#,
            r#"{"notices":[{"kind":"hint","area":"mail","title":" ","body":"y","why":["z"],"rules":[],"proposal":null}],"silent":[]}"#,
            r#"{"notices":[],"silent":[],"extra":1}"#,
            "Heute nichts.",
        ] {
            assert!(Answer::parse(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn the_schema_names_every_area_and_both_kinds() {
        let notice = &SCHEMA["properties"]["notices"]["items"]["properties"];
        assert_eq!(notice["kind"]["enum"], json!(["hint", "suggestion"]));
        assert_eq!(
            notice["area"]["enum"].as_array().unwrap().len(),
            AREAS.len()
        );
        for area in &AREAS[..8] {
            assert!(crate::news::AREAS.contains(area), "{area}");
        }
    }

    #[test]
    fn only_the_calendar_changes_and_only_with_a_yes() {
        let levels = levels();
        let levels = levels.as_array().unwrap();
        assert_eq!(levels.len(), 8);
        for level in levels {
            let expected = if level["area"] == "calendar" {
                "confirm"
            } else {
                "read"
            };
            assert_eq!(level["level"], expected);
        }
        for tool in TOOLS {
            assert!(crate::tool_contract::get(tool).is_ok(), "{tool}");
        }
        assert!(
            !TOOLS
                .iter()
                .any(|t| t.contains("send") || t.contains("delete"))
        );
    }

    #[test]
    fn counts_add_up_over_areas() {
        assert_eq!(total(&json!({"mail":2,"calendar":0,"runs":1})), 3);
        assert_eq!(total(&json!({})), 0);
    }
}
