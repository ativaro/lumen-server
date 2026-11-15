//! Revision-bound delivery choices share one account row with the proactive preference.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    notification_delivery::{Delivery, Mode},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Zustellung wurde inzwischen geändert. Bitte neu laden.",
);

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    Ok(if uri.path().starts_with("/bridge/notifications") {
        db.begin_device(headers, "notifications").await?
    } else {
        db.begin(headers, method, Scope::Area("notifications"))
            .await?
    })
}

pub(crate) async fn read(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let row: Option<(i32, bool)> = sqlx::query_as(
        "SELECT revision,proactive_push FROM notification_preferences WHERE user_id=lumen_uid() FOR SHARE")
        .fetch_optional(tx.connection()).await?;
    tx.commit().await?;
    let (revision, proactive) = row.unwrap_or((0, false));
    Ok(Json(
        json!({"revision":revision,"proactive_push":proactive}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Preference {
    revision: i32,
    proactive_push: bool,
}

pub(crate) async fn change(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("notifications")),
        "notifications",
    )
    .await?;
    let body: Preference = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &method, Scope::Area("notifications"))
        .await?;
    let revision: i32 = if body.revision == 0 {
        sqlx::query_scalar("INSERT INTO notification_preferences(user_id,proactive_push) VALUES(lumen_uid(),$1) ON CONFLICT DO NOTHING RETURNING revision")
            .bind(body.proactive_push).fetch_optional(tx.connection()).await?
    } else {
        sqlx::query_scalar("UPDATE notification_preferences SET proactive_push=$1,revision=revision+1 WHERE user_id=lumen_uid() AND revision=$2 RETURNING revision")
            .bind(body.proactive_push).bind(body.revision).fetch_optional(tx.connection()).await?
    }.ok_or(CHANGED)?;
    sqlx::query("UPDATE notification_preferences SET delivery=jsonb_set(delivery,'{modes,suggestion}',CASE WHEN $1 AND delivery->'modes'->>'suggestion'='digest' THEN '\"digest\"'::jsonb ELSE to_jsonb($2::text) END) WHERE user_id=lumen_uid() AND delivery->'modes' ? 'suggestion'")
        .bind(body.proactive_push).bind(if body.proactive_push {"immediate"} else {"inbox"})
        .execute(tx.connection()).await?;
    if !body.proactive_push {
        sqlx::query("UPDATE notifications SET push_pending=false WHERE user_id=lumen_uid() AND push_pending AND proactive")
            .execute(tx.connection()).await?;
    }
    crate::events::account(&mut tx, "notification.settings", json!({})).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"revision":revision,"proactive_push":body.proactive_push}),
    ))
}

pub(crate) async fn delivery(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let mut delivery = crate::notification_delivery::settings(&mut tx).await?;
    let row: Option<(i32, bool)> = sqlx::query_as(
        "SELECT revision,proactive_push FROM notification_preferences WHERE user_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?;
    let (revision, proactive) = row.unwrap_or((0, false));
    if proactive {
        delivery
            .modes
            .entry("suggestion".into())
            .or_insert(Mode::Immediate);
    }
    let mut value = serde_json::to_value(delivery).map_err(|_| invalid())?;
    value["revision"] = json!(revision);
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn change_delivery(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, mut value, _slot) = crate::notes::input(
        &db,
        request,
        16384,
        Some(Scope::Area("notifications")),
        "notifications",
    )
    .await?;
    let revision = value
        .as_object_mut()
        .and_then(|v| v.remove("revision"))
        .and_then(|v| v.as_i64())
        .filter(|v| (0..=i64::from(i32::MAX)).contains(v))
        .ok_or_else(invalid)? as i32;
    let body: Delivery = serde_json::from_value(value).map_err(|_| invalid())?;
    body.check()?;
    let value = serde_json::to_value(&body).map_err(|_| invalid())?;
    let selected = body.modes.get("suggestion");
    let mut tx = db
        .begin(&headers, &method, Scope::Area("notifications"))
        .await?;
    let revision: Option<i32> = if revision == 0 {
        sqlx::query_scalar("INSERT INTO notification_preferences(user_id,delivery,proactive_push) VALUES(lumen_uid(),$1,$2) ON CONFLICT DO NOTHING RETURNING revision")
            .bind(SqlJson(&value)).bind(selected.is_some_and(|v| !matches!(v,Mode::Inbox)))
            .fetch_optional(tx.connection()).await?
    } else {
        sqlx::query_scalar("UPDATE notification_preferences SET delivery=$1,proactive_push=CASE WHEN $2 THEN $3 ELSE proactive_push END,revision=revision+1 WHERE user_id=lumen_uid() AND revision=$4 RETURNING revision")
            .bind(SqlJson(&value)).bind(selected.is_some()).bind(selected.is_some_and(|v| !matches!(v,Mode::Inbox)))
            .bind(revision).fetch_optional(tx.connection()).await?
    };
    let revision = revision.ok_or(CHANGED)?;
    let proactive: bool = sqlx::query_scalar(
        "SELECT proactive_push FROM notification_preferences WHERE user_id=lumen_uid()",
    )
    .fetch_one(tx.connection())
    .await?;
    let mut after = 0i64;
    loop {
        let rows: Vec<(i64,String,bool,String)>=sqlx::query_as("SELECT id,kind,proactive,GREATEST(visible_after,coalesce(snoozed_until,visible_after),clock_timestamp())::text FROM notifications WHERE user_id=lumen_uid() AND push_pending AND id>$1 ORDER BY id LIMIT 500 FOR UPDATE")
            .bind(after).fetch_all(tx.connection()).await?;
        if rows.is_empty() {
            break;
        }
        let mut ids = Vec::with_capacity(rows.len());
        let mut pending = Vec::with_capacity(rows.len());
        let mut times = Vec::with_capacity(rows.len());
        let mut modes = Vec::with_capacity(rows.len());
        for (id, kind, is_proactive, stamp) in rows {
            let mut prefs = body.clone();
            if is_proactive && selected.is_none() {
                prefs.modes.insert(
                    "suggestion".into(),
                    if proactive {
                        Mode::Immediate
                    } else {
                        Mode::Inbox
                    },
                );
            }
            let (mode, ready) = crate::notification_delivery::due(
                &prefs,
                &kind,
                stamp.parse().map_err(|_| invalid())?,
            )?;
            ids.push(id);
            pending.push(!matches!(mode, Mode::Inbox));
            times.push(ready.to_string());
            modes.push(
                if matches!(mode, Mode::Digest) {
                    "digest"
                } else {
                    "immediate"
                }
                .to_string(),
            );
            after = id;
        }
        sqlx::query("UPDATE notifications n SET push_pending=v.pending,push_after=v.ready::timestamptz,push_mode=v.mode FROM unnest($1::bigint[],$2::bool[],$3::text[],$4::text[]) AS v(id,pending,ready,mode) WHERE n.id=v.id AND n.user_id=lumen_uid()")
            .bind(ids).bind(pending).bind(times).bind(modes).execute(tx.connection()).await?;
    }
    let mut value = value;
    value["revision"] = json!(revision);
    crate::events::account(&mut tx, "notification.settings", json!({})).await?;
    tx.commit().await?;
    Ok(Json(value))
}
