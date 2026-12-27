//! One causal chain and rolling budget for all automatic admissions.
use crate::taskexec_engine::LIMITS;
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use jiff::{SignedDuration, Timestamp};
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

pub(crate) const LOOP: &str = "Automatische Rückkopplung erkannt. Dieser Ablauf wurde pausiert. Prüfe Auslöser und Aktionen, bevor du ihn erneut aktivierst.";
pub(crate) const CHAIN: &str =
    "Die Kette automatischer Auslöser ist zu lang. Dieser Ablauf wurde pausiert.";
pub(crate) const BURST: &str = "Mehrere automatische Starts in kurzer Zeit. Weitere Änderungen werden nach einer kurzen Pause geprüft.";

pub(crate) fn id(row: &Value, field: &str) -> Result<Uuid, ApiError> {
    row[field]
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)
}
pub(crate) fn time(row: &Value, field: &str) -> Result<Option<Timestamp>, ApiError> {
    row[field]
        .as_str()
        .map(|s| s.parse().map_err(|_| invalid()))
        .transpose()
}
/// What stands for one automation of one person in the chain of causes of an event.
pub(crate) fn token(actor: Uuid, routine: Uuid) -> String {
    let mut fingerprint = crate::file_upload::python_digest(&format!("{actor}:{routine}"));
    fingerprint.truncate(24);
    fingerprint
}
pub(crate) fn origin(
    parent: &[String],
    actor: Uuid,
    routine: Uuid,
) -> Result<Vec<String>, &'static str> {
    let token = token(actor, routine);
    if parent.contains(&token) {
        return Err(LOOP);
    }
    if parent.len() >= 32 {
        return Err(CHAIN);
    }
    Ok(parent.iter().cloned().chain([token]).collect())
}
pub(crate) async fn event_origin(
    tx: &mut RequestTransaction,
    event: i64,
) -> Result<Vec<String>, ApiError> {
    let value: Option<Json<Value>> =
        sqlx::query_scalar("SELECT payload->'automation_origin' FROM events WHERE id=$1")
            .bind(event)
            .fetch_optional(tx.connection())
            .await?
            .flatten();
    value
        .map(|v| serde_json::from_value(v.0).map_err(|_| invalid()))
        .transpose()
        .map(|v| v.unwrap_or_default())
}
pub(crate) async fn pause(
    tx: &mut RequestTransaction,
    row: &Value,
    reason: &str,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET enabled=false,revision=revision+1,project_error=$3 WHERE id=$1 AND enabled AND revision=$2")
        .bind(id(row,"id")?).bind(row["revision"].as_i64().ok_or_else(invalid)?).bind(reason).execute(tx.connection()).await?;
    Ok(())
}
pub(crate) async fn burst(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<bool, ApiError> {
    let created: Option<String> = sqlx::query_scalar("SELECT to_jsonb(created)#>>'{}' FROM tasks WHERE routine_id=$1 AND NOT manual_run AND created>$2::text::timestamptz ORDER BY created DESC OFFSET 5 LIMIT 1")
        .bind(id(row,"id")?).bind((now-SignedDuration::from_secs(300)).to_string()).fetch_optional(tx.connection()).await?;
    let Some(created) = created else {
        return Ok(false);
    };
    let until =
        created.parse::<Timestamp>().map_err(|_| invalid())? + SignedDuration::from_secs(300);
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz,project_error=$3 WHERE id=$1")
        .bind(id(row, "id")?)
        .bind(until.to_string())
        .bind(BURST)
        .execute(tx.connection())
        .await?;
    Ok(true)
}
/// What the budget counts, for the root `r` of a task (`lumen_root`): a run Lumen began by itself, a routine, a schedule,
/// measurement or event of the Infrastructure app, an automation step of the background. A subtask counts for the root it
/// was handed work by.
macro_rules! automatic {
    () => {
        "(r.routine_id IS NOT NULL AND r.kind='assistant' OR r.idempotency_key LIKE 'infrastructure-schedule:%' OR r.idempotency_key LIKE 'infrastructure-metric:%' OR r.idempotency_key LIKE 'infrastructure-event:%' OR r.idempotency_key LIKE 'block:%' AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.owner_id=r.actor_id AND NOT b.testing AND b.id=CASE WHEN split_part(r.idempotency_key,':',2) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN split_part(r.idempotency_key,':',2)::uuid END AND b.value->'event'->>'background'='true'))"
    };
}
/// A click costs no automatic budget. A tool starting a routine keeps the counted `:hand:` key
/// (`routine_jobs::by_hand`), even when its own chain was empty.
macro_rules! counts {
    () => {
        "(NOT r.manual_run OR r.idempotency_key LIKE r.routine_id::text||':hand:%')"
    };
}
/// Whether the budget counts this task: a run Lumen began by itself, or a subtask of one.
pub(crate) async fn counted(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(concat!(
        "SELECT EXISTS(SELECT 1 FROM tasks r WHERE r.id=lumen_root($1) AND ",
        counts!(),
        " AND ",
        automatic!(),
        ")"
    ))
    .bind(task)
    .fetch_one(tx.connection())
    .await?)
}
/// What an unfinished run holds back of the budget: the token limit of one run (`taskexec_engine::LIMITS`). It is settled to
/// what the run used when the run ends, so that runs begun at the same moment, before any of them has used anything, cannot
/// overdraw the budget together. The limit counts read-again text at a tenth and the budget in full, so a run may use more
/// than this and is then counted with all of it.
const RUN: i64 = LIMITS.tokens as i64;
/// What a counted run costs at least. A run that reported no counters, or ended at once, is not free: one step with tools
/// carries 20 000 to 50 000 tokens (`taskexec_engine::LIMITS`), so a loop of runs that fail at once still fills the budget.
pub(crate) const LEAST: i64 = 20_000;
/// The budget of a person who has not chosen one, and the most a person may choose: 96 and 512 runs of at most `RUN` each.
/// That is the ceiling of text the budget had when it counted 96 and 512 started runs, now counted in what is spent.
const DEFAULT: i64 = 96 * RUN;
const MAX: i64 = 512 * RUN;
/// The largest budget the settings table accepts (`automatic_model_preferences.daily_tokens`).
const LARGEST: i64 = 1_000_000_000_000;

