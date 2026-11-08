//! Routine controls share account budget locks with all automatic task producers.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    crate::api::reject_retired_scope(uri)?;
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}
fn public(mut value: Value) -> Value {
    for key in ["created", "updated", "next_run", "next_review_at", "due"] {
        if let Some(time) = value[key].as_str().and_then(|v| v.parse().ok()) {
            value[key] = json!(crate::calendar_recurrence::iso(time, jiff::tz::Offset::UTC));
        }
    }
    if let Some(object) = value.as_object_mut() {
        for key in ["data_owner", "owner_user_id", "owner_project_id"] {
            object.remove(key);
        }
    }
    value
}
pub(crate) async fn list_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('can_write',lumen_data_role(r.data_owner) IN ('manager','editor'),'code_entry_id',(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=r.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1)) FROM routines r WHERE project_item_id IS NULL AND NOT watch_project ORDER BY created,id")
        .fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let result = list_value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(result))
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
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state',state,'error',error,'created',created,'artifact_id',artifact_id) FROM tasks WHERE routine_id=$1 ORDER BY created DESC,id DESC LIMIT 30")
        .bind(id).fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
}
pub(crate) async fn history(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let result = history_value(&mut tx, id, None).await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn findings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let value = findings_value(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}
async fn findings_value(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('key',key,'title',title,'detail',detail,'due',due,'updated',updated) FROM routine_findings WHERE routine_id=$1 AND active AND NOT EXISTS(SELECT 1 FROM routines WHERE id=routine_id AND watch_project) ORDER BY due NULLS LAST,key")
        .bind(id).fetch_all(tx.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
}
pub(crate) async fn tool(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    if call.name == "lumen_server_routines" {
        crate::code_source::fields(&call.arguments, &[])?;
        return list_value(&mut call.request).await;
    }
    let owners = call.file_owners().await?;
    if call.name == "lumen_routines_list" {
        crate::code_source::fields(&call.arguments, &[])?;
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'kind',kind,'trigger',trigger,'enabled',enabled,'next_run',next_run,'revision',revision) FROM routines WHERE ($1::text[] IS NULL OR data_owner::text=ANY($1)) ORDER BY created,id LIMIT 100")
            .bind(owners).fetch_all(call.request.connection()).await?;
        return Ok(json!(
            rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
        ));
    }
    crate::code_source::fields(&call.arguments, &["id"])?;
    let id = call.arguments["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if call.name == "lumen_server_routine_history" {
        let allowed: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND project_item_id IS NULL AND NOT watch_project)")
            .bind(id).fetch_one(call.request.connection()).await?;
        if !allowed {
            return Err(ApiError(StatusCode::NOT_FOUND, "Routine nicht gefunden."));
        }
        let runs = history_value(&mut call.request, id, None).await?;
        let findings = findings_value(&mut call.request, id).await?;
        return Ok(json!({"runs": runs, "findings": findings}));
    }
    history_value(&mut call.request, id, owners).await
}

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
