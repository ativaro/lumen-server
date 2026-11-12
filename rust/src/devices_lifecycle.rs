//! Disconnect keeps account data; only the owner disposes of a device's backups.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, reject_retired_scope},
    devices_registry::{flag, identity, owner, parse},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, Row, types::Json as SqlJson};
use uuid::Uuid;

const NOT_FOUND: ApiError = ApiError(StatusCode::NOT_FOUND, "Gerät nicht gefunden.");

async fn owned(db: &mut PgConnection, id: Uuid, user: Uuid, lock: bool) -> Result<Value, ApiError> {
    let sql = if lock {
        "SELECT to_jsonb(d) FROM devices d WHERE id=$1 AND user_id=$2 FOR UPDATE"
    } else {
        "SELECT to_jsonb(d) FROM devices d WHERE id=$1 AND user_id=$2"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .bind(user)
        .fetch_optional(db)
        .await?;
    Ok(row.ok_or(NOT_FOUND)?.0)
}

fn target(row: &Value) -> Result<String, ApiError> {
    row["backup_target"]
        .as_str()
        .map(str::to_owned)
        .ok_or(crate::access::Error::Database.into())
}

async fn overview(db: &mut PgConnection, id: Uuid, user: Uuid) -> Result<Value, ApiError> {
    let row = owned(db, id, user, false).await?;
    let storage = target(&row)?;
    let kind: String = sqlx::query_scalar("SELECT kind FROM storage_targets WHERE id=$1")
        .bind(&storage)
        .fetch_one(&mut *db)
        .await?;
    let prefix = format!("backups/{user}/{id}/%");
    let stored = sqlx::query("SELECT count(*) objects,coalesce(sum(size),0)::bigint bytes FROM storage_objects WHERE target_id=$1 AND key LIKE $2")
        .bind(&storage).bind(&prefix).fetch_one(&mut *db).await?;
    let objects: i64 = stored.try_get("objects")?;
    let bytes: i64 = stored.try_get("bytes")?;
    let pending: i64 =
        sqlx::query_scalar("SELECT count(*) FROM storage_gc WHERE target_id=$1 AND key LIKE $2")
            .bind(&storage)
            .bind(&prefix)
            .fetch_one(&mut *db)
            .await?;
    let recoveries: i64 = sqlx::query_scalar("SELECT count(*) FROM backup_recovery WHERE source_device=$1 AND NOT revoked AND expires>now()")
        .bind(id).fetch_one(&mut *db).await?;
    let rest = kind == "rest";
    let mut state = row["backup_disposition"].clone();
    if state == "delete" {
        state = json!(if rest {
            "operator_required"
        } else if pending > 0 || objects > 0 {
            "deleting"
        } else {
            "deleted"
        });
    }
    Ok(json!({
        "id": row["id"], "name": row["name"], "revoked": row["revoked"],
        "disconnected_at": row["disconnected_at"], "capabilities": row["capabilities"],
        "backup": {
            "state": state, "kind": kind,
            "objects": if rest { Value::Null } else { json!(objects) },
            "bytes": if rest { Value::Null } else { json!(bytes) },
            "pending": pending, "active_recoveries": recoveries,
        },
    }))
}

async fn disconnect(
    db: &mut PgConnection,
    id: Uuid,
    user: Uuid,
    remove: bool,
) -> Result<Value, ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("backup:{id}"))
        .execute(&mut *db)
        .await?;
    owned(db, id, user, true).await?;
    sqlx::query("UPDATE devices SET revoked=true,removed=removed OR $1,permissions_revision=permissions_revision+CASE WHEN NOT revoked OR ($1 AND NOT removed) THEN 1 ELSE 0 END,disconnected_at=coalesce(disconnected_at,now()) WHERE id=$2")
        .bind(remove).bind(id).execute(&mut *db).await?;
    sqlx::query("DELETE FROM sessions WHERE device_id=$1")
        .bind(id)
        .execute(&mut *db)
        .await?;
    // The native push registration (R19) ends with the device.
    sqlx::query("DELETE FROM mobile_push_tokens WHERE device_id=$1")
        .bind(id)
        .execute(&mut *db)
        .await?;
    Ok(json!({"ok":true,"device_id":id.to_string()}))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::DELETE, &uri).await?;
    let id = identity(&id)?;
    let remove = flag(&uri, "remove")?;
    let user = tx.session.id;
    let result = disconnect(tx.registry().await?, id, user, remove).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn disconnection(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    let result = overview(tx.registry().await?, id, user).await?;
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Disposition {
    decision: String,
    #[serde(default)]
    confirm_name: String,
}

pub(crate) async fn backup_disposition(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::POST, &uri).await?;
    let id = identity(&id)?;
    let body: Disposition = parse(&body)?;
    if !matches!(body.decision.as_str(), "retain" | "delete")
        || body.confirm_name.chars().count() > 90
    {
        return Err(crate::api::invalid());
    }
    let user = tx.session.id;
    let conn = tx.registry().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("backup:{id}"))
        .execute(&mut *conn)
        .await?;
    let row = owned(conn, id, user, true).await?;
    let conflict = |text| ApiError(StatusCode::CONFLICT, text);
    if row["revoked"] != json!(true) {
        return Err(conflict("Zuerst die Geräteverbindung trennen."));
    }
    if row["backup_disposition"] == "delete" {
        if body.decision != "delete" {
            return Err(conflict(
                "Die angeforderte Löschung kann nicht zurückgenommen werden.",
            ));
        }
        tx.commit().await?;
        return Ok(Json(json!({"ok":true})));
    }
    if body.decision == "delete" {
        if Some(body.confirm_name.as_str()) != row["name"].as_str() {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Zum Löschen den Gerätenamen exakt eingeben.",
            ));
        }
        let active: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM backup_recovery WHERE source_device=$1 AND NOT revoked AND expires>now())")
            .bind(id).fetch_one(&mut *conn).await?;
        if active {
            return Err(conflict(
                "Zuerst aktive Wiederherstellungsfreigaben beenden.",
            ));
        }
        let storage = target(&row)?;
        let kind: String = sqlx::query_scalar("SELECT kind FROM storage_targets WHERE id=$1")
            .bind(&storage)
            .fetch_one(&mut *conn)
            .await?;
        if kind != "rest" {
            let base = format!("backups/{user}/{id}/");
            let missing: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM storage_backup_objects b WHERE b.device_id=$1 AND NOT EXISTS(SELECT 1 FROM storage_objects o WHERE o.target_id=$2 AND o.key=$3||b.path))")
                .bind(id).bind(&storage).bind(&base).fetch_one(&mut *conn).await?;
            if missing {
                return Err(conflict(
                    "Sicherungsbestand unvollständig erfasst. Betreiberprüfung erforderlich.",
                ));
            }
            // The existing collector retries unavailable storage without claiming deletion succeeded.
            sqlx::query("INSERT INTO storage_gc(target_id,key) SELECT target_id,key FROM storage_objects WHERE target_id=$1 AND key LIKE $2 ON CONFLICT DO NOTHING")
                .bind(&storage).bind(format!("{base}%")).execute(&mut *conn).await?;
            sqlx::query("DELETE FROM storage_backup_objects WHERE device_id=$1")
                .bind(id)
                .execute(&mut *conn)
                .await?;
        }
    }
    sqlx::query("UPDATE devices SET backup_disposition=$1 WHERE id=$2")
        .bind(&body.decision)
        .bind(id)
        .execute(&mut *conn)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

