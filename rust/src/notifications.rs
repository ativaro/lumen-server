//! Account-owned notifications retain durable ids and retry-safe reminder receipts.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use jiff::Timestamp;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) fn public(row: SqlJson<Value>) -> Value {
    let mut row = crate::drive::public_row(row);
    for key in [
        "created",
        "updated",
        "visible_after",
        "push_after",
        "snoozed_until",
        "rank",
        "checked",
    ] {
        if let Some(value) = row[key].as_str().and_then(|v| v.parse::<Timestamp>().ok()) {
            row[key] = json!(crate::calendar_recurrence::iso(
                value,
                jiff::tz::Offset::UTC
            ));
        }
    }
    if let Some(fields) = row.as_object_mut() {
        for key in ["data_owner", "owner_user_id", "owner_project_id"] {
            fields.remove(key);
        }
    }
    if let Some(origin) = row.get_mut("origin") {
        public_origin(origin);
    }
    row
}

/// `origin.item_id` in an answer names a thing by its UUID, or is absent: the iPhone app reads it as one and drops
/// the whole page of notices otherwise. A word that names a place in an app is `origin.item_ref`. Notices stored
/// before that field carry their word in `item_id`; they are answered right and stay as stored.
pub(crate) fn public_origin(origin: &mut Value) {
    let Some(fields) = origin.as_object_mut() else {
        return;
    };
    fields.remove("evidence");
    // A meeting that rings: the seconds left as the Server counts them, so no device's clock decides how long.
    if let Some(end) = fields
        .get("ring")
        .and_then(Value::as_str)
        .and_then(|end| end.parse::<Timestamp>().ok())
    {
        let left = (end.as_second() - Timestamp::now().as_second()).max(0);
        fields.insert("ring_left".into(), json!(left));
    }
    if fields.get("item_id").is_some_and(|value| {
        !value.is_null()
            && value
                .as_str()
                .is_none_or(|text| text.len() != 36 || Uuid::try_parse(text).is_err())
    }) && let Some(word) = fields.remove("item_id")
    {
        fields.insert("item_ref".into(), word);
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    title: String,
    due: String,
    idempotency_key: Uuid,
}

pub(crate) async fn remind(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let uri = request.uri().clone();
    let bridge = uri.path().starts_with("/bridge/notifications");
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        if bridge {
            None
        } else {
            Some(Scope::Area("notifications"))
        },
        "notifications",
    )
    .await?;
    let mut tx = crate::notification_preferences::begin(&db, &headers, &method, &uri).await?;
    let result = remind_value(&mut tx, value).await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// When a reminder may be due, and the reason where it may not: with date, time and zone, after now, within a year.
/// The one check of a reminder (`remind_value`) and of the call that is held before it (`tool::execute_with`).
pub(crate) fn due_time(due: &str) -> Result<Timestamp, ApiError> {
    let refuse = |text: &'static str| ApiError(StatusCode::UNPROCESSABLE_ENTITY, text);
    let due: Timestamp = due.parse().map_err(|_| {
        refuse(
            "Die Zeit braucht Datum, Uhrzeit und Zeitzone, zum Beispiel 2026-12-02T07:00:00+01:00.",
        )
    })?;
    let now = Timestamp::now();
    if due <= now {
        return Err(refuse("Die Fälligkeit (due) liegt nicht in der Zukunft."));
    }
    if now.duration_until(due) > jiff::SignedDuration::from_secs(366 * 86400) {
        return Err(refuse(
            "Eine Erinnerung liegt höchstens ein Jahr im Voraus.",
        ));
    }
    Ok(due)
}

pub(crate) async fn remind_value(
    tx: &mut RequestTransaction,
    value: Value,
) -> Result<Value, ApiError> {
    let body: Reminder = serde_json::from_value(value).map_err(|_| invalid())?;
    let due = due_time(&body.due)?;
    if body.title.is_empty() || body.title.chars().count() > 300 || body.title.contains('\0') {
        return Err(invalid());
    }
    let user = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!(
            "notification-reminder:{user}:{}",
            body.idempotency_key
        ))
        .execute(tx.connection())
        .await?;
    let existing: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(n) FROM notifications n WHERE user_id=lumen_uid() AND reminder_key=$1",
    )
    .bind(body.idempotency_key)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(row) = existing {
        return Ok(public(row));
    }
    let prefs = crate::notification_delivery::settings(tx).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO notifications(user_id,data_owner,title,snoozed_until,reminder_key,kind) VALUES(lumen_uid(),$1::text::lumen_data_owner,$2,$3::text::timestamptz,$4,'reminder') RETURNING to_jsonb(notifications)")
        .bind(crate::file_upload::Owner(user,None).sql()).bind(body.title).bind(due.to_string())
        .bind(body.idempotency_key).fetch_one(tx.connection()).await?;
    let id = row.0["id"].as_i64().ok_or_else(invalid)?;
    crate::notification_delivery::schedule(tx, id, "reminder", due, &prefs).await?;
    crate::events::account(tx, "notification.created", json!({"id":id})).await?;
    let row = sqlx::query_scalar("SELECT to_jsonb(n) FROM notifications n WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    Ok(public(row))
}

