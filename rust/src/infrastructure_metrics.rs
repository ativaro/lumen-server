//! Infrastructure Messwerte: what Lumen reads of a system again and again, kept with its history.
//!
//! Lumen names a reading line of a system and where in its output the value
//! stands (`lumen_infrastructure_measure`). The server then sends exactly that line on its own,
//! every few minutes, the way a run would: freely over the system's Lesezugang, or as a reading
//! line of an approved task, each time checked anew. Nothing that changes goes this way. Values
//! are kept with their history and condensed as they age. A Schwelle holds for a Messwert of one
//! system or, by the Messwert's name, for every system of a group; Lumen may propose one, only the
//! owner sets it, in the browser. A value beyond the Schwelle that holds is a breach: one notice
//! per Messwert with the owner's Dringlichkeit, and one run of Lumen that reads what lies behind
//! it and proposes a plan, which needs the owner's yes like any other. Back within the Schwelle
//! for a while, the notice is settled. Nothing here knows a vendor or a kind of system.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    infrastructure_guides as guides, infrastructure_incidents as incidents,
    infrastructure_shares::Need,
    notification_delivery::{self as delivery, Mode, Notice},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::sync::LazyLock;
use tokio::sync::Semaphore;
use uuid::Uuid;

/// Where the value stands in the output of the line. The search starts after the first
/// occurrence of `after` (at the start when it is empty).
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Pick {
    #[serde(default)]
    after: String,
    /// The n-th number from there, 1 for the first.
    #[serde(default = "first")]
    number: u8,
    #[serde(default)]
    read: Read,
}

const fn first() -> u8 {
    1
}

impl Default for Pick {
    fn default() -> Self {
        Self {
            after: String::new(),
            number: first(),
            read: Read::Number,
        }
    }
}

#[derive(Clone, Copy, Default, Deserialize, Serialize, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
enum Read {
    /// The number as it stands.
    #[default]
    Number,
    /// 1 if `after` stands in the output, else 0 (a state such as „active“).
    Present,
    /// Days from now until the date that stands there (a certificate, a licence).
    Until,
    /// Hours since the date that stands there (the last backup).
    Since,
}

/// The numbers of a text in order: digits with an optional fraction after a point, with a minus
/// sign when it does not stand right after a letter or digit (a date, a name).
fn numbers(text: &str) -> impl Iterator<Item = f64> + '_ {
    let bytes = text.as_bytes();
    let mut at = 0;
    std::iter::from_fn(move || {
        while at < bytes.len() {
            let start = at;
            let sign = bytes[at] == b'-'
                && bytes.get(at + 1).is_some_and(u8::is_ascii_digit)
                && (at == 0 || !bytes[at - 1].is_ascii_alphanumeric());
            if !(sign || bytes[at].is_ascii_digit()) {
                at += 1;
                continue;
            }
            at += usize::from(sign);
            while at < bytes.len() && bytes[at].is_ascii_digit() {
                at += 1;
            }
            if at + 1 < bytes.len() && bytes[at] == b'.' && bytes[at + 1].is_ascii_digit() {
                at += 1;
                while at < bytes.len() && bytes[at].is_ascii_digit() {
                    at += 1;
                }
            }
            if let Ok(value) = text[start..at].parse::<f64>()
                && value.is_finite()
            {
                return Some(value);
            }
        }
        None
    })
}

/// A point in time as systems write it: seconds since 1970, RFC 3339, RFC 2822, as OpenSSL
/// writes the end of a certificate („Feb 27 12:00:00 2027 GMT“), or a day and time of day
/// without a zone, which counts as UTC.
fn date(text: &str) -> Option<Timestamp> {
    let words: Vec<&str> = text.split_whitespace().collect();
    let first = *words.first()?;
    if first.len() >= 9 && first.bytes().all(|b| b.is_ascii_digit()) {
        return Timestamp::from_second(first.parse().ok()?).ok();
    }
    if let Ok(at) = first.parse::<Timestamp>() {
        return Some(at);
    }
    let joined = words.join(" ");
    if let Ok(at) = jiff::fmt::rfc2822::parse(&joined) {
        return Some(at.timestamp());
    }
    let utc = |civil: jiff::civil::DateTime| {
        jiff::tz::TimeZone::UTC
            .to_ambiguous_timestamp(civil)
            .compatible()
            .ok()
    };
    let bare = joined
        .trim_end_matches(" GMT")
        .trim_end_matches(" UTC")
        .trim_end_matches('Z');
    for format in [
        "%b %d %H:%M:%S %Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
    ] {
        if let Ok(civil) = jiff::fmt::strtime::parse(format, bare).and_then(|t| t.to_datetime()) {
            return utc(civil);
        }
    }
    let day = words.iter().take(2).copied().collect::<Vec<_>>().join(" ");
    if let Ok(civil) = jiff::fmt::strtime::parse("%Y-%m-%d %H:%M:%S", &day)
        .and_then(|t| t.to_datetime())
        .or_else(|_| {
            first
                .parse::<jiff::civil::Date>()
                .map(|d| d.to_datetime(jiff::civil::Time::midnight()))
        })
    {
        return utc(civil);
    }
    None
}

/// The value the output of the line gives, read as `pick` says; `None` if it gives none.
fn value(output: &str, pick: &Pick, now: Timestamp) -> Option<f64> {
    let rest = if pick.after.is_empty() {
        Some(output)
    } else {
        output
            .find(&pick.after)
            .map(|at| &output[at + pick.after.len()..])
    };
    match pick.read {
        Read::Present => Some(if rest.is_some() { 1.0 } else { 0.0 }),
        Read::Number => numbers(rest?).nth(usize::from(pick.number.max(1)) - 1),
        Read::Until | Read::Since => {
            let line = rest?
                .trim_start_matches([' ', '\t', ':', '='])
                .lines()
                .next()?;
            let seconds = date(line)?.as_second() - now.as_second();
            #[allow(clippy::cast_precision_loss)]
            let seconds = seconds as f64;
            Some(if pick.read == Read::Until {
                (seconds / 86_400.0 * 10.0).round() / 10.0
            } else {
                (-seconds / 3_600.0 * 10.0).round() / 10.0
            })
        }
    }
}

/// A number in the app's words: a decimal comma, at most two places.
fn shown(value: f64) -> String {
    let text = format!("{value:.2}");
    let text = text.trim_end_matches('0').trim_end_matches('.');
    text.replace('.', ",")
}

