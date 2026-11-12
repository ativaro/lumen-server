//! Explicit shared KDBX access. Membership and key epoch gate ciphertext; nothing is decrypted here.
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    vault_sync::{
        ALL, CURRENT, FIELDS, FULL, MISSING, REUSED, TAKEN, advisory, browser, download, gc,
        optional_uuid, query, reauthorize, receive, refence, row, store, uuid,
    },
};

const OWNER: &[&str] = &["owner"];
const WRITERS: &[&str] = &["owner", "editor"];
const MEMBERS: &[&str] = &["owner", "editor", "reader"];

#[derive(Deserialize)]
struct NewVault {
    title: String,
}

#[derive(Deserialize)]
struct Member {
    email: String,
    #[serde(default = "reader")]
    role: String,
}
fn reader() -> String {
    "reader".into()
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    browser(db, headers, method, uri, ALL).await
}

/// Serializes one shared vault and returns its owner after checking the caller's live role.
async fn access(tx: &mut RequestTransaction, id: Uuid, roles: &[&str]) -> Result<Uuid, ApiError> {
    advisory(tx, format!("shared-vault:{id}")).await?;
    let found =
        sqlx::query("SELECT owner_id,lumen_vault_role(id) AS role FROM shared_vaults WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Tresor nicht gefunden."))?;
    let role: Option<String> = found.try_get("role")?;
    if !role.is_some_and(|r| roles.contains(&r.as_str())) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Tresorfreigabe erlaubt die Aktion nicht.",
        ));
    }
    Ok(found.try_get("owner_id")?)
}

async fn json_rows(
    tx: &mut RequestTransaction,
    sql: String,
    id: Option<Uuid>,
) -> Result<Value, ApiError> {
    let mut select = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql));
    if let Some(id) = id {
        select = select.bind(id);
    }
    let rows = select.fetch_all(tx.connection()).await?;
    Ok(json!(rows.into_iter().map(|v| v.0).collect::<Vec<_>>()))
}

pub(crate) async fn vaults(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let result = json_rows(&mut tx, "SELECT jsonb_build_object('id',id,'title',title,'epoch',epoch,'role',lumen_vault_role(id)) FROM shared_vaults ORDER BY created,id LIMIT 100".into(), None).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: axum::body::Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let body: NewVault = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if !(1..=100).contains(&body.title.chars().count()) {
        return Err(invalid());
    }
    db.vault_destination().await?;
    let user = tx.session.id;
    advisory(&mut tx, format!("shared-vault-owner:{user}")).await?;
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM shared_vaults WHERE owner_id=$1")
        .bind(user)
        .fetch_one(tx.connection())
        .await?;
    if count >= 20 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 20 gemeinsame Tresore.",
        ));
    }
    let title = body.title.trim();
    let created: SqlJson<Value> = sqlx::query_scalar("INSERT INTO shared_vaults(id,owner_id,title) VALUES($1,$2,$3) RETURNING jsonb_build_object('id',id,'title',title,'epoch',epoch,'role','owner')")
        .bind(Uuid::new_v4()).bind(user).bind(if title.is_empty() { "Tresor" } else { title })
        .fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(created.0))
}

