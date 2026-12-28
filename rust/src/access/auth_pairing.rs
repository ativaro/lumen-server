//! Short-lived browser-to-desktop requests; durable credentials only reach the confirming desktop.
use super::Database;
use super::auth_mobile::reconnect_target;
use super::auth_sessions::{
    Mobile, anonymous, hash, mobile_device, object, path_id, reply, text, token, user, uuid,
};
use crate::api::{ApiError, invalid};
use axum::{
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use serde_json::{Map, Value, json};
use sqlx::{PgConnection, Row, postgres::PgRow};
use uuid::Uuid;

const CAPABILITIES: &[&str] = &[
    "backup",
    "tasks",
    "artifacts",
    "memory",
    "memory_sync",
    "preferences_sync",
    "notifications",
    "desktop",
    "services",
    "inbox",
    "household",
    "notes",
    "projects",
    "code",
    "translate",
    "media",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "wake",
    "manage",
    "approvals",
    "system_read",
    "device_control",
    "chat",
];

/// `None` when absent; JSON null is accepted only where the previous contract allowed it.
fn capabilities(
    body: &Map<String, Value>,
    nullable: bool,
) -> Result<Option<Vec<String>>, ApiError> {
    let items = match body.get("capabilities") {
        None => return Ok(None),
        Some(Value::Null) if nullable => return Ok(None),
        Some(Value::Array(items)) if items.len() <= CAPABILITIES.len() => items,
        _ => return Err(invalid()),
    };
    items
        .iter()
        .map(|item| match item.as_str() {
            Some(value) if CAPABILITIES.contains(&value) => Ok(value.to_owned()),
            _ => Err(invalid()),
        })
        .collect::<Result<_, _>>()
        .map(Some)
}

/// A direct pairing by the signed-in browser account: the desktop credential pair is returned
/// once; only its hashes are stored.
pub(crate) async fn pair(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    let mut tx = db
        .begin(&headers, &Method::POST, super::Scope::Profile)
        .await?;
    match tx.session.device {
        super::Device::Browser => {}
        super::Device::Mobile(_) => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
            ));
        }
        _ => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ));
        }
    }
    let body = object(request, false).await?;
    let name = text(&body, "name", 1, 90, None)?;
    let rights = capabilities(&body, false)?.unwrap_or_else(|| {
        CAPABILITIES
            .iter()
            .map(|value| (*value).to_owned())
            .collect()
    });
    if body
        .get("protocol")
        .is_some_and(|value| value.as_i64() != Some(1))
        || body
            .keys()
            .any(|key| !matches!(key.as_str(), "name" | "capabilities" | "protocol"))
    {
        return Err(invalid());
    }
    let owner = tx.session.id;
    // Device rows are server-owned; the authenticated session stays held in this transaction.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let (device, token, backup, _) =
        issue_device(tx.connection(), owner, &name, &rights, None, None, false).await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"id":device,"token":token,"backup_token":backup}),
        None,
    ))
}

