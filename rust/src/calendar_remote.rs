//! Permission transactions end before provider I/O; an advisory guard serializes reads.
use crate::{
    access::{Database, RequestTransaction},
    account_sign_in,
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;
/// How long one request waits for the account's turn behind another read or the background sync.
pub(crate) const TURN: std::time::Duration = std::time::Duration::from_secs(30);

pub(crate) async fn slot() -> Result<tokio::sync::SemaphorePermit<'static>, ApiError> {
    let busy = || {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Kalender sind gerade ausgelastet.",
        )
    };
    tokio::time::timeout(
        std::time::Duration::from_secs(5),
        crate::mail_folders::PROVIDER_IO.acquire(),
    )
    .await
    .map_err(|_| busy())?
    .map_err(|_| busy())
}
pub(crate) async fn state(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Value, Value), ApiError> {
    let row = crate::calendar_accounts::owned(tx, id).await?;
    let cfg = crate::calendar_accounts::credentials(&row)?;
    let target = if row["provider"].as_str().is_some_and(|p| !p.is_empty()) {
        Value::Null
    } else {
        crate::calendar_accounts::target(
            tx,
            row["target_id"]
                .as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
        )
        .await?
    };
    Ok((row, cfg, target))
}
#[derive(Deserialize)]
pub struct Window {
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
    crate::held::network();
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
    use crate::mail_folders::Principal;
    // As for mail: one request per person and per account at a time, everybody waits their turn behind the background
    // sync, and the sync holds the account's place itself and reads within its own bound.
    let sync = matches!(principal, Principal::Sync(_));
    let wait = match principal {
        _ if sync => std::time::Duration::ZERO,
        crate::mail_folders::Principal::Held(_) => std::time::Duration::from_secs(5),
        _ => TURN,
    };
    let until = tokio::time::Instant::now() + wait;
    let (_slot, _guard, row, cfg, target, provider_token) = loop {
        // Only a caller that keeps a transaction open counts against the pool's places.
        let slot = if matches!(principal, crate::mail_folders::Principal::Held(_)) {
            Some(slot().await?)
        } else {
            None
        };
        let mut current = principal.begin(db).await?;
        let (mut row, mut cfg, mut target) = state(&mut current, id).await?;
        if account_sign_in::moved(&row) {
            return Err(account_sign_in::MOVED);
        }
        // An account over a connection has no token of its own.
        let token = target.is_null() && crate::calendar_google::service(&row).is_none();
        if token {
            // Renewed with no transaction open.
            let owner = crate::mail_folders::Principal::Actor(current.session.id);
            current.commit().await?;
            crate::mail_oauth::renew(db, owner, crate::mail_oauth::Store::Calendar, id).await?;
            current = principal.begin(db).await?;
            (row, cfg, target) = state(&mut current, id).await?;
        }
        let provider_token = if token {
            Some(crate::calendar_oauth::access_token(&mut current, &row).await?)
        } else {
            None
        };
        current.commit().await?;
        if sync {
            break (slot, None, row, cfg, target, provider_token);
        }
        if let Some(guard) = db.source_read_guard("calendar", id).await? {
            break (slot, Some(guard), row, cfg, target, provider_token);
        }
        if tokio::time::Instant::now() >= until {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Eine Kalenderanfrage läuft bereits.",
            ));
        }
        drop(slot);
        tokio::time::sleep(std::time::Duration::from_millis(200)).await;
    };
    let service = crate::calendar_google::service(&row);
    let owner = crate::drive_edit::id(&row, "user_id")?.ok_or_else(invalid)?;
    let value = tokio::time::timeout(std::time::Duration::from_secs(35), async {
        let result = if let Some(service) = service {
            let mut client = crate::calendar_google::Client::new(db, owner, service).await?;
            if let Some((calendar, start, end)) = window {
                client.events(&calendar, start, end).await?
            } else {
                client.collections().await?
            }
        } else if let Some(token) = provider_token {
            let client = crate::calendar_provider::Client::new(token).await?;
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
    })?;
    let value = match value {
        Ok(value) => value,
        // A password the calendar server turned down, or a connection whose sign-in the provider ended.
        Err(error)
            if account_sign_in::is_ended(&error) && (!target.is_null() || service.is_some()) =>
        {
            let tried = row["config_cipher"].as_str().ok_or_else(invalid)?;
            account_sign_in::ended(db, owner, crate::mail_oauth::Store::Calendar, id, tried).await;
            return Err(error);
        }
        Err(error) => return Err(error),
    };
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
    account_sign_in::clear(&mut tx, crate::mail_oauth::Store::Calendar, id).await?;
    tx.commit().await?;
    Ok(value)
}
pub async fn calendars(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    read(
        &db,
        crate::mail_folders::Principal::Inbox(&headers),
        id,
        None,
    )
    .await
    .map(Json)
}
pub async fn events(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(window): Query<Window>,
) -> Result<Json<Value>, ApiError> {
    read(
        &db,
        crate::mail_folders::Principal::Inbox(&headers),
        id,
        Some(window),
    )
    .await
    .map(Json)
}
