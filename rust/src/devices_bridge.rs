//! A paired device reads and reports only its own connection; grants are rechecked per request.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    devices_registry::parse,
    file_upload::Owner,
};
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

const SYNC_FEATURES: &[&str] = &[
    "note_collections_v1",
    "notifications_v1",
    "memory_sync_v1",
    "memory_context_v1",
    "memory_learning_v1",
    "memory_categories_v1",
    "knowledge_context_v1",
    "preferences_sync_v1",
];

async fn paired(
    db: &Database,
    headers: &HeaderMap,
    capability: Option<&str>,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let tx = db.begin_paired(headers, capability).await?;
    let Device::Paired(device) = tx.session.device else {
        return Err(crate::access::Error::Device.into());
    };
    Ok((tx, device))
}

/// The authenticated device row as the historic Python bridge principal saw it.
async fn principal(tx: &mut RequestTransaction, device: Uuid) -> Result<Value, ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('device_id',id,'notification_cursor',notification_cursor,'capabilities',capabilities,'protocol',protocol,'permissions_revision',permissions_revision) FROM devices WHERE id=$1")
        .bind(device).fetch_one(tx.registry().await?).await?;
    Ok(row.0)
}

pub(crate) async fn me(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, None).await?;
    let mut user = principal(&mut tx, device).await?;
    let id = tx.session.id;
    user["id"] = json!(id);
    user["name"] = json!(tx.session.name);
    tx.actor_role().await?;
    let can_create: Option<bool> = sqlx::query_scalar(
        "SELECT lumen_data_role(ROW($1,NULL)::lumen_data_owner) IN ('manager','editor')",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    let Value::Object(mut out) = user else {
        unreachable!("jsonb_build_object")
    };
    out.insert("can_create".into(), json!(can_create.unwrap_or(false)));
    out.insert("sync_features".into(), json!(SYNC_FEATURES));
    Ok(Json(Value::Object(out)))
}

fn has(grants: &Value, name: &str) -> bool {
    grants
        .as_array()
        .is_some_and(|v| v.iter().any(|g| g == name))
}

pub(crate) async fn sync(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let (tx, device) = paired(&db, &headers, None).await?;
    sync_snapshot(tx, device, uri).await
}

pub(crate) async fn sync_snapshot(
    mut tx: RequestTransaction,
    device: Uuid,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut after = Uuid::nil();
    let mut expected = None;
    for (key, value) in form_urlencoded::parse(uri.query().unwrap_or("").as_bytes()) {
        match key.as_ref() {
            "after" => after = Uuid::parse_str(&value).map_err(|_| invalid())?,
            "memory_version" => expected = Some(value.into_owned()),
            _ => {}
        }
    }
    let user = principal(&mut tx, device).await?;
    let id = tx.session.id;
    let owner = Owner(id, None);
    tx.actor_role().await?;
    // A shared event lock gives each page a committed snapshot; the version rejects a changed one.
    sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    let latest: i64 = sqlx::query_scalar("SELECT COALESCE(max(id),0) FROM events WHERE data_owner=$1::text::lumen_data_owner AND payload->>'kind'='memory'")
        .bind(owner.sql()).fetch_one(tx.connection()).await?;
    let version = format!("{latest}:{}", user["permissions_revision"]);
    if expected.is_some_and(|v| v != version) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das geteilte Gedächtnis hat sich geändert. Abgleich neu beginnen.",
        ));
    }
    let memories: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'updated',updated) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='memory' AND confirmed AND NOT deleted AND id>$2 ORDER BY id LIMIT 100")
        .bind(owner.sql()).bind(after).fetch_all(tx.connection()).await?;
    let tasks: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'prompt',prompt,'kind',kind,'state',state,'revision',revision,'generation',generation,'checkpoint',checkpoint,'created',created) FROM tasks WHERE actor_id=$1 AND target=$2 AND state='waiting_device' AND expires>now() ORDER BY created LIMIT 100")
        .bind(id).bind(device.to_string()).fetch_all(tx.connection()).await?;
    let cursor = user["notification_cursor"].as_i64().unwrap_or(0);
    let notifications: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(n)-'data_owner'-'owner_user_id'-'owner_project_id' FROM notifications n WHERE data_owner=$1::text::lumen_data_owner AND id>$2
        AND id<COALESCE((SELECT min(id) FROM notifications WHERE data_owner=$1::text::lumen_data_owner AND id>$2 AND (visible_after>now() OR snoozed_until>now())),9223372036854775807)
        ORDER BY id LIMIT 100",
    )
    .bind(owner.sql())
    .bind(cursor)
    .fetch_all(tx.connection())
    .await?;
    tx.commit().await?;
    let grants = &user["capabilities"];
    let unwrap = |rows: Vec<SqlJson<Value>>| rows.into_iter().map(|r| r.0).collect::<Vec<_>>();
    let memories = if has(grants, "memory") {
        unwrap(memories)
    } else {
        vec![]
    };
    let tasks = if has(grants, "desktop") && has(grants, "tasks") {
        unwrap(tasks)
    } else {
        vec![]
    };
    let notifications = if has(grants, "notifications") {
        let mut rows = unwrap(notifications);
        for row in &mut rows {
            if let Some(origin) = row.get_mut("origin") {
                crate::notifications::public_origin(origin);
            }
        }
        rows
    } else {
        vec![]
    };
    let memory_cursor = (memories.len() == 100).then(|| memories[99]["id"].clone());
    Ok(Json(json!({
        "memories": memories,
        "memory_cursor": memory_cursor,
        "memory_version": version,
        "capabilities": grants,
        "tasks": tasks,
        "notifications": notifications,
        "notification_protocol": 1,
        "user_id": id.to_string(),
    })))
}