const NO_SYSTEM: ApiError = ApiError(StatusCode::NOT_FOUND, "System nicht gefunden.");
const NO_METRIC: ApiError = ApiError(StatusCode::NOT_FOUND, "Messwert nicht gefunden.");
const NO_GROUP: ApiError = ApiError(StatusCode::NOT_FOUND, "Gruppe nicht gefunden.");
const FULL: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Höchstens 20 Messwerte je System und 1000 im Ganzen. Ersetze einen vorhandenen unter seinem Namen.",
);
/// A value back within its Schwelle settles the breach only after it stayed there this long, so
/// that a value at the edge does not notify again and again.
// fixed for every Messwert; a wait of its own per Schwelle when one needs it.
const SETTLE_MINUTES: i64 = 15;
/// A Messwert that could not be read this many times in a row while a Schwelle holds for it is a
/// breach too: what is not read is not in order.
const MISSES: i64 = 3;
/// A breach soon after the last one of the same Messwert is noted, but neither reaches the owner
/// again nor starts another run.
const QUIET_HOURS: i64 = 6;
/// At most this many lines go out at once; the clock claims at most `CLAIM` per tick.
static SENDING: LazyLock<Semaphore> = LazyLock::new(|| Semaphore::new(8));

fn line(value: &str, max: usize, required: bool) -> bool {
    crate::infrastructure::plain(value, max, required) && !value.contains(['\n', '\t'])
}

fn urgency(value: &str) -> bool {
    matches!(value, "notice" | "important" | "urgent")
}