async fn paired(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    reject_retired_scope(uri)?;
    let tx = db.begin_paired(headers, None).await?;
    let Device::Paired(device) = tx.session.device else {
        return Err(crate::access::Error::Device.into());
    };
    Ok((tx, device))
}

pub(crate) async fn preview(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &uri).await?;
    let user = tx.session.id;
    let result = overview(tx.registry().await?, device, user).await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// A revoked token may only repeat this idempotent disconnect, never read data or change retention.
pub(crate) async fn disconnect_self(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let missing = ApiError(StatusCode::UNAUTHORIZED, "Geräteschlüssel fehlt.");
    let mut values = headers.get_all("authorization").iter();
    let value = values.next().and_then(|v| v.to_str().ok()).unwrap_or("");
    let (scheme, token) = value.split_once(' ').unwrap_or((value, ""));
    if !scheme.eq_ignore_ascii_case("bearer") || token.is_empty() || token.chars().count() > 200 {
        return Err(missing);
    }
    let hash: String = Sha256::digest(token.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let mut tx = db.registry_transaction().await?;
    let row: Option<(Uuid, Uuid)> = sqlx::query_as("SELECT d.id,d.user_id FROM devices d JOIN users u ON u.id=d.user_id WHERE d.token_hash=$1 AND u.active")
        .bind(&hash).fetch_optional(&mut *tx).await?;
    let (id, user) = row.ok_or(ApiError(StatusCode::UNAUTHORIZED, "Gerät nicht verbunden."))?;
    let result = disconnect(&mut tx, id, user, false).await?;
    tx.commit().await.map_err(crate::access::Error::from)?;
    Ok(Json(result))
}
