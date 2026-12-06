//! Outbound-only desktop requests: one file, a fixed app, a system snapshot, Wake-on-LAN or a
//! bounded management operation. No local paths or executable commands; ownership is never inferred.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    devices_registry::{identity, owner_for, parse},
    file_read,
    file_upload::Owner,
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::{PgConnection, types::Json as SqlJson};
use std::net::Ipv4Addr;
use uuid::Uuid;

/// How long a request stays open that a tool call of a run waits for (a folder or file of the computer, a command it
/// was allowed to run): the queue of the computer ends the wait with its answer or with this time, which has to pass
/// before the call ends (`tool_host::CALL`, its wait for a place included), or the run ends with it.
pub(crate) const WAITED_FOR: std::time::Duration = std::time::Duration::from_secs(90);
const _: () = assert!(
    WAITED_FOR.as_secs() + crate::tool_host::PLACE_WAIT.as_secs()
        < crate::tool_host::CALL.as_secs()
);

pub(crate) const FULL: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Es warten bereits fünf Desktop-Anfragen.",
);
pub(crate) const ONCE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Jeden Desktop nur einmal auswählen.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Anfrage nicht gefunden.");
const CHANGED: ApiError = ApiError(StatusCode::NOT_FOUND, "Die Anfrage wurde geändert.");
const EXPIRED: ApiError = ApiError(StatusCode::GONE, "Die Desktop-Anfrage ist abgelaufen.");
const DONE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Anfrage ist bereits bearbeitet.",
);
const FILE_CHANGED: ApiError = ApiError(StatusCode::CONFLICT, "Die Dateianfrage wurde geändert.");
const SERVICES: [&str; 3] = [
    "lumen-server-connector.service",
    "lumen-watch.service",
    "lumen-jobs.service",
];
const STATES: &[&str] = &[
    "active",
    "inactive",
    "failed",
    "activating",
    "deactivating",
    "unknown",
];
pub(crate) const OPERATIONS: &[&str] = &[
    "restart-jobs",
    "restart-watch",
    "services",
    "update-apply",
    "update-check",
];

/// Signed internal callers (agent tools, the Python MCP mount, the schedule tick) act as the
/// ticket's account on exactly the signed method and path; everyone else is a session owner.
pub(crate) async fn caller(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
    uri: &Uri,
    mobile: bool,
) -> Result<RequestTransaction, ApiError> {
    let mut values = headers.get_all("x-lumen-device-tool").iter();
    let Some(value) = values.next() else {
        return owner_for(db, headers, &method, mobile).await;
    };
    const DENIED: ApiError = ApiError(StatusCode::FORBIDDEN, "Ungültiger Geräteauftrag.");
    #[derive(Deserialize)]
    struct Ticket {
        purpose: String,
        actor: Uuid,
        method: String,
        path: String,
    }
    let raw = value.to_str().map_err(|_| DENIED)?;
    let ticket: Ticket =
        serde_json::from_value(crate::service_config::ticket(raw, 60)?).map_err(|_| DENIED)?;
    if values.next().is_some()
        || ticket.purpose != "device-tool"
        || ticket.method != method.as_str()
        || ticket.path != uri.path()
        || uri.query().is_some()
    {
        return Err(DENIED);
    }
    Ok(db.mcp_actor(ticket.actor).await?)
}

/// The paired desktop of a bridge request; `capability` as the historic `require` checks.
pub(crate) async fn paired(
    db: &Database,
    headers: &HeaderMap,
    capabilities: &[&str],
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let tx = db
        .begin_paired(headers, capabilities.first().copied())
        .await?;
    let Device::Paired(device) = tx.session.device else {
        return Err(crate::access::Error::Device.into());
    };
    require(&tx, &capabilities[capabilities.len().min(1)..])?;
    Ok((tx, device))
}

pub(crate) fn require(tx: &RequestTransaction, capabilities: &[&str]) -> Result<(), ApiError> {
    if capabilities
        .iter()
        .all(|c| tx.session.capabilities.iter().any(|v| v == c))
    {
        Ok(())
    } else {
        Err(crate::access::Error::DeviceCapability.into())
    }
}

/// Per-account receipt lock: diagnostics, wake requests, management and schedules serialize here.
pub(crate) async fn lock_account(conn: &mut PgConnection, user: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("device-receipts:{user}"))
        .execute(conn)
        .await?;
    Ok(())
}

pub(crate) async fn rows(
    conn: &mut PgConnection,
    sql: &'static str,
    user: Uuid,
    key: &str,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(user)
        .bind(key)
        .fetch_all(conn)
        .await?;
    Ok(rows.into_iter().map(|r| r.0).collect())
}

fn uuid(value: &Value) -> Option<Uuid> {
    value.as_str().and_then(|v| Uuid::parse_str(v).ok())
}

