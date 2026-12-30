//! A data read belongs to the account. Save the pending state with the sign-in,
//! release the transaction, then use the same remote reader as the Inbox.
//! Neither the page nor the provider's words belong in a log or a model result.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mail_folders::{Principal, Read},
    mail_oauth::Store,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Konto nicht gefunden.");

// All SQL fragments are fixed by the store. Only values travel in parameters.
fn target(store: Store) -> (&'static str, &'static str, &'static str) {
    match store {
        Store::Mail => ("mail_accounts", "id", "user_id=lumen_uid() AND NOT revoked"),
        Store::Calendar => (
            "calendar_accounts",
            "id",
            "user_id=lumen_uid() AND NOT revoked",
        ),
        Store::Contacts => (
            "inbox_preferences",
            "contact_service_id",
            "owner_id=lumen_uid() AND EXISTS (SELECT 1 FROM service_access s WHERE s.user_id=lumen_uid() AND NOT s.revoked AND s.id=contact_service_id)",
        ),
    }
}

/// Only attach untrusted detail to the person's own account list.
pub(crate) async fn attach(
    tx: &mut RequestTransaction,
    store: Store,
    rows: &mut [Value],
) -> Result<(), ApiError> {
    let (table, key, condition) = target(store);
    let checks: Vec<(String, Value)> = sqlx::query_as(sqlx::AssertSqlSafe(format!(
        "SELECT {key}::text,read_check FROM {table} WHERE {condition} AND read_check IS NOT NULL"
    )))
    .fetch_all(tx.connection())
    .await?;
    for (id, check) in checks {
        if let Some(row) = rows.iter_mut().find(|r| r["id"] == id) {
            row["read_check"] = check;
        }
    }
    Ok(())
}

pub async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
    method: Method,
    Path((kind, id)): Path<(String, Uuid)>,
) -> Result<Json<Value>, ApiError> {
    let store = match kind.as_str() {
        "mail" => Store::Mail,
        "calendar" => Store::Calendar,
        "contacts" => Store::Contacts,
        _ => return Err(MISSING),
    };
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &method).await?;
    if method == Method::POST {
        let row = match store {
            Store::Calendar => Some(crate::calendar_accounts::owned(&mut tx, id).await?),
            Store::Mail => Some(crate::mail_folders::account(&mut tx, id, false).await?.0),
            Store::Contacts => None,
        };
        if row.as_ref().is_some_and(crate::account_sign_in::moved) {
            return Err(crate::account_sign_in::MOVED);
        }
        crate::account_sign_in::check(&mut tx, store, id).await?;
        start(&db, tx, &[(store, id)]).await?;
        return Ok(Json(json!({"state":"checking"})));
    }
    let (table, key, condition) = target(store);
    let state: Option<Value> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT read_check FROM {table} WHERE {condition} AND {key}=$1"
    )))
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(MISSING)?;
    tx.commit().await?;
    Ok(Json(state.unwrap_or_default()))
}

pub async fn start(
    db: &Database,
    mut tx: RequestTransaction,
    accounts: &[(Store, Uuid)],
) -> Result<(), ApiError> {
    let user = tx.session.id;
    let started = jiff::Timestamp::now().to_string();
    for &(store, id) in accounts {
        let (table, key, condition) = target(store);
        let changed = sqlx::query(sqlx::AssertSqlSafe(format!(
            "UPDATE {table} SET read_check=jsonb_strip_nulls(jsonb_build_object(
                'state','checking','started',$2::text,'since',read_check->'since'))
             WHERE {condition} AND {key}=$1"
        )))
        .bind(id)
        .bind(&started)
        .execute(tx.connection())
        .await?;
        if changed.rows_affected() != 1 {
            return Err(MISSING);
        }
    }
    tx.commit().await?;
    for &(store, id) in accounts {
        let db = db.clone();
        let started = started.clone();
        tokio::spawn(async move {
            // Another read of the account may run longer than one waits for its turn: this one waits again.
            let result = loop {
                match Box::pin(read(&db, user, store, id)).await {
                    Err(error)
                        if [
                            crate::mail_folders::RUNNING.1,
                            crate::calendar_remote::RUNNING.1,
                        ]
                        .contains(&error.1) => {}
                    other => break other,
                }
            };
            if let Ok(mut tx) = db.mcp_actor(user).await
                && save(&mut tx, store, id, &json!({"started":started}), result)
                    .await
                    .is_ok()
            {
                let _ = tx.commit().await;
            }
        });
    }
    Ok(())
}