/// Include recorded learning costs from older tasks in the same budget as current work.
macro_rules! spent {
    () => {
        "coalesce((t.engine_trace#>>'{spent,tokens}')::bigint,0)+coalesce((t.engine_trace#>>'{learning,spent,tokens}')::bigint,0)"
    };
}

/// One run the budget counts: when it began, what it used (never less than `LEAST`) and what it still holds back (an
/// unfinished run up to `RUN`, a finished one nothing).
struct Charge {
    created: Timestamp,
    used: i64,
    held: i64,
}

/// The counted runs of the person in the last 24 hours, newest first.
async fn charges(tx: &mut RequestTransaction, user: Uuid) -> Result<Vec<Charge>, ApiError> {
    let sql = concat!(
        "SELECT to_jsonb(t.created)#>>'{}',greatest(x.s,$2),CASE WHEN t.state=ANY($4) THEN 0 ELSE greatest($3-greatest(x.s,$2),0) END FROM tasks t JOIN tasks r ON r.id=lumen_root(t.id) CROSS JOIN LATERAL (SELECT ",
        spent!(),
        " AS s) x WHERE t.actor_id=$1 AND t.created>now()-interval '24 hours' AND ",
        counts!(),
        " AND ",
        automatic!(),
        " ORDER BY t.created DESC"
    );
    let rows: Vec<(String, i64, i64)> = sqlx::query_as(sql)
        .bind(user)
        .bind(LEAST)
        .bind(RUN)
        .bind(crate::wake::TERMINAL.to_vec())
        .fetch_all(tx.connection())
        .await?;
    rows.into_iter()
        .map(|(created, used, held)| {
            Ok(Charge {
                created: created.parse().map_err(|_| invalid())?,
                used,
                held,
            })
        })
        .collect()
}

/// When the budget has room again: the newest runs, added up, reach the limit at some run; once that one leaves the last
/// 24 hours, the newer ones alone are under it. `None` while the runs have not reached the limit.
fn frees(rows: &[Charge], limit: i64) -> Result<Option<Timestamp>, ApiError> {
    let mut sum = 0i64;
    for run in rows {
        sum = sum.saturating_add(run.used.saturating_add(run.held));
        if sum >= limit {
            return run
                .created
                .checked_add(SignedDuration::from_secs(86400))
                .map(Some)
                .map_err(|_| invalid());
        }
    }
    Ok(None)
}

