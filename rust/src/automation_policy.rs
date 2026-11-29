//! One causal chain and rolling budget for all automatic observation admissions.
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
pub(crate) const REVIEW_LOOP: &str = "Mehrere kurzfristige Wiedervorlagen ohne Fortschritt. Dieses Thema wurde pausiert. Prüfe den Auftrag und aktiviere es bei Bedarf erneut.";
pub(crate) const BURST: &str = "Mehrere automatische Starts in kurzer Zeit. Weitere Änderungen werden nach einer kurzen Pause geprüft.";

/// Lumen's own initiative – Mitdenken, the Wachdienst and the wake of a Vorhaben – starts no new
/// run in the person's one quiet time and catches up at its end. What the person planned
/// (schedules, intervals, changes, events, project schedules) runs at its time; only its notice
/// waits. `Some(end)` while such a routine has to wait.
pub(crate) async fn quiet(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<Option<Timestamp>, ApiError> {
    if !own(row) {
        return Ok(None);
    }
    crate::notification_delivery::after_quiet(tx, now).await
}

/// Whether a routine is Lumen's own initiative rather than something the person planned.
pub(crate) fn own(row: &Value) -> bool {
    row["watch_project"] == true
        || row["template"] == crate::day_watch::TEMPLATE
        || row["template"] == crate::initiatives::TEMPLATE
}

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
    sqlx::query("UPDATE routines SET enabled=false,revision=revision+1,next_review_at=NULL,project_error=$3 WHERE id=$1 AND enabled AND revision=$2")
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
    let until = quiet(tx, row, until).await?.unwrap_or(until);
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz,project_error=$3 WHERE id=$1")
        .bind(id(row, "id")?)
        .bind(until.to_string())
        .bind(BURST)
        .execute(tx.connection())
        .await?;
    Ok(true)
}
pub(crate) async fn admitted(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<bool, ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{actor}"))
        .execute(tx.connection())
        .await?;
    let mut budget = crate::project_watch::budget(tx).await?;
    let review = time(row, "next_review_at")?;
    if review.is_some_and(|v| v <= now) {
        budget["remaining"] = budget["priority_remaining"].clone();
        budget["resumes_at"] = budget["priority_resumes_at"].clone();
    }
    if budget["remaining"].as_i64().ok_or_else(invalid)? > 0 {
        return Ok(true);
    }
    let mut resume = time(&budget, "resumes_at")?.ok_or_else(invalid)?;
    if let Some(review) = review.filter(|v| *v > now) {
        resume = resume.min(review);
    }
    let resume = quiet(tx, row, resume).await?.unwrap_or(resume);
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
        .bind(id(row, "id")?)
        .bind(resume.to_string())
        .execute(tx.connection())
        .await?;
    Ok(false)
}
pub(crate) async fn repeated_review(
    tx: &mut RequestTransaction,
    row: &Value,
    snapshot: &Value,
    now: Timestamp,
) -> Result<bool, ApiError> {
    let rows: Vec<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('state',state,'review',watch_review_at,'snapshot',watch_snapshot,'progress',engine_trace->>'watch_progress') FROM tasks WHERE routine_id=$1 AND routine_revision=$2 AND created>$3::text::timestamptz ORDER BY created DESC,id DESC LIMIT 6")
        .bind(id(row,"id")?).bind(row["revision"].as_i64().ok_or_else(invalid)?).bind((now-SignedDuration::from_secs(900)).to_string()).fetch_all(tx.connection()).await?;
    let values = rows
        .iter()
        .map(|r| &r.0)
        .take_while(|r| {
            r["state"] == "completed"
                && !r["review"].is_null()
                && r["snapshot"] == *snapshot
                && r["progress"].as_str().is_some_and(|v| !v.is_empty())
        })
        .map(|r| r["progress"].clone())
        .collect::<Vec<_>>();
    Ok(
        (values.len() >= 3 && values[..3].iter().all(|v| *v == values[0]))
            || (values.len() == 6 && values.iter().enumerate().all(|(i, v)| *v == values[i % 2])),
    )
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
