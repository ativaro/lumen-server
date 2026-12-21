//! Short-lived personal Vault ciphertext relay; decryption and explicit approval stay on clients.
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use ring::rand::{SecureRandom, SystemRandom};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, postgres::PgRow, types::Json as SqlJson};
use uuid::Uuid;

use crate::{
    access::{Database, RequestTransaction, session_hash},
    api::{ApiError, invalid},
    vault_sync::{ALL, Clients, advisory, browser, uuid},
};

const EXCHANGE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ungültiger verschlüsselter Austausch.",
);
const KEY: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ein RSA-OAEP-Schlüssel mit 3072 Bit wird benötigt.",
);
const NOT_FOUND: ApiError = ApiError(StatusCode::NOT_FOUND, "Entsperranfrage nicht gefunden.");
const ANSWERED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Entsperranfrage wurde bereits beantwortet.",
);
const EXPIRED: ApiError = ApiError(StatusCode::GONE, "Die Entsperranfrage ist abgelaufen.");
const NO_MOBILE: Clients = Clients {
    desktop: true,
    mobile: false,
};
const NO_DESKTOP: Clients = Clients {
    desktop: false,
    mobile: true,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct UnlockRequest {
    id: Uuid,
    version_id: Uuid,
    public_key: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Approval {
    ciphertext: String,
}

fn decode(value: &str) -> Result<Vec<u8>, ApiError> {
    let raw = STANDARD.decode(value).map_err(|_| EXCHANGE)?;
    if STANDARD.encode(&raw) != value {
        return Err(EXCHANGE);
    }
    Ok(raw)
}

/// Canonical DER SubjectPublicKeyInfo of an RSA key with a 3072-bit modulus and e=65537.
fn validate_key(value: &str) -> Result<(), ApiError> {
    use pkcs1::der::Decode;
    let raw = decode(value)?;
    let info = spki::SubjectPublicKeyInfoRef::from_der(&raw).map_err(|_| KEY)?;
    // Strict DER plus the fixed 422-byte layout of such a key leaves exactly one encoding.
    if info.algorithm != pkcs1::ALGORITHM_ID || raw.len() != 422 {
        return Err(KEY);
    }
    let public = pkcs1::RsaPublicKeyRef::from_der(info.subject_public_key.as_bytes().ok_or(KEY)?)
        .map_err(|_| KEY)?;
    let modulus = public.modulus.as_bytes();
    if modulus.len() != 384
        || modulus[0] & 0x80 == 0
        || public.public_exponent.as_bytes() != [1, 0, 1]
    {
        return Err(KEY);
    }
    Ok(())
}

struct Principal {
    device: Option<Uuid>,
    kind: Option<String>,
    revision: Option<i32>,
    label: String,
}

async fn principal(
    tx: &mut RequestTransaction,
    db: &Database,
    proof: &str,
) -> Result<Option<Principal>, ApiError> {
    let found = sqlx::query("SELECT * FROM lumen_vault_unlock_session($1,$2)")
        .bind(proof)
        .bind(db.origin())
        .fetch_optional(tx.connection())
        .await?;
    Ok(match found {
        Some(row) => Some(Principal {
            device: row.try_get("device_id")?,
            kind: row.try_get("device_kind")?,
            revision: row.try_get("permissions_revision")?,
            label: row.try_get("label")?,
        }),
        None => None,
    })
}

/// The exact cookie session behind this request, re-proven through the database function.
async fn actor(
    tx: &mut RequestTransaction,
    db: &Database,
    headers: &HeaderMap,
    mobile: bool,
) -> Result<(String, Principal), ApiError> {
    let proof = session_hash(headers)?;
    match principal(tx, db, &proof).await? {
        Some(found) if !mobile || found.kind.as_deref() == Some("mobile") => Ok((proof, found)),
        _ => Err(ApiError(
            StatusCode::FORBIDDEN,
            if mobile {
                "Eine aktuelle mobile Vault-Gerätefreigabe wird benötigt."
            } else {
                "Die Vault-Sitzung ist beendet."
            },
        )),
    }
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    clients: Clients,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = browser(db, headers, method, clients).await?;
    let user = tx.session.id;
    advisory(&mut tx, format!("vault:{user}")).await?;
    sqlx::query("UPDATE vault_unlock_requests SET state='expired',ciphertext=NULL WHERE expires<=clock_timestamp() AND state IN ('pending','approved')")
        .execute(tx.connection()).await?;
    sqlx::query(
        "DELETE FROM vault_unlock_requests WHERE expires<clock_timestamp()-interval '8 minutes'",
    )
    .execute(tx.connection())
    .await?;
    Ok(tx)
}

const COLUMNS: &str = "id,user_id,version_id,public_key,nonce,state,requester_label,requester_session,requester_device,requester_revision,approver_session,approver_device,approver_revision,ciphertext,jsonb_build_object('created',created,'expires',expires) AS times";

fn public(row: &PgRow) -> Result<Value, ApiError> {
    let id: Uuid = row.try_get("id")?;
    let user: Uuid = row.try_get("user_id")?;
    let version: Uuid = row.try_get("version_id")?;
    let key: String = row.try_get("public_key")?;
    let nonce: String = row.try_get("nonce")?;
    let binding = serde_json::to_vec(&json!([
        "lumen-vault-remote-v1",
        id,
        user,
        version,
        key,
        nonce
    ]))
    .map_err(|_| invalid())?;
    let digest = Sha256::digest(&binding);
    let code = u32::from_be_bytes([digest[0], digest[1], digest[2], digest[3]]) % 1_000_000;
    let times: SqlJson<Value> = row.try_get("times")?;
    Ok(json!({
        "id": id, "user_id": user, "version_id": version, "public_key": key, "nonce": nonce,
        "created": times.0["created"], "expires": times.0["expires"],
        "state": row.try_get::<String, _>("state")?,
        "requester_label": row.try_get::<String, _>("requester_label")?,
        "verification_code": format!("{code:06}"),
    }))
}

async fn live(tx: &mut RequestTransaction, db: &Database, row: &PgRow) -> Result<(), ApiError> {
    let current = sqlx::query("SELECT 1 FROM vault_versions WHERE id=$1 AND current FOR SHARE")
        .bind(row.try_get::<Uuid, _>("version_id")?)
        .fetch_optional(tx.connection())
        .await?;
    if current.is_none() {
        return Err(ApiError(
            StatusCode::GONE,
            "Die Entsperranfrage ist nicht mehr gültig.",
        ));
    }
    let requester = principal(tx, db, row.try_get("requester_session")?).await?;
    if requester.is_none_or(|p| {
        (p.device, p.revision)
            != (
                row.try_get("requester_device").ok().flatten(),
                row.try_get("requester_revision").ok().flatten(),
            )
    }) {
        return Err(ApiError(
            StatusCode::GONE,
            "Die anfragende Sitzung ist nicht mehr freigegeben.",
        ));
    }
    if row.try_get::<String, _>("state")? == "approved" {
        let session: Option<String> = row.try_get("approver_session")?;
        let approver = match session {
            Some(session) => principal(tx, db, &session).await?,
            None => None,
        };
        if approver.is_none_or(|p| {
            p.kind.as_deref() != Some("mobile")
                || (p.device, p.revision)
                    != (
                        row.try_get("approver_device").ok().flatten(),
                        row.try_get("approver_revision").ok().flatten(),
                    )
        }) {
            return Err(ApiError(
                StatusCode::GONE,
                "Die mobile Freigabe wurde inzwischen entzogen.",
            ));
        }
    }
    let valid: Option<bool> = sqlx::query_scalar(
        "SELECT expires>clock_timestamp() FROM vault_unlock_requests WHERE id=$1",
    )
    .bind(row.try_get::<Uuid, _>("id")?)
    .fetch_optional(tx.connection())
    .await?;
    if valid != Some(true) {
        return Err(EXPIRED);
    }
    Ok(())
}

async fn load(
    tx: &mut RequestTransaction,
    db: &Database,
    id: Uuid,
    proof: Option<&str>,
) -> Result<PgRow, ApiError> {
    let found = sqlx::query(sqlx::AssertSqlSafe(format!(
        "SELECT {COLUMNS} FROM vault_unlock_requests WHERE id=$1 FOR UPDATE"
    )))
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(NOT_FOUND)?;
    if proof.is_some_and(|p| found.try_get::<&str, _>("requester_session").ok() != Some(p)) {
        return Err(NOT_FOUND);
    }
    live(tx, db, &found).await?;
    Ok(found)
}

pub(crate) async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    body: axum::body::Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, ALL).await?;
    let body: UnlockRequest = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if !(1..=1024).contains(&body.public_key.chars().count()) {
        return Err(invalid());
    }
    validate_key(&body.public_key)?;
    let (proof, principal) = actor(&mut tx, &db, &headers, false).await?;
    if principal.kind.as_deref() == Some("mobile") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Anfrage wird im zu entsperrenden Browser erstellt.",
        ));
    }
    let head: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM vault_versions WHERE current FOR SHARE")
            .fetch_optional(tx.connection())
            .await?;
    if head != Some(body.version_id) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die aktuelle Tresorfassung hat sich geändert.",
        ));
    }
    let counts = sqlx::query("SELECT count(*) AS recent,count(*) FILTER(WHERE state IN ('pending','approved')) AS pending FROM vault_unlock_requests WHERE created>clock_timestamp()-interval '10 minutes'")
        .fetch_one(tx.connection()).await?;
    if counts.try_get::<i64, _>("recent")? >= 10 || counts.try_get::<i64, _>("pending")? >= 3 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Entsperranfragen. Bitte kurz warten.",
        ));
    }
    let mut nonce = [0; 32];
    SystemRandom::new()
        .fill(&mut nonce)
        .map_err(|_| invalid())?;
    let nonce = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(nonce);
    let user = tx.session.id;
    let inserted = sqlx::query(sqlx::AssertSqlSafe(format!("INSERT INTO vault_unlock_requests(id,user_id,version_id,requester_session,requester_device,requester_revision,requester_label,public_key,nonce) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(id) DO NOTHING RETURNING {COLUMNS}")))
        .bind(body.id).bind(user).bind(body.version_id).bind(&proof).bind(principal.device)
        .bind(principal.revision).bind(&principal.label).bind(&body.public_key).bind(&nonce)
        .fetch_optional(tx.connection()).await?
        .ok_or(ApiError(StatusCode::CONFLICT, "Diese Entsperrkennung wurde bereits verwendet."))?;
    let result = public(&inserted)?;
    // PostgreSQL delivers this only on commit; a rejected or rolled-back request wakes nobody.
    sqlx::query("SELECT pg_notify('lumen_vault_unlock',$1)")
        .bind(body.id.to_string())
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn pending(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, NO_DESKTOP).await?;
    let (proof, _) = actor(&mut tx, &db, &headers, true).await?;
    let rows = sqlx::query(sqlx::AssertSqlSafe(format!("SELECT {COLUMNS} FROM vault_unlock_requests WHERE state='pending' AND requester_session<>$1 ORDER BY created LIMIT 3 FOR UPDATE")))
        .bind(&proof)
        .fetch_all(tx.connection())
        .await?;
    let mut result = Vec::new();
    for row in rows {
        if live(&mut tx, &db, &row).await.is_ok() {
            result.push(public(&row)?);
        }
    }
    tx.commit().await?;
    Ok(Json(json!(result)))
}

pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, NO_MOBILE).await?;
    let id = uuid(&id)?;
    let (proof, _) = actor(&mut tx, &db, &headers, false).await?;
    let found = load(&mut tx, &db, id, Some(&proof)).await?;
    let result = public(&found)?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: axum::body::Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, NO_DESKTOP).await?;
    let id = uuid(&id)?;
    let body: Approval = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if body.ciphertext.chars().count() != 512 {
        return Err(invalid());
    }
    let ciphertext = decode(&body.ciphertext)?;
    if ciphertext.len() != 384 {
        return Err(EXCHANGE);
    }
    let (proof, principal) = actor(&mut tx, &db, &headers, true).await?;
    let found = load(&mut tx, &db, id, None).await?;
    if found.try_get::<&str, _>("requester_session")? == proof
        || found.try_get::<&str, _>("state")? != "pending"
    {
        return Err(ANSWERED);
    }
    actor(&mut tx, &db, &headers, true).await?;
    let changed = sqlx::query("UPDATE vault_unlock_requests SET state='approved',ciphertext=$1,approver_session=$2,approver_device=$3,approver_revision=$4 WHERE id=$5 AND expires>clock_timestamp() RETURNING id")
        .bind(&ciphertext).bind(&proof).bind(principal.device).bind(principal.revision).bind(id)
        .fetch_optional(tx.connection()).await?;
    if changed.is_none() {
        return Err(EXPIRED);
    }
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