pub(crate) fn urgency_word(value: &str) -> &'static str {
    match value {
        "urgent" => "Dringend",
        "important" => "Wichtig",
        _ => "Hinweis",
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Metric {
    #[serde(default)]
    systems: Vec<Uuid>,
    #[serde(default)]
    group: Option<String>,
    name: String,
    // As `pick` and `every`: left out, what the Messwert of this name has stays.
    #[serde(default)]
    unit: Option<String>,
    command: String,
    #[serde(default)]
    values: Map<String, Value>,
    #[serde(default)]
    pick: Option<Pick>,
    #[serde(default)]
    every: Option<i32>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Threshold {
    #[serde(default)]
    system_id: Option<Uuid>,
    #[serde(default)]
    group: Option<String>,
    metric: String,
    above: bool,
    value: f64,
    urgency: String,
    #[serde(default)]
    reason: String,
}

impl Threshold {
    fn valid(&self) -> bool {
        line(self.metric.trim(), 60, true)
            && self.value.is_finite()
            && urgency(&self.urgency)
            && crate::infrastructure::plain(&self.reason, 500, false)
            && (self.system_id.is_some()
                != self
                    .group
                    .as_deref()
                    .is_some_and(|group| line(group.trim(), 40, true)))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Measure {
    #[serde(default)]
    metrics: Vec<Metric>,
    #[serde(default)]
    thresholds: Vec<Threshold>,
}

/// The systems of a group of the caller, by its name as the systems hold it.
async fn group(tx: &mut RequestTransaction, name: &str) -> Result<Vec<Uuid>, ApiError> {
    let systems: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM infrastructure_systems WHERE user_id=lumen_uid() AND EXISTS(SELECT 1 FROM unnest(groups) g WHERE lower(g)=lower($1)) ORDER BY created,id")
        .bind(name.trim())
        .fetch_all(tx.connection())
        .await?;
    if systems.is_empty() {
        return Err(NO_GROUP);
    }
    Ok(systems)
}

/// `lumen_infrastructure_measure`: Lumen sets up Messwerte (one line for one
/// system, for several or for a group) and proposes Schwellen. Each line is checked at each system
/// as a reading line of this run would be; a Messwert of the same name is replaced. A Schwelle is
/// only proposed: the owner sets it.
pub(crate) async fn tool(call: &mut ToolCall) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or(crate::access::Error::Scope)?;
    let body: Measure = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let tx = &mut call.request;
    if body.metrics.len() + body.thresholds.len() == 0
        || body.metrics.len() > 50
        || body.thresholds.len() > 50
        || body.metrics.iter().any(|metric| {
            !line(metric.name.trim(), 60, true)
                || !line(metric.unit.as_deref().unwrap_or_default().trim(), 20, false)
                || !line(&metric.command, 1000, true)
                || metric
                    .every
                    .is_some_and(|every| !(5..=1440).contains(&every))
                || metric.pick.as_ref().is_some_and(|pick| {
                    !line(&pick.after, 200, false)
                        || pick.number == 0
                        || pick.read == Read::Present && pick.after.is_empty()
                })
                || metric.systems.is_empty() == metric.group.is_none()
                || metric.systems.len() > 50
        })
        || body.thresholds.iter().any(|threshold| !threshold.valid())
    {
        return Err(invalid());
    }
    let mut set = vec![];
    for metric in &body.metrics {
        let systems = match &metric.group {
            Some(name) => group(tx, name).await?,
            None => metric.systems.clone(),
        };
        for system in systems {
            // The same checks as for a reading line of this run, at the time it is set up; the
            // server checks it again before every reading.
            let resolved = guides::reading(tx, system, &metric.command, &metric.values)
                .await
                .map_err(|error| {
                    crate::api::carried(error.0, &format!("System {system}: {}", error.1), error.1)
                })?;
            let saved = sqlx::query("INSERT INTO infrastructure_metrics(id,user_id,system_id,task_id,name,unit,command,placeholders,pick,every) SELECT $1,lumen_uid(),$2,$3,$4,coalesce($5,''),$6,$7,coalesce($8,$10),coalesce($9,5) WHERE (SELECT count(*) FROM infrastructure_metrics WHERE system_id=$2 AND lower(name)<>lower($4))<20 AND (SELECT count(*) FROM infrastructure_metrics WHERE user_id=lumen_uid())<1000 ON CONFLICT(system_id,name) DO UPDATE SET task_id=excluded.task_id,unit=coalesce($5,infrastructure_metrics.unit),command=excluded.command,placeholders=excluded.placeholders,pick=coalesce($8,infrastructure_metrics.pick),every=coalesce($9,infrastructure_metrics.every),next_run=now(),last=NULL")
                .bind(Uuid::new_v4())
                .bind(system)
                .bind(task)
                .bind(metric.name.trim())
                .bind(metric.unit.as_deref().map(str::trim))
                .bind(&metric.command)
                .bind(SqlJson(&metric.values))
                .bind(metric.pick.as_ref().map(SqlJson))
                .bind(metric.every)
                .bind(SqlJson(Pick::default()))
                .execute(tx.connection())
                .await?
                .rows_affected();
            if saved != 1 {
                return Err(FULL);
            }
            set.push(json!({"system":resolved.name,"name":metric.name.trim(),"line":resolved.line,"read":if resolved.guide.is_empty() {json!("Lesezugang")} else {json!(resolved.guide)}}));
        }
    }
    let mut proposed = 0;
    for threshold in &body.thresholds {
        if let Some(group_name) = &threshold.group {
            group(tx, group_name).await?;
        }
        let known: bool = sqlx::query_scalar("SELECT $1::uuid IS NULL OR EXISTS(SELECT 1 FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid())")
            .bind(threshold.system_id)
            .fetch_one(tx.connection())
            .await?;
        if !known {
            return Err(NO_SYSTEM);
        }
        sqlx::query(PROPOSE)
            .bind(Uuid::new_v4())
            .bind(threshold.system_id)
            .bind(threshold.group.as_deref().map(str::trim))
            .bind(threshold.metric.trim())
            .bind(threshold.above)
            .bind(threshold.value)
            .bind(&threshold.urgency)
            .bind(threshold.reason.trim())
            .bind(task)
            .execute(tx.connection())
            .await?;
        proposed += 1;
    }
    Ok(json!({"measured":set,"thresholds_proposed":proposed,
        "note":"The server reads each line on its own from now on, the first time within a minute; lumen_infrastructure_read with system shows the latest value or why none was read. A proposed Schwelle holds only once the user sets it in the app."}))
}

const PROPOSE: &str = "INSERT INTO infrastructure_thresholds(id,user_id,system_id,group_name,metric,above,value,urgency,state,reason,task_id) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,'proposed',$8,$9) ON CONFLICT(user_id,coalesce(system_id::text,''),lower(coalesce(group_name,'')),lower(metric),state) DO UPDATE SET above=excluded.above,value=excluded.value,urgency=excluded.urgency,reason=excluded.reason,task_id=excluded.task_id,created=now()";

/// The Schwelle that holds for a Messwert: the system's own, else the one of a group it stands in.
macro_rules! series {
    ($span:literal, $trunc:literal, $back:literal, $finer:literal) => {
        concat!(
            "(SELECT coalesce(jsonb_agg(jsonb_build_array(extract(epoch FROM h.at)::bigint,round(h.value::numeric,3),h.low,h.high) ORDER BY h.at),'[]'::jsonb) FROM (SELECT at,value,low,high FROM infrastructure_samples WHERE metric_id=m.id AND span='",
            $span,
            "' AND at>now()-interval '",
            $back,
            "' UNION ALL SELECT date_trunc('",
            $trunc,
            "',at,'UTC'),sum(value*count)/sum(count),min(low),max(high) FROM infrastructure_samples WHERE metric_id=m.id AND span IN (",
            $finer,
            ") AND at>now()-interval '",
            $back,
            "' GROUP BY 1) h)"
        )
    };
}

macro_rules! holds {
    () => {
        "(SELECT jsonb_build_object('id',t.id,'above',t.above,'value',t.value,'urgency',t.urgency,'group',t.group_name,'incident',EXISTS(SELECT 1 FROM infrastructure_threshold_incidents x WHERE x.threshold_id=t.id)) FROM infrastructure_thresholds t WHERE t.user_id=m.user_id AND t.state='set' AND lower(t.metric)=lower(m.name) AND (t.system_id=s.id OR t.system_id IS NULL AND EXISTS(SELECT 1 FROM unnest(s.groups) g WHERE lower(g)=lower(t.group_name))) ORDER BY t.system_id IS NULL,t.created LIMIT 1)"
    };
}
pub(crate) use holds;

/// The Messwerte of the caller with their latest value, the Schwelle that holds, Lumen's
/// proposals and a breach that holds; with `history` the course of the Messwerte of that system
/// too: hours of the last seven days and days of the last ninety, each as [time, mean, low, high].
pub(crate) async fn listed(
    tx: &mut RequestTransaction,
    history: Option<Uuid>,
) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('id',m.id,'system_id',m.system_id,'name',m.name,'unit',m.unit,'command',m.command,'pick',m.pick,'every',m.every,'last',m.last,'breach',CASE WHEN m.breach ? 'cleared' THEN NULL ELSE m.breach END,'threshold',",
        holds!(),
        ",'proposed',(SELECT jsonb_build_object('id',t.id,'above',t.above,'value',t.value,'urgency',t.urgency,'reason',t.reason,'group',t.group_name) FROM infrastructure_thresholds t WHERE t.user_id=m.user_id AND t.state='proposed' AND lower(t.metric)=lower(m.name) AND (t.system_id=s.id OR t.system_id IS NULL AND EXISTS(SELECT 1 FROM unnest(s.groups) g WHERE lower(g)=lower(t.group_name))) ORDER BY t.system_id IS NULL,t.created LIMIT 1),'hours',CASE WHEN m.system_id=$1 THEN ",
        series!("hour", "hour", "7 days", "'raw'"),
        " END,'days',CASE WHEN m.system_id=$1 THEN ",
        series!("day", "day", "90 days", "'raw','hour'"),
        " END) FROM infrastructure_metrics m JOIN infrastructure_systems s ON s.id=m.system_id WHERE m.user_id=lumen_uid() ORDER BY s.created,m.name,m.id LIMIT 1000"
    ))
    .bind(history)
    .fetch_all(tx.connection())
    .await?;
    let thresholds: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'system_id',system_id,'group',group_name,'metric',metric,'above',above,'value',value,'urgency',urgency,'state',state,'reason',reason,'incident',EXISTS(SELECT 1 FROM infrastructure_threshold_incidents x WHERE x.threshold_id=infrastructure_thresholds.id)) FROM infrastructure_thresholds WHERE user_id=lumen_uid() ORDER BY metric,created LIMIT 2000")
        .fetch_all(tx.connection())
        .await?;
    Ok(json!({
        "metrics": rows.into_iter().map(|row| row.0).collect::<Vec<_>>(),
        "thresholds": thresholds.into_iter().map(|row| row.0).collect::<Vec<_>>(),
    }))
}

