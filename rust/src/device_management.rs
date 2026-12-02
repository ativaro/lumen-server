//! Bounded delegated desktop operations and their schedules. Device ownership is never inferred
//! from admin; a delegate acts only through a current grant whose revision the receipt pins.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    device_actions::{
        FULL, ONCE, OPERATIONS, caller, checked_revision, lock_account, paired, require, rows,
        status_of, targets, wake_as,
    },
    devices_registry::{devices_of, identity, owner_for, parse},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{PgConnection, Row, types::Json as SqlJson};
use uuid::Uuid;

const DENIED: ApiError = ApiError(StatusCode::FORBIDDEN, "Geräteverwaltung nicht freigegeben.");

async fn owned(conn: &mut PgConnection, device: Uuid, user: Uuid) -> Result<(), ApiError> {
    let found: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR UPDATE",
    )
    .bind(device)
    .bind(user)
    .fetch_optional(conn)
    .await?;
    found
        .map(|_| ())
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Gerät nicht gefunden."))
}

pub(crate) async fn managers(
    State(db): State<Database>,
    Path(device): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::GET, true).await?;
    let device = identity(&device)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    owned(conn, device, user).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',g.id,'operations',g.operations,'revision',g.revision,'name',u.name,'email',u.email) FROM device_management_grants g JOIN users u ON u.id=g.delegate_id WHERE g.device_id=$1")
        .bind(device).fetch_all(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

fn operations(value: &Value, max: usize) -> Result<Vec<String>, ApiError> {
    let given = value
        .as_array()
        .filter(|v| (1..=max).contains(&v.len()))
        .ok_or_else(invalid)?;
    let mut values = given
        .iter()
        .map(|v| {
            v.as_str()
                .filter(|v| OPERATIONS.contains(v))
                .map(str::to_owned)
                .ok_or_else(invalid)
        })
        .collect::<Result<Vec<_>, _>>()?;
    values.sort();
    values.dedup();
    Ok(values)
}

fn only(body: &Value, keys: &[&str]) -> Result<(), ApiError> {
    match body.as_object() {
        Some(map) if map.keys().all(|k| keys.contains(&k.as_str())) => Ok(()),
        _ => Err(invalid()),
    }
}

pub(crate) async fn grant(
    State(db): State<Database>,
    Path(device): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::PUT, false).await?;
    let device = identity(&device)?;
    let body: Value = parse(&body)?;
    only(&body, &["email", "operations"])?;
    let email = body["email"]
        .as_str()
        .filter(|v| (3..=254).contains(&v.chars().count()))
        .ok_or_else(invalid)?;
    let operations = operations(&body["operations"], 5)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    owned(conn, device, user).await?;
    let person: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM users WHERE lower(email)=lower($1) AND active")
            .bind(email.trim())
            .fetch_optional(&mut *conn)
            .await?;
    let person = person.filter(|p| *p != user).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Ein anderes aktives Lumen-Konto angeben.",
    ))?;
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO device_management_grants(id,device_id,delegate_id,operations) VALUES($1,$2,$3,$4) ON CONFLICT(device_id,delegate_id) DO UPDATE SET operations=EXCLUDED.operations,revision=device_management_grants.revision+1 RETURNING jsonb_build_object('id',id,'operations',operations,'revision',revision)")
        .bind(Uuid::new_v4()).bind(device).bind(person).bind(&operations).fetch_one(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(row.0))
}