fn query_uuid(uri: &Uri, name: &str) -> Result<Option<Uuid>, ApiError> {
    let mut value = None;
    for (key, raw) in form_urlencoded::parse(uri.query().unwrap_or("").as_bytes()) {
        if key == name {
            value = Some(Uuid::parse_str(&raw).map_err(|_| invalid())?);
        }
    }
    Ok(value)
}

pub(crate) async fn history(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::GET, true).await?;
    let device = query_uuid(&uri, "device_id")?;
    let user = tx.session.id;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('expired',expires<=now() AND state IN ('pending','claimed')) FROM desktop_actions a WHERE user_id=$1 AND app IS DISTINCT FROM 'computer' AND app IS DISTINCT FROM 'computer_effect' AND NOT dismissed AND ($2::uuid IS NULL OR device_id=$2 OR wake_target=$2) ORDER BY created DESC LIMIT 50")
        .bind(user).bind(device).fetch_all(tx.registry().await?).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

pub(crate) async fn dismiss(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::POST, true).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let row: Option<(String, bool)> = sqlx::query_as(
        "SELECT state,expires<=now() FROM desktop_actions WHERE id=$1 AND user_id=$2 FOR UPDATE",
    )
    .bind(id)
    .bind(user)
    .fetch_optional(&mut *conn)
    .await?;
    let (state, expired) = row.ok_or(MISSING)?;
    if !matches!(state.as_str(), "failed" | "declined")
        && !(expired && matches!(state.as_str(), "pending" | "claimed"))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Nur erfolglose Versuche können entfernt werden.",
        ));
    }
    // Keep execution receipts and request IDs so retries cannot execute twice.
    sqlx::query("UPDATE desktop_actions SET dismissed=true WHERE id=$1")
        .bind(id)
        .execute(&mut *conn)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn pending(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let waiting = uri.query() == Some("wait=1");
    let until = tokio::time::Instant::now() + std::time::Duration::from_secs(8);
    let (device, mut rows) = pending_now(&db, &headers).await?;
    if let Some(device) = device {
        while waiting && rows.is_empty() && tokio::time::Instant::now() < until {
            tokio::time::sleep(std::time::Duration::from_secs(1)).await;
            let mut tx = db.registry_transaction().await?;
            let any:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM desktop_actions WHERE device_id=$1 AND state='pending' AND expires>clock_timestamp())")
                .bind(device).fetch_one(&mut *tx).await?;
            tx.commit().await?;
            if any {
                rows = pending_now(&db, &headers).await?.1;
            }
        }
    }
    Ok(Json(json!(rows)))
}

async fn pending_now(
    db: &Database,
    headers: &HeaderMap,
) -> Result<(Option<Uuid>, Vec<Value>), ApiError> {
    let (mut tx, device) = paired(db, headers, &[]).await?;
    let has = |name: &str| tx.session.capabilities.iter().any(|v| v == name);
    if !has("desktop") {
        tx.commit().await?;
        return Ok((None, vec![]));
    }
    let flags = (
        has("artifacts"),
        has("wake"),
        has("manage") || has("system_read"),
        has("system_read"),
    );
    let user = tx.session.id;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'app',app) FROM desktop_actions WHERE device_id=$1 AND user_id=$2 AND state='pending' AND expires>now() AND (app IS DISTINCT FROM 'computer' OR EXISTS(SELECT FROM live_computer_actions live WHERE live.id=desktop_actions.id)) AND (app IS NOT NULL OR $3) AND (app IS DISTINCT FROM 'wake' OR $4) AND (app IS DISTINCT FROM 'management' OR $5) AND (app IS DISTINCT FROM 'system_snapshot' OR $6) ORDER BY created LIMIT 5")
        .bind(device).bind(user).bind(flags.0).bind(flags.1).bind(flags.2).bind(flags.3)
        .fetch_all(tx.registry().await?).await?;
    tx.commit().await?;
    Ok((Some(device), rows.into_iter().map(|r| r.0).collect()))
}

/// The locked request of this desktop with every grant it depends on rechecked.
async fn record(tx: &mut RequestTransaction, id: Uuid, device: Uuid) -> Result<Value, ApiError> {
    require(tx, &["desktop"])?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('valid',a.expires>now()) FROM desktop_actions a WHERE a.id=$1 AND a.device_id=$2 AND a.user_id=$3 FOR UPDATE OF a")
        .bind(id).bind(device).bind(user).fetch_optional(&mut *conn).await?.ok_or(MISSING)?;
    let mut row = row.0;
    if row["app"] == "computer" {
        crate::computer::validate(tx.registry().await?, user, id, None).await?;
    }
    if row["app"] == "computer_effect" {
        row["effect"] =
            crate::computer_effect::delivery(tx.registry().await?, &row, user, device).await?;
    }
    if row["app"] == "system_snapshot" {
        require(tx, &["system_read"])?;
    }
    if row["app"] == "management" {
        crate::device_management::validate_action(tx.registry().await?, &row).await?;
    }
    if row["app"] == "wake" {
        require(tx, &["wake"])?;
        let current: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND wake_profile=$3)")
            .bind(uuid(&row["wake_target"])).bind(user).bind(SqlJson(&row["wake_profile"]))
            .fetch_one(tx.registry().await?).await?;
        if !current {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Die Weckfreigabe ist nicht mehr aktuell.",
            ));
        }
    }
    if !row["file_id"].is_null() {
        require(tx, &["artifacts"])?;
    }
    if row["valid"] != true {
        return Err(EXPIRED);
    }
    for key in ["name", "mime", "size", "sha256"] {
        row[key] = Value::Null;
    }
    Ok(row)
}