#[derive(Deserialize)]
struct SyncReceipt {
    version: String,
}

pub(crate) async fn sync_complete(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, Some("memory")).await?;
    let body: SyncReceipt = parse(&body)?;
    let valid = body.version.len() <= 90
        && body.version.split_once(':').is_some_and(|(a, b)| {
            [a, b]
                .iter()
                .all(|p| !p.is_empty() && p.bytes().all(|c| c.is_ascii_digit()))
        });
    if !valid {
        return Err(invalid());
    }
    let owner = Owner(tx.session.id, None);
    let conn = tx.registry().await?;
    sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(&mut *conn)
        .await?;
    let row = sqlx::query(
        "SELECT permissions_revision,capabilities FROM devices WHERE id=$1 AND NOT revoked FOR UPDATE",
    )
    .bind(device)
    .fetch_optional(&mut *conn)
    .await?;
    let ended = ApiError(StatusCode::FORBIDDEN, "Gedächtniszugriff beendet.");
    let row = row.ok_or(ended)?;
    let grants: Vec<String> = row.try_get("capabilities")?;
    if !grants.iter().any(|g| g == "memory") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Gedächtniszugriff beendet.",
        ));
    }
    let revision: i32 = row.try_get("permissions_revision")?;
    let latest: i64 = sqlx::query_scalar("SELECT COALESCE(max(id),0) FROM events WHERE data_owner=$1::text::lumen_data_owner AND payload->>'kind'='memory'")
        .bind(owner.sql()).fetch_one(&mut *conn).await?;
    if body.version != format!("{latest}:{revision}") {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Abgleich ist nicht mehr aktuell.",
        ));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='memory' AND confirmed AND NOT deleted")
        .bind(owner.sql()).fetch_one(&mut *conn).await?;
    sqlx::query("UPDATE devices SET memory_synced_at=now(),memory_synced_version=$1,memory_synced_count=$2 WHERE id=$3")
        .bind(&body.version).bind(count).bind(device).execute(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
struct Ack {
    notification_id: i64,
}

pub(crate) async fn acknowledge(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, Some("notifications")).await?;
    let body: Ack = parse(&body)?;
    if body.notification_id < 1 {
        return Err(invalid());
    }
    let owner = Owner(tx.session.id, None);
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let valid: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM notifications WHERE id=$1 AND user_id=$2 AND data_owner=$3::text::lumen_data_owner)")
        .bind(body.notification_id).bind(user).bind(owner.sql()).fetch_one(&mut *conn).await?;
    if !valid {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Benachrichtigung nicht gefunden.",
        ));
    }
    sqlx::query(
        "UPDATE devices SET notification_cursor=GREATEST(notification_cursor,$1) WHERE id=$2",
    )
    .bind(body.notification_id)
    .bind(device)
    .execute(&mut *conn)
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn backup_complete(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, Some("backup")).await?;
    sqlx::query("UPDATE devices SET last_backup=now() WHERE id=$1")
        .bind(device)
        .execute(tx.registry().await?)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true,"source":"device-reported"})))
}

