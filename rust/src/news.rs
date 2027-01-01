//! `lumen_news_since`: what changed for the caller since a moment, what is due on a day (today or
//! tomorrow), what got done and what waits for the person's decision, one area per call. It reads
//! with the queries and rights of the tools that already show each area and judges nothing:
//! whether a mail needs a reaction is what the existing mail check stored, and what matters is the
//! model's decision. Read-only, personal conversations and routines only.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use jiff::{SignedDuration, Timestamp, civil::Date, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// The areas in the order the overview lists them.
pub(crate) const AREAS: [&str; 10] = [
    "mail",
    "calendar",
    "tasks",
    "notes",
    "projects",
    "household",
    "infrastructure",
    "runs",
    "done",
    "decisions",
];
/// Items per area in one answer; `total` always says how many there are.
const ITEMS: usize = 20;
/// New mails looked at per call. A fuller mailbox is counted, and `truncated` says so.
const MAILS: i64 = 500;
/// What the area `infrastructure` may take in one answer: the tool's answers are cut beyond
/// 16000 characters (`tool_dispatch`), and the moment and the day stand beside it.
const INFRASTRUCTURE_SIZE: usize = 15_000;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    #[serde(default)]
    area: Option<String>,
    #[serde(default)]
    since: Option<String>,
    #[serde(default)]
    timezone: Option<String>,
    /// The day `calendar` and `tasks` read: `today` (the default) or `tomorrow`.
    #[serde(default)]
    day: Option<String>,
}

/// The moment and the day one call reads.
struct Window {
    since: Timestamp,
    now: Timestamp,
    zone: TimeZone,
    timezone: String,
    today: Date,
    /// The day `calendar` and `tasks` read.
    day: Date,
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
        "decisions" => &["lumen_notifications_list"],
        "done" => &[
            "lumen_inbox_tasks",
            "lumen_project_tasks",
            "lumen_notifications_list",
        ],
        _ => &[],
    }
}

fn readable(call: &ToolCall, area: &str) -> bool {
    readers(area).iter().any(|tool| call.allows(tool))
}

/// The start of a day in the caller's zone.
fn midnight(day: Date, zone: &TimeZone) -> Result<Timestamp, ApiError> {
    Ok(day
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp())
}

