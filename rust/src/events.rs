//! Durable account cursors; each batch rechecks the current session and RLS.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{
        IntoResponse, Response,
        sse::{Event, Sse},
    },
};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use std::{
    collections::{HashMap, VecDeque},
    convert::Infallible,
    time::{Duration, Instant},
};

async fn begin(db: &Database, headers: &HeaderMap) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, &Method::GET, Scope::Profile).await?;
    // Device channels have separate payload and scope contracts.
    if tx.session.device != Device::Browser {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}

fn cursor(raw: Option<&String>) -> Result<i64, ApiError> {
    crate::project_collections::integer(raw.map(String::as_str).unwrap_or("0"))
        .and_then(|n| (n >= 0).then_some(n).ok_or_else(invalid))
}

pub(crate) async fn keys(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    let mut keys: Vec<String> = sqlx::query_scalar("SELECT lumen_data_key(data_owner) FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)")
        .fetch_all(tx.connection()).await?;
    let projects: Vec<String> =
        sqlx::query_scalar("SELECT 'project:'||id::text FROM project_collections ORDER BY id")
            .fetch_all(tx.connection())
            .await?;
    keys.extend(projects);
    Ok(keys)
}

pub(crate) async fn account(
    tx: &mut RequestTransaction,
    kind: &str,
    payload: Value,
) -> Result<(), ApiError> {
    let owner = crate::file_upload::Owner(tx.session.id, None);
    crate::drive_edit::event(tx, &owner, kind, payload).await
}

pub(crate) async fn barrier(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    let keys = keys(tx).await?;
    for key in &keys {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    Ok(keys)
}

async fn rows(db: &Database, headers: &HeaderMap, after: i64) -> Result<Vec<Value>, ApiError> {
    let mut tx = begin(db, headers).await?;
    barrier(&mut tx).await?;
    let rows: Vec<SqlJson<Value>> =
        // subject and family are the generated lookup columns of migration 198, not event fields.
        sqlx::query_scalar("SELECT to_jsonb(e)-'subject'-'family' FROM events e WHERE id>$1 ORDER BY id LIMIT 200")
            .bind(after)
            .fetch_all(tx.connection())
            .await?;
    tx.commit().await?;
    Ok(rows
        .into_iter()
        .map(|r| crate::file_read::public(r.0))
        .collect())
}

pub(crate) async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Vec<Value>>, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    Ok(Json(
        rows(&db, &headers, cursor(params.get("after"))?).await?,
    ))
}

struct Stream {
    db: Database,
    headers: HeaderMap,
    cursor: i64,
    pending: VecDeque<Value>,
    checked: Instant,
    wait: bool,
    done: bool,
}

pub(crate) async fn stream(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut after = cursor(params.get("after"))?;
    let last = headers
        .get("Last-Event-ID")
        .map(|h| h.to_str().map(str::to_owned))
        .transpose()
        .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültiger Ereigniscursor."))?;
    let last = crate::project_collections::integer(
        Some(last.as_deref().unwrap_or("0"))
            .filter(|v| !v.contains('.'))
            .ok_or(ApiError(
                StatusCode::BAD_REQUEST,
                "Ungültiger Ereigniscursor.",
            ))?,
    )
    .ok()
    .filter(|v| *v >= 0)
    .ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Ungültiger Ereigniscursor.",
    ))?;
    after = after.max(last);
    let tail = crate::drive_edit::boolean(
        &serde_json::json!({"tail":params.get("tail").map(String::as_str).unwrap_or("false")}),
        "tail",
        Some(false),
    )?;
    let mut tx = begin(&db, &headers).await?;
    if tail && after == 0 {
        barrier(&mut tx).await?;
        after = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
            .fetch_one(tx.connection())
            .await?;
    }
    tx.commit().await?;
    let state = Stream {
        db,
        headers,
        cursor: after,
        pending: VecDeque::new(),
        checked: Instant::now(),
        wait: false,
        done: false,
    };
    let stream = futures_util::stream::unfold(state, |mut state| async move {
        if state.done {
            return None;
        }
        if state.checked.elapsed() >= Duration::from_millis(500) {
            // Slow readers cannot keep an authorized batch alive after withdrawal.
            state.pending.clear();
        }
        if state.pending.is_empty() {
            if state.wait {
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
            match rows(&state.db, &state.headers, state.cursor).await {
                Ok(rows) => {
                    state.pending = rows.into();
                    state.checked = Instant::now();
                }
                Err(error) => {
                    state.done = true;
                    if error.0.is_client_error() {
                        return Some((
                            Ok::<_, Infallible>(Event::default().event("revoked").data("{}")),
                            state,
                        ));
                    }
                    // Transient backend failures close the stream; the client resumes its durable cursor.
                    return None;
                }
            }
        }
        let event = if let Some(row) = state.pending.pop_front() {
            state.cursor = row["id"].as_i64().expect("database event id");
            state.wait = state.pending.is_empty();
            Event::default()
                .id(state.cursor.to_string())
                .data(row.to_string())
        } else {
            state.wait = true;
            Event::default().comment("keepalive")
        };
        Some((Ok::<_, Infallible>(event), state))
    });
    Ok((
        [("X-Accel-Buffering", "no"), ("Cache-Control", "no-store")],
        Sse::new(stream),
    )
        .into_response())
}
