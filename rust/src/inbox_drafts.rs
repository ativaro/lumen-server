//! Private draft reads and revision-bound state changes, with no delivery side effects.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub fn public(row: Value, body: bool) -> Result<Value, ApiError> {
    let row = crate::drive::public_row(SqlJson(row));
    let mut result = serde_json::Map::new();
    for key in [
        "id",
        "account_id",
        "recipients",
        "subject",
        "state",
        "revision",
        "created",
        "expires",
        "scheduled_at",
        "detail",
    ] {
        result.insert(key.into(), row[key].clone());
    }
    let details = &row["details"];
    for key in ["cc", "bcc"] {
        result.insert(
            key.into(),
            details.get(key).cloned().unwrap_or_else(|| json!([])),
        );
    }
    if let Some(address) = details.get("from_address") {
        result.insert("from_address".into(), address.clone());
    }
    result.insert("source_id".into(), details["source_id"].clone());
    result.insert(
        "sender_name".into(),
        details
            .get("sender_name")
            .cloned()
            .unwrap_or_else(|| json!("")),
    );
    let attachments = details["attachments"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .map(|item| {
            let id = item["id"].as_str().ok_or_else(invalid)?;
            let mut value = item.as_object().cloned().ok_or_else(invalid)?;
            value.insert("content_type".into(), details["image_types"][id].clone());
            value.insert(
                "inline".into(),
                json!(details["inline_images"][id].as_bool().unwrap_or(false)),
            );
            if let Some(source) = details["attachment_sources"].get(id) {
                value.insert("source".into(), source.clone());
            }
            Ok(Value::Object(value))
        })
        .collect::<Result<Vec<_>, ApiError>>()?;
    result.insert("attachments".into(), json!(attachments));
    if body {
        result.insert("body".into(), row["body"].clone());
        result.insert("body_html".into(), details["body_html"].clone());
        result.insert(
            "forward".into(),
            json!(
                details["forwarded"]
                    .as_object()
                    .is_some_and(|v| !v.is_empty())
            ),
        );
        result.insert("forwarded".into(), details["forwarded"].clone());
        result.insert("recipient_text".into(), details["recipient_text"].clone());
    }
    Ok(Value::Object(result))
}

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("inbox")).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    Ok(tx)
}

pub async fn record(tx: &mut RequestTransaction, id: Uuid, write: bool) -> Result<Value, ApiError> {
    optional(tx, id, write)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Entwurf nicht gefunden."))
}

pub async fn optional(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<Option<Value>, ApiError> {
    let query = if write {
        "SELECT to_jsonb(d) FROM mail_drafts d WHERE id=$1 AND purged IS NULL FOR UPDATE"
    } else {
        "SELECT to_jsonb(d) FROM mail_drafts d WHERE id=$1 AND purged IS NULL"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    Ok(row.map(|v| v.0))
}

pub(crate) async fn active(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row = record(tx, id, false).await?;
    let account = row["account_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    crate::inbox_messages::account(tx, account).await?;
    record(tx, id, true).await
}

/// The drafts that have not gone out, newest first: what a run needs to find one and change it.
pub(crate) async fn open(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision,'account_id',account_id,'recipients',recipients,'cc',coalesce(details->'cc','[]'),'bcc',coalesce(details->'bcc','[]'),'subject',subject,'state',state,'created',created) FROM mail_drafts WHERE state NOT IN ('accepted','declined') ORDER BY created DESC,id DESC LIMIT 100")
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

#[derive(Deserialize)]
pub struct Page {
    before: Option<Uuid>,
}

pub async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(page): Query<Page>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    const UNCERTAIN: &str = "Versand unklar. Im Postfach prüfen.";
    tx.record_if_possible(async |tx| {
        sqlx::query("UPDATE mail_drafts SET state='uncertain',detail=$1 WHERE state='sending' AND started<now()-interval '2 minutes'").bind(UNCERTAIN).execute(tx.connection()).await?;
        Ok(())
    }).await?;
    let before = if let Some(id) = page.before {
        Some(
            record(&mut tx, id, false).await?["created"]
                .as_str()
                .ok_or_else(invalid)?
                .to_owned(),
        )
    } else {
        None
    };
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'account_id',account_id,'recipients',recipients,'subject',subject,'state',CASE WHEN overdue THEN 'uncertain' ELSE state END,'revision',revision,'created',created,'expires',expires,'scheduled_at',scheduled_at,'detail',CASE WHEN overdue THEN $3 ELSE detail END,'details',details-ARRAY['body_html','forwarded','recipient_text']) FROM mail_drafts CROSS JOIN LATERAL (SELECT state='sending' AND started<now()-interval '2 minutes' AS overdue) status WHERE purged IS NULL AND ($1::uuid IS NULL OR (created,id)<($2::text::timestamptz,$1)) ORDER BY created DESC,id DESC LIMIT 100")
        .bind(page.before).bind(before).bind(UNCERTAIN).fetch_all(tx.connection()).await?;
    let values = rows
        .into_iter()
        .map(|v| public(v.0, false))
        .collect::<Result<Vec<_>, _>>()?;
    tx.commit().await?;
    Ok(Json(json!(values)))
}

pub async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let result = public(record(&mut tx, id, false).await?, true)?;
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Revision {
    revision: i32,
}

pub async fn transition(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 1000, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Revision = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::POST).await?;
        let result = transition_in(
            &mut tx,
            id,
            body.revision.into(),
            uri.path().ends_with("/restore"),
            uri.path().ends_with("/cancel"),
        )
        .await?;
        tx.commit().await?;
        Ok(Json(result))
    })
    .await
}

/// Discards a pending draft, takes a discarded one back, or withdraws a release. The caller holds the Inbox lock
/// (`begin`); `lumen_trash` discards and takes back this way.
pub(crate) async fn transition_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    restore: bool,
    cancel: bool,
) -> Result<Value, ApiError> {
    if restore {
        let row = record(tx, id, false).await?;
        let account = row["account_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        crate::inbox_messages::account(tx, account).await?;
    }
    let row = record(tx, id, true).await?;
    let allowed = if restore {
        row["state"] == "declined"
    } else if cancel {
        row["state"] == "queued" || row["state"] == "scheduled"
    } else {
        row["state"] == "pending"
    };
    if row["revision"] != revision || !allowed {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Entwurf wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    // A question her connection still asks about this release goes with it: a late yes must not look like sending.
    if cancel {
        crate::service_questions::withdraw(tx, &format!("draft:{id}:{}", revision)).await?;
    }
    let changed: SqlJson<Value>=sqlx::query_scalar("UPDATE mail_drafts SET state=$2,revision=revision+1,approved_revision=NULL,scheduled_at=CASE WHEN $3 THEN NULL ELSE scheduled_at END,detail=CASE WHEN $3 THEN '' ELSE detail END,expires=CASE WHEN $4 THEN now()+interval '24 hours' ELSE expires END WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
        .bind(id).bind(if restore || cancel {"pending"} else {"declined"}).bind(cancel).bind(restore).fetch_one(tx.connection()).await?;
    public(changed.0, true)
}
