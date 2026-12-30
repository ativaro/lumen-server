//! Inbox source selection reads only public account fields, never credentials.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::ApiError,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

pub async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    Ok(())
}
pub async fn account_values(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    lock(tx).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'address',address,'imap_target',imap_target,'smtp_target',smtp_target,'preferences',preferences,'revision',revision,'checked_at',checked_at,'connection_error',connection_error,'auth_provider',auth_provider,'service_id',service_id) FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created").fetch_all(tx.connection()).await?;
    let mut rows: Vec<Value> = rows.into_iter().map(crate::drive::public_row).collect();
    // An ended sign-in, and why the stored mail of that account is old, for whoever reads it. Only those carry these.
    for stale in crate::account_sign_in::stale(tx, None).await? {
        for row in &mut rows {
            if row["id"] == stale["account_id"] {
                row["sign_in_ended"] = true.into();
                row["last_error"] = stale["note"].clone();
            }
        }
    }
    Ok(rows)
}

#[derive(Default, Deserialize)]
pub struct TasksQuery {
    trash: Option<String>,
    #[serde(default)]
    pub(crate) offset: i64,
    status: Option<String>,
    #[serde(default)]
    search: String,
    on: Option<String>,
}

pub(crate) async fn task_values(
    tx: &mut RequestTransaction,
    query: TasksQuery,
) -> Result<Value, ApiError> {
    use crate::api::invalid;
    let status = query.status.as_deref().unwrap_or("all");
    if !(0..=500).contains(&query.offset)
        || query.search.chars().count() > 200
        || !matches!(status, "all" | "open" | "done" | "due" | "upcoming")
    {
        return Err(invalid());
    }
    let trash = match query.trash {
        Some(value) => crate::drive_edit::boolean(&json!({"trash":value}), "trash", None)?,
        None => false,
    };
    let today = match query.on {
        Some(value) => value.parse::<jiff::civil::Date>().map_err(|_| invalid())?,
        None => jiff::tz::TimeZone::try_system()
            .map_err(|_| {
                ApiError(
                    axum::http::StatusCode::SERVICE_UNAVAILABLE,
                    "Die Serverzeitzone ist nicht verfügbar.",
                )
            })?
            .to_datetime(jiff::Timestamp::now())
            .date(),
    };
    if today.year() < 1 {
        return Err(invalid());
    }
    let search = format!(
        "%{}%",
        query
            .search
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    lock(tx).await?;
    let mut rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'operation_id',operation_id,'title',title,'due',due,'done',done,'trashed',trashed,'state',state,'revision',revision,'source_id',source_id,'created',created,'updated',updated) FROM inbox_tasks WHERE trashed=$1 AND ($2='all' OR ($2='done' AND done) OR ($2='open' AND NOT done) OR ($2='due' AND NOT done AND due<=$3::text::date) OR ($2='upcoming' AND NOT done AND due<=$3::text::date+7)) AND ($4='' OR title ILIKE $5 ESCAPE '\\') ORDER BY done,due NULLS LAST,created DESC,id LIMIT 101 OFFSET $6")
        .bind(trash).bind(status).bind(today.to_string()).bind(&query.search).bind(search).bind(query.offset).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 100).then_some(query.offset + 100);
    rows.truncate(100);
    Ok(
        json!({"items":rows.into_iter().map(crate::drive::public_row).collect::<Vec<_>>(),"next":next}),
    )
}

pub async fn tasks(
    State(db): State<Database>,
    Query(query): Query<TasksQuery>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    let result = task_values(&mut tx, query).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub async fn accounts(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    let mut result = account_values(&mut tx).await?;
    crate::account_read::attach(&mut tx, crate::mail_oauth::Store::Mail, &mut result).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}
