//! Routine controls share account budget locks with all automatic task producers.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::Value;

pub(crate) async fn read_budget(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    let value = crate::project_watch::budget(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Budget {
    revision: i32,
    daily_limit: i32,
}

pub(crate) async fn change_budget(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Budget = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 || !(1..=4096).contains(&body.daily_limit) {
        return Err(invalid());
    }
    let mut tx = db.begin(&headers, &method, Scope::Area("tasks")).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let before = crate::project_watch::budget(&mut tx).await?;
    if i64::from(body.daily_limit) > before["max_limit"].as_i64().ok_or_else(invalid)? {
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
    sqlx::query("INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET daily_limit=excluded.daily_limit,revision=automatic_model_preferences.revision+1")
        .bind(body.daily_limit).execute(tx.connection()).await?;
    if i64::from(body.daily_limit) > before["daily_limit"].as_i64().ok_or_else(invalid)? {
        sqlx::query("UPDATE code_block_runs SET value=value-'model_wait_until',revision=revision+1,updated=now() WHERE id IN (SELECT id FROM code_block_runs WHERE owner_id=lumen_uid() AND value ? 'model_wait_until' FOR UPDATE SKIP LOCKED)")
            .execute(tx.connection()).await?;
        sqlx::query("UPDATE routines SET next_run=now() WHERE id IN (SELECT id FROM routines WHERE user_id=lumen_uid() AND enabled AND next_run IN ($1::text::timestamptz,$2::text::timestamptz) FOR UPDATE SKIP LOCKED)")
            .bind(before["resumes_at"].as_str()).bind(before["priority_resumes_at"].as_str())
            .execute(tx.connection()).await?;
    }
    let value = crate::project_watch::budget(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}
