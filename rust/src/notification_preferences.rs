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

pub async fn begin(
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

/// The zone of the device she opened Lumen on holds until she chooses one herself: stored only where she has none.
/// Both device hints share one revision, so an already open delivery form must refresh before saving.
/// Whoever is signed in may say it, with or without the right "notifications": every run of hers is told the time.
/// Beside it, the browser's first word about the language of her scans and photos (`text_languages`), likewise kept
/// only where she has none; a language nobody carries refuses nothing.
pub async fn device_zone(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 256, Some(Scope::Profile), "notifications").await?;
    // "Etc/Unknown" is what a browser says that does not know its zone; it would count as UTC.
    let zone = value["timezone"]
        .as_str()
        .filter(|zone| zone.len() <= 100 && !zone.eq_ignore_ascii_case("Etc/Unknown"))
        .filter(|zone| jiff::tz::TimeZone::get(zone).is_ok())
        .ok_or_else(invalid)?;
    let language = match value.get("language") {
        None => None,
        Some(v) => Some(
            v.as_str()
                .filter(|s| matches!(*s, "de" | "en"))
                .ok_or_else(invalid)?,
        ),
    };
    let mut tx = db.begin(&headers, &method, Scope::Profile).await?;
    let stored: Option<String> = sqlx::query_scalar(
        "INSERT INTO notification_preferences AS p(user_id,delivery,language) VALUES(lumen_uid(),$1,$2)
         ON CONFLICT(user_id) DO UPDATE SET delivery=excluded.delivery || p.delivery,
             language=coalesce(p.language,excluded.language), revision=p.revision+1
         WHERE NOT p.delivery ? 'timezone' OR (p.language IS NULL AND excluded.language IS NOT NULL)
         RETURNING delivery->>'timezone'",
    )
    .bind(SqlJson(json!({"timezone":zone})))
    .bind(language)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(tag) = value["text_language"].as_str() {
        sqlx::query("INSERT INTO document_preferences AS p(user_id,languages) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET languages=excluded.languages WHERE p.languages IS NULL")
            .bind(crate::text_languages::reported(tag))
            .execute(tx.connection())
            .await?;
    }
    let zone = if let Some(zone) = stored {
        crate::events::account(&mut tx, "notification.settings", json!({})).await?;
        zone
    } else {
        sqlx::query_scalar(
            "SELECT delivery->>'timezone' FROM notification_preferences WHERE user_id=lumen_uid()",
        )
        .fetch_one(tx.connection())
        .await?
    };
    tx.commit().await?;
    Ok(Json(json!({"timezone":zone})))
}

pub async fn read(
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

pub async fn change(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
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

pub async fn delivery(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    // Only what she chose: the proactive switch holds where a notice is sent and stands in for no choice here.
    let delivery = crate::notification_delivery::settings(&mut tx).await?;
    let revision: i32 = sqlx::query_scalar(
        "SELECT revision FROM notification_preferences WHERE user_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?
    .unwrap_or(0);
    let mut value = serde_json::to_value(delivery).map_err(|_| invalid())?;
    value["revision"] = json!(revision);
    tx.commit().await?;
    Ok(Json(value))
}

pub async fn change_delivery(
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
    let mut tx = db
        .begin(&headers, &method, Scope::Area("notifications"))
        .await?;
    let value = serde_json::to_value(&body).map_err(|_| invalid())?;
    let selected = body.modes.get("suggestion");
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
        // The last column: what is for her and keeps its own default, a chat message (`chat::notify`), the call of a
        // meeting that began at once or has come to its time (`chat_meetings::invite`) and what a run she asked from
        // her phone or browser tells her (`publish_run`).
        let rows: Vec<(i64,String,bool,String,bool)>=sqlx::query_as(concat!("SELECT id,kind,proactive,GREATEST(visible_after,coalesce(snoozed_until,visible_after),clock_timestamp())::text,coalesce(source_key LIKE 'chat:%' OR source_key LIKE 'meeting:%' AND (origin->>'begun'='true' OR EXISTS(SELECT 1 FROM chat_meetings m WHERE m.id::text=notifications.origin->>'meeting' AND m.starts IS NULL)),false) OR (split_part(coalesce(source_key,''),':',1) IN ('task-result','task-approval','task-problem','task-message','task-outcome') AND ",
            crate::notification_delivery::asked_from_device!("notifications.task_id"),
            ") FROM notifications WHERE user_id=lumen_uid() AND push_pending AND id>$1 ORDER BY id LIMIT 500 FOR UPDATE"))
            .bind(after).fetch_all(tx.connection()).await?;
        if rows.is_empty() {
            break;
        }
        let mut ids = Vec::with_capacity(rows.len());
        let mut pending = Vec::with_capacity(rows.len());
        let mut times = Vec::with_capacity(rows.len());
        let mut modes = Vec::with_capacity(rows.len());
        for (id, kind, is_proactive, stamp, to_her) in rows {
            let prefs = if is_proactive {
                body.clone().proactive(&kind, proactive)
            } else if to_her {
                body.clone().for_her(&kind)
            } else {
                body.clone()
            };
            let (mode, ready) = crate::notification_delivery::due(
                &prefs,
                &kind,
                stamp.parse().map_err(|_| invalid())?,
            )?;
            ids.push(id);
            pending.push(!matches!(mode, Mode::Inbox));
            times.push(ready.to_string());
            modes.push(mode.stored().to_string());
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