/// `since` as asked (at most 31 days back, not in the future), otherwise 24 hours ago. The zone as
/// asked, otherwise the person's one for notifications.
async fn window(call: &mut ToolCall, input: &Input) -> Result<Window, ApiError> {
    let now = Timestamp::now();
    let timezone = match &input.timezone {
        Some(zone) => zone.clone(),
        None => crate::notification_delivery::settings(&mut call.request)
            .await
            .map_or_else(|_| "UTC".into(), |prefs| prefs.quiet().2.to_owned()),
    };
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
        None => now - SignedDuration::from_hours(24),
    };
    let today = now.to_zoned_datetime(zone.clone()).date();
    let day = match input.day.as_deref() {
        None | Some("today") => today,
        Some("tomorrow") => today.tomorrow().map_err(|_| invalid())?,
        Some(_) => return Err(invalid()),
    };
    Ok(Window {
        since,
        now,
        zone,
        timezone,
        today,
        day,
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

/// New mails since the moment, in mail accounts that are still connected; of a mailbox a connection carries only what
/// the sync told as arrived, its other rows are mails someone looked at. `needs_reaction` is the stored verdict of the
/// existing mail check (Inbox → Einrichten → Hinweise), `null` where it did not check the mail.
async fn mail(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(&mut call.request).await?;
    let since = w.since.to_string();
    let total: i64 = sqlx::query_scalar("SELECT count(*) FROM inbox_message_states m WHERE m.owner_id=lumen_uid() AND m.updated>to_timestamp(0) AND m.created>$1::text::timestamptz AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=m.account_id AND NOT a.revoked AND (a.service_id IS NULL OR EXISTS(SELECT 1 FROM events e WHERE e.subject=m.id::text AND e.kind='mail.received')))")
        .bind(&since).fetch_one(call.request.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',m.id,'sender',m.metadata->'sender','subject',m.metadata->'subject','sent',m.metadata->'sent','received',m.created,'folder',m.folder,'check',(SELECT t.result FROM inbox_mail_analyses a JOIN tasks t ON t.id=a.task_id AND t.state='completed' WHERE a.message_id=m.id AND a.automatic AND a.purpose='summary' ORDER BY a.created DESC LIMIT 1)) FROM inbox_message_states m WHERE m.owner_id=lumen_uid() AND m.updated>to_timestamp(0) AND m.created>$1::text::timestamptz AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=m.account_id AND NOT a.revoked AND (a.service_id IS NULL OR EXISTS(SELECT 1 FROM events e WHERE e.subject=m.id::text AND e.kind='mail.received'))) ORDER BY m.created DESC,m.id LIMIT $2")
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

/// The calendars the caller sees in the Calendar app.
async fn calendars(call: &mut ToolCall) -> Result<Vec<Value>, ApiError> {
    Ok(
        crate::calendar_shared::overview_in(&mut call.request, false)
            .await?
            .into_iter()
            .filter(|row| row["role"] != "invited" && row["archived"] != true)
            .take(50)
            .collect(),
    )
}

/// The day's appointments in `calendars`, asked of their servers; `proof` is the call asking.
async fn appointments(
    db: &Database,
    proof: &[u8],
    calendars: &[Value],
    w: &Window,
) -> Result<Value, ApiError> {
    let search: crate::calendar_search::Search = serde_json::from_value(json!({
        "calendars": calendars.iter().map(|row| &row["id"]).collect::<Vec<_>>(),
        "start": w.day.to_string(),
        "end": w.day.tomorrow().map_err(|_| invalid())?.to_string(),
        "timezone": w.timezone,
    }))
    .map_err(|_| invalid())?;
    tokio::time::timeout(
        std::time::Duration::from_secs(40),
        crate::calendar_search::search_in(db, crate::mail_folders::Principal::Call(proof), search),
    )
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender hat nicht rechtzeitig geantwortet.",
        )
    })?
}

/// The day's appointments as they were asked before the areas are read: the calendars asked and
/// their servers' answer.
type Today = Option<(Vec<Value>, Result<Value, ApiError>)>;

/// The day's appointments in every calendar the caller sees in the Calendar app, and where two of
/// them overlap. All-day entries never overlap.
async fn calendar(call: &mut ToolCall, w: &Window, today: &mut Today) -> Result<Value, ApiError> {
    let calendars = calendars(call).await?;
    if calendars.is_empty() {
        return Ok(page(vec![], json!({"overlaps":[]})));
    }
    let ids = |rows: &[Value]| rows.iter().map(|row| row["id"].clone()).collect::<Vec<_>>();
    let found = match today.take() {
        Some((asked, found)) if ids(&asked) == ids(&calendars) => found?,
        _ => {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Kalender haben sich während des Lesens geändert. Bitte erneut lesen.",
            ));
        }
    };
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
        items.push(json!({"occurrence":event["occurrence"],"id":event["id"],"calendar_id":event["calendar_id"],"title":event["title"],"start":event["start"],"end":event["end"],"all_day":whole,
            "location":event["location"],"calendar":titles.get(event["calendar_id"].as_str().unwrap_or_default())}));
    }
    let mut overlaps = Vec::new();
    for (i, a) in spans.iter().enumerate() {
        for (j, b) in spans.iter().enumerate().skip(i + 1) {
            if let (Some(a), Some(b)) = (a, b)
                && a.0 < b.1
                && b.0 < a.1
            {
                overlaps.push(json!({"things":[items[i]["id"],items[j]["id"]],"first":items[i]["title"],"second":items[j]["title"],
                    "from":crate::calendar_recurrence::iso(a.0.max(b.0), jiff::tz::Offset::UTC)}));
            }
        }
    }
    let mut value = page(items, json!({"overlaps":overlaps}));
    value["total"] = found["total"].clone();
    Ok(value)
}

/// Open tasks due on the day or earlier: Inbox tasks and project to-dos, as those apps list them.
/// `overdue` is measured against today.
async fn tasks(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let (today, day) = (w.today.to_string(), w.day.to_string());
    let mut rows = Vec::new();
    if call.allows("lumen_inbox_tasks") {
        crate::inbox_metadata::lock(&mut call.request).await?;
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'due',due,'overdue',due<$1::date,'from','Inbox') FROM inbox_tasks WHERE owner_id=lumen_uid() AND NOT done AND NOT trashed AND due<=$2::date ORDER BY due,id LIMIT 200")
            .bind(&today).bind(&day).fetch_all(call.request.connection()).await?));
    }
    if call.allows("lumen_project_tasks") {
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('id',i.id,'title',i.title,'due',i.due,'overdue',i.due<$1::date,'from',c.title) FROM project_items i JOIN project_collections c ON c.id=i.project_id WHERE i.kind='manual' AND NOT i.done AND NOT i.archived AND NOT c.archived AND i.due<=$2::date ORDER BY i.due,i.id LIMIT 200")
            .bind(&today).bind(&day).fetch_all(call.request.connection()).await?));
    }
    rows.sort_by(|a, b| a["due"].as_str().cmp(&b["due"].as_str()));
    Ok(page(rows, json!({})))
}

