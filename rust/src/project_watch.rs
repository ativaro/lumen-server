use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use jiff::Timestamp;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn point(value: &Value) -> Result<Option<Timestamp>, ApiError> {
    value
        .as_str()
        .map(|v| v.parse().map_err(|_| invalid()))
        .transpose()
}
fn timestamp(time: Timestamp, zone: jiff::tz::TimeZone) -> String {
    let value = time.to_zoned(zone);
    let civil = value.datetime().to_string();
    let civil = if let Some((whole, fraction)) = civil.split_once('.') {
        format!("{whole}.{:0<6}", &fraction[..fraction.len().min(6)])
    } else {
        civil
    };
    let offset = value.offset().seconds();
    let seconds = offset.unsigned_abs();
    let mut result = format!(
        "{civil}{}{:02}:{:02}",
        if offset < 0 { '-' } else { '+' },
        seconds / 3600,
        seconds / 60 % 60
    );
    if !seconds.is_multiple_of(60) {
        result.push_str(&format!(":{:02}", seconds % 60));
    }
    result
}
fn utc(time: Timestamp) -> String {
    timestamp(time, jiff::tz::TimeZone::UTC)
}
async fn budget(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let max = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_MAX", 512)?;
    let default = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_BUDGET", 96)?;
    if !(1..=4096).contains(&max) || !(1..=4096).contains(&default) {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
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
    let reserve = 8.min(total / 8);
    let regular = total - reserve;
    let rows:Vec<String>=sqlx::query_scalar("SELECT to_jsonb(t.created)#>>'{}' FROM tasks t WHERE t.actor_id=$1 AND t.created>now()-interval '24 hours' AND NOT t.manual_run AND (t.routine_id IS NOT NULL AND t.kind='assistant' OR t.idempotency_key LIKE 'block:%' AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.owner_id=t.actor_id AND NOT b.testing AND b.id=CASE WHEN split_part(t.idempotency_key,':',2) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN split_part(t.idempotency_key,':',2)::uuid END AND b.value->'event'->>'background'='true')) ORDER BY t.created DESC LIMIT $2").bind(user).bind(total).fetch_all(tx.connection()).await?;
    let resume = |count: i64| -> Result<Option<String>, ApiError> {
        rows.get((count - 1) as usize)
            .map(|v| {
                let created = v.parse::<Timestamp>().map_err(|_| invalid())?;
                Ok(utc(created
                    .checked_add(jiff::SignedDuration::from_secs(86400))
                    .map_err(|_| invalid())?))
            })
            .transpose()
    };
    Ok(
        json!({"limit":regular,"remaining":(regular-rows.len() as i64).max(0),"resumes_at":resume(regular)?,"daily_limit":total,"max_limit":max,"reserve":reserve,"priority_remaining":(total-rows.len() as i64).max(0),"priority_resumes_at":resume(total)?,"revision":revision}),
    )
}

pub(crate) async fn configuration(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    project_collections::current(&mut tx, project).await?;
    let result = configuration_value(&mut tx, project).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn configuration_value(
    tx: &mut RequestTransaction,
    project: Uuid,
) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)-'data_owner'-'owner_user_id'-'owner_project_id' FROM routines r WHERE project_id=$1 AND watch_project AND user_id=lumen_uid()").bind(project).fetch_optional(tx.connection()).await?;
    let mut latest = Value::Null;
    let routine = if let Some(mut row) = row {
        let id = row.0["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let value:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state',state,'error',error,'created',created) FROM tasks WHERE routine_id=$1 ORDER BY created DESC LIMIT 1").bind(id).fetch_optional(tx.connection()).await?;
        latest = value.map(crate::drive::public_row).unwrap_or(Value::Null);
        let mut budget = budget(tx).await?;
        if point(&row.0["next_review_at"])?.is_some_and(|v| v <= Timestamp::now()) {
            budget["limit"] = budget["daily_limit"].clone();
            budget["remaining"] = budget["priority_remaining"].clone();
            budget["resumes_at"] = budget["priority_resumes_at"].clone();
        }
        let mut effective = Value::Null;
        if row.0["enabled"] == true
            && let Some(mut review) = point(&row.0["next_review_at"])?
        {
            if let Some(resume) = point(&budget["priority_resumes_at"])? {
                review = review.max(resume);
            }
            let zone = row.0["timezone"].as_str().ok_or_else(invalid)?;
            let ready = crate::notification_delivery::quiet(
                zone,
                row.0["quiet_start"].as_i64().ok_or_else(invalid)? as i8,
                row.0["quiet_end"].as_i64().ok_or_else(invalid)? as i8,
                review,
            )?;
            effective = if ready == review {
                json!(utc(ready))
            } else {
                json!(timestamp(
                    ready,
                    jiff::tz::TimeZone::get(zone).map_err(|_| invalid())?
                ))
            };
        }
        row.0["budget"] = budget;
        row.0["effective_review_at"] = effective;
        crate::drive::public_row(row)
    } else {
        Value::Null
    };
    let root: Option<(String, i32)> =
        sqlx::query_as("SELECT goal,revision FROM project_items WHERE id=$1 AND project_id=$1")
            .bind(project)
            .fetch_optional(tx.connection())
            .await?;
    let (goal, revision) = root.unwrap_or((String::new(), 0));
    Ok(json!({"routine":routine,"latest":latest,"goal":goal,"project_revision":revision}))
}

#[cfg(test)]
mod tests {
    #[test]
    fn times_keep_python_microseconds_and_complete_offset() {
        let value = "2026-11-08T07:00:00.1234Z".parse().unwrap();
        assert_eq!(super::utc(value), "2026-11-08T07:00:00.123400+00:00");
        assert_eq!(
            super::timestamp(value, jiff::tz::TimeZone::get("Europe/Zurich").unwrap()),
            "2026-11-08T08:00:00.123400+01:00"
        );
    }
}
