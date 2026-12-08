//! One causal chain and rolling budget for all automatic admissions.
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
pub(crate) fn origin(
    parent: &[String],
    actor: Uuid,
    routine: Uuid,
) -> Result<Vec<String>, &'static str> {
    let fingerprint = crate::file_upload::python_digest(&format!("{actor}:{routine}"));
    let token = &fingerprint[..24];
    if parent.iter().any(|v| v == token) {
        return Err(LOOP);
    }
    if parent.len() >= 32 {
        return Err(CHAIN);
    }
    Ok(parent
        .iter()
        .cloned()
        .chain(std::iter::once(token.into()))
        .collect())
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
/// measurement or event of the Infrastructure app, an automation step of the background. A subtask counts as one run of
/// the root it was handed work by.
macro_rules! automatic {
    () => {
        "(r.routine_id IS NOT NULL AND r.kind='assistant' OR r.idempotency_key LIKE 'infrastructure-schedule:%' OR r.idempotency_key LIKE 'infrastructure-metric:%' OR r.idempotency_key LIKE 'infrastructure-event:%' OR r.idempotency_key LIKE 'block:%' AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.owner_id=r.actor_id AND NOT b.testing AND b.id=CASE WHEN split_part(r.idempotency_key,':',2) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN split_part(r.idempotency_key,':',2)::uuid END AND b.value->'event'->>'background'='true'))"
    };
}
/// Whether the budget counts this task: a run Lumen began by itself, or a subtask of one.
pub(crate) async fn counted(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(concat!(
        "SELECT EXISTS(SELECT 1 FROM tasks r WHERE r.id=lumen_root($1) AND NOT r.manual_run AND ",
        automatic!(),
        ")"
    ))
    .bind(task)
    .fetch_one(tx.connection())
    .await?)
}
/// The account's rolling budget: automatically started model runs in the last 24 hours against the
/// person's limit, and the subtasks they handed work to (each is a model run of its own). Manual runs, plain reminders
/// and model-free routine reports take no place.
pub(crate) async fn budget(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let max = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_MAX", 512)?;
    let default = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_BUDGET", 96)?;
    if !(1..=4096).contains(&max) || !(1..=4096).contains(&default) {
        return Err(ApiError(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "Das automatische Auftragsbudget ist ungültig konfiguriert.",
        ));
    }
    let user = tx.session.id;
    let preference: Option<(i32, i32)> = sqlx::query_as(
        "SELECT daily_limit,revision FROM automatic_model_preferences WHERE user_id=$1",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    let (limit, revision) = preference
        .map(|(l, r)| (i64::from(l), r))
        .unwrap_or((default, 0));
    let total = limit.min(max);
    let rows: Vec<String> = sqlx::query_scalar(concat!(
        "SELECT to_jsonb(t.created)#>>'{}' FROM tasks t JOIN tasks r ON r.id=lumen_root(t.id) WHERE t.actor_id=$1 AND t.created>now()-interval '24 hours' AND NOT r.manual_run AND ",
        automatic!(),
        " ORDER BY t.created DESC LIMIT $2"
    ))
    .bind(user)
    .bind(total)
    .fetch_all(tx.connection())
    .await?;
    let resumes = rows
        .get((total - 1) as usize)
        .map(|v| {
            let created = v.parse::<Timestamp>().map_err(|_| invalid())?;
            Ok::<_, ApiError>(crate::routine_clock::timestamp(
                created
                    .checked_add(SignedDuration::from_secs(86400))
                    .map_err(|_| invalid())?,
                jiff::tz::TimeZone::UTC,
            ))
        })
        .transpose()?;
    Ok(
        json!({"limit":total,"remaining":(total-rows.len() as i64).max(0),"resumes_at":resumes,"daily_limit":total,"max_limit":max,"revision":revision}),
    )
}
pub(crate) async fn admitted(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{actor}"))
        .execute(tx.connection())
        .await?;
    let budget = budget(tx).await?;
    if budget["remaining"].as_i64().ok_or_else(invalid)? > 0 {
        return Ok(true);
    }
    let resume = time(&budget, "resumes_at")?.ok_or_else(invalid)?;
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
