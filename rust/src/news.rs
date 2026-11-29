//! `lumen_news_since`: what changed for the caller since a moment and what is due today, one area
//! per call. It reads with the queries and rights of the tools that already show each area and
//! judges nothing: whether a mail needs a reaction is what the existing mail check stored, and
//! what matters is the model's decision. Read-only, personal conversations and routines only.
use crate::{
    access::{Database, Device, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use jiff::{SignedDuration, Timestamp, civil::Date, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

/// The areas in the order the overview lists them.
pub(crate) const AREAS: [&str; 9] = [
    "mail",
    "calendar",
    "tasks",
    "notes",
    "projects",
    "household",
    "infrastructure",
    "runs",
    "watch",
];
/// Items per area in one answer; `total` always says how many there are.
const ITEMS: usize = 20;
/// New mails looked at per call. A fuller mailbox is counted, and `truncated` says so.
const MAILS: i64 = 500;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    #[serde(default)]
    area: Option<String>,
    #[serde(default)]
    since: Option<String>,
    #[serde(default)]
    timezone: Option<String>,
}

/// The moment and the day one call reads.
struct Window {
    since: Timestamp,
    now: Timestamp,
    zone: TimeZone,
    timezone: String,
    today: Date,
}

/// Whether the caller may read with `tool`: a paired desktop or a phone only with that tool's own
/// device grant, as when it calls the tool itself.
fn allowed(call: &ToolCall, tool: &str) -> bool {
    let Ok((capability, _, mobile)) = ToolCall::specification(tool) else {
        return false;
    };
    let held = |c: &str| call.request.session.capabilities.iter().any(|v| v == c);
    match call.request.session.device {
        Device::Browser | Device::Worker => true,
        Device::Mobile(_) => !mobile.is_empty() && mobile.iter().all(|c| held(c)),
        Device::Paired(_) | Device::Desktop { .. } => held(capability),
    }
}

/// The tools whose rights an area reads with; an area appears when any of them is allowed.
fn readers(area: &str) -> &'static [&'static str] {
    match area {
        "mail" => &["lumen_inbox_search"],
        "calendar" => &["lumen_inbox_calendar_search"],
        "tasks" => &["lumen_inbox_tasks", "lumen_project_tasks"],
        "notes" => &["lumen_notes_search"],
        "projects" => &["lumen_projects_list"],
        "household" => &["lumen_household_list"],
        "infrastructure" => &["lumen_infrastructure_read"],
        "runs" => &["lumen_tasks_list"],
        "watch" => &["lumen_notifications_list"],
        _ => &[],
    }
}

fn readable(call: &ToolCall, area: &str) -> bool {
    readers(area).iter().any(|tool| allowed(call, tool))
}

/// The start of a day in the caller's zone.
fn midnight(day: Date, zone: &TimeZone) -> Result<Timestamp, ApiError> {
    Ok(day
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp())
}

/// `since` as asked (at most 31 days back, not in the future), otherwise the caller's last
/// completed Morgenüberblick, otherwise 24 hours ago.
async fn window(call: &mut ToolCall, input: &Input) -> Result<Window, ApiError> {
    let now = Timestamp::now();
    let stored: Option<String> = sqlx::query_scalar(
        "SELECT timezone FROM routines WHERE user_id=lumen_uid() AND template='morning_overview'",
    )
    .fetch_optional(call.request.connection())
    .await?;
    // Without a Morgenüberblick the person's zone is the one of Lumen Notification.
    let delivery = match stored {
        Some(_) => None,
        None => crate::notification_delivery::settings(&mut call.request)
            .await
            .ok()
            .map(|prefs| prefs.quiet().2.to_owned()),
    };
    let timezone = input
        .timezone
        .clone()
        .or(stored)
        .or(delivery)
        .unwrap_or_else(|| "UTC".into());
    if timezone.chars().count() > 80 {
        return Err(invalid());
    }
    let zone = TimeZone::get(&timezone).map_err(|_| invalid())?;
    let since = match &input.since {
        Some(text) => {
            let since: Timestamp = text.parse().map_err(|_| invalid())?;
            if since > now || since < now - SignedDuration::from_hours(31 * 24) {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Der Zeitpunkt muss in den letzten 31 Tagen liegen.",
                ));
            }
            since
        }
        None => {
            let last: Option<i64> = sqlx::query_scalar("SELECT (extract(epoch FROM max(t.created))*1000000)::bigint FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE r.user_id=lumen_uid() AND r.template='morning_overview' AND t.state='completed' AND t.id IS DISTINCT FROM $1")
                .bind(call.task_id()).fetch_one(call.request.connection()).await?;
            match last {
                Some(micros) => Timestamp::from_microsecond(micros).map_err(|_| invalid())?,
                None => now - SignedDuration::from_hours(24),
            }
        }
    };
    let today = now.to_zoned_datetime(zone.clone()).date();
    Ok(Window {
        since,
        now,
        zone,
        timezone,
        today,
    })
}