/// Notes Lumen may read that changed since the moment.
async fn notes(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'updated',updated,'holds_foreign',lumen_document_foreign(documents)) FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND updated>$1::text::timestamptz ORDER BY updated DESC,id LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// Projects whose details or to-dos changed since the moment.
async fn projects(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'title',c.title,'updated',greatest(c.updated,max(i.updated)),'changed_tasks',count(i.id)) FROM project_collections c LEFT JOIN project_items i ON i.project_id=c.id AND i.updated>$1::text::timestamptz WHERE NOT c.archived GROUP BY c.id HAVING c.updated>$1::text::timestamptz OR count(i.id)>0 ORDER BY greatest(c.updated,max(i.updated)) DESC LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// What the house reported to the caller's routines since the moment, and household entries
/// whose reminder window is open (Geräte & Verträge).
async fn household(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let events = values(sqlx::query_scalar("SELECT jsonb_build_object('at',e.at,'event',e.event,'routine',r.name,'outcome',e.outcome,'data',e.data) FROM routine_events e JOIN routines r ON r.id=e.routine_id WHERE r.user_id=lumen_uid() AND e.at>$1::text::timestamptz ORDER BY e.at DESC,e.id LIMIT 200")
        .bind(w.since.to_string()).fetch_all(call.request.connection()).await?);
    let due: Vec<Value> = household_due(&mut call.request, w.today, &call.destination)
        .await?
        .into_iter()
        .take(ITEMS)
        .map(|(_, title, due)| json!({"title":title,"due":due}))
        .collect();
    Ok(page(events, json!({"due_entries":due})))
}

/// Household entries whose reminder window is open on `today`, of the owners everyone reading
/// `destination` may see.
async fn household_due(
    tx: &mut RequestTransaction,
    today: jiff::civil::Date,
    destination: &str,
) -> Result<Vec<(Uuid, String, String)>, ApiError> {
    Ok(sqlx::query_as("WITH source AS (SELECT lumen_data_destinations() AS owner) SELECT h.id,h.title,h.due::text FROM household h WHERE NOT h.archived AND h.due IS NOT NULL AND h.due-h.remind_days<=$2::text::date AND h.data_owner IN (SELECT owner FROM source WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id))) ORDER BY h.due,h.id LIMIT 500")
        .bind(destination).bind(today.to_string()).fetch_all(tx.connection()).await?)
}

/// Whether the caller has entered a system in the Infrastruktur app: without one the area is not
/// part of the overview.
async fn has_systems(call: &mut ToolCall) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE user_id=lumen_uid())",
    )
    .fetch_one(call.request.connection())
    .await?)
}