pub(crate) async fn withdraw(
    State(db): State<Database>,
    Path((device, id)): Path<(String, String)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::DELETE, false).await?;
    let (device, id) = (identity(&device)?, identity(&id)?);
    let user = tx.session.id;
    let conn = tx.registry().await?;
    owned(conn, device, user).await?;
    sqlx::query("DELETE FROM device_management_grants WHERE id=$1 AND device_id=$2")
        .bind(id)
        .bind(device)
        .execute(&mut *conn)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn managed_of(
    conn: &mut PgConnection,
    user: Uuid,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT jsonb_build_object('id',d.id,'name',d.name,'last_seen',d.last_seen,'inventory',d.inventory,'owned',d.user_id=$1,
          'recently_seen',coalesce(d.last_seen>clock_timestamp()-interval '90 seconds',false),
          'operations',CASE WHEN d.user_id=$1 THEN CASE WHEN 'manage'=ANY(d.capabilities) THEN $2::text[] ELSE ARRAY['services','update-check'] END ELSE g.operations END)
          FROM devices d JOIN users u ON u.id=d.user_id
          LEFT JOIN device_management_grants g ON g.device_id=d.id AND g.delegate_id=$1
          WHERE NOT d.revoked AND u.active AND 'desktop'=ANY(d.capabilities)
          AND ('manage'=ANY(d.capabilities) OR ('system_read'=ANY(d.capabilities) AND d.user_id=$1))
          AND (d.user_id=$1 OR (g.id IS NOT NULL AND 'manage'=ANY(d.capabilities))) ORDER BY d.name",
    )
    .bind(user)
    .bind(OPERATIONS)
    .fetch_all(conn)
    .await?;
    Ok(rows.into_iter().map(|r| r.0).collect())
}

pub(crate) async fn managed(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::GET, &uri, true).await?;
    let user = tx.session.id;
    let rows = managed_of(tx.registry().await?, user).await?;
    tx.commit().await?;
    Ok(Json(json!(rows)))
}

/// The locked target and, for a delegate, the current grant for exactly this operation.
async fn authorized(
    conn: &mut PgConnection,
    device: Uuid,
    actor: Uuid,
    operation: &str,
) -> Result<Option<(Uuid, i32)>, ApiError> {
    let row = sqlx::query("SELECT d.user_id,d.capabilities FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND NOT d.revoked AND u.active AND 'desktop'=ANY(d.capabilities) FOR UPDATE OF d")
        .bind(device).fetch_optional(&mut *conn).await?.ok_or(DENIED)?;
    let owner: Uuid = row.try_get("user_id")?;
    let capabilities: Vec<String> = row.try_get("capabilities")?;
    let has = |name: &str| capabilities.iter().any(|c| c == name);
    if !(has("manage")
        || owner == actor && has("system_read") && matches!(operation, "services" | "update-check"))
    {
        return Err(DENIED);
    }
    if owner == actor {
        return Ok(None);
    }
    let grant: Option<(Uuid, i32)> = sqlx::query_as("SELECT g.id,g.revision FROM device_management_grants g JOIN users u ON u.id=g.delegate_id WHERE device_id=$1 AND delegate_id=$2 AND u.active AND $3=ANY(operations)")
        .bind(device).bind(actor).bind(operation).fetch_optional(&mut *conn).await?;
    grant.map(Some).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Diese Verwaltungsaktion ist nicht freigegeben.",
    ))
}

fn grant_fields(grant: Option<(Uuid, i32)>) -> (Value, Value) {
    match grant {
        Some((id, revision)) => (json!(id.to_string()), json!(revision)),
        None => (Value::Null, Value::Null),
    }
}

/// A receipt stays readable/executable only while its pinned grant revision is current.
pub(crate) async fn validate_action(conn: &mut PgConnection, row: &Value) -> Result<(), ApiError> {
    let data = &row["management"];
    let device = row["device_id"]
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok());
    let actor = row["requested_by"]
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok());
    let (Some(device), Some(actor), Some(operation)) = (device, actor, data["operation"].as_str())
    else {
        return Err(DENIED);
    };
    let (grant, revision) = grant_fields(authorized(conn, device, actor, operation).await?);
    if data["grant"] != grant || data["grant_revision"] != revision {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Verwaltungsfreigabe hat sich geändert.",
        ));
    }
    Ok(())
}

/// Pydantic `Management`: `update-apply` needs a previously checked 40-hex revision.
fn management(body: &Value) -> Result<(Uuid, Vec<Uuid>, String, Value), ApiError> {
    only(body, &["request_id", "devices", "operation", "revision"])?;
    let operation = body["operation"]
        .as_str()
        .filter(|v| OPERATIONS.contains(v))
        .ok_or_else(invalid)?;
    let revision = match &body["revision"] {
        Value::Null => Value::Null,
        Value::String(v) if checked_revision(v) => json!(v),
        _ => return Err(invalid()),
    };
    if (operation == "update-apply") != !revision.is_null() {
        return Err(invalid());
    }
    let (request, devices) = targets(body)?;
    Ok((request, devices, operation.to_owned(), revision))
}