pub(crate) async fn start(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    let mut tx = user(
        &db,
        &headers,
        &Method::POST,
        Mobile::Capability("device_control"),
        false,
    )
    .await?;
    let body = object(request, false).await?;
    let name = text(&body, "name", 1, 90, None)?;
    let mut rights = capabilities(&body, false)?;
    if body
        .get("protocol")
        .is_some_and(|value| value.as_i64() != Some(1))
    {
        return Err(invalid());
    }
    let target = uuid(&body, "target_device_id")?;
    let (identity, code) = (Uuid::new_v4(), token(32)?);
    let (owner, mobile) = (tx.session.id, mobile_device(&tx).is_some());
    let db_tx = tx.connection();
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(owner)
        .execute(&mut *db_tx)
        .await?;
    let mut revision = None;
    if let Some(target) = target {
        let row = reconnect_target(db_tx, target, owner, "desktop", None).await?;
        let granted: Vec<String> = row.try_get("capabilities")?;
        let requested = rights.get_or_insert_with(|| granted.clone());
        if mobile && !requested.iter().all(|value| granted.contains(value)) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Zusätzliche Gerätefreigaben bitte mit deinem persönlichen Browserkonto bestätigen.",
            ));
        }
        revision = Some(row.try_get::<i32, _>("permissions_revision")?);
        sqlx::query("UPDATE device_pairings SET state='declined' WHERE target_device_id=$1 AND state='pending'").bind(target).execute(&mut *db_tx).await?;
    } else if mobile {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Neue Geräte bitte mit deinem persönlichen Browserkonto verbinden. Bestehende Verbindungen kannst du hier wiederherstellen.",
        ));
    }
    let rights = rights.unwrap_or_else(|| {
        CAPABILITIES
            .iter()
            .map(|value| (*value).to_owned())
            .collect()
    });
    sqlx::query("DELETE FROM device_pairings WHERE expires<now()-interval '1 day'")
        .execute(&mut *db_tx)
        .await?;
    let open: i64 = sqlx::query_scalar("SELECT count(*) FROM device_pairings WHERE user_id=$1 AND state='pending' AND expires>now()")
        .bind(owner).fetch_one(&mut *db_tx).await?;
    if open >= 5 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Es sind bereits fünf Verbindungsanfragen offen. Bitte kurz warten.",
        ));
    }
    sqlx::query("INSERT INTO device_pairings(id,user_id,name,code_hash,capabilities,target_device_id,target_revision) VALUES ($1,$2,$3,$4,$5,$6,$7)")
        .bind(identity).bind(owner).bind(name).bind(hash(&code)).bind(rights).bind(target).bind(revision)
        .execute(&mut *db_tx).await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"id":identity,"code":code,"expires_seconds":300}),
        None,
    ))
}

pub(crate) async fn status(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(
        &db,
        &headers,
        &Method::GET,
        Mobile::Capability("device_control"),
        false,
    )
    .await?;
    let identity = path_id(&identity)?;
    let owner = tx.session.id;
    let row: Value = sqlx::query_scalar("SELECT jsonb_build_object('device_id',device_id,'state',CASE WHEN state='pending' AND expires<=now() THEN 'expired' ELSE state END) FROM device_pairings WHERE id=$1 AND user_id=$2")
        .bind(identity).bind(owner).fetch_optional(tx.connection()).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Anfrage nicht gefunden."))?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, row, None))
}