pub(crate) async fn connection(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, None).await?;
    let user = tx.session.id;
    let owner = Owner(user, None);
    let conn = tx.registry().await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('name',name,'capabilities',capabilities,'last_backup',last_backup,'last_check',last_check,'last_restore',last_restore,'backup_state',backup_state,'backup_error',backup_error,'memory_synced_at',memory_synced_at,'memory_synced_count',memory_synced_count) FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked")
        .bind(device).bind(user).fetch_optional(&mut *conn).await?;
    let row = row
        .ok_or(ApiError(StatusCode::FORBIDDEN, "Verbindung beendet."))?
        .0;
    let rights = &row["capabilities"];
    let tasks: Vec<SqlJson<Value>> = if has(rights, "tasks") {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'state',state,'target',target,'generation',generation) FROM tasks WHERE data_owner=$1::text::lumen_data_owner AND actor_id=$2 ORDER BY created DESC LIMIT 20")
            .bind(owner.sql()).bind(user).fetch_all(&mut *conn).await?
    } else {
        vec![]
    };
    tx.commit().await?;
    let pick = |keys: &[&str]| {
        Value::Object(
            keys.iter()
                .map(|k| ((*k).to_owned(), row[*k].clone()))
                .collect::<Map<_, _>>(),
        )
    };
    Ok(Json(json!({
        "name": row["name"],
        "capabilities": rights,
        "tasks": tasks.into_iter().map(|t| t.0).collect::<Vec<_>>(),
        "backup": if has(rights, "backup") { pick(&["last_backup","last_check","last_restore","backup_state","backup_error"]) } else { Value::Null },
        "memory": if has(rights, "memory") { pick(&["memory_synced_at","memory_synced_count"]) } else { Value::Null },
    })))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Inventory {
    connector: String,
    os: String,
    architecture: String,
    lumen: String,
    #[serde(default)]
    status_access: Option<bool>,
    #[serde(default)]
    folder_listing: bool,
    #[serde(default)]
    computer_effects: bool,
    supported: Vec<String>,
}

pub(crate) async fn inventory(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, None).await?;
    let body: Inventory = parse(&body)?;
    let within = |v: &str, n: usize| v.chars().count() <= n;
    if !within(&body.connector, 40)
        || !within(&body.os, 170)
        || !within(&body.architecture, 40)
        || !within(&body.lumen, 80)
        || body.supported.len() > 4
        || body.supported.iter().any(|v| {
            !matches!(
                v.as_str(),
                "system_snapshot" | "wake" | "services" | "update"
            )
        })
    {
        return Err(invalid());
    }
    let mut stored = json!({"connector":body.connector,"os":body.os,"architecture":body.architecture,"lumen":body.lumen,"supported":body.supported});
    if let Some(access) = body.status_access {
        stored["status_access"] = json!(access);
    }
    if body.folder_listing {
        stored["folder_listing"] = json!(true);
    }
    if body.computer_effects && body.folder_listing {
        stored["computer_effects"] = json!(true);
    }
    sqlx::query("UPDATE devices SET inventory=$1,inventory_seen=now() WHERE id=$2 AND NOT revoked")
        .bind(SqlJson(stored))
        .bind(device)
        .execute(tx.registry().await?)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SystemAccess {
    enabled: bool,
}

pub(crate) async fn system_access(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, None).await?;
    let body: SystemAccess = parse(&body)?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let rights: Option<Vec<String>> = sqlx::query_scalar(
        "SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR UPDATE",
    )
    .bind(device)
    .bind(user)
    .fetch_optional(&mut *conn)
    .await?;
    let mut rights: Vec<String> = rights
        .ok_or(ApiError(StatusCode::FORBIDDEN, "Gerätezugriff beendet."))?
        .into_iter()
        .filter(|v| v != "system_read")
        .collect();
    if body.enabled {
        if !rights.iter().any(|v| v == "desktop") {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Desktop-Zugriff zuerst im Server freigeben.",
            ));
        }
        rights.push("system_read".into());
    }
    sqlx::query(
        "UPDATE devices SET capabilities=$1, permissions_revision=permissions_revision+1 WHERE id=$2",
    )
    .bind(&rights)
    .bind(device)
    .execute(&mut *conn)
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