/// Build the exact preview from the locked registry and an already completed update check.
pub(crate) async fn maintenance_plan(
    tx: &mut RequestTransaction,
    device: Uuid,
    op: &str,
    check: Option<Uuid>,
) -> Result<(Value, bool), ApiError> {
    let title = match (op, check.is_some()) {
        ("restart-jobs", false) => "Auftragsdienst neu starten",
        ("restart-watch", false) => "Wächter neu starten",
        ("update-apply", true) => "Geprüftes Update einspielen",
        _ => return Err(invalid()),
    };
    let user = tx.session.id;
    let conn = tx.registry().await?;
    lock_account(conn, user).await?;
    let (grant, grant_revision) = grant_fields(authorized(conn, device, user, op).await?);
    let (name,owner,owner_name,online): (String,Uuid,String,bool) = sqlx::query_as(
        "SELECT d.name,u.id,u.name,coalesce(d.last_seen > clock_timestamp()-interval '90 seconds',false) FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1")
        .bind(device).fetch_one(&mut *conn).await?;
    let mut version = None;
    if let Some(check) = check {
        // A later completed check supersedes the previous plan, even in the same conversation.
        let proof: Option<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT to_jsonb(a) FROM desktop_actions a WHERE device_id=$1 AND requested_by=$2 AND app='management' AND management->>'operation'='update-check' AND state='completed' AND result->>'operation'='update-check' ORDER BY updated DESC,id DESC LIMIT 1")
            .bind(device).bind(user).fetch_optional(&mut *conn).await?;
        let proof = proof
            .filter(|p| p.0["management"]["request_id"] == check.to_string())
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Bitte das Update auf diesem Rechner erneut prüfen.",
            ))?
            .0;
        validate_action(conn, &proof).await?;
        version = Some(
            proof["result"]["version"]
                .as_str()
                .filter(|v| checked_revision(v))
                .ok_or_else(invalid)?
                .to_owned(),
        );
    }
    let mut body = format!("Rechner: {name} ({device})\nBesitzer: {owner_name}\nVorgang: {title}");
    if let Some(v) = &version {
        body.push_str(&format!("\nVersion: {v}"));
    }
    let plan = json!({"device":device,"owner":owner,"owner_name":owner_name,"name":name,"operation":op,"title":title,"body":body,"grant":grant,"grant_revision":grant_revision,"check_id":check,"revision":version});
    tx.actor_role().await?;
    Ok((plan, online))
}

/// One receipt per target device; repeated request IDs return the same receipts.
pub(crate) async fn manage_as(
    tx: &mut RequestTransaction,
    body: &Value,
) -> Result<Value, ApiError> {
    let (request, devices, operation, revision) = management(body)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    lock_account(conn, user).await?;
    // A separate receipt key lives in management JSON; an existing batch_id stays diagnostic-only.
    let previous = rows(conn, "SELECT to_jsonb(a)||jsonb_build_object('expired',expires<=now()) FROM desktop_actions a WHERE requested_by=$1 AND management->>'request_id'=$2 ORDER BY device_id", user, &request.to_string()).await?;
    if !previous.is_empty() {
        let same = previous.len() == devices.len()
            && previous.iter().zip(&devices).all(|(row, device)| {
                row["device_id"] == device.to_string()
                    && row["management"]["operation"] == operation
                    && row["management"]["revision"] == revision
            });
        if !same {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Anfrage gehört zu einer anderen Verwaltungsaktion.",
            ));
        }
        for row in &previous {
            validate_action(conn, row).await?;
        }
        return Ok(json!({"id":request,"actions":previous}));
    }
    let mut actions = Vec::new();
    for device in devices {
        let grant = authorized(conn, device, user, &operation).await?;
        let waiting: i64 = sqlx::query_scalar("SELECT count(*) FROM desktop_actions WHERE device_id=$1 AND state IN ('pending','claimed') AND expires>now()")
            .bind(device).fetch_one(&mut *conn).await?;
        if waiting >= 5 {
            return Err(FULL);
        }
        let (grant, grant_revision) = grant_fields(grant);
        let data = json!({"operation":operation,"revision":revision,"request_id":request.to_string(),
            "grant":grant,"grant_revision":grant_revision});
        let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO desktop_actions(id,user_id,device_id,app,requested_by,management,expires) VALUES($1,(SELECT user_id FROM devices WHERE id=$2),$2,'management',$3,$4,now()+interval '30 minutes') RETURNING to_jsonb(desktop_actions)")
            .bind(Uuid::new_v4()).bind(device).bind(user).bind(SqlJson(data)).fetch_one(&mut *conn).await?;
        actions.push(row.0);
    }
    Ok(json!({"id":request,"actions":actions}))
}

