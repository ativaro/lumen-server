//! Private immutable change proposals use the current calendar authority at approval.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_events::{self as events, Event},
    calendar_shared::{self as shared, Access},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::BTreeMap;
use uuid::Uuid;

/// What a read of an appointment shows of it and a change may name.
const FIELDS: [&str; 11] = [
    "title",
    "start",
    "end",
    "description",
    "location",
    "source_id",
    "repeat",
    "recurrence",
    "timezone",
    "reminder_minutes",
    "attendees",
];
fn fields(view: &Value) -> serde_json::Map<String, Value> {
    FIELDS
        .iter()
        .filter_map(|key| Some(((*key).to_owned(), view.get(*key)?.clone())))
        .collect()
}
/// An appointment as a read shows it, without what belongs to the whole series.
fn one_time(view: &Value) -> serde_json::Map<String, Value> {
    let mut event = fields(view);
    event.remove("repeat");
    event.remove("recurrence");
    event
}

/// The same inside a rule: a part not named stays, `null` is gone. A series ends by a count or by a date, so naming
/// one takes the other.
fn merge_rule(rule: &mut serde_json::Map<String, Value>, parts: &serde_json::Map<String, Value>) {
    for (part, value) in parts {
        if value.is_null() {
            rule.remove(part);
            continue;
        }
        match part.as_str() {
            "count" => drop(rule.remove("until")),
            "until" => drop(rule.remove("count")),
            _ => {}
        }
        rule.insert(part.clone(), value.clone());
    }
}

/// What an appointment comes to: two spellings of the same time are one.
fn gist(event: serde_json::Map<String, Value>) -> Option<Value> {
    let event: Event = serde_json::from_value(event.into()).ok()?;
    let (_, _, mut payload, start, end) = event.payload().ok()?;
    for (key, stamp) in [("start", start), ("end", end)] {
        if payload[key].as_str()?.len() > 10 {
            payload[key] = json!(stamp);
        }
    }
    Some(payload)
}

/// What a proposal is made of: a whole appointment (a new one, or a stored one as the editor sends it), or what a call
/// names of a stored one: not named stays as it is, `null` is gone.
// Made once per call and passed on at once: a box would only add an allocation.
#[allow(clippy::large_enum_variant)]
pub(crate) enum Asked {
    Whole(Event),
    Named {
        revision: i32,
        fields: BTreeMap<String, Value>,
    },
}
/// The stored appointment a proposal is about.
pub(crate) struct Target {
    pub(crate) id: Uuid,
    pub(crate) whole_series: bool,
    /// One time of a series, by its `occurrence_key`.
    pub(crate) occurrence: Option<String>,
    pub(crate) cancel: bool,
}