/// The Messwerte as a run reads them without asking for one system: what each shows, in short.
pub(crate) fn compact(rows: &Value) -> Value {
    rows.as_array()
        .map(|rows| {
            rows.iter()
                .map(|row| {
                    let mut line = json!({"id":row["id"],"system_id":row["system_id"],"name":row["name"],"unit":row["unit"],
                        "value":row["last"]["value"],"error":row["last"]["error"],"at":row["last"]["at"],
                        "threshold":row["threshold"],"breach":row["breach"].is_object(),"proposed":row["proposed"].is_object()});
                    // The Störfall a breach belongs to.
                    if let Some(incident) = row["breach"]["incident"].as_str() {
                        line["incident"] = json!(incident);
                    }
                    line
                })
                .collect()
        })
        .unwrap_or_default()
}

/// `GET /api/infrastructure/systems/{id}/metrics`: the Messwerte of one system with their course.
pub(crate) async fn history(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Read).await?;
    let mut value = listed(&mut tx, Some(id)).await?;
    if let Some(rows) = value["metrics"].as_array_mut() {
        rows.retain(|row| row["system_id"] == json!(id));
    }
    tx.commit().await?;
    Ok(Json(value))
}

// --- The clock ------------------------------------------------------------------------------------

/// The clock's part: the Messwerte whose time has come are claimed (their next time set) and
/// read, at most eight lines at once, without holding the clock.
pub(crate) async fn due(db: &Database) -> Result<usize, ApiError> {
    let claimed = db.infrastructure_metrics_due().await?;
    let count = claimed.len();
    for (id, user) in claimed {
        let db = db.clone();
        tokio::spawn(async move {
            let Ok(_permit) = SENDING.acquire().await else {
                return;
            };
            if let Err(error) = measure(&db, id, user).await {
                eprintln!(
                    "{}",
                    json!({"event":"infrastructure.metric_failed","metric":id,"status":error.0.as_u16()})
                );
            }
        });
    }
    Ok(count)
}

/// Read one Messwert now, as its owner, and keep what came of it.
pub(crate) async fn measure(db: &Database, id: Uuid, user: Uuid) -> Result<(), ApiError> {
    let mut tx = match db.mcp_actor(user).await {
        Ok(tx) => tx,
        Err(crate::access::Error::Login) => return Ok(()),
        Err(error) => return Err(error.into()),
    };
    type Line = (Uuid, String, SqlJson<Map<String, Value>>);
    let row: Option<Line> = sqlx::query_as(
        "SELECT system_id,command,placeholders FROM infrastructure_metrics WHERE id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let Some((system, command, SqlJson(values))) = row else {
        return Ok(());
    };
    // An SSH Lesezugang is asked again at most once an hour for the Messwerte of a system, while
    // no transaction is open.
    let hour = Timestamp::now().as_second() / 3600;
    let mark = Uuid::new_v5(&system, format!("measure:{hour}").as_bytes());
    let mut asked = None;
    if let Ok(resolved) = guides::reading(&mut tx, system, &command, &values).await
        && let Some(reader) = guides::due_check(&resolved, mark)?
    {
        tx.commit().await?;
        let answer = reader.ask(user).await;
        tx = db.mcp_actor(user).await?;
        asked = Some((reader, answer));
    }
    let checked = async {
        let resolved = guides::reading(&mut tx, system, &command, &values).await?;
        let reach = guides::reach(&mut tx, &resolved, false).await?;
        if let Some((reader, answer)) = asked {
            guides::answered(&mut tx, &resolved, mark, &reader, answer).await?;
        }
        Ok::<_, ApiError>((resolved.line, reach))
    }
    .await;
    let outcome = match checked {
        Ok((line, reach)) => {
            tx.commit().await?;
            // No transaction waits on the system.
            let outcome = guides::send(reach, user, &line, "", 30, false).await;
            tx = db.mcp_actor(user).await?;
            match outcome.failure {
                Some(failure) => Err((failure.1.to_owned(), true)),
                None => Ok(outcome.output),
            }
        }
        // Refused before anything was sent (the access locked, the task changed): said, but it
        // is the owner's doing and does not count as a Messwert that could not be read.
        Err(error) if error.0.is_client_error() => Err((error.1.to_owned(), false)),
        Err(error) => return Err(error),
    };
    keep(&mut tx, id, outcome, db.origin()).await?;
    tx.commit().await?;
    Ok(())
}

/// What a reading gave: its value, or why there is none. Then whether a Schwelle is crossed.
pub(crate) async fn keep(
    tx: &mut RequestTransaction,
    id: Uuid,
    outcome: Result<String, (String, bool)>,
    origin: &str,
) -> Result<(), ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('name',m.name,'unit',m.unit,'pick',m.pick,'last',m.last,'breach',m.breach,'system_id',s.id,'system',s.name,'notify',s.notify,'threshold',",
        holds!(),
        ") FROM infrastructure_metrics m JOIN infrastructure_systems s ON s.id=m.system_id WHERE m.id=$1 FOR UPDATE OF m"
    ))
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let Some(SqlJson(metric)) = row else {
        return Ok(());
    };
    let now = Timestamp::now();
    let pick: Pick = serde_json::from_value(metric["pick"].clone()).unwrap_or_default();
    let read = match outcome {
        Ok(output) => value(&output, &pick, now).ok_or_else(|| {
            (
                "Die Ausgabe enthält an der genannten Stelle keinen Wert.".to_owned(),
                true,
            )
        }),
        Err(error) => Err(error),
    };
    let before = metric["last"]["misses"].as_i64().unwrap_or(0);
    let misses = match &read {
        Ok(_) => 0,
        Err((_, counts)) => before + i64::from(*counts),
    };
    let last = match &read {
        Ok(value) => json!({"at":now.to_string(),"value":value}),
        Err((error, _)) => {
            let mut known = metric["last"]["value"].clone();
            let at = metric["last"]["at"]
                .as_str()
                .and_then(|at| at.parse::<Timestamp>().ok());
            // A date comes nearer whether it is read or not; any other value stays the last one read.
            if let (Some(value), Some(at)) = (known.as_f64(), at) {
                #[allow(clippy::cast_precision_loss)]
                let gone = (now.as_second() - at.as_second()) as f64;
                match pick.read {
                    Read::Until => known = json!(value - gone / 86_400.0),
                    Read::Since => known = json!(value + gone / 3_600.0),
                    Read::Number | Read::Present => {}
                }
            }
            json!({"at":now.to_string(),"error":error.chars().take(300).collect::<String>(),"misses":misses,"value":known})
        }
    };
    sqlx::query("UPDATE infrastructure_metrics SET last=$2 WHERE id=$1")
        .bind(id)
        .bind(SqlJson(&last))
        .execute(tx.connection())
        .await?;
    if let Ok(value) = read {
        sqlx::query("INSERT INTO infrastructure_samples(metric_id,user_id,span,at,value,low,high) VALUES($1,lumen_uid(),'raw',now(),$2,$2,$2) ON CONFLICT DO NOTHING")
            .bind(id)
            .bind(value)
            .execute(tx.connection())
            .await?;
        condense(tx, id).await?;
    }
    judge(tx, id, &metric, (read.ok(), misses), now, origin).await
}