async fn live(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let valid: bool = sqlx::query_scalar("SELECT $1::text::timestamptz>clock_timestamp()")
        .bind(row["expires"].as_str())
        .fetch_one(tx.connection())
        .await?;
    if valid { Ok(()) } else { Err(EXPIRED) }
}

/// An artifact consumer's real reader and source grant, held through its decision.
async fn consumer_file(
    tx: &mut RequestTransaction,
    origin: &str,
    file: Uuid,
) -> Result<Value, ApiError> {
    tx.actor_role().await?;
    let binding = file_read::binding(tx, file).await?;
    crate::task_read::check_reader(tx, origin).await?;
    let (row, _) = file_read::file(tx, file, binding, origin).await?;
    let scope = crate::photo_publish::owner(&row)?;
    let direct: bool =
        sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner) IS NOT NULL")
            .bind(scope.sql())
            .fetch_one(tx.connection())
            .await?;
    if direct {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
            .bind(scope.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, "Die Dateifreigabe wurde entzogen."))?;
    } else {
        // The same owner lock serializes individual share revocation and folder moves.
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(scope.sql())
            .execute(tx.connection())
            .await?;
    }
    let sql = if direct {
        "SELECT id FROM files WHERE id=$1 FOR SHARE"
    } else {
        "SELECT id FROM files WHERE id=$1"
    };
    sqlx::query_scalar::<_, Uuid>(sql)
        .bind(file)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."))?;
    let (current, _) = file_read::file(tx, file, binding, origin).await?;
    if current["data_owner"] != row["data_owner"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Dateibereich wurde während des Lesens geändert.",
        ));
    }
    crate::task_read::check_reader(tx, origin).await?;
    file_read::same_binding(tx, file, binding).await?;
    Ok(current)
}

/// One request of this desktop; a file request keeps its reader grant until `finish`.
async fn action_record(
    db: &Database,
    tx: &mut RequestTransaction,
    device: Uuid,
    id: Uuid,
) -> Result<Value, ApiError> {
    require(tx, &["desktop"])?;
    let user = tx.session.id;
    let candidate: Option<(Option<Uuid>, Option<String>)> = sqlx::query_as(
        "SELECT file_id,app FROM desktop_actions WHERE id=$1 AND device_id=$2 AND user_id=$3",
    )
    .bind(id)
    .bind(device)
    .bind(user)
    .fetch_optional(tx.registry().await?)
    .await?;
    let (file, app) = candidate.ok_or(MISSING)?;
    let Some(file) = file else {
        let row = record(tx, id, device).await?;
        if !row["file_id"].is_null() || row["app"].as_str() != app.as_deref() {
            return Err(CHANGED);
        }
        return Ok(row);
    };
    consumer_file(tx, db.origin(), file).await?;
    let mut row = record(tx, id, device).await?;
    if uuid(&row["file_id"]) != Some(file) || !row["app"].is_null() {
        return Err(CHANGED);
    }
    let current = consumer_file(tx, db.origin(), file).await?;
    live(tx, &row).await?;
    for key in ["name", "mime", "size", "sha256"] {
        row[key] = current[key].clone();
    }
    Ok(row)
}

/// A file request's grant must still hold after its change, inside the same transaction.
async fn finish(db: &Database, tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    if let Some(file) = uuid(&row["file_id"]) {
        consumer_file(tx, db.origin(), file).await?;
        live(tx, row).await?;
    }
    Ok(())
}

/// The connector submits the names. Only the watched task may fetch them back from the server.
fn bridge_response(mut row: Value) -> Value {
    if row["app"] == "computer" {
        row["result"] = Value::Null;
        if let Some(fields) = row.as_object_mut() {
            fields.remove("run_backend");
            fields.remove("run_backend_start");
        }
    }
    row
}

pub(crate) async fn preview(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &[]).await?;
    let id = identity(&id)?;
    let row = action_record(&db, &mut tx, device, id).await?;
    finish(&db, &mut tx, &row).await?;
    tx.commit().await?;
    Ok(Json(bridge_response(row)))
}

fn literal<'a>(value: &'a Value, allowed: &[&str]) -> Result<&'a str, ApiError> {
    value
        .as_str()
        .filter(|v| allowed.contains(v))
        .ok_or_else(invalid)
}

fn revision(value: &Value) -> Result<i64, ApiError> {
    value.as_i64().filter(|v| *v >= 1).ok_or_else(invalid)
}