pub(crate) async fn cancel(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(
        &db,
        &headers,
        &Method::DELETE,
        Mobile::Capability("device_control"),
        false,
    )
    .await?;
    let identity = path_id(&identity)?;
    let owner = tx.session.id;
    sqlx::query("UPDATE device_pairings SET state='declined' WHERE id=$1 AND user_id=$2 AND state='pending' RETURNING id")
        .bind(identity).bind(owner).fetch_optional(tx.connection()).await?
        .ok_or(ApiError(StatusCode::CONFLICT, "Diese Anfrage ist bereits abgeschlossen. Geräteübersicht aktualisieren."))?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

struct Confirmation {
    id: Uuid,
    code: String,
    capabilities: Option<Vec<String>>,
    /// The desktop application asks for the person's own key of its conversation (`devices.seat_hash`).
    seat: bool,
    program: bool,
}

async fn confirmation(db: &Database, request: Request) -> Result<Confirmation, ApiError> {
    anonymous(db, &request).await?;
    let body = object(request, false).await?;
    let seat = match body.get("seat") {
        None => false,
        Some(Value::Bool(value)) => *value,
        Some(_) => return Err(invalid()),
    };
    let program = match body.get("program_access") {
        None => false,
        Some(Value::Bool(value)) => *value,
        Some(_) => return Err(invalid()),
    };
    Ok(Confirmation {
        program,
        seat,
        capabilities: capabilities(&body, true)?,
        id: uuid(&body, "id")?.ok_or_else(invalid)?,
        code: text(&body, "code", 40, 100, None)?,
    })
}

async fn pending(db: &mut PgConnection, body: &Confirmation) -> Result<PgRow, ApiError> {
    // Pairing creation and confirmation take the owner lock before the ticket lock.
    sqlx::query("SELECT id FROM users WHERE id=(SELECT user_id FROM device_pairings WHERE id=$1) FOR UPDATE")
        .bind(body.id).execute(&mut *db).await?;
    sqlx::query("SELECT p.user_id,p.name,p.capabilities,p.target_device_id,p.target_revision,u.name AS account,u.email FROM device_pairings p JOIN users u ON u.id=p.user_id WHERE p.id=$1 AND p.code_hash=$2 AND p.state='pending' AND p.expires>now() AND u.active FOR UPDATE OF p")
        .bind(body.id).bind(hash(&body.code)).fetch_optional(&mut *db).await?
        .ok_or(ApiError(StatusCode::GONE, "Diese Anfrage ist abgelaufen oder bereits abgeschlossen. Bitte im Server erneut starten."))
}

fn offer(address: &str, row: &PgRow, rights: &[String]) -> Result<Value, ApiError> {
    Ok(json!({
        "server": address,
        "name": row.try_get::<String, _>("name")?,
        "capabilities": rights,
        "protocol": 1,
        "pairing_features": ["capabilities_v1", "seat_v1", "program_v1"],
        "account": row.try_get::<String, _>("account")?,
        "email": row.try_get::<String, _>("email")?,
    }))
}

pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let address = db.request_address(request.headers()).await?;
    let body = confirmation(&db, request).await?;
    let mut tx = db.transaction().await?;
    let row = pending(&mut tx, &body).await?;
    tx.commit().await?;
    let rights: Vec<String> = row.try_get("capabilities")?;
    Ok(reply(StatusCode::OK, offer(&address, &row, &rights)?, None))
}

/// Issues or reconnects the desktop credential pair, and with `seat` the person's own key of its conversation;
/// only the hashes are stored. This is the one place that writes `devices.seat_hash`, and it is reached only
/// by a pairing the person started in her browser (or on her phone), whose code the desktop presents: no
/// device token reaches it. A re-pairing replaces the key, or clears it when the desktop does not ask.
async fn issue_device(
    db: &mut PgConnection,
    owner: Uuid,
    name: &str,
    rights: &[String],
    target: Option<Uuid>,
    revision: Option<i32>,
    seat: bool,
) -> Result<(Uuid, String, String, Option<String>), ApiError> {
    let identity = target.unwrap_or_else(Uuid::new_v4);
    let seat = if seat { Some(token(48)?) } else { None };
    let seat_hash = seat.as_deref().map(hash);
    let (token, backup) = (token(48)?, token(48)?);
    let active: Option<bool> =
        sqlx::query_scalar("SELECT active FROM users WHERE id=$1 FOR UPDATE")
            .bind(owner)
            .fetch_optional(&mut *db)
            .await?;
    if active != Some(true) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Konto ist nicht aktiv.",
        ));
    }
    if target.is_some() {
        reconnect_target(db, identity, owner, "desktop", revision).await?;
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM devices WHERE user_id=$1 AND NOT revoked AND id!=$2",
    )
    .bind(owner)
    .bind(identity)
    .fetch_one(&mut *db)
    .await?;
    if count >= 20 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal 20 aktive Geräte pro Konto.",
        ));
    }
    if target.is_some() {
        sqlx::query("DELETE FROM sessions WHERE device_id=$1")
            .bind(identity)
            .execute(&mut *db)
            .await?;
        sqlx::query("UPDATE devices SET name=$1,token_hash=$2,backup_hash=$3,capabilities=$4,seat_hash=$6,program_hash=NULL,revoked=false,disconnected_at=NULL,last_seen=NULL,permissions_revision=permissions_revision+1,confirmed_until=DEFAULT WHERE id=$5")
            .bind(name).bind(hash(&token)).bind(hash(&backup)).bind(rights).bind(identity).bind(&seat_hash).execute(&mut *db).await?;
    } else {
        sqlx::query("INSERT INTO devices(id,user_id,name,token_hash,backup_hash,capabilities,backup_target,seat_hash) VALUES ($1,$2,$3,$4,$5,$6,(SELECT target_id FROM storage_classes WHERE name='backup'),$7)")
            .bind(identity).bind(owner).bind(name).bind(hash(&token)).bind(hash(&backup)).bind(rights).bind(&seat_hash).execute(&mut *db).await?;
    }
    Ok((identity, token, backup, seat))
}