/// The Infrastruktur app since the moment, each list with its total: the open findings as its
/// Heute tab counts them (`items`), Störfälle that are open or were closed since (`incidents`),
/// the runs that ended (`runs`), Messwerte beyond their Schwelle (`breaches`), Lumen's plans and whether one
/// waits for a yes (`plans`), Messwerte whose value changed and whether Lumen changed that system
/// meanwhile (`changed`), and what comes up in 60 days (`coming`): a date read as a Messwert, the
/// age of one, a part's due day. `total` adds them up.
async fn infrastructure(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let since = w.since.to_string();
    let today = w.today.to_string();
    let findings = values(sqlx::query_scalar(concat!("SELECT jsonb_build_object('title',f.title,'text',f.body,'grade',CASE f.severity WHEN 'important' THEN 'Wichtig' ELSE 'Hinweis' END,'system',(SELECT s.name FROM infrastructure_systems s WHERE s.id=f.system_id),'created',f.created,'due',f.due,'new',f.created>$1::text::timestamptz) FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND f.kind='finding' AND f.severity IN ('notice','important') AND ", crate::infrastructure::holding!(), " ORDER BY f.severity='important' DESC,f.created DESC,f.id LIMIT 200"))
        .bind(&since).fetch_all(call.request.connection()).await?);
    // Who started a run, by its key: a Messwert beyond its Schwelle, an event of a system, the
    // closing of a Störfall (its report), the window of a Dauerfreigabe (`schedule`), or the
    // person. A run over several systems names them (`systems`).
    let runs = values(sqlx::query_scalar("SELECT jsonb_build_object('system',(SELECT s.name FROM infrastructure_systems s WHERE s.id=i.system_id),'systems',(SELECT jsonb_agg(s.name ORDER BY s.created,s.id) FROM infrastructure_systems s WHERE s.id=ANY(i.systems)),'title',t.title,'state',t.state,'error',nullif(t.error,''),'result',left(t.result,400),'started_by',CASE WHEN t.idempotency_key LIKE 'infrastructure-metric:%' THEN 'threshold' WHEN t.idempotency_key LIKE 'infrastructure-event:%' THEN 'event' WHEN t.idempotency_key LIKE 'infrastructure-incident-report:%' THEN 'report' WHEN t.idempotency_key LIKE 'infrastructure-schedule:%' THEN 'schedule' ELSE 'person' END,'at',t.updated) FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id WHERE i.user_id=lumen_uid() AND t.state IN ('completed','failed','cancelled','interrupted') AND t.updated>$1::text::timestamptz ORDER BY t.updated DESC,t.id LIMIT 200")
        .bind(&since).fetch_all(call.request.connection()).await?);
    // A Störfall that is open, with the latest entry of its Zeitleiste, or was closed since the
    // moment, with the Abschlussbericht Lumen laid down in Notes (or the state of its run).
    let incidents = values(sqlx::query_scalar("SELECT jsonb_build_object('title',i.title,'state',i.state,'urgency',CASE i.urgency WHEN 'urgent' THEN 'Dringend' WHEN 'important' THEN 'Wichtig' ELSE 'Hinweis' END,'systems',(SELECT coalesce(jsonb_agg(s.name ORDER BY s.name),'[]'::jsonb) FROM infrastructure_systems s WHERE s.id=ANY(i.systems)),'opened',i.opened,'closed',i.closed,'closed_by',nullif(i.closed_name,''),'latest',(SELECT jsonb_build_object('at',e.at,'kind',e.kind,'text',e.text) FROM infrastructure_incident_entries e WHERE e.incident_id=i.id ORDER BY e.at DESC,e.id DESC LIMIT 1),'report',(SELECT d.title FROM documents d WHERE d.id=i.note_id AND NOT d.deleted),'report_run',(SELECT t.state FROM tasks t WHERE t.id=i.report_task)) FROM infrastructure_incidents i WHERE i.user_id=lumen_uid() AND (i.state='open' OR i.closed>$1::text::timestamptz) ORDER BY i.state='open' DESC,i.opened DESC,i.id LIMIT 200")
        .bind(&since).fetch_all(call.request.connection()).await?);
    // A breach that began or settled since the moment, or still holds.
    let breaches = values(sqlx::query_scalar("SELECT jsonb_build_object('metric',m.name,'system',s.name,'unit',m.unit,'value',m.breach->'value','threshold',m.breach->'threshold','above',m.breach->'above','urgency',CASE m.breach->>'urgency' WHEN 'urgent' THEN 'Dringend' WHEN 'important' THEN 'Wichtig' ELSE 'Hinweis' END,'since',m.breach->'since','holds',NOT m.breach ? 'cleared','back',m.breach->'cleared','looked_into',m.breach->>'task' IS NOT NULL) FROM infrastructure_metrics m JOIN infrastructure_systems s ON s.id=m.system_id WHERE m.user_id=lumen_uid() AND m.breach ? 'since' AND (NOT m.breach ? 'cleared' OR (m.breach->>'cleared')::timestamptz>$1::text::timestamptz) ORDER BY m.breach->>'since' DESC,m.id LIMIT 200")
        .bind(&since).fetch_all(call.request.connection()).await?);
    // A plan stays `pending` until the app next looks; past its time it has expired.
    let plans = values(sqlx::query_scalar("SELECT jsonb_build_object('plan',coalesce(nullif(p.guide,''),'Plan von Lumen'),'system',s.name,'state',CASE WHEN p.state='pending' AND p.expires<=now() THEN 'expired' ELSE p.state END,'waits_for_yes',p.state='pending' AND p.expires>now(),'unasked',p.allowance_id IS NOT NULL,'decided_by',nullif(p.decided_name,''),'reason',left(p.reason,300),'series',nullif(p.series,''),'created',p.created,'expires',p.expires,'finished',p.finished) FROM infrastructure_proposals p JOIN infrastructure_systems s ON s.id=p.system_id WHERE p.user_id=lumen_uid() AND (p.created>$1::text::timestamptz OR p.finished>$1::text::timestamptz OR p.state='pending' AND p.expires>now()) ORDER BY p.state='pending' AND p.expires>now() DESC,p.created DESC,p.id LIMIT 200")
        .bind(&since).fetch_all(call.request.connection()).await?);
    // A counted or read state that differs from its last value before the moment. Dates change by
    // themselves and stand under `coming`.
    let changed = values(sqlx::query_scalar("SELECT jsonb_build_object('metric',m.name,'system',s.name,'unit',m.unit,'before',b.value,'now',(m.last->>'value')::float8,'at',m.last->'at','lumen_changed',EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.user_id=lumen_uid() AND p.system_id=m.system_id AND p.started>$1::text::timestamptz AND p.steps @> '[{\"kind\":\"changes\"}]')) FROM infrastructure_metrics m JOIN infrastructure_systems s ON s.id=m.system_id CROSS JOIN LATERAL (SELECT x.value FROM infrastructure_samples x WHERE x.metric_id=m.id AND x.at<=$1::text::timestamptz ORDER BY x.at DESC,x.span='raw' DESC LIMIT 1) b WHERE m.user_id=lumen_uid() AND coalesce(m.pick->>'read','number') IN ('number','present') AND jsonb_typeof(m.last->'value')='number' AND (m.last->>'value')::float8<>b.value ORDER BY s.name,m.name LIMIT 200")
        .bind(&since).fetch_all(call.request.connection()).await?);
    let mut coming = values(sqlx::query_scalar(concat!("SELECT jsonb_build_object('kind',CASE m.pick->>'read' WHEN 'until' THEN 'ends' ELSE 'age' END,'metric',m.name,'system',s.name,CASE m.pick->>'read' WHEN 'until' THEN 'days_left' ELSE 'hours' END,m.last->'value','at',m.last->'at','threshold',", crate::infrastructure_metrics::holds!(), ",'beyond',m.breach ? 'since' AND NOT m.breach ? 'cleared') FROM infrastructure_metrics m JOIN infrastructure_systems s ON s.id=m.system_id WHERE m.user_id=lumen_uid() AND jsonb_typeof(m.last->'value')='number' AND (m.pick->>'read'='since' OR m.pick->>'read'='until' AND (m.last->>'value')::float8<=60) ORDER BY m.pick->>'read' DESC,(m.last->>'value')::float8,m.id LIMIT 200"))
        .fetch_all(call.request.connection()).await?);
    coming.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('kind','due','name',o.name,'what',o.kind,'system',s.name,'due',o.due,'note',o.detail) FROM infrastructure_objects o JOIN infrastructure_systems s ON s.id=o.system_id WHERE o.user_id=lumen_uid() AND o.due<=$1::date+60 ORDER BY o.due,o.name LIMIT 200")
        .bind(&today).fetch_all(call.request.connection()).await?));
    let lists = [
        ("incidents", incidents),
        ("runs", runs),
        ("breaches", breaches),
        ("plans", plans),
        ("changed", changed),
        ("coming", coming),
    ];
    Ok(fit(&findings, &lists))
}