fn object(value: &Value) -> Result<&Map<String, Value>, ApiError> {
    value.as_object().ok_or_else(invalid)
}

fn only(map: &Map<String, Value>, keys: &[&str]) -> Result<(), ApiError> {
    if map.keys().all(|k| keys.contains(&k.as_str())) {
        Ok(())
    } else {
        Err(invalid())
    }
}

pub(crate) async fn progress(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &[]).await?;
    let id = identity(&id)?;
    let body: Value = parse(&body)?;
    let map = object(&body)?;
    only(map, &["revision", "checks", "current"])?;
    let revision = revision(&body["revision"])?;
    let mut checks = Map::new();
    for (name, check) in object(&body["checks"])? {
        literal(&json!(name), &SERVICES)?;
        let fields = object(check)?;
        only(fields, &["state", "load", "expected"])?;
        let value = json!({
            "state": literal(&check["state"], STATES)?,
            "load": literal(&check["load"], &["loaded", "not-found", "error", "unknown"])?,
            "expected": literal(&check["expected"], &["running", "optional", "on-demand", "unknown"])?,
        });
        checks.insert(name.clone(), value);
    }
    let current = match &body["current"] {
        Value::Null => None,
        value => Some(literal(value, &SERVICES)?),
    };
    let count = checks.len();
    if !SERVICES[..count.min(3)]
        .iter()
        .all(|s| checks.contains_key(*s))
        || current != SERVICES.get(count).copied()
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültiger Prüffortschritt.",
        ));
    }
    let row = action_record(&db, &mut tx, device, id).await?;
    if row["app"] != "management" || row["management"]["operation"] != "services" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Aktion unterstützt keinen Prüffortschritt.",
        ));
    }
    if row["state"] != "claimed" || row["revision"] != revision {
        return Err(DONE);
    }
    if let Some(previous) = row["progress"]["checks"].as_object()
        && previous
            .iter()
            .any(|(name, value)| checks.get(name) != Some(value))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bereits gemeldete Prüfergebnisse dürfen sich nicht ändern.",
        ));
    }
    sqlx::query("UPDATE desktop_actions SET progress=$1,updated=now() WHERE id=$2")
        .bind(SqlJson(json!({"checks":checks,"current":current})))
        .bind(id)
        .execute(tx.registry().await?)
        .await?;
    finish(&db, &mut tx, &row).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

fn bounded_int(value: &Value, min: i64, max: i64, optional: bool) -> Result<Value, ApiError> {
    match value {
        Value::Null if optional => Ok(Value::Null),
        _ => value
            .as_i64()
            .filter(|v| (min..=max).contains(v))
            .map(Value::from)
            .ok_or_else(invalid),
    }
}

fn bounded_float(value: &Value, max: f64) -> Result<Value, ApiError> {
    match value {
        Value::Null => Ok(Value::Null),
        _ => value
            .as_f64()
            .filter(|v| (0.0..=max).contains(v))
            .map(Value::from)
            .ok_or_else(invalid),
    }
}

/// Pydantic `SystemSnapshot | ManagementResult`, dumped in JSON mode; `true` marks management.
fn device_result(value: &Value) -> Result<Option<(Value, bool)>, ApiError> {
    if value.is_null() {
        return Ok(None);
    }
    let map = object(value)?;
    let snapshot = || -> Result<Value, ApiError> {
        only(
            map,
            &[
                "measured",
                "cpu",
                "cores",
                "memory_total",
                "memory_used",
                "disk_total",
                "disk_used",
                "receive",
                "send",
            ],
        )?;
        let measured = crate::note_capture::local_time(&value["measured"])?.to_string();
        let large = 1_i64 << 60;
        Ok(json!({
            "measured": measured,
            "cpu": bounded_float(&value["cpu"], 100.0)?,
            "cores": bounded_int(&value["cores"], 1, 65536, false)?,
            "memory_total": bounded_int(&value["memory_total"], 0, large, true)?,
            "memory_used": bounded_int(&value["memory_used"], 0, large, true)?,
            "disk_total": bounded_int(&value["disk_total"], 0, large, true)?,
            "disk_used": bounded_int(&value["disk_used"], 0, large, true)?,
            "receive": bounded_float(&value["receive"], 1e15)?,
            "send": bounded_float(&value["send"], 1e15)?,
        }))
    };
    if let Ok(result) = snapshot() {
        return Ok(Some((result, false)));
    }
    only(map, &["operation", "version", "services"])?;
    let version = match &value["version"] {
        Value::Null => Value::Null,
        Value::String(v) if checked_revision(v) => json!(v),
        _ => return Err(invalid()),
    };
    let mut services = Map::new();
    if let Some(given) = map.get("services") {
        for (name, state) in object(given)? {
            literal(&json!(name), &SERVICES)?;
            services.insert(name.clone(), json!(literal(state, STATES)?));
        }
    }
    Ok(Some((
        json!({"operation":literal(&value["operation"], OPERATIONS)?,"version":version,"services":services}),
        true,
    )))
}