pub(crate) async fn approve(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let address = db.request_address(request.headers()).await?;
    let body = confirmation(&db, request).await?;
    let mut tx = db.transaction().await?;
    let row = pending(&mut tx, &body).await?;
    let requested: Vec<String> = row.try_get("capabilities")?;
    let mut rights = Vec::new();
    for value in body
        .capabilities
        .clone()
        .unwrap_or_else(|| requested.clone())
    {
        if !rights.contains(&value) {
            rights.push(value);
        }
    }
    if !rights.iter().all(|value| requested.contains(value)) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nicht angefragte Fähigkeiten können nicht freigegeben werden.",
        ));
    }
    let (device, token, backup, seat) = issue_device(
        &mut tx,
        row.try_get("user_id")?,
        row.try_get::<&str, _>("name")?,
        &rights,
        row.try_get("target_device_id")?,
        row.try_get("target_revision")?,
        body.seat,
    )
    .await?;
    sqlx::query("UPDATE device_pairings SET state='connected',device_id=$1 WHERE id=$2")
        .bind(device)
        .bind(body.id)
        .execute(&mut *tx)
        .await?;
    let program = if body.program {
        Some(replace_program(&mut tx, device).await?)
    } else {
        None
    };
    tx.commit().await?;
    let mut value = offer(&address, &row, &rights)?;
    value["device_id"] = json!(device);
    value["token"] = json!(token);
    value["backup_token"] = json!(backup);
    if let Some(key) = program {
        value["program_token"] = json!(key);
    }
    if let Some(seat) = seat {
        value["seat_token"] = json!(seat);
    }
    Ok(reply(StatusCode::OK, value, None))
}

pub(crate) async fn decline(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let body = confirmation(&db, request).await?;
    let mut tx = db.transaction().await?;
    pending(&mut tx, &body).await?;
    sqlx::query("UPDATE device_pairings SET state='declined' WHERE id=$1")
        .bind(body.id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

async fn replace_program(db: &mut PgConnection, device: Uuid) -> Result<String, ApiError> {
    let key = format!("{}{}", super::PROGRAM_PREFIX, token(48)?);
    sqlx::query("UPDATE devices SET program_hash=$2 WHERE id=$1 AND kind='desktop' AND NOT revoked RETURNING id")
        .bind(device).bind(hash(&key)).fetch_one(db).await?;
    Ok(key)
}

/// A connected desktop may obtain a separate program credential without re-pairing or changing its Drive binding.
pub(crate) async fn program_access(
    State(db): State<Database>,
    method: Method,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = db.begin_bearer(&headers, None, true).await?;
    if !tx.person_key().await? {
        let missing = ApiError(
            StatusCode::FORBIDDEN,
            "Der persönliche Schlüssel dieses Desktops ist erforderlich.",
        );
        return Err(crate::task_approvals::key_refusal(&mut tx, missing).await?);
    }
    let super::Device::Paired(device) = tx.session.device else {
        return Err(invalid());
    };
    let conn = tx.registry().await?;
    let value = if method == Method::DELETE {
        sqlx::query("UPDATE devices SET program_hash=NULL WHERE id=$1")
            .bind(device)
            .execute(conn)
            .await?;
        json!({"ok":true})
    } else {
        json!({"program_token": replace_program(conn,device).await?, "device_id":device})
    };
    tx.commit().await?;
    Ok(reply(StatusCode::OK, value, None))
}