pub(crate) async fn manage(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::POST, &uri, true).await?;
    let value = manage_as(&mut tx, &parse(&body)?).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn status_as(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let mut actions = rows(conn, "SELECT to_jsonb(a)||jsonb_build_object('expired',expires<=now() AND state IN ('pending','claimed')) FROM desktop_actions a WHERE requested_by=$1 AND management->>'request_id'=$2 ORDER BY device_id", user, &id.to_string()).await?;
    if actions.is_empty() {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Verwaltungsauftrag nicht gefunden.",
        ));
    }
    // Withdrawn grants must stop exposing device results to the former delegate.
    for row in &mut actions {
        validate_action(conn, row).await?;
        if row["expired"] == true && row["management"]["task_approval"] == true {
            if row["state"] == "pending" {
                row["outcome"] = json!("unreachable");
                row["message"] = json!(
                    "Nicht ausgeführt. Der Rechner hat den Auftrag nicht rechtzeitig abgeholt. Ein neuer Versuch braucht ein neues Ja."
                );
            } else {
                row["outcome"] = json!("unknown");
                row["message"] = json!(
                    "Der Rechner hat den Auftrag abgeholt, aber kein Ergebnis zurückgegeben."
                );
            }
        }
    }
    Ok(json!({"id":id,"actions":actions}))
}

pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = caller(&db, &headers, Method::GET, &uri, true).await?;
    let id = identity(&id)?;
    let value = status_as(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}

// Paired desktops use the same receipts, grants and queue as the web client.
pub(crate) async fn bridge_devices(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = paired(&db, &headers, &["device_control"]).await?;
    let own = devices_of(&mut tx, false).await?;
    let user = tx.session.id;
    let mut rows: Vec<Value> = managed_of(tx.registry().await?, user)
        .await?
        .into_iter()
        .map(|mut row| {
            row["wake_ready"] = json!(false);
            row
        })
        .collect();
    for device in own.into_iter().filter(|d| d["revoked"] != true) {
        let index = match rows.iter().position(|r| r["id"] == device["id"]) {
            Some(index) => index,
            None => {
                rows.push(json!({"id":device["id"],"name":device["name"],"last_seen":device["last_seen"],"inventory":device["inventory"]}));
                rows.len() - 1
            }
        };
        let row = &mut rows[index];
        row["owned"] = json!(true);
        row["wake_ready"] = json!(match &device["wake_profile"] {
            Value::Null | Value::Bool(false) => false,
            Value::Object(m) => !m.is_empty(),
            Value::Array(a) => !a.is_empty(),
            Value::String(s) => !s.is_empty(),
            _ => true,
        });
        if row.get("operations").is_none() {
            row["operations"] = json!([]);
        }
    }
    tx.commit().await?;
    Ok(Json(json!(rows)))
}