pub(crate) fn checked_revision(value: &str) -> bool {
    value.len() == 40
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

pub(crate) async fn decision(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &[]).await?;
    let id = identity(&id)?;
    let body: Value = parse(&body)?;
    object(&body)?;
    let revision = revision(&body["revision"])?;
    let state = literal(
        &body["state"],
        &["claimed", "completed", "declined", "failed"],
    )?;
    let row = action_record(&db, &mut tx, device, id).await?;
    let computer = row["app"] == "computer";
    let effect = row["app"] == "computer_effect";
    let private = if effect && state == "completed" {
        Some(crate::computer_effect::output(&body["result"])?)
    } else {
        None
    };
    let result = if effect {
        if private.is_none() && !body["result"].is_null() {
            return Err(invalid());
        }
        None
    } else if computer && row["run_request"]["operation"] == "preview" {
        if body["result"].is_null() {
            None
        } else {
            Some((crate::computer_effect::snapshot(&body["result"])?, false))
        }
    } else if computer {
        crate::computer::result(&body["result"], &row["run_request"])?.map(|v| (v, false))
    } else {
        device_result(&body["result"])?
    };
    let bad = |text| ApiError(StatusCode::BAD_REQUEST, text);
    let management = row["app"] == "management";
    let plan = &row["management"];
    if let Some((value, kind)) = &result {
        if management != *kind {
            return Err(bad("Unpassendes Geräteergebnis."));
        }
        if management && value["operation"] != plan["operation"] {
            return Err(bad("Unpassende Verwaltungsaktion."));
        }
        if management && plan["operation"] == "update-apply" && value["version"] != plan["revision"]
        {
            return Err(bad(
                "Die Update-Version stimmt nicht mit dem Auftrag überein.",
            ));
        }
    }
    let expected =
        (row["app"] == "system_snapshot" || management || computer) && state == "completed";
    if expected != result.is_some() {
        return Err(bad(
            "Diese Desktop-Anfrage benötigt einen passenden Systemstatus.",
        ));
    }
    let result = result.map(|(value, _)| value);
    if state == "completed" && !row["progress"].is_null() {
        let checks = row["progress"]["checks"].as_object();
        let reported: Option<Map<String, Value>> = checks.map(|c| {
            c.iter()
                .map(|(k, v)| (k.clone(), v["state"].clone()))
                .collect()
        });
        if checks.is_none_or(|c| c.len() != SERVICES.len())
            || result.as_ref().map(|r| r["services"].as_object().cloned()) != Some(reported)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Diensteprüfung ist noch nicht vollständig.",
            ));
        }
    }
    let stored = result.clone().unwrap_or(Value::Null);
    if row["revision"] == revision + 1 && row["state"] == state && row["result"] == stored {
        if let Some(value) = &private {
            let call = uuid(&row["effect_call"]).ok_or_else(invalid)?;
            let same: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT FROM desktop_effects WHERE call_id=$1 AND device_id=$2 AND decided_by=$3 AND private_result=$4)",
            )
            .bind(call)
            .bind(device)
            .bind(tx.session.id)
            .bind(SqlJson(value))
            .fetch_one(tx.registry().await?)
            .await?;
            if !same {
                return Err(DONE);
            }
        }
        finish(&db, &mut tx, &row).await?;
        tx.commit().await?;
        let mut replay = row;
        replay["replayed"] = json!(true);
        return Ok(Json(bridge_response(replay)));
    }
    let previous = if matches!(state, "claimed" | "declined") {
        "pending"
    } else {
        "claimed"
    };
    if row["state"] != previous || row["revision"] != revision {
        return Err(DONE);
    }
    let user = tx.session.id;
    let updated: SqlJson<Value> = sqlx::query_scalar("UPDATE desktop_actions SET state=$1,result=$2,revision=revision+1,updated=now(),expires=CASE WHEN $1='claimed' AND management->>'task_approval'='true' THEN now()+interval '30 minutes' ELSE expires END WHERE id=$3 AND user_id=$4 AND device_id=$5 RETURNING to_jsonb(desktop_actions)")
        .bind(state).bind(result.map(SqlJson)).bind(id).bind(user).bind(device)
        .fetch_one(tx.registry().await?).await?;
    if let Some(value) = private {
        let call = uuid(&row["effect_call"]).ok_or_else(invalid)?;
        let n=sqlx::query("UPDATE desktop_effects SET private_result=$1 WHERE call_id=$2 AND device_id=$3 AND decided_by=$4 AND private_result IS NULL")
            .bind(SqlJson(value)).bind(call).bind(device).bind(user).execute(tx.registry().await?).await?.rows_affected();
        if n != 1 {
            return Err(CHANGED);
        }
    }
    finish(&db, &mut tx, &row).await?;
    tx.commit().await?;
    Ok(Json(bridge_response(updated.0)))
}