fn values(rows: Vec<SqlJson<Value>>) -> Vec<Value> {
    rows.into_iter().map(|row| row.0).collect()
}

/// At most `ITEMS` of `rows` with their total.
fn page(rows: Vec<Value>, extra: Value) -> Value {
    let total = rows.len();
    let mut value = json!({"total":total,"items":rows.into_iter().take(ITEMS).collect::<Vec<_>>()});
    if let (Some(value), Some(extra)) = (value.as_object_mut(), extra.as_object()) {
        value.extend(extra.clone());
    }
    value
}

/// New mails since the moment, in mail accounts that are still connected. `needs_reaction` is the stored verdict of the existing mail check
/// (Inbox → Einrichten → Hinweise), `null` where it did not check the mail.
async fn mail(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(&mut call.request).await?;
    let since = w.since.to_string();
    let total: i64 = sqlx::query_scalar("SELECT count(*) FROM inbox_message_states m WHERE m.owner_id=lumen_uid() AND m.created>$1::text::timestamptz AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=m.account_id AND NOT a.revoked)")
        .bind(&since).fetch_one(call.request.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',m.id,'sender',m.metadata->'sender','subject',m.metadata->'subject','sent',m.metadata->'sent','received',m.created,'folder',m.folder,'check',(SELECT t.result FROM inbox_mail_analyses a JOIN tasks t ON t.id=a.task_id AND t.state='completed' WHERE a.message_id=m.id AND a.automatic AND a.purpose='summary' ORDER BY a.created DESC LIMIT 1)) FROM inbox_message_states m WHERE m.owner_id=lumen_uid() AND m.created>$1::text::timestamptz AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=m.account_id AND NOT a.revoked) ORDER BY m.created DESC,m.id LIMIT $2")
        .bind(&since).bind(MAILS).fetch_all(call.request.connection()).await?;
    let mut flagged = Vec::new();
    let mut other = Vec::new();
    let mut checked = 0;
    for SqlJson(mut row) in rows {
        let verdict = row["check"]
            .as_str()
            .and_then(crate::inbox_calendar::notice);
        row.as_object_mut().ok_or_else(invalid)?.remove("check");
        match verdict {
            Some(notice) if notice.notify => {
                checked += 1;
                row["needs_reaction"] = json!(true);
                row["check_title"] = json!(notice.title.trim());
                row["check_summary"] = json!(notice.summary.trim());
                flagged.push(row);
            }
            Some(_) => {
                checked += 1;
                row["needs_reaction"] = json!(false);
                other.push(row);
            }
            None => {
                row["needs_reaction"] = Value::Null;
                other.push(row);
            }
        }
    }
    let needing = flagged.len();
    flagged.extend(other);
    let mut value = page(
        flagged,
        json!({"needs_reaction":needing,"checked":checked,"truncated":total>MAILS}),
    );
    value["total"] = json!(total);
    Ok(value)
}

/// Today's appointments in every calendar the caller sees in the Calendar app, and where two of
/// them overlap. All-day entries never overlap.
async fn calendar(db: &Database, call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let calendars: Vec<Value> = crate::calendar_shared::overview_in(&mut call.request, false)
        .await?
        .into_iter()
        .filter(|row| row["role"] != "invited" && row["archived"] != true)
        .take(50)
        .collect();
    if calendars.is_empty() {
        return Ok(page(vec![], json!({"overlaps":[]})));
    }
    let search: crate::calendar_search::Search = serde_json::from_value(json!({
        "calendars": calendars.iter().map(|row| &row["id"]).collect::<Vec<_>>(),
        "start": w.today.to_string(),
        "end": w.today.tomorrow().map_err(|_| invalid())?.to_string(),
        "timezone": w.timezone,
    }))
    .map_err(|_| invalid())?;
    let principal = crate::mail_folders::Principal::Observation(call.request.session.id, None);
    let found = tokio::time::timeout(
        std::time::Duration::from_secs(40),
        crate::calendar_search::search_in(db, principal, search),
    )
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender hat nicht rechtzeitig geantwortet.",
        )
    })??;
    let titles: std::collections::HashMap<String, &Value> = calendars
        .iter()
        .map(|row| {
            (
                row["id"].as_str().unwrap_or_default().to_owned(),
                &row["title"],
            )
        })
        .collect();
    let mut items = Vec::new();
    let mut spans = Vec::new();
    for event in found["items"].as_array().into_iter().flatten() {
        let whole = event["start"].as_str().is_some_and(|s| s.len() == 10);
        spans.push(
            (!whole)
                .then(|| crate::calendar_search::interval(event, &w.zone))
                .transpose()?,
        );
        items.push(json!({"id":event["id"],"calendar_id":event["calendar_id"],"title":event["title"],"start":event["start"],"end":event["end"],"all_day":whole,
            "location":event["location"],"calendar":titles.get(event["calendar_id"].as_str().unwrap_or_default())}));
    }
    let mut overlaps = Vec::new();
    for (i, a) in spans.iter().enumerate() {
        for (j, b) in spans.iter().enumerate().skip(i + 1) {
            if let (Some(a), Some(b)) = (a, b)
                && a.0 < b.1
                && b.0 < a.1
            {
                overlaps.push(json!({"first":items[i]["title"],"second":items[j]["title"],
                    "from":crate::calendar_recurrence::iso(a.0.max(b.0), jiff::tz::Offset::UTC)}));
            }
        }
    }
    let mut value = page(items, json!({"overlaps":overlaps}));
    value["total"] = found["total"].clone();
    Ok(value)
}