pub(crate) async fn bridge_manage(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = paired(&db, &headers, &["device_control"]).await?;
    let value = manage_as(&mut tx, &parse(&body)?).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn bridge_status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = paired(&db, &headers, &["device_control"]).await?;
    let id = identity(&id)?;
    let value = status_as(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn bridge_wake(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = paired(&db, &headers, &["device_control", "wake"]).await?;
    let id = identity(&id)?;
    let value = wake_as(&mut tx, id, &parse(&body)?).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn bridge_wake_status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = paired(&db, &headers, &["device_control"]).await?;
    require(&tx, &["wake"])?;
    let id = identity(&id)?;
    let value = status_of(&mut tx, id).await?;
    if value["app"] != "wake" {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Weckauftrag nicht gefunden.",
        ));
    }
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn schedules(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::GET, true).await?;
    let user = tx.session.id;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(s) FROM device_schedules s WHERE user_id=$1 ORDER BY name",
    )
    .bind(user)
    .fetch_all(tx.registry().await?)
    .await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

/// Fixed target snapshot per schedule; the worker tick creates one receipt per due run.
pub(crate) async fn save_schedule(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::PUT, true).await?;
    let id = identity(&id)?;
    let body: Value = parse(&body)?;
    only(&body, &["name", "request", "interval_minutes", "first_run"])?;
    let name = body["name"]
        .as_str()
        .filter(|v| (1..=100).contains(&v.chars().count()))
        .ok_or_else(invalid)?;
    let interval = match &body["interval_minutes"] {
        Value::Null if body.get("interval_minutes").is_none() => 1440,
        value => value
            .as_i64()
            .filter(|v| (15..=525_600).contains(v))
            .ok_or_else(invalid)?,
    };
    // Pydantic validated the whole body first; duplicate targets are rejected after the clock check.
    let request = match management(&body["request"]) {
        Err(error) if error.1 != ONCE.1 => return Err(error),
        other => other,
    };
    let first = crate::note_capture::local_time(&body["first_run"])?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let future = match first.time.tz_offset {
        Some(_) => {
            sqlx::query_scalar("SELECT $1::text::timestamptz>=clock_timestamp()")
                .bind(first.to_string())
                .fetch_one(&mut *conn)
                .await?
        }
        None => false,
    };
    if !future {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Einen zukünftigen Zeitpunkt mit Zeitzone wählen.",
        ));
    }
    let (request, devices, operation, revision) = request?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("device-schedule:{id}"))
        .execute(&mut *conn)
        .await?;
    let old: Option<Uuid> =
        sqlx::query_scalar("SELECT user_id FROM device_schedules WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(&mut *conn)
            .await?;
    lock_account(conn, user).await?;
    if old.is_some_and(|o| o != user) {
        return Err(ApiError(StatusCode::NOT_FOUND, "Zeitplan nicht gefunden."));
    }
    if old.is_none() {
        let count: i64 =
            sqlx::query_scalar("SELECT count(*) FROM device_schedules WHERE user_id=$1")
                .bind(user)
                .fetch_one(&mut *conn)
                .await?;
        if count >= 50 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Maximal 50 Gerätezeitpläne pro Konto.",
            ));
        }
    }
    for device in &devices {
        authorized(conn, *device, user, &operation).await?;
    }
    // The stored request keeps the submitted device order, as Pydantic dumped it.
    let given: Vec<String> = body["request"]["devices"]
        .as_array()
        .map(|v| {
            v.iter()
                .filter_map(|d| d.as_str().and_then(|s| Uuid::parse_str(s).ok()))
                .map(|d| d.to_string())
                .collect()
        })
        .unwrap_or_default();
    let stored = json!({"request_id":request.to_string(),"devices":given,"operation":operation,"revision":revision});
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO device_schedules(id,user_id,name,request,interval_minutes,next_run) VALUES($1,$2,$3,$4,$5,$6::text::timestamptz) ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,request=EXCLUDED.request,interval_minutes=EXCLUDED.interval_minutes,next_run=EXCLUDED.next_run,enabled=true,last_error=NULL,updated=now() RETURNING to_jsonb(device_schedules)")
        .bind(id).bind(user).bind(name).bind(SqlJson(stored)).bind(interval as i32).bind(first.to_string())
        .fetch_one(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(row.0))
}

pub(crate) async fn remove_schedule(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::DELETE, true).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    sqlx::query("DELETE FROM device_schedules WHERE id=$1 AND user_id=$2")
        .bind(id)
        .bind(user)
        .execute(tx.registry().await?)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