fn public(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    let mut result = [
        "id",
        "account_id",
        "native_calendar_id",
        "state",
        "created",
        "expires",
        "detail",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect::<serde_json::Map<_, _>>();
    for key in ["before", "after"] {
        result.insert(key.into(), row["payload"][key].clone());
    }
    result.insert(
        "source_id".into(),
        row["payload"]
            .get("source_id")
            .filter(|v| !v.is_null())
            .unwrap_or(&row["payload"]["after"]["source_id"])
            .clone(),
    );
    if row["state"] == "conflict"
        && let Some(reference) = row["payload"].get("compare_ref")
    {
        result.insert("compare_ref".into(), reference.clone());
    }
    result.into()
}
async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    Ok(())
}
pub(crate) async fn prepare_local(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    asked: Asked,
    operation: Option<Uuid>,
    mut target: Option<Target>,
) -> Result<Value, ApiError> {
    let asked = match asked {
        Asked::Whole(body) => Asked::Whole(body.normalized()?),
        named => named,
    };
    let id = match (operation, &asked) {
        (Some(id), _) => id,
        (None, Asked::Whole(body)) => body.id,
        (None, Asked::Named { .. }) => return Err(invalid()),
    };
    let part = target.as_ref().map_or_else(String::new, |target| {
        format!(
            "{}{}{}{}",
            target.id,
            if target.whole_series { "True" } else { "False" },
            target.occurrence.as_deref().unwrap_or(""),
            if target.cancel { "cancel" } else { "" }
        )
    });
    // What was asked, as it was asked: the same request finds its proposal, whatever is stored meanwhile.
    let serialized = format!(
        "{calendar}{part}{}",
        match &asked {
            Asked::Whole(body) => serde_json::to_string(body),
            Asked::Named { revision, fields } => serde_json::to_string(&(revision, fields)),
        }
        .map_err(|_| invalid())?
    );
    let digest = Sha256::digest(serialized.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    shared::guard(tx, calendar, Access::Write, false).await?;
    lock(tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let conflict = ApiError(
        StatusCode::CONFLICT,
        "Diese Vorschlagskennung wurde bereits anders verwendet.",
    );
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(conflict);
        }
        return Ok(public(old.0));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let revision = match &asked {
        Asked::Whole(body) => body.revision,
        Asked::Named { revision, .. } => *revision,
    };
    let before = if let Some(target) = &mut target {
        let row = events::row(tx, calendar, target.id)
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."))?;
        if row["payload"]["_trashed"] == true {
            return Err(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."));
        }
        if row["revision"] != revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Termin inzwischen geändert. Beide Fassungen bleiben erhalten.",
            ));
        }
        let series = row["payload"]["repeat"] != "none";
        // A read gives every appointment a key; it names one time only in a series.
        if !series {
            target.occurrence = None;
        }
        // One time of a series, or all of it: a series is never changed by a guess.
        if row["payload"]["_closed"] == true
            || series && target.occurrence.is_some() == target.whole_series
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Bei einer Serie ausdrücklich wählen: ein einzelnes Mal oder die ganze Serie.",
            ));
        }
        match &target.occurrence {
            Some(key) => {
                crate::calendar_read::local_value(tx, calendar, target.id, Some(key)).await?
            }
            None => events::public(&row, tx.session.id)?,
        }
    } else {
        Value::Null
    };
    let event = match asked {
        Asked::Whole(body) => body,
        Asked::Named {
            revision,
            fields: named,
        } => {
            let target = target.as_ref().ok_or_else(invalid)?;
            let mut event = if target.occurrence.is_some() {
                one_time(&before)
            } else {
                fields(&before)
            };
            event.insert("id".into(), json!(target.id));
            event.insert("revision".into(), json!(revision));
            let was = event.clone();
            if !target.cancel {
                // A rule belongs to its kind of repeating.
                if named
                    .get("repeat")
                    .is_some_and(|kind| event.get("repeat") != Some(kind))
                {
                    event.remove("recurrence");
                }
                for (key, value) in named {
                    if value.is_null() {
                        // Gone would be their default here: UTC, one single event. The paired computer's calls pass
                        // no schema that refuses it.
                        if key == "repeat" || key == "timezone" {
                            return Err(invalid());
                        }
                        event.remove(&key);
                    } else if key == "recurrence"
                        && let Some(parts) = value.as_object()
                        && let Some(rule) = event.get_mut(&key).and_then(Value::as_object_mut)
                    {
                        merge_rule(rule, parts);
                    } else {
                        event.insert(key, value);
                    }
                }
                if target.occurrence.is_some()
                    && event.get("repeat").is_some_and(|kind| kind != "none")
                {
                    return Err(invalid());
                }
                // Her card would not say that nothing changes, and allowing it would still pin that time of a series.
                if gist(event.clone()).is_some_and(|now| gist(was) == Some(now)) {
                    return Err(ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Der Vorschlag ändert nichts am Termin. Die neuen Angaben nennen oder zum Absagen cancel=true setzen. Ein schon offener Vorschlag bleibt, bis die Person ihn ablehnt.",
                    ));
                }
            }
            serde_json::from_value(event.into()).map_err(|_| invalid())?
        }
    };
    let (_, revision, mut after, _, _) = event.payload()?;
    // A link that stays, with a cancellation too, may lead to a mail since deleted or moved: only one named anew must
    // be there.
    if after["source_id"] != before["source_id"]
        && let Some(id) = crate::drive_edit::id(&after, "source_id")?
    {
        crate::inbox_messages::reference(tx, id, false).await?;
    }
    // Both marks stand inside `after`: a version that does not know them refuses the whole proposal at approval
    // (`Event` takes no unknown field) instead of writing one time over the whole series.
    if let Some(target) = &target {
        if target.occurrence.is_some() {
            after["occurrence_key"] = before["occurrence_key"].clone();
        }
        if target.cancel {
            after["cancelled"] = json!(true);
        }
    }
    let mut payload = json!({"before":before,"after":after});
    if let Some(target) = &target {
        payload["target_id"] = json!(target.id);
        payload["expected_revision"] = json!(revision);
    }
    let owner = crate::file_upload::Owner(tx.session.id, None);
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO calendar_proposals(id,user_id,data_owner,native_calendar_id,request_hash,payload) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_proposals)")
        .bind(id).bind(owner.sql()).bind(calendar).bind(digest).bind(SqlJson(payload)).fetch_optional(tx.connection()).await?.ok_or(conflict)?;
    Ok(public(row.0))
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct External {
    id: Uuid,
    account_id: Uuid,
    source_id: Option<Uuid>,
    calendar: String,
    #[serde(default)]
    path: String,
    #[serde(default)]
    etag: String,
    title: String,
    start: Value,
    end: Value,
    // Left out of a change of an event, its value stays.
    description: Option<String>,
    location: Option<String>,
}
impl External {
    fn normalize(mut self) -> Result<Self, ApiError> {
        let (start, _, first, day) = crate::calendar_series::occurrence(&self.start)?;
        let (end, _, last, last_day) = crate::calendar_series::occurrence(&self.end)?;
        // A new event without them has them empty.
        if self.path.is_empty() {
            self.description.get_or_insert_default();
            self.location.get_or_insert_default();
        }
        let description = self.description.as_deref().unwrap_or_default();
        let location = self.location.as_deref().unwrap_or_default();
        if day != last_day
            || last <= first
            || self.calendar.is_empty()
            || self.calendar.chars().count() > 2000
            || self.path.chars().count() > 2000
            || self.etag.chars().count() > 500
            || self.title.is_empty()
            || self.title.chars().count() > 500
            || description.chars().count() > 12000
            || location.chars().count() > 500
            || [self.title.as_str(), description, location]
                .iter()
                .any(|s| s.contains('\0'))
            || !self.path.is_empty()
                && (!(self.etag.starts_with('"') || self.etag.starts_with("W/\""))
                    || !self.etag.ends_with('"')
                    || self.etag.chars().any(|c| c < ' ' || c == '\u{7f}'))
        {
            return Err(invalid());
        }
        self.start = start;
        self.end = end;
        Ok(self)
    }
}
pub(crate) async fn propose_external(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(mut body): Json<External>,
) -> Result<Json<Value>, ApiError> {
    // The page names every field; one it leaves out is empty.
    body.description.get_or_insert_default();
    body.location.get_or_insert_default();
    shared::begin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    prepare_external(&db, crate::mail_folders::Principal::Inbox(&headers), body)
        .await
        .map(Json)
}
pub(crate) async fn prepare_external(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    body: External,
) -> Result<Value, ApiError> {
    let body = body.normalize()?;
    let raw = serde_json::to_value(&body).map_err(|_| invalid())?;
    let digest = Sha256::digest(serde_json::to_vec(&body).map_err(|_| invalid())?)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    // Its failure counts only where the token is used: a proposal already stored is answered without one.
    let store = crate::mail_oauth::Store::Calendar;
    let renewed = crate::mail_oauth::renew(db, principal, store, body.account_id).await;
    let mut tx = principal.begin(db).await?;
    let (account, cfg, target) = crate::calendar_remote::state(&mut tx, body.account_id).await?;
    if let Some(source) = body.source_id {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
    }
    lock(&mut tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Vorschlags-ID wurde bereits anders verwendet.",
            ));
        }
        let value = public(old.0);
        tx.commit().await?;
        return Ok(value);
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let service = crate::calendar_google::service(&account);
    if service.is_some() {
        crate::calendar_google::writable(&mut tx, body.account_id, &body.calendar).await?;
    }
    let token = if target.is_null() && service.is_none() {
        renewed?;
        Some(crate::calendar_oauth::access_token(&mut tx, &account).await?)
    } else {
        None
    };
    let actor = tx.session.id;
    tx.commit().await?;
    let _slot = crate::calendar_remote::slot().await?;
    let _guard = db
        .source_read_guard("calendar", body.account_id)
        .await?
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Kalenderanfrage läuft bereits.",
        ))?;
    let mut payload = tokio::time::timeout(std::time::Duration::from_secs(35), async {
        if let Some(service) = service {
            crate::calendar_google::Client::new(db, actor, service)
                .await?
                .prepare(&raw)
                .await
        } else if let Some(token) = token {
            crate::calendar_provider::Client::new(token)
                .await?
                .prepare(&raw)
                .await
        } else {
            crate::calendar_dav::Client::new(&target, &cfg)
                .await?
                .prepare(cfg["path"].as_str().ok_or_else(invalid)?, &raw)
                .await
        }
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender antwortet nicht rechtzeitig.",
        )
    })??;
    let mut tx = principal.begin(db).await?;
    let (current, _, destination) = crate::calendar_remote::state(&mut tx, body.account_id).await?;
    if current["revision"] != account["revision"]
        || current["config_cipher"] != account["config_cipher"]
        || destination != target
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto inzwischen geändert. Erneut laden.",
        ));
    }
    if let Some(source) = body.source_id {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
        payload["source_id"] = json!(source);
    }
    // Share the opaque identity used by calendar_view. The live event still needs a fresh, authorized read.
    if !target.is_null()
        && !body.path.is_empty()
        && let Some(path) = payload["path"].as_str()
    {
        let calendar_id = Uuid::new_v5(&body.account_id, body.calendar.as_bytes());
        let event_id = Uuid::new_v5(&calendar_id, format!("{path}|").as_bytes());
        payload["compare_ref"] = json!({"calendar_id":calendar_id,"event_id":event_id});
    }
    payload["account_revision"] = current["revision"].clone();
    lock(&mut tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Vorschlags-ID wurde bereits anders verwendet.",
            ));
        }
        let value = public(old.0);
        tx.commit().await?;
        return Ok(value);
    }
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO calendar_proposals(id,user_id,data_owner,account_id,request_hash,payload) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_proposals)")
        .bind(body.id).bind(crate::file_upload::Owner(actor,None).sql()).bind(body.account_id).bind(digest).bind(SqlJson(payload)).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Diese Vorschlags-ID wurde bereits anders verwendet."))?;
    let value = public(row.0);
    tx.commit().await?;
    Ok(value)
}
pub(crate) async fn propose_local(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Event>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let result = prepare_local(&mut tx, calendar, Asked::Whole(body), None, None).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn propose_collection(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    Json(mut input): Json<Value>,
) -> Result<Json<Value>, ApiError> {
    let fields = input.as_object_mut().ok_or_else(invalid)?;
    let path = fields.remove("path").unwrap_or(json!(""));
    let etag = fields.remove("etag").unwrap_or(json!(""));
    let event: Event = serde_json::from_value(input).map_err(|_| invalid())?;
    let (id, _, mut values, _, _) = event.payload_with_title_limit(500)?;
    if values["repeat"] != "none"
        || values["reminder_minutes"] != 0
        || values["attendees"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Serien, Einladungen und Anbietererinnerungen im ursprünglichen Kalender bearbeiten.",
        ));
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let selected = crate::calendar_view::collection(&mut tx, calendar)
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Externer Kalender nicht verfügbar.",
        ))?;
    if selected["writable"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Kalender ist nur zum Ansehen freigegeben.",
        ));
    }
    tx.commit().await?;
    let fields = values.as_object_mut().ok_or_else(invalid)?;
    for key in [
        "repeat",
        "recurrence",
        "timezone",
        "reminder_minutes",
        "attendees",
    ] {
        fields.remove(key);
    }
    fields.insert("id".into(), json!(id));
    fields.insert("account_id".into(), selected["account_id"].clone());
    fields.insert("calendar".into(), selected["path"].clone());
    fields.insert("path".into(), path);
    fields.insert("etag".into(), etag);
    let body = serde_json::from_value(values).map_err(|_| invalid())?;
    propose_external(State(db), headers, Json(body)).await
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Change {
    request_id: Uuid,
    event: Event,
    #[serde(default)]
    whole_series: bool,
}
pub(crate) async fn propose_change(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Change>,
) -> Result<Json<Value>, ApiError> {
    if body.event.id != id {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die Zielkennung stimmt nicht zum Termin.",
        ));
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let result = prepare_local(
        &mut tx,
        calendar,
        Asked::Whole(body.event),
        Some(body.request_id),
        Some(Target {
            id,
            whole_series: body.whole_series,
            occurrence: None,
            cancel: false,
        }),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::GET).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    sqlx::query("UPDATE calendar_proposals SET state='uncertain' WHERE user_id=lumen_uid() AND state='sending' AND started<now()-interval '2 minutes'")
        .execute(tx.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE user_id=lumen_uid() ORDER BY created DESC LIMIT 100").fetch_all(tx.connection()).await?;
    let mut proposals: Vec<_> = rows.into_iter().map(|row| public(row.0)).collect();
    crate::chat_meeting_dates::show_moves(
        &mut tx,
        proposals.iter_mut().filter_map(|p| p.get_mut("before")),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!(proposals)))
}
pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    if sqlx::query("UPDATE calendar_proposals SET state='declined' WHERE id=$1 AND user_id=lumen_uid() AND state='pending'").bind(id).execute(tx.connection()).await?.rows_affected() != 1 {
        return Err(ApiError(StatusCode::CONFLICT, "Dieser Vorschlag ist nicht mehr offen."));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(approve_action(db, id, headers))
        .await
        .map(Json)
}
async fn approve_action(db: Database, id: Uuid, headers: HeaderMap) -> Result<Value, ApiError> {
    // The account's token first: the transaction below stays open while the calendar is locked.
    let mut first = shared::begin(&db, &headers, &Method::POST).await?;
    let account: Option<Option<Uuid>> = sqlx::query_scalar(
        "SELECT account_id FROM calendar_proposals WHERE id=$1 AND user_id=lumen_uid() AND state='pending'",
    )
    .bind(id)
    .fetch_optional(first.connection())
    .await?;
    let actor = first.session.id;
    first.commit().await?;
    if let Some(Some(account)) = account {
        let person = crate::mail_folders::Principal::Actor(actor);
        crate::mail_oauth::renew(&db, person, crate::mail_oauth::Store::Calendar, account).await?;
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    // The calendar is written in her name: through her desktop only with her key (`task_approvals::needs_key`).
    crate::task_approvals::needs_key(&mut tx).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid() AND state='pending' AND expires>now() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist nicht mehr offen.",
        ))?
        .0;
    if crate::drive_edit::id(&row, "native_calendar_id")?.is_none() {
        let account_id = crate::drive_edit::id(&row, "account_id")?.ok_or_else(invalid)?;
        let (account, cfg, target) = crate::calendar_remote::state(&mut tx, account_id).await?;
        if row["payload"]
            .get("account_revision")
            .is_some_and(|v| *v != account["revision"])
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Kalenderkonto inzwischen geändert. Erneut vorbereiten.",
            ));
        }
        if let Some(source) = crate::drive_edit::id(&row["payload"], "source_id")? {
            crate::inbox_messages::reference(&mut tx, source, false).await?;
        }
        let actor = tx.session.id;
        let service = crate::calendar_google::service(&account);
        let token = if target.is_null() && service.is_none() {
            Some(crate::calendar_oauth::access_token(&mut tx, &account).await?)
        } else {
            None
        };
        let _slot = crate::calendar_remote::slot().await?;
        let _guard = db
            .source_read_guard("calendar", account_id)
            .await?
            .ok_or(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Eine Kalenderanfrage läuft bereits.",
            ))?;
        sqlx::query("UPDATE calendar_proposals SET state='sending',started=now() WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let effect = async {
            let mut proof = shared::begin(&db, &headers, &Method::POST).await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='45s'")
                .execute(proof.connection())
                .await?;
            let (current, _, destination) =
                crate::calendar_remote::state(&mut proof, account_id).await?;
            if current["revision"] != account["revision"]
                || current["config_cipher"] != account["config_cipher"]
                || destination != target
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Kalenderkonto inzwischen geändert. Erneut laden.",
                ));
            }
            if let Some(source) = crate::drive_edit::id(&row["payload"], "source_id")? {
                crate::inbox_messages::reference(&mut proof, source, false).await?;
            }
            if let Some(service) = service {
                // The connection reads itself anew in transactions of its own: none of ours stays open over them.
                proof.commit().await?;
                return match crate::calendar_google::Client::new(&db, actor, service).await {
                    Ok(mut client) => client.apply(&row["payload"]).await,
                    // Nothing was sent.
                    Err(_) => Ok(409),
                };
            }
            let code = if let Some(token) = token {
                crate::calendar_provider::Client::new(token)
                    .await?
                    .apply(&row["payload"])
                    .await?
            } else {
                crate::calendar_dav::Client::new(&target, &cfg)
                    .await?
                    .apply(cfg["path"].as_str().ok_or_else(invalid)?, &row["payload"])
                    .await?
            };
            proof.commit().await?;
            Ok::<_, ApiError>(code)
        };
        let status = match tokio::time::timeout(std::time::Duration::from_secs(35), effect).await {
            Ok(Ok(200 | 201 | 204)) => "accepted",
            Ok(Ok(403 | 404 | 409 | 412)) => "conflict",
            Ok(Err(error)) if matches!(error.0.as_u16(), 403 | 404 | 409 | 412) => "conflict",
            _ => "uncertain",
        };
        db.calendar_outcome(id, actor, status).await?;
        // The write and its outcome stand; a cache that stays for five minutes is no reason to say otherwise.
        if service.is_some()
            && let Err(error) = crate::calendar_google::stale(&db, actor, account_id).await
        {
            crate::worker::log("sync.calendar_failed", &error.0.as_u16().to_string());
        }
        return Ok(json!({"id":id,"state":status}));
    }
    let calendar = crate::drive_edit::id(&row, "native_calendar_id")?.ok_or_else(invalid)?;
    if let Some(source) = crate::drive_edit::id(&row["payload"], "source_id")? {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
    }
    let target = crate::drive_edit::id(&row["payload"], "target_id")?;
    let revision = row["payload"]
        .get("expected_revision")
        .and_then(Value::as_i64)
        .unwrap_or(1);
    let revision = i32::try_from(revision).map_err(|_| invalid())?;
    let mut after = row["payload"]["after"].clone();
    let marks = after.as_object_mut().ok_or_else(invalid)?;
    let cancel = marks.remove("cancelled") == Some(json!(true));
    let occurrence = marks.remove("occurrence_key");
    let mut series = None;
    if let Some((target, key)) = target.zip(occurrence.as_ref().and_then(Value::as_str)) {
        // What counts is that this time is still as she saw it: another one of the series may have changed since, as
        // when she allows two of them one after the other.
        let stored = events::row(&mut tx, calendar, target)
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."))?;
        let now = crate::calendar_read::local_value(&mut tx, calendar, target, Some(key)).await?;
        if one_time(&now) != one_time(&row["payload"]["before"]) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Termin inzwischen geändert. Beide Fassungen bleiben erhalten.",
            ));
        }
        let revision = stored["revision"]
            .as_i64()
            .and_then(|n| i32::try_from(n).ok())
            .ok_or_else(invalid)?;
        let event = (!cancel)
            .then(|| Event::from_payload(&after, target, revision))
            .transpose()?;
        let change = crate::calendar_series::Change::one(id, revision, key, event);
        // Her way back starts from the series as it stands now.
        series = Some(crate::calendar_series::apply(&mut tx, calendar, target, change).await?);
    } else if let Some(target) = target.filter(|_| cancel) {
        events::move_to_bin(&mut tx, calendar, target, revision, false).await?;
    } else {
        let event = Event::from_payload(&after, target.unwrap_or(id), revision)?;
        events::save(&mut tx, calendar, event, target.is_some()).await?;
    }
    // A new event Lumen proposed in a run about a message leads back to it from her yes on: the proposal is the call's
    // own id, so its run is found by it.
    if target.is_none()
        && let Some(task) = sqlx::query_scalar::<_, Uuid>(
            "SELECT task_id FROM assistant_tool_calls WHERE id=$1 AND actor_id=lumen_uid()",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
    {
        crate::chat_links::made_in_run(&mut tx, task, "event", id).await?;
    }
    sqlx::query("UPDATE calendar_proposals SET state='accepted' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let mut done = json!({"id":id,"state":"accepted"});
    if let Some(mut series) = series {
        done["event"] = series["event"].take();
    }
    Ok(done)
}