/// The lists of the area, each with its total and as many items as fit in one answer: fewer of
/// each when they are long, never fewer than one.
fn fit(findings: &[Value], lists: &[(&str, Vec<Value>)]) -> Value {
    let first = |rows: &[Value], shown: usize| json!({"total":rows.len(),"items":&rows[..rows.len().min(shown)]});
    let total = findings.len() + lists.iter().map(|(_, rows)| rows.len()).sum::<usize>();
    let mut shown = ITEMS;
    loop {
        let mut value = first(findings, shown);
        for (key, rows) in lists {
            value[*key] = first(rows, shown);
        }
        value["total"] = json!(total);
        if shown == 1
            || crate::file_upload::python_json(&value).chars().count() <= INFRASTRUCTURE_SIZE
        {
            return value;
        }
        shown /= 2;
    }
}

/// The caller's own runs that failed since the moment, with the reason the app shows. A title is the name of a routine or
/// the beginning of an order, and no mark covers the texts of routines yet: a run of a routine is foreign, any other says what
/// its family read.
async fn runs(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('title',title,'state',state,'error',error,'at',updated,'holds_foreign',routine_id IS NOT NULL OR lumen_run_foreign(id,$3,$4,$5)) FROM tasks WHERE actor_id=lumen_uid() AND state IN ('failed','interrupted') AND NOT dismissed AND updated>$1::text::timestamptz AND id IS DISTINCT FROM $2 ORDER BY updated DESC,id LIMIT 200")
        .bind(w.since.to_string()).bind(call.task_id()).bind(crate::outflow::always()).bind(crate::tool_contract::names()).bind([crate::outflow::HANDED_MAIL, crate::outflow::HANDED_NOTICE].as_slice()).fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

/// What got done since the moment: Inbox tasks and project to-dos ticked off, and Lumen's own steps
/// (`acts`) that ran – without asking or after the person's yes – and whether one was taken back.
async fn done(call: &mut ToolCall, w: &Window) -> Result<Value, ApiError> {
    let since = w.since.to_string();
    let mut rows = Vec::new();
    if call.allows("lumen_inbox_tasks") {
        crate::inbox_metadata::lock(&mut call.request).await?;
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind','task','title',title,'from','Inbox','at',updated) FROM inbox_tasks WHERE owner_id=lumen_uid() AND done AND NOT trashed AND updated>$1::text::timestamptz ORDER BY updated DESC,id LIMIT 200")
            .bind(&since).fetch_all(call.request.connection()).await?));
    }
    if call.allows("lumen_project_tasks") {
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('id',i.id,'kind','task','title',i.title,'from',c.title,'at',i.updated) FROM project_items i JOIN project_collections c ON c.id=i.project_id WHERE i.kind='manual' AND i.done AND NOT i.archived AND NOT c.archived AND i.updated>$1::text::timestamptz ORDER BY i.updated DESC,i.id LIMIT 200")
            .bind(&since).fetch_all(call.request.connection()).await?));
    }
    if call.allows("lumen_notifications_list") {
        rows.extend(values(sqlx::query_scalar("SELECT jsonb_build_object('kind','lumen','title',title,'made',jsonb_build_array(step,undo,result),'area',area,'asked',asked,'taken_back',state='undone','partly',state='done' AND error<>'','at',coalesce(decided,created)) FROM acts WHERE user_id=lumen_uid() AND state IN ('done','undone') AND coalesce(decided,created)>$1::text::timestamptz ORDER BY coalesce(decided,created) DESC,id LIMIT 200")
            .bind(&since).fetch_all(call.request.connection()).await?));
    }
    rows.sort_by(|a, b| b["at"].as_str().cmp(&a["at"].as_str()));
    // A step of Lumen's names its thing, so that deleting that for good finds the words here (`purge/receipts.rs`).
    for row in rows.iter_mut().filter_map(Value::as_object_mut) {
        if let Some(Value::Array(made)) = row.remove("made") {
            row.insert(
                "things".into(),
                crate::purge::receipts::things(&made).into(),
            );
        }
    }
    Ok(page(rows, json!({})))
}