pub(crate) fn identity(value: &str) -> Result<i64, ApiError> {
    value
        .parse::<i64>()
        .ok()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)
}
pub(crate) async fn owned(
    tx: &mut RequestTransaction,
    id: i64,
    lock: bool,
) -> Result<Value, ApiError> {
    if id < 1 {
        return Err(invalid());
    }
    let query = if lock {
        "SELECT to_jsonb(n) FROM notifications n WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE"
    } else {
        "SELECT to_jsonb(n) FROM notifications n WHERE id=$1 AND user_id=lumen_uid()"
    };
    let value: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    Ok(value
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Meldung nicht gefunden."))?
        .0)
}

pub(crate) async fn page(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let Query(query) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = query
        .get("after")
        .map(|s| s.parse::<i64>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if after < 0 {
        return Err(invalid());
    }
    let descending = !uri.path().starts_with("/bridge/");
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let mut result = page_value(&mut tx, after, descending, db.origin()).await?;
    // The number on the icon of Chat & Meet on a paired computer, which reads no list of chats.
    if !descending && tx.session.capabilities.iter().any(|v| v == "chat") {
        result["chat_unread"] = json!(crate::chat::unread(&mut tx).await?);
    }
    tx.commit().await?;
    Ok(Json(result))
}

const PAGE_ROW: &str = "SELECT jsonb_build_object('id',id,'task_id',task_id,'title',left(title,300),'body',left(body,2000),'created',created,'updated',updated,'read',read,'archived',archived,'resolved',resolved,'kind',kind,'origin',origin,'snoozed_until',snoozed_until,'state_revision',state_revision,'attention',attention,'proactive',proactive,'push_mode',push_mode) FROM notifications WHERE user_id=lumen_uid() AND id";

pub(crate) async fn page_value(
    tx: &mut RequestTransaction,
    after: i64,
    descending: bool,
    origin: &str,
) -> Result<Value, ApiError> {
    if after < 0 {
        return Err(invalid());
    }
    let mut statement = sqlx::QueryBuilder::new(PAGE_ROW);
    statement.push(if descending { "<" } else { ">" });
    statement.push_bind(if descending && after == 0 {
        i64::MAX
    } else {
        after
    });
    // A desktop asking for what came after the newest it knows alerts her: what a quiet time holds is not told.
    let alerting = !descending && after > 0;
    if alerting {
        statement.push(" AND lumen_quiet_until(origin) IS NULL");
    }
    statement.push(if descending {
        " AND visible_after<=now() ORDER BY id DESC LIMIT 100"
    } else {
        " AND visible_after<=now() ORDER BY id ASC LIMIT 100"
    });
    let raw: Vec<SqlJson<Value>> = statement
        .build_query_scalar()
        .fetch_all(tx.connection())
        .await?;
    let mut rows = raw.into_iter().map(|r| r.0).collect::<Vec<_>>();
    let next = if rows.len() == 100 {
        rows.last().map(|r| r["id"].clone())
    } else {
        None
    };
    // A notice published anew keeps its number (one per chat, per task), and one a quiet time held may have been passed
    // by a later one of a chat let through. To a desktop, which asks for what came after the newest it knows, both have
    // come after that one: they stand in front and take no part in the paging.
    if !descending && after > 0 && rows.len() < 100 {
        let mut renewed = sqlx::QueryBuilder::new(PAGE_ROW);
        renewed.push("<=").push_bind(after);
        renewed.push(" AND visible_after<=now() AND lumen_quiet_until(origin) IS NULL AND NOT read AND NOT archived AND NOT resolved AND greatest(CASE WHEN state_revision>1 THEN updated END,nullif(lumen_deliverable(user_id,origin,visible_after),visible_after))>(SELECT created FROM notifications WHERE user_id=lumen_uid() AND id=").push_bind(after);
        renewed
            .push(") ORDER BY id DESC LIMIT ")
            .push_bind(100 - rows.len() as i64);
        let renewed: Vec<SqlJson<Value>> = renewed
            .build_query_scalar()
            .fetch_all(tx.connection())
            .await?;
        rows.splice(0..0, renewed.into_iter().rev().map(|r| r.0));
    }
    crate::notification_sources::decorate(tx, &mut rows, origin).await?;
    let unread = unread(tx).await?;
    Ok(
        json!({"items":rows.into_iter().map(|r|public(SqlJson(r))).collect::<Vec<_>>(),"next":next,"unread":unread}),
    )
}

/// What the app counts as unread for the caller; the number on the phone's icon is this one (`push_background.rs`).
pub(crate) async fn unread(tx: &mut RequestTransaction) -> Result<i64, ApiError> {
    let ordinary: i64 = sqlx::query_scalar("SELECT count(*) FROM notifications WHERE user_id=lumen_uid() AND visible_after<=now() AND lumen_quiet_until(origin) IS NULL AND NOT read AND NOT archived AND NOT resolved AND coalesce(origin->>'kind','')<>'calendar_event' AND (snoozed_until IS NULL OR snoozed_until<=now())").fetch_one(tx.connection()).await?;
    Ok(ordinary + crate::notification_sources::calendar_unread(tx).await?)
}

pub(crate) async fn count(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let unread = unread(&mut tx).await?;
    let next: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(least(min(greatest(visible_after,coalesce(snoozed_until,visible_after))),(SELECT min((step->>'until')::timestamptz) FROM acts WHERE user_id=lumen_uid() AND kind='quiet' AND state='done' AND (step->>'until')::timestamptz>now()))) FROM notifications WHERE user_id=lumen_uid() AND NOT read AND NOT archived AND NOT resolved AND greatest(visible_after,coalesce(snoozed_until,visible_after))>now()")
        .fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"unread":unread,"next_change":next.map(|v|v.0)}),
    ))
}