pub(crate) async fn queue_room(conn: &mut PgConnection, device: Uuid) -> Result<(), ApiError> {
    let waiting: i64 = sqlx::query_scalar("SELECT count(*) FROM desktop_actions WHERE device_id=$1 AND state='pending' AND expires>now()")
        .bind(device).fetch_one(&mut *conn).await?;
    if waiting >= 5 {
        return Err(FULL);
    }
    Ok(())
}

/// Queue one fixed app or snapshot on an own desktop; at most five pending requests.
pub(crate) async fn enqueue(
    conn: &mut PgConnection,
    device: Uuid,
    app: &str,
    user: Uuid,
    batch: Option<Uuid>,
) -> Result<Value, ApiError> {
    enqueue_bound(conn, device, app, user, batch, None).await
}

pub(crate) async fn enqueue_effect(
    conn: &mut PgConnection,
    device: Uuid,
    user: Uuid,
    call: Uuid,
) -> Result<Value, ApiError> {
    enqueue_bound(conn, device, "computer_effect", user, None, Some(call)).await
}

async fn enqueue_bound(
    conn: &mut PgConnection,
    device: Uuid,
    app: &str,
    user: Uuid,
    batch: Option<Uuid>,
    effect: Option<Uuid>,
) -> Result<Value, ApiError> {
    let capabilities: Vec<String> = sqlx::query_scalar("SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND 'desktop'=ANY(capabilities) FOR UPDATE")
        .bind(device).bind(user).fetch_optional(&mut *conn).await?
        .ok_or(ApiError(StatusCode::FORBIDDEN, "Dieser Desktop ist nicht freigegeben."))?;
    if app == "system_snapshot" && !capabilities.iter().any(|c| c == "system_read") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Systemabfragen sind in der Serververbindung deaktiviert.",
        ));
    }
    queue_room(conn, device).await?;
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO desktop_actions(id,user_id,device_id,app,batch_id,effect_call,expires) VALUES($1,$2,$3,$4,$5,$6,now()+CASE WHEN $6::uuid IS NULL THEN interval '5 minutes' ELSE make_interval(secs=>$7) END) RETURNING to_jsonb(desktop_actions)")
        .bind(Uuid::new_v4()).bind(user).bind(device).bind(app).bind(batch).bind(effect).bind(WAITED_FOR.as_secs_f64())
        .fetch_one(&mut *conn).await?;
    Ok(row.0)
}

pub(crate) fn launch_app(value: &Value) -> Result<&str, ApiError> {
    literal(&value["app"], &["system", "system_snapshot"])
}

pub(crate) async fn launch(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::POST, &uri, false).await?;
    let id = identity(&id)?;
    let body: Value = parse(&body)?;
    object(&body)?;
    let app = launch_app(&body)?;
    let user = tx.session.id;
    let row = enqueue(tx.registry().await?, id, app, user, None).await?;
    tx.commit().await?;
    Ok(Json(row))
}

pub(crate) async fn status_of(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('expired',expires<=now() AND state IN ('pending','claimed')) FROM desktop_actions a WHERE id=$1 AND user_id=$2 AND app IS DISTINCT FROM 'computer' AND app IS DISTINCT FROM 'computer_effect'")
        .bind(id).bind(user).fetch_optional(tx.registry().await?).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Desktop-Anfrage nicht gefunden."))?;
    Ok(row.0)
}

pub(crate) async fn action_status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::GET, &uri, true).await?;
    let id = identity(&id)?;
    let row = status_of(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// `request_id` plus 1–20 distinct device IDs, in the order Python sorted UUIDs.
pub(crate) fn targets(body: &Value) -> Result<(Uuid, Vec<Uuid>), ApiError> {
    let request = body["request_id"]
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let given = body["devices"]
        .as_array()
        .filter(|v| (1..=20).contains(&v.len()))
        .ok_or_else(invalid)?;
    let mut devices = given
        .iter()
        .map(|v| uuid(v).ok_or_else(invalid))
        .collect::<Result<Vec<_>, _>>()?;
    let count = devices.len();
    devices.sort();
    devices.dedup();
    if devices.len() != count {
        return Err(ONCE);
    }
    Ok((request, devices))
}

fn ids(rows: &[Value]) -> Vec<Option<Uuid>> {
    rows.iter().map(|r| uuid(&r["device_id"])).collect()
}

pub(crate) async fn diagnose(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::POST, &uri, true).await?;
    let value = diagnose_as(&mut tx, &parse(&body)?).await?;
    tx.commit().await?;
    Ok(Json(value))
}

/// One diagnostic batch of the caller's account: replayed by its request id, never partial.
pub(crate) async fn diagnose_as(
    tx: &mut RequestTransaction,
    body: &Value,
) -> Result<Value, ApiError> {
    only(object(body)?, &["request_id", "devices"])?;
    let (request, devices) = targets(body)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    // Serialize receipts per owner; max 20 devices, no new queue or worker.
    lock_account(conn, user).await?;
    let previous = batch(conn, user, request).await?;
    if !previous.is_empty() {
        if ids(&previous) != devices.iter().map(|d| Some(*d)).collect::<Vec<_>>() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Anfrage gehört zu einer anderen Geräteauswahl.",
            ));
        }
        return Ok(json!({"id":request,"actions":previous}));
    }
    // One transaction: unauthorized/full targets cannot leave partial requests.
    let mut actions = Vec::new();
    for device in devices {
        actions.push(enqueue(conn, device, "system_snapshot", user, Some(request)).await?);
    }
    Ok(json!({"id":request,"actions":actions}))
}