/// What waits for the person now, whenever it came: open questions and decisions in Lumen
/// Notification (a step with yes, a plan), oldest first. The notice of a run that no longer waits itself stands for its
/// steps, which are listed themselves.
async fn decisions(call: &mut ToolCall) -> Result<Value, ApiError> {
    let rows = values(sqlx::query_scalar("SELECT jsonb_build_object('kind',kind,'title',title,'body',left(body,500),'at',created,'origin',origin) FROM notifications WHERE user_id=lumen_uid() AND kind IN ('decision','question') AND NOT (coalesce(source_key,'') LIKE 'task-approval:%' AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=notifications.task_id AND t.state<>'waiting_approval')) AND (NOT resolved AND NOT archived OR EXISTS(SELECT 1 FROM acts a WHERE a.user_id=notifications.user_id AND a.id=CASE WHEN starts_with(notifications.source_key,'act:') THEN substr(notifications.source_key,5)::uuid END AND a.state='proposed' AND a.expires>clock_timestamp())) AND visible_after<=now() ORDER BY created,id LIMIT 200")
        .fetch_all(call.request.connection()).await?);
    Ok(page(rows, json!({})))
}

async fn area(
    call: &mut ToolCall,
    w: &Window,
    area: &str,
    today: &mut Today,
) -> Result<Value, ApiError> {
    match area {
        "mail" => mail(call, w).await,
        "calendar" => calendar(call, w, today).await,
        "tasks" => tasks(call, w).await,
        "notes" => notes(call, w).await,
        "projects" => projects(call, w).await,
        "household" => household(call, w).await,
        "infrastructure" => infrastructure(call, w).await,
        "runs" => runs(call, w).await,
        "done" => done(call, w).await,
        "decisions" => decisions(call).await,
        _ => Err(invalid()),
    }
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let input: Input = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let w = window(&mut call, &input).await?;
    // The calendars' servers answer while no lock is held on the task; the areas are read after.
    let mut today = None;
    if input.area.as_deref().is_none_or(|name| name == "calendar") && readable(&call, "calendar") {
        // A calendar list that cannot be read now is said where the area is read.
        sqlx::query("SAVEPOINT news_area")
            .execute(call.request.connection())
            .await?;
        let listed = calendars(&mut call).await;
        sqlx::query(if listed.is_ok() {
            "RELEASE SAVEPOINT news_area"
        } else {
            "ROLLBACK TO SAVEPOINT news_area"
        })
        .execute(call.request.connection())
        .await?;
        if let Ok(calendars) = listed
            && !calendars.is_empty()
        {
            let asked = async { Ok(appointments(db, proof, &calendars, &w).await) };
            let (again, found) = crate::tool::unlocked(db, call, proof, asked).await?;
            call = again;
            today = Some((calendars, found));
        }
    }
    let value = told(&mut call, &input, &w, &mut today).await?;
    call.finish().await?;
    Ok(value)
}