pub(crate) async fn single(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let mut rows = vec![owned(&mut tx, identity(&id)?, false).await?];
    crate::notification_sources::decorate(&mut tx, &mut rows, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(public(SqlJson(rows.remove(0)))))
}

pub(crate) async fn feed(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let Query(query) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let view = query.get("view").map(String::as_str).unwrap_or("open");
    let search = query.get("q").map(|v| v.trim()).unwrap_or("");
    let cursor = query.get("cursor").map(String::as_str).unwrap_or("");
    let limit = query
        .get("limit")
        .map(|v| v.parse::<i64>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(100);
    if !matches!(
        view,
        "open" | "attention" | "proactive" | "later" | "done" | "history"
    ) || query
        .get("q")
        .is_some_and(|v| v.chars().count() > 300 || v.contains('\0'))
        || cursor.len() > 160
        || !(1..=100).contains(&limit)
    {
        return Err(invalid());
    }
    let (mut anchor, mut after) = if cursor.is_empty() {
        (None, None)
    } else {
        let bytes = URL_SAFE_NO_PAD
            .decode(cursor.trim_end_matches('='))
            .map_err(|_| invalid())?;
        let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        let row = value
            .as_array()
            .filter(|v| v.len() == 2)
            .ok_or_else(invalid)?;
        let stamp = row[0]
            .as_str()
            .and_then(|s| s.parse::<Timestamp>().ok())
            .ok_or_else(invalid)?;
        let id = row[1].as_i64().filter(|v| *v > 0).ok_or_else(invalid)?;
        (Some(stamp.to_string()), Some(id))
    };
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let mut result = Vec::new();
    loop {
        let chunk:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(n)||jsonb_build_object('rank',GREATEST(updated,visible_after)) FROM notifications n WHERE user_id=lumen_uid() AND visible_after<=now() AND archived=($1='history') AND CASE WHEN $1='history' THEN true WHEN $1='done' THEN (resolved OR origin->>'kind'='calendar_event') ELSE NOT resolved END AND ($1 NOT IN ('open','attention','proactive') OR snoozed_until IS NULL OR snoozed_until<=now()) AND ($1<>'later' OR snoozed_until>now()) AND ($1<>'attention' OR attention OR kind IN ('question','decision','problem')) AND ($1<>'proactive' OR proactive) AND ($2='' OR strpos(lower(title||' '||body),lower($2))>0) AND ($3::text IS NULL OR (GREATEST(updated,visible_after),id)<($3::text::timestamptz,$4::bigint)) ORDER BY GREATEST(updated,visible_after) DESC,id DESC LIMIT $5")
            .bind(view).bind(search).bind(anchor.as_deref()).bind(after).bind(limit).fetch_all(tx.connection()).await?;
        let count = chunk.len();
        if count == 0 {
            break;
        }
        let mut chunk = chunk.into_iter().map(|r| r.0).collect::<Vec<_>>();
        let last = chunk.last().ok_or_else(invalid)?;
        anchor = Some(last["rank"].as_str().ok_or_else(invalid)?.into());
        after = last["id"].as_i64();
        crate::notification_sources::decorate(&mut tx, &mut chunk, db.origin()).await?;
        result.extend(
            chunk
                .into_iter()
                .filter(|v| view == "history" || (v["resolved"] == true) == (view == "done")),
        );
        if result.len() >= limit as usize || count < limit as usize {
            break;
        }
    }
    let more = result.len() >= limit as usize;
    result.truncate(limit as usize);
    let next = if more {
        let last = result.last().ok_or_else(invalid)?;
        let rank = last["rank"]
            .as_str()
            .and_then(|s| s.parse::<Timestamp>().ok())
            .ok_or_else(invalid)?;
        Some(
            URL_SAFE_NO_PAD.encode(crate::file_upload::python_compact(&json!([
                crate::calendar_recurrence::iso(rank, jiff::tz::Offset::UTC),
                last["id"]
            ]))),
        )
    } else {
        None
    };
    for row in &mut result {
        row.as_object_mut().ok_or_else(invalid)?.remove("rank");
    }
    let response = json!({"items":result.into_iter().map(|r|public(SqlJson(r))).collect::<Vec<_>>(),"next":next});
    tx.commit().await?;
    Ok(Json(response))
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let method = request.method().clone();
    let uri = request.uri().clone();
    let bridge = uri.path().starts_with("/bridge/");
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        if bridge {
            None
        } else {
            Some(Scope::Area("notifications"))
        },
        "notifications",
    )
    .await?;
    let mut tx = crate::notification_preferences::begin(&db, &headers, &method, &uri).await?;
    let result = change_value(&mut tx, id, value, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn change_value(
    tx: &mut RequestTransaction,
    id: i64,
    mut value: Value,
    origin: &str,
) -> Result<Value, ApiError> {
    if id < 1 {
        return Err(invalid());
    }
    let revision = value
        .as_object_mut()
        .and_then(|v| v.remove("revision"))
        .and_then(|v| v.as_i64())
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    let fields = value
        .as_object_mut()
        .filter(|v| !v.is_empty())
        .ok_or_else(invalid)?;
    if fields.keys().any(|v| {
        !matches!(
            v.as_str(),
            "read" | "archived" | "resolved" | "snoozed_until"
        )
    }) {
        return Err(invalid());
    }
    for key in ["read", "archived", "resolved"] {
        if fields.contains_key(key) {
            let parsed = crate::drive_edit::boolean(&Value::Object(fields.clone()), key, None)?;
            fields.insert(key.into(), json!(parsed));
        }
    }
    let snooze = if fields.get("snoozed_until").is_some_and(|v| !v.is_null()) {
        Some(
            fields["snoozed_until"]
                .as_str()
                .and_then(|v| v.parse::<Timestamp>().ok())
                .ok_or_else(invalid)?,
        )
    } else {
        None
    };
    if snooze.is_some_and(|v| {
        Timestamp::now().duration_until(v) > jiff::SignedDuration::from_secs(366 * 86400)
    }) {
        return Err(invalid());
    }
    if fields.get("resolved") == Some(&json!(true)) {
        fields.entry("read").or_insert(json!(true));
    }
    if snooze.is_some_and(|v| v > Timestamp::now()) {
        fields.entry("read").or_insert(json!(false));
    }
    let original = owned(tx, id, true).await?;
    let mut projected = vec![original.clone()];
    crate::notification_sources::decorate(tx, &mut projected, origin).await?;
    if fields.get("resolved") == Some(&json!(false)) && projected[0]["source_current"] == false {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Quelle dieser Meldung ist nicht mehr aktuell. Bitte den aktuellen Stand öffnen.",
        ));
    }
    if fields.get("resolved") == Some(&json!(true)) && original["kind"] == "decision" {
        let reference = &original["origin"];
        let reference_id = reference["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok());
        let blocked=match reference["kind"].as_str(){
            Some("task")=>sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval')").bind(reference_id).fetch_one(tx.connection()).await?,
            Some("service_call")=>sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM service_calls WHERE id=$1 AND user_id=lumen_uid() AND state='pending')").bind(reference_id).fetch_one(tx.connection()).await?,
            _=>false};
        if blocked {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte zuerst die konkrete Anfrage erlauben oder ablehnen.",
            ));
        }
    }
    let same = fields.iter().all(|(key, v)| {
        if key == "snoozed_until" {
            original[key]
                .as_str()
                .and_then(|v| v.parse::<Timestamp>().ok())
                == snooze
        } else {
            original[key] == *v
        }
    });
    if same {
        return Ok(public(SqlJson(projected.remove(0))));
    }
    if original["state_revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Meldungszustand wurde auf einem anderen Gerät geändert. Bitte erneut wählen.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE notifications SET read=CASE WHEN $2 THEN $3 ELSE read END,archived=CASE WHEN $4 THEN $5 ELSE archived END,resolved=CASE WHEN $6 THEN $7 ELSE resolved END,snoozed_until=CASE WHEN $8 THEN $9::text::timestamptz ELSE snoozed_until END WHERE id=$1 AND user_id=lumen_uid() RETURNING to_jsonb(notifications)")
        .bind(id).bind(fields.contains_key("read")).bind(fields.get("read").and_then(Value::as_bool))
        .bind(fields.contains_key("archived")).bind(fields.get("archived").and_then(Value::as_bool))
        .bind(fields.contains_key("resolved")).bind(fields.get("resolved").and_then(Value::as_bool))
        .bind(fields.contains_key("snoozed_until")).bind(snooze.map(|v|v.to_string())).fetch_one(tx.connection()).await?;
    crate::events::account(tx, "notification.changed", json!({"id":id})).await?;
    let mut rows = vec![row.0];
    crate::notification_sources::decorate(tx, &mut rows, origin).await?;
    Ok(public(SqlJson(rows.remove(0))))
}