async fn batch(conn: &mut PgConnection, user: Uuid, id: Uuid) -> Result<Vec<Value>, ApiError> {
    rows(conn, "SELECT to_jsonb(a)||jsonb_build_object('expired',expires<=now() AND state IN ('pending','claimed')) FROM desktop_actions a WHERE user_id=$1 AND batch_id=$2::uuid ORDER BY device_id", user, &id.to_string()).await
}

pub(crate) async fn diagnostic_status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::GET, &uri, true).await?;
    let value = diagnostic_status_as(&mut tx, identity(&id)?).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn diagnostic_status_as(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let actions = batch(tx.registry().await?, user, id).await?;
    if actions.is_empty() {
        return Err(ApiError(StatusCode::NOT_FOUND, "Diagnose nicht gefunden."));
    }
    Ok(json!({"id":id,"actions":actions}))
}

/// Pydantic `WakeProfile` in JSON mode: unicast MAC (lower case) and a LAN broadcast address.
fn wake_profile(value: &Value) -> Result<Value, ApiError> {
    let map = object(value)?;
    only(map, &["relay", "mac", "broadcast"])?;
    let relay = uuid(&value["relay"]).ok_or_else(invalid)?;
    let mac = value["mac"].as_str().ok_or_else(invalid)?;
    let parts: Vec<&str> = mac.split(':').collect();
    if parts.len() != 6
        || parts
            .iter()
            .any(|p| p.len() != 2 || !p.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err(invalid());
    }
    let raw: Vec<u8> = parts
        .iter()
        .map(|p| u8::from_str_radix(p, 16).unwrap_or(0))
        .collect();
    if raw.iter().all(|b| *b == 0) || raw[0] & 1 == 1 {
        return Err(invalid());
    }
    let broadcast: Ipv4Addr = value["broadcast"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if broadcast.is_unspecified()
        || broadcast.is_loopback()
        || broadcast.is_multicast()
        || broadcast.is_broadcast()
    {
        return Err(invalid());
    }
    Ok(json!({"relay":relay,"mac":mac.to_ascii_lowercase(),"broadcast":broadcast.to_string()}))
}

async fn wake_relay(conn: &mut PgConnection, relay: Uuid, user: Uuid) -> Result<bool, ApiError> {
    let online: Option<bool> = sqlx::query_scalar("SELECT coalesce(last_seen>now()-interval '90 seconds',false) FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND ARRAY['desktop','wake']::text[] <@ capabilities FOR UPDATE")
        .bind(relay).bind(user).fetch_optional(conn).await?;
    online.ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Das sendende Gerät ist nicht für Wake-on-LAN freigegeben.",
    ))
}

pub(crate) async fn configure_wake(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::PUT, true).await?;
    let id = identity(&id)?;
    let profile = wake_profile(&parse(&body)?)?;
    let relay = uuid(&profile["relay"]).ok_or_else(invalid)?;
    if relay == id {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Zum Aufwecken wird ein anderes eingeschaltetes Gerät benötigt.",
        ));
    }
    let user = tx.session.id;
    let conn = tx.registry().await?;
    // The account lock also serializes changes with wake requests.
    lock_account(conn, user).await?;
    wake_relay(conn, relay, user).await?;
    let target: SqlJson<Value> = sqlx::query_scalar("UPDATE devices SET wake_profile=$1 WHERE id=$2 AND user_id=$3 AND NOT revoked RETURNING jsonb_build_object('id',id,'wake_profile',wake_profile)")
        .bind(SqlJson(&profile)).bind(id).bind(user).fetch_optional(&mut *conn).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Gerät nicht gefunden."))?;
    tx.commit().await?;
    Ok(Json(target.0))
}

pub(crate) async fn disable_wake(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::DELETE, true).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    sqlx::query("UPDATE devices SET wake_profile=NULL WHERE id=$1 AND user_id=$2")
        .bind(id)
        .bind(user)
        .execute(tx.registry().await?)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