pub(crate) fn headers(page: &Value) -> Result<Value, ApiError> {
    let messages = page["messages"].as_array().ok_or_else(invalid)?;
    let latest = messages
        .iter()
        .map(|mail| crate::inbox_messages::sent_time(&mail["sent"]))
        .filter(|&time| time > 0)
        .max()
        .and_then(|time| jiff::Timestamp::from_nanosecond(time).ok());
    // The count is of one page: a next page says that there is more.
    let more = !page["before"].is_null();
    Ok(
        json!({"state":"ok","count":messages.len(),"more":more,"latest":latest.map(|time|time.to_string())}),
    )
}

async fn read(db: &Database, user: Uuid, store: Store, id: Uuid) -> Result<Value, ApiError> {
    let actor = Principal::Actor(user);
    let count = match store {
        Store::Mail => {
            let page = crate::mail_transport::HeaderPage {
                folder: "INBOX".into(),
                before: None,
                search: String::new(),
                include_folders: false,
            };
            let (tx, _, value) =
                crate::mail_folders::request_as(db, actor, id, Read::Headers(page)).await?;
            tx.rollback().await?;
            return headers(&value);
        }
        Store::Calendar => crate::calendar_accounts::sync_in(db, actor, id).await?["calendars"]
            .as_u64()
            .ok_or_else(invalid)?,
        Store::Contacts => {
            crate::inbox_recipients::page(db, user, id).await?;
            return Ok(json!({"state":"ok"}));
        }
    };
    Ok(json!({"state":"ok","count":count}))
}

/// Normal reads share the same failure history. A partial page proves that access
/// returned, but says nothing about the number of messages in the Inbox.
pub(crate) async fn recovered(
    tx: &mut RequestTransaction,
    store: Store,
    id: Uuid,
    previous: &Value,
    page: Option<Value>,
) -> Result<(), ApiError> {
    let value = match page {
        Some(value) if value != *previous => value,
        None if previous["state"] == "failed" || previous.is_null() => json!({"state":"ok"}),
        _ => return Ok(()),
    };
    save(tx, store, id, previous, Ok(value)).await
}

/// The failed request no longer has a transaction. Its public error is already
/// screened by the transport. Never replace it with a failure of this bookkeeping.
pub(crate) async fn failed(
    db: &Database,
    user: Uuid,
    store: Store,
    id: Uuid,
    previous: &Value,
    error: &ApiError,
) {
    // Lumen's own 401, 403, 404 and 409 are about rights and records, not about reading at the provider; a provider
    // access that ran out is. A run hears no reason of a service, so what it hears never replaces what she reads.
    if matches!(error.0.as_u16(), 401 | 403 | 404 | 409) && error.1 != crate::mail_oauth::denied().1
        || crate::mail_folders::IN_TOOL_RUN.try_with(|_| ()).is_ok()
    {
        return;
    }
    if let Ok(mut tx) = db.mcp_actor(user).await
        && save(
            &mut tx,
            store,
            id,
            previous,
            Err(ApiError(error.0, error.1)),
        )
        .await
        .is_ok()
    {
        let _ = tx.commit().await;
    }
}

// A later sign-in or retry supersedes an outstanding request.
async fn save(
    tx: &mut RequestTransaction,
    store: Store,
    id: Uuid,
    previous: &Value,
    result: Result<Value, ApiError>,
) -> Result<(), ApiError> {
    let (table, key, condition) = target(store);
    let value = result.unwrap_or_else(|error| {
        let reason = error.1.split_whitespace().collect::<Vec<_>>().join(" ");
        // Whether to try later, or to look at the access at the provider.
        let later = matches!(error.0.as_u16(), 429 | 503 | 504)
            || [
                crate::mcp_transport::AWAY,
                crate::mcp_oauth_tokens::AWAY,
                crate::mail_oauth::AWAY,
            ]
            .contains(&error.1);
        json!({"state":"failed","later":later,"reason":reason.chars().take(600).collect::<String>()})
    });
    sqlx::query(sqlx::AssertSqlSafe(format!(
        "UPDATE {table}
         SET read_check=CASE WHEN $2::jsonb->>'state'='failed' THEN
           $2::jsonb||jsonb_build_object('since',COALESCE(read_check->'since',to_jsonb(now())))
           ELSE jsonb_strip_nulls($2::jsonb) END
         WHERE {condition} AND {key}=$1 AND coalesce(read_check,'null'::jsonb) @> $3::jsonb"
    )))
    .bind(id)
    .bind(value)
    .bind(previous)
    .execute(tx.connection())
    .await?;
    Ok(())
}
