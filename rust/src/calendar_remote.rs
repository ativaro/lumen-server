//! Permission transactions end before provider I/O; an advisory guard serializes reads.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;
static IO: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);
pub(crate) async fn state(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Value, Value), ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('data_owner',lumen_data_key(a.data_owner)) FROM calendar_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Kalenderkonto nicht gefunden.",
        ))?
        .0;
    let cfg = crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?;
    if ["id", "user_id", "data_owner", "target_id", "path"]
        .iter()
        .any(|k| cfg[k] != row[k])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Zuordnung dieses Kalenderkontos ist ungültig.",
        ));
    }
    if let Some(provider) = row["provider"].as_str().filter(|v| !v.is_empty()) {
        if !matches!(provider, "google" | "microsoft")
            || cfg["provider"] != provider
            || cfg["subject"] != row["oauth_subject"]
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Kalender-Anbieteridentität stimmt nicht überein.",
            ));
        }
        return Ok((row, cfg, Value::Null));
    }
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let target:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM mail_targets t WHERE id=$1 AND protocol='caldav' AND NOT revoked FOR SHARE").bind(row["target_id"].as_str().and_then(|s|s.parse::<Uuid>().ok()).ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok((
        row,
        cfg,
        target
            .ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Kalenderziel ist nicht freigegeben.",
            ))?
            .0,
    ))
}
#[derive(Deserialize)]
pub(crate) struct Window {
    pub calendar: String,
    pub start: String,
    pub end: String,
}
pub(crate) async fn read(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    id: Uuid,
    window: Option<Window>,
) -> Result<Value, ApiError> {
    let window = window
        .map(|w| {
            let start = w
                .start
                .parse::<jiff::civil::Date>()
                .map_err(|_| invalid())?;
            let end = w.end.parse::<jiff::civil::Date>().map_err(|_| invalid())?;
            if start.year() < 1
                || end.year() < 1
                || !(1..=90).contains(
                    &start
                        .until((jiff::Unit::Day, end))
                        .map_err(|_| invalid())?
                        .get_days(),
                )
            {
                return Err(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Bitte einen Zeitraum von höchstens 90 Tagen wählen.",
                ));
            }
            Ok((w.calendar, start, end))
        })
        .transpose()?;
    let tx = principal.begin(db).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    let _slot = tokio::time::timeout(std::time::Duration::from_secs(5), IO.acquire())
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Kalender sind gerade ausgelastet.",
            )
        })?
        .map_err(|_| invalid())?;
    let mut current = principal.begin(db).await?;
    let (row, cfg, target) = state(&mut current, id).await?;
    let provider_token = if target.is_null() {
        Some(crate::calendar_oauth::access_token(&mut current, &row).await?)
    } else {
        None
    };
    current.commit().await?;
    let _guard = db
        .source_read_guard("calendar", actor)
        .await?
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Kalenderanfrage läuft bereits.",
        ))?;
    let value = tokio::time::timeout(std::time::Duration::from_secs(35), async {
        let result = if let Some(token) = provider_token {
            let client = crate::calendar_provider::Client::new(
                row["provider"].as_str().ok_or_else(invalid)?,
                token,
            )
            .await?;
            if let Some((calendar, start, end)) = window {
                client.events(&calendar, start, end).await?
            } else {
                client.collections().await?
            }
        } else {
            let client = crate::calendar_dav::Client::new(&target, &cfg).await?;
            let root = cfg["path"].as_str().ok_or_else(invalid)?;
            if let Some((calendar, start, end)) = window {
                client.events(root, &calendar, start, end).await?
            } else {
                client.collections(root).await?
            }
        };
        Ok::<Value, ApiError>(json!(result))
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender antwortet nicht rechtzeitig.",
        )
    })??;
    let mut tx = principal.begin(db).await?;
    let (current, _, current_target) = state(&mut tx, id).await?;
    if current["revision"] != row["revision"]
        || current["config_cipher"] != row["config_cipher"]
        || current_target != target
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto inzwischen geändert. Erneut laden.",
        ));
    }
    tx.commit().await?;
    Ok(value)
}
pub(crate) async fn calendars(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    read(
        &db,
        crate::mail_folders::Principal::Inbox(&headers),
        id,
        None,
    )
    .await
    .map(Json)
}
pub(crate) async fn events(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Query(window): Query<Window>,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    read(
        &db,
        crate::mail_folders::Principal::Inbox(&headers),
        id,
        Some(window),
    )
    .await
    .map(Json)
}