/// A browser window that can be seen says so with each of its requests (`web/src/api.ts`).
pub(crate) fn visible(headers: &HeaderMap) -> bool {
    headers.contains_key("x-lumen-visible")
}

/// The device she asked from has fetched a run that came to a stop: she has it in front of her, so what announces that
/// (`notification_delivery::publish_run`) counts as read and goes no further. Her phone says so for what it asked; a
/// page fetches in the background too, so a browser says so for what was asked in a browser and only while `visible`.
/// That another kind of device looks does not mean she holds the one that asked: what her phones hear of a question from
/// a browser as well (`notification_delivery::also_phones`) a window does not take from them while it is still to go out.
pub(crate) async fn shown(
    tx: &mut RequestTransaction,
    tasks: &[Uuid],
    visible: bool,
) -> Result<(), ApiError> {
    let seen: Vec<i64> = match tx.session.device {
        Device::Mobile(phone) => sqlx::query_scalar("UPDATE notifications n SET read=true,push_pending=false FROM tasks t WHERE t.id=ANY($1) AND coalesce((t.engine_trace->>'asked_on')::uuid,t.tool_device_id)=$2 AND t.state IN ('completed','failed','interrupted','waiting_approval') AND n.task_id=t.id AND n.user_id=lumen_uid() AND NOT n.read AND n.source_key IN ('task-result:'||t.id,'task-approval:'||t.id,'task-problem:'||t.id) RETURNING n.id")
            .bind(tasks)
            .bind(phone)
            .fetch_all(tx.connection())
            .await?,
        Device::Browser if visible => sqlx::query_scalar(concat!("UPDATE notifications n SET read=true,push_pending=false FROM tasks t WHERE t.id=ANY($1) AND t.state IN ('completed','failed','interrupted','waiting_approval') AND n.task_id=t.id AND n.user_id=lumen_uid() AND NOT n.read AND n.source_key IN ('task-result:'||t.id,'task-approval:'||t.id,'task-problem:'||t.id) AND ", crate::notification_delivery::asked_in_browser!("n.task_id"), " AND NOT (n.push_pending AND ", crate::notification_delivery::also_phones!("n"), ") RETURNING n.id"))
            .bind(tasks)
            .fetch_all(tx.connection())
            .await?,
        _ => return Ok(()),
    };
    for id in seen {
        crate::events::account(tx, "notification.changed", json!({"id":id})).await?;
    }
    Ok(())
}