/// Queue Wake-on-LAN through the configured online relay; the request ID is the receipt.
pub(crate) async fn wake_as(
    tx: &mut RequestTransaction,
    target: Uuid,
    body: &Value,
) -> Result<Value, ApiError> {
    only(object(body)?, &["request_id"])?;
    let request = uuid(&body["request_id"]).ok_or_else(invalid)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    lock_account(conn, user).await?;
    let previous: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(a) FROM desktop_actions a WHERE id=$1")
            .bind(request)
            .fetch_optional(&mut *conn)
            .await?;
    if let Some(previous) = previous {
        if uuid(&previous.0["user_id"]) != Some(user)
            || uuid(&previous.0["wake_target"]) != Some(target)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Anfrage gehört zu einem anderen Ziel.",
            ));
        }
        return Ok(previous.0);
    }
    let profile: Option<Option<SqlJson<Value>>> = sqlx::query_scalar(
        "SELECT wake_profile FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked",
    )
    .bind(target)
    .bind(user)
    .fetch_optional(&mut *conn)
    .await?;
    let Some(Some(SqlJson(profile))) = profile.filter(|p| {
        p.as_ref()
            .is_some_and(|v| v.0 != Value::Null && v.0 != json!({}))
    }) else {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Wake-on-LAN für dieses Gerät zuerst einrichten.",
        ));
    };
    let profile = wake_profile(&profile)?;
    let relay = uuid(&profile["relay"]).ok_or_else(invalid)?;
    if !wake_relay(conn, relay, user).await? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das sendende Gerät ist nicht verbunden.",
        ));
    }
    let recent: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM desktop_actions WHERE user_id=$1 AND wake_target=$2 AND created>now()-interval '30 seconds')")
        .bind(user).bind(target).fetch_one(&mut *conn).await?;
    if recent {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Bitte vor dem nächsten Weckversuch 30 Sekunden warten.",
        ));
    }
    let waiting: i64 = sqlx::query_scalar("SELECT count(*) FROM desktop_actions WHERE device_id=$1 AND state='pending' AND expires>now()")
        .bind(relay).fetch_one(&mut *conn).await?;
    if waiting >= 5 {
        return Err(FULL);
    }
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO desktop_actions(id,user_id,device_id,app,wake_target,wake_profile) VALUES($1,$2,$3,'wake',$4,$5) RETURNING to_jsonb(desktop_actions)")
        .bind(request).bind(user).bind(relay).bind(target).bind(SqlJson(&profile))
        .fetch_one(&mut *conn).await?;
    Ok(row.0)
}

pub(crate) async fn wake(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::POST, &uri, true).await?;
    let id = identity(&id)?;
    let row = wake_as(&mut tx, id, &parse(&body)?).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// `GET /bridge/artifacts/{id}` for an ordinary file: only through a claimed one-file request of
/// this desktop. Returns the file row with the request proof every later chunk must still match.
pub(crate) async fn artifact_file(
    tx: &mut RequestTransaction,
    origin: &str,
    file: Uuid,
) -> Result<Value, ApiError> {
    require(tx, &["desktop", "artifacts"])?;
    let Device::Paired(device) = tx.session.device else {
        return Err(crate::access::Error::Device.into());
    };
    let user = tx.session.id;
    let native: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND d.kind='desktop' AND NOT d.revoked AND u.active AND ARRAY['desktop','artifacts']::text[] <@ d.capabilities FOR SHARE OF d,u)")
        .bind(device).bind(user).fetch_one(tx.registry().await?).await?;
    if !native {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Desktop-Dateifreigabe wurde entzogen.",
        ));
    }
    let row = consumer_file(tx, origin, file).await?;
    if row["purpose"] != "user" || row["trashed"] != false {
        return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."));
    }
    crate::desktop_artifact::preview(&row)?;
    let private = crate::photo_publish::owner(&row)?.sql() == Owner(user, None).sql();
    let candidate: Option<Uuid> = sqlx::query_scalar("SELECT id FROM desktop_actions WHERE file_id=$1 AND user_id=$2 AND device_id=$3 AND app IS NULL AND state='claimed' AND NOT dismissed AND expires>clock_timestamp() ORDER BY created,id LIMIT 1")
        .bind(file).bind(user).bind(device).fetch_optional(tx.registry().await?).await?;
    let action = match candidate {
        Some(id) => Some(record(tx, id, device).await?),
        None => None,
    };
    tx.actor_role().await?;
    let (true, Some(action)) = (private, action) else {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Keine aktuelle Dateianfrage für diesen Desktop.",
        ));
    };
    let proof = |a: &Value| {
        [
            "id",
            "revision",
            "expires",
            "user_id",
            "device_id",
            "file_id",
            "app",
        ]
        .map(|k| a[k].clone())
        .to_vec()
    };
    let claimed = |a: &Value| a["state"] == "claimed" && a["dismissed"] == false;
    if uuid(&action["file_id"]) != Some(file) || !action["app"].is_null() || !claimed(&action) {
        return Err(FILE_CHANGED);
    }
    let mut current_file = consumer_file(tx, origin, file).await?;
    let id = uuid(&action["id"]).ok_or(FILE_CHANGED)?;
    let current = record(tx, id, device).await?;
    tx.actor_role().await?;
    if proof(&current) != proof(&action) || !claimed(&current) {
        return Err(FILE_CHANGED);
    }
    live(tx, &current).await?;
    current_file["_action"] = json!(proof(&current));
    Ok(current_file)
}