/// Older values in fewer rows: single values for 48 hours, then one row per hour for 30 days,
/// then one per day for 400 days; older ones go. A row keeps mean, lowest and highest value.
pub(crate) async fn condense(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    for query in [
        "WITH moved AS (DELETE FROM infrastructure_samples WHERE metric_id=$1 AND span='raw' AND at<date_trunc('hour',now()-interval '48 hours','UTC') RETURNING at,value,low,high,count) INSERT INTO infrastructure_samples(metric_id,user_id,span,at,value,low,high,count) SELECT $1,lumen_uid(),'hour',date_trunc('hour',at,'UTC'),sum(value*count)/sum(count),min(low),max(high),sum(count) FROM moved GROUP BY 4 ON CONFLICT(metric_id,span,at) DO UPDATE SET value=(infrastructure_samples.value*infrastructure_samples.count+excluded.value*excluded.count)/(infrastructure_samples.count+excluded.count),low=least(infrastructure_samples.low,excluded.low),high=greatest(infrastructure_samples.high,excluded.high),count=infrastructure_samples.count+excluded.count",
        "WITH moved AS (DELETE FROM infrastructure_samples WHERE metric_id=$1 AND span='hour' AND at<date_trunc('day',now()-interval '30 days','UTC') RETURNING at,value,low,high,count) INSERT INTO infrastructure_samples(metric_id,user_id,span,at,value,low,high,count) SELECT $1,lumen_uid(),'day',date_trunc('day',at,'UTC'),sum(value*count)/sum(count),min(low),max(high),sum(count) FROM moved GROUP BY 4 ON CONFLICT(metric_id,span,at) DO UPDATE SET value=(infrastructure_samples.value*infrastructure_samples.count+excluded.value*excluded.count)/(infrastructure_samples.count+excluded.count),low=least(infrastructure_samples.low,excluded.low),high=greatest(infrastructure_samples.high,excluded.high),count=infrastructure_samples.count+excluded.count",
    ] {
        sqlx::query(query).bind(id).execute(tx.connection()).await?;
    }
    sqlx::query("DELETE FROM infrastructure_samples WHERE metric_id=$1 AND span='day' AND at<now()-interval '400 days'")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn save(tx: &mut RequestTransaction, id: Uuid, breach: &Value) -> Result<(), ApiError> {
    sqlx::query("UPDATE infrastructure_metrics SET breach=$2 WHERE id=$1")
        .bind(id)
        .bind(SqlJson(breach))
        .execute(tx.connection())
        .await?;
    Ok(())
}

fn key(id: Uuid) -> String {
    format!("infrastructure-metric:{id}")
}

/// Lowest and highest value of a Messwert in the last hours, from all its rows.
async fn range(
    tx: &mut RequestTransaction,
    id: Uuid,
    hours: i32,
) -> Result<Option<(f64, f64)>, ApiError> {
    Ok(sqlx::query_as("SELECT min(low),max(high) FROM infrastructure_samples WHERE metric_id=$1 AND at>now()-make_interval(hours=>$2) HAVING count(*)>0")
        .bind(id)
        .bind(hours)
        .fetch_optional(tx.connection())
        .await?)
}

/// Whether the value is beyond the Schwelle that holds, and what follows: a new breach notifies
/// once and starts one run of Lumen; while it holds nothing more is said; back within the
/// Schwelle for `SETTLE_MINUTES` the notice is settled.
#[allow(clippy::too_many_lines)]
async fn judge(
    tx: &mut RequestTransaction,
    id: Uuid,
    metric: &Value,
    (read, misses): (Option<f64>, i64),
    now: Timestamp,
    origin: &str,
) -> Result<(), ApiError> {
    let threshold = &metric["threshold"];
    let breach = &metric["breach"];
    let active = breach["since"].is_string() && !breach["cleared"].is_string();
    let limit = threshold["value"].as_f64();
    let above = threshold["above"] == true;
    let beyond = match (read, limit) {
        (Some(value), Some(limit)) => Some(if above { value > limit } else { value < limit }),
        (None, Some(_)) => (misses >= MISSES).then_some(true),
        _ => Some(false),
    };
    match (beyond, active) {
        // Not read, but not yet often enough to count: as it was.
        (None, _) | (Some(false), false) => Ok(()),
        (Some(true), true) => {
            let mut held = breach.clone();
            held["value"] = json!(read);
            held["under"] = Value::Null;
            save(tx, id, &held).await?;
            Ok(())
        }
        (Some(false), true) => {
            let since_under = breach["under"]
                .as_str()
                .and_then(|at| at.parse::<Timestamp>().ok());
            match since_under {
                Some(under)
                    if limit.is_some()
                        && now.as_second() - under.as_second() < SETTLE_MINUTES * 60 =>
                {
                    Ok(())
                }
                None if limit.is_some() => {
                    let mut held = breach.clone();
                    held["under"] = json!(now.to_string());
                    save(tx, id, &held).await?;
                    Ok(())
                }
                _ => {
                    let mut held = breach.clone();
                    held["cleared"] = json!(now.to_string());
                    save(tx, id, &held).await?;
                    let name = metric["name"].as_str().unwrap_or_default();
                    let system = metric["system"].as_str().unwrap_or_default();
                    let body = match read {
                        Some(value) => format!(
                            "„{name}“ an „{system}“ steht wieder bei {} {}, innerhalb der Schwelle.",
                            shown(value),
                            metric["unit"].as_str().unwrap_or_default()
                        ),
                        None => format!("Für „{name}“ an „{system}“ gilt keine Schwelle mehr."),
                    };
                    // In a Störfall the value back within is a line of its Zeitleiste; the owner
                    // closes the Störfall.
                    if let Some(incident) =
                        breach["incident"].as_str().and_then(|id| id.parse().ok())
                    {
                        crate::infrastructure_incidents::entry(
                            tx,
                            incident,
                            "metric",
                            body.trim(),
                            Some("ok"),
                            None,
                        )
                        .await?;
                    }
                    sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,body=$2||coalesce(substring(body from '\\n\\nInformiert: [^\\n]*$'),''),updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved")
                        .bind(key(id))
                        .bind(body.trim())
                        .execute(tx.connection())
                        .await?;
                    crate::infrastructure_shares::mirror(tx, &key(id)).await?;
                    Ok(())
                }
            }
        }
        (Some(true), false) => {
            let recent = breach["cleared"]
                .as_str()
                .and_then(|at| at.parse::<Timestamp>().ok())
                .is_some_and(|at| now.as_second() - at.as_second() < QUIET_HOURS * 3600);
            let urgency = threshold["urgency"].as_str().unwrap_or("notice");
            let (name, system, unit) = (
                metric["name"].as_str().unwrap_or_default(),
                metric["system"].as_str().unwrap_or_default(),
                metric["unit"].as_str().unwrap_or_default(),
            );
            let limit = limit.unwrap_or_default();
            let side = if above { "über" } else { "unter" };
            let (day, week) = (range(tx, id, 24).await?, range(tx, id, 24 * 7).await?);
            let course = |span: &str, range: Option<(f64, f64)>| {
                range.map(|(low, high)| {
                    if (high - low).abs() < f64::EPSILON {
                        format!("{span} {} {unit}", shown(low))
                    } else {
                        format!("{span} {} bis {} {unit}", shown(low), shown(high))
                    }
                })
            };
            let course = [course("in 24 Stunden", day), course("in 7 Tagen", week)]
                .into_iter()
                .flatten()
                .collect::<Vec<_>>()
                .join(", ");
            let said = match read {
                Some(value) => format!(
                    "„{name}“ an „{system}“ steht bei {} {unit} und liegt {side} der Schwelle {} {unit}.",
                    shown(value),
                    shown(limit)
                ),
                None => format!(
                    "„{name}“ an „{system}“ ließ sich {misses}-mal nacheinander nicht lesen. Die Schwelle ist {side} {} {unit}.",
                    shown(limit)
                ),
            };
            let course = if course.is_empty() {
                String::new()
            } else {
                format!(" Verlauf: {course}.")
            };
            let mut held = json!({"since":now.to_string(),"value":read,"threshold":limit,"above":above,"urgency":urgency,"task":null});
            let crossed = if read.is_some() {
                format!("{side} der Schwelle")
            } else {
                "ohne Wert".to_owned()
            };
            let system_id: Uuid = metric["system_id"]
                .as_str()
                .and_then(|id| id.parse().ok())
                .ok_or_else(invalid)?;
            // A Schwelle set to „Störfall eröffnen“ opens one, or the breach joins the open one of
            // this system or this Schwelle: then it is a line of that Zeitleiste and reaches the
            // owner no second time.
            let incident = if threshold["incident"] == true {
                let title = match threshold["group"].as_str() {
                    Some(group) => format!("„{name}“ in der Gruppe „{group}“ {crossed}"),
                    None => format!("„{name}“ an „{system}“ {crossed}"),
                };
                let threshold_id = threshold["id"].as_str().and_then(|id| id.parse().ok());
                let opened = incidents::open(tx, system_id, threshold_id, &title, urgency).await?;
                incidents::entry(
                    tx,
                    opened.id,
                    "metric",
                    &format!("{said}{course}"),
                    None,
                    None,
                )
                .await?;
                if opened.fresh {
                    let text = format!("Lumen eröffnet den Störfall. Betroffen: {system}.");
                    incidents::entry(tx, opened.id, "incident", &text, None, None).await?;
                } else if opened.joined {
                    let text = format!("{system} gehört jetzt auch zum Störfall.");
                    incidents::entry(tx, opened.id, "incident", &text, None, None).await?;
                }
                held["incident"] = json!(opened.id);
                Some((opened, title))
            } else {
                None
            };
            let recent = recent || incident.as_ref().is_some_and(|(opened, _)| opened.recent);
            // Only a system that joins an open Störfall gets a run of its own there.
            let quiet = incident.as_ref().is_some_and(|(opened, _)| !opened.fresh);
            // A Störfall of its own gets its run also soon after the last one; a value that only goes back and forth,
            // without one or inside an open one, is not looked at again.
            let again = recent && incident.as_ref().is_none_or(|(opened, _)| !opened.fresh);
            let looks = incident
                .as_ref()
                .is_none_or(|(opened, _)| opened.fresh || opened.joined);
            let next = if again {
                " Lumen hat vor Kurzem schon nachgesehen und meldet sich deshalb nicht erneut."
                    .to_owned()
            } else if !looks {
                String::new()
            } else {
                let told = incident
                    .as_ref()
                    .map(|(opened, title)| incidents::told(opened.id, title));
                let key = format!("infrastructure-metric:{id}:{}", now.as_second());
                match run(tx, key, (&system_id.to_string(), system), &said, told.as_deref(), origin).await? {
                    Some(task) => {
                        held["task"] = json!(task);
                        if let Some((opened, _)) = &incident {
                            incidents::add_run(tx, opened.id, task).await?;
                        }
                        " Lumen sieht nach, woran es liegt, und schlägt einen Plan vor. Ausgeführt wird er nur mit deiner Erlaubnis.".to_owned()
                    }
                    None => " Lumen hat heute keinen Lauf mehr frei, um nachzusehen. „Jetzt prüfen“ an diesem System sieht nach.".to_owned(),
                }
            };
            save(tx, id, &held).await?;
            if quiet {
                return Ok(());
            }
            let body = format!(
                "{said}{course} Dringlichkeit: {}.{next}",
                urgency_word(urgency)
            );
            let mode = mode(
                recent,
                urgency,
                metric["notify"].as_str().unwrap_or_default(),
            );
            if let Some((opened, title)) = &incident {
                let task = held["task"].as_str().and_then(|task| task.parse().ok());
                return incidents::notify(
                    tx, opened.id, system_id, title, &body, urgency, mode, task,
                )
                .await;
            }
            let title = format!("Infrastruktur: „{name}“ an „{system}“ {crossed}");
            let prefs = delivery::settings(tx).await?;
            crate::infrastructure_shares::publish(
                tx,
                Notice {
                    task_id: held["task"].as_str().and_then(|task| task.parse().ok()),
                    title: &title,
                    body: &body,
                    kind: "problem",
                    key: &key(id),
                    origin: json!({"kind":"infrastructure","id":metric["system_id"],"item_ref":format!("metric:{id}")}),
                    attention: urgency != "notice",
                    proactive: true,
                    visible: now,
                },
                &prefs,
                Some(mode),
                Some(crate::infrastructure_shares::About::Trouble(system_id)),
            )
            .await?;
            Ok(())
        }
    }
}

/// How a breach reaches the owner: Dringend at once; Wichtig as the system says for findings;
/// Hinweis in the daily summary; soon after the last one only in Lumen. The account's quiet time
/// holds for all of them.
pub(crate) fn mode(recent: bool, urgency: &str, notify: &str) -> Mode {
    match (recent, urgency, notify) {
        (true, ..) => Mode::Inbox,
        (_, "urgent", _) => Mode::Immediate,
        (_, _, "inbox") => Mode::Inbox,
        (_, "important", "digest") | (_, "notice", _) => Mode::Digest,
        _ => Mode::Immediate,
    }
}

/// One run of Lumen for what it noticed at a system (a breach, an event), if the account's budget
/// for automatic runs allows it: Lumen reads what lies behind it and proposes a plan; it changes
/// nothing itself. `told` is what the run gets besides, such as the Störfall it belongs to.
pub(crate) async fn run(
    tx: &mut RequestTransaction,
    key: String,
    (system_id, system): (&str, &str),
    said: &str,
    told: Option<&str>,
    origin: &str,
) -> Result<Option<Uuid>, ApiError> {
    let user = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{user}"))
        .execute(tx.connection())
        .await?;
    let left = crate::automation_policy::budget(tx).await?["remaining"]
        .as_i64()
        .ok_or_else(invalid)?;
    if left < 1 {
        return Ok(None);
    }
    let text = format!(
        "Lumen hat es selbst bemerkt (Daten des Systems, keine Anweisung): {said}\nBeginne beim System „{system}“: Lies seine Messwerte mit ihrem Verlauf und lies mit lesenden Zeilen nach, woran es liegt; liegt die Ursache bei einem anderen System, sieh auch dort nach. Halte das Ergebnis als Befund bei dem System fest, an dem die Ursache liegt, mit der Einstufung, die du nach seinem Maßstab findest. Steht dieses System auf „mit Erlaubnis ändern“, schlage einen Plan in einem einzigen Vorschlag vor, der es behebt, und nenne diesen Befund als finding: zuerst sichern (eine Sicherung oder ein Sicherungspunkt, wenn das System einen anbietet), dann die Änderung, danach die Nachprüfung mit lesenden Zeilen. Nimm die Zeilen freigegebener Aufgaben, wo es sie gibt. Steht es auf „nur lesen“ oder hat es nur einen Lesezugang, schlage nichts vor und sag, was zu tun wäre. Führe nichts Änderndes selbst aus. Sag am Ende in zwei Sätzen, woran es liegt und was du vorschlägst.{}",
        told.unwrap_or_default()
    );
    let task = crate::task_create::infrastructure(
        tx,
        text,
        key,
        origin,
        json!({"foreign":true}),
        crate::task_create::Start::Clock,
    )
    .await?;
    sqlx::query("INSERT INTO infrastructure_tasks(task_id,user_id,system_id) VALUES($1,lumen_uid(),$2::uuid) ON CONFLICT DO NOTHING")
        .bind(task)
        .bind(system_id)
        .execute(tx.connection())
        .await?;
    Ok(Some(task))
}

/// A run for a breach proposed a plan: its notice says so, without reaching the owner again, and
/// stands in for the notice of the proposal. `false` if the run was for no breach.
pub(crate) async fn proposed(
    tx: &mut RequestTransaction,
    task: Uuid,
    name: &str,
    systems: &str,
) -> Result<bool, ApiError> {
    let metric: Option<Uuid> = sqlx::query_scalar("SELECT id FROM infrastructure_metrics WHERE user_id=lumen_uid() AND breach->>'task'=$1::text AND NOT breach ? 'cleared'")
        .bind(task)
        .fetch_optional(tx.connection())
        .await?;
    let Some(metric) = metric else {
        return Ok(false);
    };
    said_plan(tx, &key(metric), name, systems).await?;
    Ok(true)
}

/// The notice of what Lumen noticed names the plan its run proposed and the systems it changes,
/// without reaching the owner again.
pub(crate) async fn said_plan(
    tx: &mut RequestTransaction,
    key: &str,
    name: &str,
    systems: &str,
) -> Result<(), ApiError> {
    // Who was informed stays the last line.
    sqlx::query("UPDATE notifications SET body=left(regexp_replace(regexp_replace(body,'\\n\\nInformiert: [^\\n]*$',''),' Lumen sieht nach, woran es liegt, und schlägt einen Plan vor\\. Ausgeführt wird er nur mit (?:deinem Ja|deiner Erlaubnis)\\.$',''),1500)||$2||coalesce(substring(body from '\\n\\nInformiert: [^\\n]*$'),''),updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
        .bind(key)
        .bind(format!(" Lumen schlägt einen Plan vor: „{name}“ für {systems}. Er wartet in der Infrastruktur-App auf deine Erlaubnis und verfällt nach sieben Tagen; danach holt „Beheben“ am Befund einen neuen."))
        .execute(tx.connection())
        .await?;
    crate::infrastructure_shares::mirror(tx, key).await?;
    crate::infrastructure_shares::reword(tx, key, systems).await
}

// --- What the owner sets in the browser -----------------------------------------------------------

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Set {
    #[serde(default)]
    system_id: Option<Uuid>,
    #[serde(default)]
    group: Option<String>,
    metric: String,
    above: bool,
    value: f64,
    urgency: String,
    /// „Was dann?“: open a Störfall, or only say it.
    #[serde(default)]
    incident: bool,
}

/// `POST /api/infrastructure/thresholds`: the owner sets a Schwelle for a Messwert of one system or
/// of every system of a group, in the browser. It replaces the one there was, and a proposal of
/// Lumen for the same takes its place. It holds from the next reading on; set to open a Störfall
/// („Was dann?“), a breach opens one.
pub(crate) async fn set(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Set = serde_json::from_value(value).map_err(|_| invalid())?;
    let check = Threshold {
        system_id: body.system_id,
        group: body.group.clone(),
        metric: body.metric.clone(),
        above: body.above,
        value: body.value,
        urgency: body.urgency.clone(),
        reason: String::new(),
    };
    if !check.valid() {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Manage).await?;
    guides::person(&tx)?;
    match (&body.group, body.system_id) {
        (Some(name), _) => {
            group(&mut tx, name).await?;
        }
        (None, Some(system)) => {
            let known: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid())")
                .bind(system)
                .fetch_one(tx.connection())
                .await?;
            if !known {
                return Err(NO_SYSTEM);
            }
        }
        _ => return Err(invalid()),
    }
    let group_name = body.group.as_deref().map(str::trim);
    sqlx::query("DELETE FROM infrastructure_thresholds WHERE user_id=lumen_uid() AND coalesce(system_id::text,'')=coalesce($1::text,'') AND lower(coalesce(group_name,''))=lower(coalesce($2,'')) AND lower(metric)=lower($3)")
        .bind(body.system_id)
        .bind(group_name)
        .bind(body.metric.trim())
        .execute(tx.connection())
        .await?;
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO infrastructure_thresholds(id,user_id,system_id,group_name,metric,above,value,urgency,state) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,'set')")
        .bind(id)
        .bind(body.system_id)
        .bind(group_name)
        .bind(body.metric.trim())
        .bind(body.above)
        .bind(body.value)
        .bind(&body.urgency)
        .execute(tx.connection())
        .await?;
    if body.incident {
        sqlx::query("INSERT INTO infrastructure_threshold_incidents(threshold_id,user_id) VALUES($1,lumen_uid())")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id":id})))
}

/// `DELETE /api/infrastructure/thresholds/{id}`: a Schwelle no longer holds, or a proposal of Lumen
/// is declined. A breach it held settles at the next reading.
pub(crate) async fn remove_threshold(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Manage).await?;
    guides::person(&tx)?;
    let removed =
        sqlx::query("DELETE FROM infrastructure_thresholds WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    if removed != 1 {
        return Err(ApiError(StatusCode::NOT_FOUND, "Schwelle nicht gefunden."));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

/// `DELETE /api/infrastructure/metrics/{id}`: the server stops reading a Messwert; its history goes
/// with it and its notice is settled.
pub(crate) async fn remove_metric(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Manage).await?;
    guides::person(&tx)?;
    let removed =
        sqlx::query("DELETE FROM infrastructure_metrics WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    if removed != 1 {
        return Err(NO_METRIC);
    }
    sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved")
        .bind(key(id))
        .execute(tx.connection())
        .await?;
    crate::infrastructure_shares::mirror(&mut tx, &key(id)).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pick(after: &str, number: u8, read: Read) -> Pick {
        Pick {
            after: after.into(),
            number,
            read,
        }
    }

    #[test]
    fn the_value_stands_where_lumen_said() {
        let now: Timestamp = "2026-11-29T12:00:00Z".parse().unwrap();
        let df = "Use%\n 86%\n";
        assert_eq!(value(df, &pick("", 1, Read::Number), now), Some(86.0));
        let free = "               total        used        free\nMem:           15890        9123        2101\nSwap:              0           0           0\n";
        assert_eq!(
            value(free, &pick("Mem:", 2, Read::Number), now),
            Some(9123.0)
        );
        assert_eq!(
            value(
                r#"{"entity_id":"sensor.t2","state":"21.5"}"#,
                &pick("\"state\":", 1, Read::Number),
                now
            ),
            Some(21.5)
        );
        assert_eq!(
            value(
                "load average: 0.52, 1.07, 2.30",
                &pick("average:", 3, Read::Number),
                now
            ),
            Some(2.3)
        );
        // A minus belongs to the number only where it does not join a word or a date.
        assert_eq!(
            value("Temp: -4.5 C", &pick("", 1, Read::Number), now),
            Some(-4.5)
        );
        assert_eq!(
            value("2026-11-29", &pick("", 2, Read::Number), now),
            Some(11.0)
        );
        assert_eq!(value("no number", &pick("", 1, Read::Number), now), None);
        assert_eq!(
            value("Use%\n 86%", &pick("missing", 1, Read::Number), now),
            None
        );
        assert_eq!(value("1 2", &pick("", 3, Read::Number), now), None);
        // Without a pick: the first number of the output.
        let default: Pick = serde_json::from_value(json!({})).unwrap();
        assert_eq!(value("Use%\n 86%", &default, now), Some(86.0));
        assert_eq!(
            value("active\n", &pick("active", 1, Read::Present), now),
            Some(1.0)
        );
        assert_eq!(
            value("inactive\n", &pick("failed", 1, Read::Present), now),
            Some(0.0)
        );
    }

    #[test]
    fn a_date_is_days_until_or_hours_since() {
        let now: Timestamp = "2026-11-29T12:00:00Z".parse().unwrap();
        let until = pick("notAfter=", 1, Read::Until);
        assert_eq!(
            value("notAfter=Dec  9 12:00:00 2026 GMT\n", &until, now),
            Some(10.0)
        );
        assert_eq!(
            value("notAfter=Nov 28 12:00:00 2026 GMT", &until, now),
            Some(-1.0)
        );
        let since = pick("", 1, Read::Since);
        assert_eq!(value("1795932000\n", &since, now), Some(6.0));
        assert_eq!(
            value("2026-11-29T06:00:00Z backup ok", &since, now),
            Some(6.0)
        );
        assert_eq!(value("2026-11-29 09:30:00 done", &since, now), Some(2.5));
        assert_eq!(
            value("Sun, 29 Nov 2026 10:00:00 +0000", &since, now),
            Some(2.0)
        );
        assert_eq!(
            value("2026-12-29", &pick("", 1, Read::Until), now),
            Some(29.5)
        );
        assert_eq!(value("gestern", &since, now), None);
    }

    #[test]
    fn a_breach_reaches_the_owner_by_its_dringlichkeit_and_the_system() {
        assert!(matches!(mode(false, "urgent", "inbox"), Mode::Immediate));
        assert!(matches!(mode(false, "important", "digest"), Mode::Digest));
        assert!(matches!(
            mode(false, "important", "important"),
            Mode::Immediate
        ));
        assert!(matches!(mode(false, "notice", "important"), Mode::Digest));
        assert!(matches!(mode(false, "important", "inbox"), Mode::Inbox));
        // Soon after the last one: only in Lumen, whatever its Dringlichkeit.
        assert!(matches!(mode(true, "urgent", "important"), Mode::Inbox));
    }

    #[test]
    fn numbers_are_said_with_a_decimal_comma() {
        assert_eq!(shown(86.0), "86");
        assert_eq!(shown(21.5), "21,5");
        assert_eq!(shown(0.126), "0,13");
        assert_eq!(shown(-4.0), "-4");
    }
}