pub(crate) async fn context(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let value = context_value(&db, &mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn context_value(
    db: &Database,
    tx: &mut RequestTransaction,
    id: i64,
) -> Result<Value, ApiError> {
    if !matches!(tx.session.device, Device::Browser | Device::Worker)
        && !tx.session.capabilities.iter().any(|v| v == "tasks")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Aufgaben sind für dieses Gerät nicht freigegeben.",
        ));
    }
    let original = owned(tx, id, false).await?;
    if original["origin"]["kind"] == "project" && !original["origin"]["item_id"].is_null() {
        let valid: bool = sqlx::query_scalar("SELECT lumen_project_task_reminder_current($1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
        if !valid {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Diese Aufgabe ist nicht mehr verfügbar.",
            ));
        }
    }
    if !crate::notification_sources::calendar_active(tx, std::slice::from_ref(&original))
        .await?
        .contains(&id)
    {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Terminerinnerung ist nicht mehr aktuell.",
        ));
    }
    let mut parent = Value::Null;
    let mut conversation = Value::Null;
    if let Some(task) = original["task_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
    {
        let task = crate::task_api::result(
            tx,
            task,
            db.origin(),
            crate::task_read::Columns::Conversation,
        )
        .await?;
        if task["kind"] == "assistant" {
            parent = task["id"].clone();
            conversation = task["conversation_id"].clone();
        }
    }
    let mut origin = original["origin"].clone();
    public_origin(&mut origin);
    let response = json!({"prompt":format!("{}\n\n{}\n{}",crate::outflow::HANDED_NOTICE,original["title"].as_str().unwrap_or(""),original["body"].as_str().unwrap_or("")),"parent_id":parent,"conversation_id":conversation,"origin":origin});
    Ok(response)
}