/// The approved answer is handed out once: with no caller to receive it, it stays (`telemetry::with_the_page`).
pub(crate) async fn consume(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(consume_run(db, id, headers)).await
}

async fn consume_run(
    db: Database,
    id: String,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, NO_MOBILE).await?;
    let id = uuid(&id)?;
    let (proof, _) = actor(&mut tx, &db, &headers, false).await?;
    let found = load(&mut tx, &db, id, Some(&proof)).await?;
    if found.try_get::<&str, _>("state")? != "approved" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Keine freigegebene Antwort vorhanden.",
        ));
    }
    actor(&mut tx, &db, &headers, false).await?;
    let changed = sqlx::query("UPDATE vault_unlock_requests SET state='consumed',ciphertext=NULL WHERE id=$1 AND expires>clock_timestamp() RETURNING id")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    if changed.is_none() {
        return Err(EXPIRED);
    }
    let ciphertext: Vec<u8> = found
        .try_get::<Option<Vec<u8>>, _>("ciphertext")?
        .ok_or(EXPIRED)?;
    tx.commit().await?;
    Ok(Json(json!({"ciphertext": STANDARD.encode(ciphertext)})))
}

async fn finish(
    db: Database,
    id: String,
    headers: HeaderMap,
    state: &str,
    clients: Clients,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, clients).await?;
    let id = uuid(&id)?;
    let (proof, principal) = actor(&mut tx, &db, &headers, false).await?;
    let found = load(&mut tx, &db, id, None).await?;
    if found.try_get::<&str, _>("requester_session")? != proof
        && (state != "declined" || principal.kind.as_deref() != Some("mobile"))
    {
        return Err(NOT_FOUND);
    }
    if !matches!(found.try_get::<&str, _>("state")?, "pending" | "approved") {
        return Err(ANSWERED);
    }
    sqlx::query("UPDATE vault_unlock_requests SET state=$1,ciphertext=NULL WHERE id=$2")
        .bind(state)
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    finish(db, id, headers, "declined", ALL).await
}

pub(crate) async fn cancel(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    finish(db, id, headers, "cancelled", NO_MOBILE).await
}