pub(crate) async fn members(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let id = uuid(&id)?;
    access(&mut tx, id, MEMBERS).await?;
    let result = json_rows(&mut tx, "SELECT jsonb_build_object('user_id',user_id,'name',name,'role',role) FROM vault_members WHERE vault_id=$1 ORDER BY name,user_id".into(), Some(id)).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn add_member(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
    body: axum::body::Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let id = uuid(&id)?;
    let body: Member = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if !(3..=254).contains(&body.email.chars().count())
        || !matches!(body.role.as_str(), "reader" | "editor")
    {
        return Err(invalid());
    }
    let owner = access(&mut tx, id, OWNER).await?;
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM vault_members WHERE vault_id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if count >= 50 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 50 Tresormitglieder.",
        ));
    }
    let person = tx
        .vault_account(&body.email.to_lowercase())
        .await?
        .filter(|(person, _)| *person != owner)
        .ok_or(ApiError(
            StatusCode::BAD_REQUEST,
            "Aktives anderes Lumen-Konto erforderlich.",
        ))?;
    sqlx::query("INSERT INTO vault_members(vault_id,user_id,name,role) VALUES($1,$2,$3,$4) ON CONFLICT(vault_id,user_id) DO UPDATE SET role=excluded.role,name=excluded.name")
        .bind(id).bind(person.0).bind(&person.1).bind(&body.role)
        .execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub(crate) async fn versions(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let id = uuid(&id)?;
    access(&mut tx, id, MEMBERS).await?;
    let result = json_rows(&mut tx, format!("SELECT to_jsonb(v) FROM (SELECT {FIELDS},epoch FROM shared_vault_versions WHERE vault_id=$1 ORDER BY created DESC,id LIMIT 200) v"), Some(id)).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn content(
    State(db): State<Database>,
    Path((id, version)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let (id, version) = (uuid(&id)?, uuid(&version)?);
    access(&mut tx, id, MEMBERS).await?;
    download(tx, "shared_vault_versions", version, Some(id)).await
}

pub(crate) async fn upload(
    State(db): State<Database>,
    Path((id, version)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (parts, body) = request.into_parts();
    let (headers, uri) = (parts.headers, parts.uri);
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let (id, version) = (uuid(&id)?, uuid(&version)?);
    let epoch: i32 = query(&uri, "epoch")
        .and_then(|v| v.trim().parse().ok())
        .ok_or_else(invalid)?;
    let expected = optional_uuid(&uri, "expected")?;
    let revoke = optional_uuid(&uri, "revoke")?;
    let roles = if revoke.is_some() { OWNER } else { WRITERS };
    access(&mut tx, id, roles).await?;
    let device = std::mem::replace(&mut tx.session.device, Device::Browser);
    tx.commit().await?;
    let upload = receive(&db, body).await?;
    let mut tx = reauthorize(&db, &headers, &uri, false, &device).await?;
    access(&mut tx, id, roles).await?;
    let current: i32 = sqlx::query_scalar("SELECT epoch FROM shared_vaults WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    let select = format!(
        "SELECT to_jsonb(v) FROM (SELECT {FIELDS},epoch FROM shared_vault_versions WHERE vault_id=$1 AND "
    );
    let old = row(&mut tx, format!("{select}id=$2) v"), &[id, version]).await?;
    let head = row(&mut tx, format!("{select}current) v"), &[id]).await?;
    if let Some(old) = old {
        if old["sha256"] != json!(upload.sha)
            || old["parent"] != json!(expected)
            || old["epoch"] != json!(epoch + revoke.is_some() as i32)
        {
            return Err(REUSED);
        }
        tx.commit().await?;
        return Ok(Json(
            json!({"applied": old["current"], "version": old, "head": head}),
        ));
    }
    if current != epoch {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Tresorschlüssel wurde geändert. Bitte neu entsperren.",
        ));
    }
    let quota = sqlx::query("SELECT count(*) n,coalesce(sum(size),0)::bigint size FROM shared_vault_versions WHERE vault_id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if quota.try_get::<i64, _>("n")? >= 200
        || quota.try_get::<i64, _>("size")? as u64 + upload.size > 512 * 1024 * 1024
    {
        return Err(FULL);
    }
    let applied = expected.map(|v| json!(v)).unwrap_or(Value::Null)
        == head.as_ref().map_or(Value::Null, |h| h["id"].clone());
    let mut epoch = epoch;
    if let Some(member) = revoke {
        let Some(head) = head.as_ref().filter(|_| applied) else {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Tresor inzwischen geändert. Vor dem Entzug erneut abgleichen.",
            ));
        };
        if head["sha256"] == json!(upload.sha) {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Vor dem Entzug ist eine neue Verschlüsselung erforderlich.",
            ));
        }
        let removed = sqlx::query(
            "DELETE FROM vault_members WHERE vault_id=$1 AND user_id=$2 RETURNING user_id",
        )
        .bind(id)
        .bind(member)
        .fetch_optional(tx.connection())
        .await?;
        if removed.is_none() {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Tresormitglied nicht gefunden.",
            ));
        }
        sqlx::query("UPDATE shared_vaults SET epoch=epoch+1 WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        epoch += 1;
    }
    let (target, key) = store(&db, &mut tx, upload.file).await?;
    let mut tx = refence(&db, tx, &headers).await?;
    if applied {
        sqlx::query("UPDATE shared_vault_versions SET current=false WHERE vault_id=$1 AND current")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    let inserted: Option<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!("WITH v AS (INSERT INTO shared_vault_versions(id,vault_id,epoch,parent,current,sha256,storage_target,object_key,size) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(id) DO NOTHING RETURNING {FIELDS},epoch) SELECT to_jsonb(v) FROM v")))
        .bind(version).bind(id).bind(epoch).bind(expected).bind(applied).bind(&upload.sha)
        .bind(&target).bind(&key).bind(upload.size as i64)
        .fetch_optional(tx.connection()).await?;
    let version = inserted.ok_or(TAKEN)?.0;
    tx.vault_publish(&target, &key).await?;
    tx.commit().await?;
    let head = if applied {
        version.clone()
    } else {
        head.unwrap_or(Value::Null)
    };
    Ok(Json(
        json!({"version": version, "head": head, "applied": applied}),
    ))
}

pub(crate) async fn remove(
    State(db): State<Database>,
    Path((id, version)): Path<(String, String)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE, &uri).await?;
    let (id, version) = (uuid(&id)?, uuid(&version)?);
    access(&mut tx, id, OWNER).await?;
    let found = sqlx::query("SELECT current,storage_target,object_key FROM shared_vault_versions WHERE vault_id=$1 AND id=$2")
        .bind(id)
        .bind(version)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(MISSING)?;
    if found.try_get::<bool, _>("current")? {
        return Err(CURRENT);
    }
    gc(
        &mut tx,
        found.try_get("storage_target")?,
        found.try_get("object_key")?,
    )
    .await?;
    sqlx::query("DELETE FROM shared_vault_versions WHERE vault_id=$1 AND id=$2")
        .bind(id)
        .bind(version)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}