/// The account's rolling budget: the tokens that the automatically started model runs of the last 24 hours used (and an
/// unfinished one still may use) against the person's limit. A subtask is a run of its own and counts by its own tokens.
/// Manual runs (but a routine run once by hand), plain reminders and model-free routine reports take nothing. A run starts only while `remaining` is above
/// zero; every producer of automatic runs asks this one place.
pub(crate) async fn budget(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let max = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_TOKENS_MAX", MAX)?;
    let default = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_TOKENS", DEFAULT)?;
    if !(1..=LARGEST).contains(&max) || !(1..=LARGEST).contains(&default) {
        return Err(ApiError(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "Das automatische Auftragsbudget ist ungültig konfiguriert.",
        ));
    }
    let user = tx.session.id;
    let preference: Option<(Option<i64>, i32)> = sqlx::query_as(
        "SELECT daily_tokens,revision FROM automatic_model_preferences WHERE user_id=$1",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    let (limit, revision) = preference
        .map(|(tokens, revision)| (tokens.unwrap_or(default), revision))
        .unwrap_or((default, 0));
    let total = limit.min(max);
    let rows = charges(tx, user).await?;
    let used: i64 = rows.iter().map(|run| run.used).sum();
    let held: i64 = rows.iter().map(|run| run.held).sum();
    let resumes =
        frees(&rows, total)?.map(|at| crate::routine_clock::timestamp(at, jiff::tz::TimeZone::UTC));
    Ok(
        json!({"limit":total,"used":used,"remaining":(total-used-held).max(0),"resumes_at":resumes,"max_limit":max,"revision":revision}),
    )
}
/// Whether the budget of automatic runs is used up; `Some` says when it has room again. Under the lock that every
/// producer of automatic runs takes.
pub(crate) async fn full(tx: &mut RequestTransaction) -> Result<Option<Timestamp>, ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{actor}"))
        .execute(tx.connection())
        .await?;
    let budget = budget(tx).await?;
    if budget["remaining"].as_i64().ok_or_else(invalid)? > 0 {
        return Ok(None);
    }
    time(&budget, "resumes_at")?.ok_or_else(invalid).map(Some)
}
/// A start of the clock or of an event: with no room in the budget the routine waits until there is.
pub(crate) async fn admitted(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let Some(resume) = full(tx).await? else {
        return Ok(true);
    };
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
        .bind(id(row, "id")?)
        .bind(resume.to_string())
        .execute(tx.connection())
        .await?;
    Ok(false)
}
pub(crate) async fn bind(
    tx: &mut RequestTransaction,
    task: Uuid,
    path: &[String],
) -> Result<(), ApiError> {
    sqlx::query("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}') || $2 WHERE id=$1")
        .bind(task)
        .bind(Json(json!({"automation_origin":path})))
        .execute(tx.connection())
        .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(hours: i64, used: i64, held: i64) -> Charge {
        Charge {
            created: Timestamp::UNIX_EPOCH + SignedDuration::from_hours(hours),
            used,
            held,
        }
    }

    /// `frees`, with an `ApiError` (which has no `Debug`) turned into a failure of the test.
    fn room(rows: &[Charge], limit: i64) -> Option<Timestamp> {
        frees(rows, limit).unwrap_or_else(|_| panic!("the day of a run is out of range"))
    }

    #[test]
    fn the_budget_has_room_again_when_the_run_that_fills_it_has_left_the_day() {
        // Newest first: 7, 4 and 1 million. The two newest reach 10 million, the oldest never matters: it leaves first.
        let rows = [
            run(9, 7_000_000, 0),
            run(5, 4_000_000, 0),
            run(1, 1_000_000, 0),
        ];
        let at = room(&rows, 10_000_000).unwrap();
        assert_eq!(at, rows[1].created + SignedDuration::from_secs(86400));
        // Exactly at the limit counts as full, one token below it does not.
        assert!(room(&rows[..1], 7_000_000).is_some());
        assert!(room(&rows[..1], 7_000_001).is_none());
        assert!(room(&[], 1).is_none());
        // What an unfinished run holds counts like what it used.
        assert!(room(&[run(1, 20_000, RUN - 20_000)], RUN).is_some());
    }

    #[test]
    fn the_default_and_the_most_are_the_old_count_in_runs_of_the_size_of_one_run() {
        assert_eq!((RUN, DEFAULT, MAX), (5_000_000, 480_000_000, 2_560_000_000));
        const { assert!(LEAST < RUN && MAX < LARGEST) };
    }
    #[test]
    fn a_causal_loop_and_a_long_chain_are_distinct() {
        let actor = Uuid::from_u128(1);
        let first = Uuid::from_u128(2);
        let second = Uuid::from_u128(3);
        let path = origin(&[], actor, first).unwrap();
        assert_eq!(path[0].len(), 24);
        let path = origin(&path, actor, second).unwrap();
        assert_eq!(origin(&path, actor, first), Err(LOOP));
        assert_eq!(origin(&vec!["other".into(); 32], actor, first), Err(CHAIN));
        assert!(origin(&path, Uuid::from_u128(4), first).is_ok());
    }
}