/// Open tasks due today or earlier: Inbox tasks and project to-dos, as those apps list them.
async fn tasks(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let today = w.today.to_string();
    let mut rows = Vec::new();
    if allowed(call, "lumen_inbox_tasks") {
        crate::inbox_metadata::lock(&mut call.request).await?;
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('title',title,'due',due,'overdue',due<$1::date,'from','Inbox') FROM inbox_tasks WHERE owner_id=lumen_uid() AND NOT done AND NOT trashed AND due<=$1::date ORDER BY due,id LIMIT 200")
            .bind(&today).fetch_all(call.request.connection()).await?));
    }
    if allowed(call, "lumen_project_tasks") {
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('title',i.title,'due',i.due,'overdue',i.due<$1::date,'from',c.title) FROM project_items i JOIN project_collections c ON c.id=i.project_id WHERE i.kind='manual' AND NOT i.done AND NOT i.archived AND NOT c.archived AND i.due<=$1::date ORDER BY i.due,i.id LIMIT 200")
            .bind(&today).fetch_all(call.request.connection()).await?));
    }
    rows.sort_by(|a, b| a["due"].as_str().cmp(&b["due"].as_str()));
    Ok(page(rows, json!({})))
}

/// Notes Lumen may read that changed since the moment.
async fn notes(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('title',title,'updated',updated) FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND updated>$1::text::timestamptz ORDER BY updated DESC,id LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// Projects whose details or to-dos changed since the moment.
async fn projects(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('title',c.title,'updated',greatest(c.updated,max(i.updated)),'changed_tasks',count(i.id)) FROM project_collections c LEFT JOIN project_items i ON i.project_id=c.id AND i.updated>$1::text::timestamptz WHERE NOT c.archived GROUP BY c.id HAVING c.updated>$1::text::timestamptz OR count(i.id)>0 ORDER BY greatest(c.updated,max(i.updated)) DESC LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// What the house reported to the caller's routines since the moment, and household entries
/// whose reminder window is open (Geräte & Verträge).
async fn household(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let events = values(sqlx::query_scalar("SELECT jsonb_build_object('at',e.at,'event',e.event,'routine',r.name,'outcome',e.outcome,'data',e.data) FROM routine_events e JOIN routines r ON r.id=e.routine_id WHERE r.user_id=lumen_uid() AND e.at>$1::text::timestamptz ORDER BY e.at DESC,e.id LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    let due: Vec<Value> =
        crate::taskexec_routine::household_due(&mut call.request, w.today, &call.destination)
            .await?
            .into_iter()
            .take(ITEMS)
            .map(|(_, title, due)| json!({"title":title,"due":due}))
            .collect();
    Ok(page(events, json!({"due_entries":due})))
}

/// The open findings of the Infrastruktur app, as its Heute tab counts them.
async fn infrastructure(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar(concat!("SELECT jsonb_build_object('title',f.title,'text',f.body,'grade',CASE f.severity WHEN 'important' THEN 'Wichtig' ELSE 'Hinweis' END,'system',(SELECT s.name FROM infrastructure_systems s WHERE s.id=f.system_id),'created',f.created,'new',f.created>$1::text::timestamptz) FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND f.kind='finding' AND f.severity IN ('notice','important') AND f.created>=", crate::infrastructure::baseline!(), " AND NOT EXISTS(SELECT 1 FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id WHERE i.task_id=f.task_id AND i.kind='check' AND t.state<>'completed') ORDER BY f.severity='important' DESC,f.created DESC,f.id LIMIT 200"))
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// The caller's own runs that failed since the moment, with the reason the app shows.
async fn runs(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('title',title,'state',state,'error',error,'at',updated) FROM tasks WHERE actor_id=lumen_uid() AND state IN ('failed','interrupted') AND NOT dismissed AND updated>$1::text::timestamptz AND id IS DISTINCT FROM $2 ORDER BY updated DESC,id LIMIT 200")
        .bind(w.since.to_string()).bind(call.task_id()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// Notices of the Wachdienst that waited without push because the day's push budget was used up;
/// they belong in the next Morgenüberblick.
async fn watch(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('title',title,'body',body,'at',created) FROM notifications WHERE user_id=lumen_uid() AND source_key LIKE 'day-watch:%' AND origin->>'held'='true' AND NOT resolved AND NOT archived AND created>$1::text::timestamptz ORDER BY created DESC,id LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

async fn area(
    db: &Database,
    call: &mut ToolCall,
    w: &Window,
    area: &str,
) -> Result<Value, ApiError> {
    match area {
        "mail" => mail(call, w).await,
        "calendar" => calendar(db, call, w).await,
        "tasks" => tasks(call, w).await,
        "notes" => notes(call, w).await,
        "projects" => projects(call, w).await,
        "household" => household(call, w).await,
        "infrastructure" => infrastructure(call, w).await,
        "runs" => runs(call, w).await,
        "watch" => watch(call, w).await,
        _ => Err(invalid()),
    }
}

pub(crate) async fn execute(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Input = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let w = window(call, &input).await?;
    let mut value = json!({"since":crate::calendar_recurrence::iso(w.since, jiff::tz::Offset::UTC),
        "now":crate::calendar_recurrence::iso(w.now, jiff::tz::Offset::UTC),"timezone":w.timezone,"today":w.today.to_string(),
        "day_starts":crate::calendar_recurrence::iso(midnight(w.today, &w.zone)?, jiff::tz::Offset::UTC)});
    if let Some(name) = &input.area {
        if !AREAS.contains(&name.as_str()) {
            return Err(invalid());
        }
        if !readable(call, name) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diesen Bereich darf Lumen hier nicht lesen.",
            ));
        }
        value[name.as_str()] = area(db, call, &w, name).await?;
        return Ok(value);
    }
    // The overview: how many items each readable area has. An area that cannot be read now
    // says so instead of hiding the others.
    let mut areas = serde_json::Map::new();
    for name in AREAS {
        if !readable(call, name) {
            continue;
        }
        sqlx::query("SAVEPOINT news_area")
            .execute(call.request.connection())
            .await?;
        let counted = area(db, call, &w, name).await;
        sqlx::query(if counted.is_ok() {
            "RELEASE SAVEPOINT news_area"
        } else {
            "ROLLBACK TO SAVEPOINT news_area"
        })
        .execute(call.request.connection())
        .await?;
        let entry = match counted {
            Ok(found) => {
                let mut entry = json!({"count":found["total"]});
                for key in ["needs_reaction", "overlaps", "due_entries"] {
                    if let Some(extra) = found.get(key) {
                        entry[key] = match extra {
                            Value::Array(rows) => json!(rows.len()),
                            other => other.clone(),
                        };
                    }
                }
                entry
            }
            Err(error) => json!({"unreadable":error.1}),
        };
        areas.insert(name.to_owned(), entry);
    }
    value["areas"] = Value::Object(areas);
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_area_reads_with_an_existing_tool_and_rights() {
        for area in AREAS {
            assert!(!readers(area).is_empty(), "{area}");
            for tool in readers(area) {
                assert!(ToolCall::specification(tool).is_ok(), "{tool}");
                assert!(crate::tool_contract::get(tool).is_ok(), "{tool}");
            }
        }
        assert!(readers("contacts").is_empty());
    }

    #[test]
    fn a_page_keeps_its_total_and_at_most_twenty_items() {
        let rows: Vec<Value> = (0..30).map(|i| json!({"n":i})).collect();
        let value = page(rows, json!({"overlaps":[]}));
        assert_eq!(value["total"], 30);
        assert_eq!(value["items"].as_array().unwrap().len(), ITEMS);
        assert_eq!(value["overlaps"], json!([]));
    }

    #[test]
    fn a_day_begins_at_local_midnight() {
        let zone = TimeZone::get("Europe/Zurich").unwrap();
        let day: Date = "2026-11-28".parse().unwrap();
        assert_eq!(
            midnight(day, &zone).ok().unwrap().to_string(),
            "2026-11-27T23:00:00Z"
        );
    }
}