async fn told(
    call: &mut ToolCall,
    input: &Input,
    w: &Window,
    today: &mut Today,
) -> Result<Value, ApiError> {
    let mut value = json!({"since":crate::calendar_recurrence::iso(w.since, jiff::tz::Offset::UTC),
        "now":crate::calendar_recurrence::iso(w.now, jiff::tz::Offset::UTC),"timezone":w.timezone,"today":w.today.to_string(),"day":w.day.to_string(),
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
        value[name.as_str()] = area(call, w, name, today).await?;
        value["holds_foreign"] = json!(holds_foreign(name, &value[name.as_str()]));
        return Ok(value);
    }
    // The overview: how many items each readable area has. An area that cannot be read now
    // says so instead of hiding the others.
    let mut areas = serde_json::Map::new();
    for name in AREAS {
        if !readable(call, name) || name == "infrastructure" && !has_systems(call).await? {
            continue;
        }
        sqlx::query("SAVEPOINT news_area")
            .execute(call.request.connection())
            .await?;
        let counted = area(call, w, name, today).await;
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
    // Counts and dates only: nothing anyone wrote.
    value["holds_foreign"] = json!(false);
    Ok(value)
}

/// Whether what one area delivered holds content that is not the person's: for the notes and the runs it says so on
/// each item it shows (what a note holds, what a run read); every other area shows text of mail, calendar, projects,
/// the house, systems and what Lumen recorded from them, and stays foreign.
fn holds_foreign(area: &str, delivered: &Value) -> bool {
    match area {
        "notes" | "runs" => crate::outflow::delivered(&delivered["items"]),
        _ => true,
    }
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
    fn the_infrastructure_fits_one_answer_and_keeps_every_total() {
        let long = |n: usize| -> Vec<Value> {
            (0..n)
                .map(|i| json!({"n":i,"text":"ä".repeat(300)}))
                .collect()
        };
        let lists: Vec<(&str, Vec<Value>)> = ["incidents", "runs", "breaches", "plans"]
            .into_iter()
            .map(|key| (key, long(30)))
            .collect();
        let value = fit(&long(25), &lists);
        assert!(crate::file_upload::python_json(&value).chars().count() <= INFRASTRUCTURE_SIZE);
        assert_eq!(value["total"], 25 + 4 * 30);
        assert_eq!(value["runs"]["total"], 30);
        assert!(!value["runs"]["items"].as_array().unwrap().is_empty());
        // Short lists show every item.
        let value = fit(&long(2), &[("runs", vec![json!({"n":1})])]);
        assert_eq!(value["items"].as_array().unwrap().len(), 2);
        assert_eq!(value["runs"]["items"], json!([{"n":1}]));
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
