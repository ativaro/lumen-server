//! Browser-approved Mobile sign-in, receipt revocation and lost-acknowledgement-safe renewal.
use super::auth_sessions::{
    Mobile, anonymous, cookie, give_back, hash, limit, mobile_device, new_session, object, path_id,
    pattern, reply, secure_flag, sign_in, text, token, urlsafe, user, uuid,
};
use super::{AREAS, Database, session_hash};
use crate::api::{ApiError, invalid};
use axum::{
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::{Value, json};
use sqlx::{PgConnection, Row, postgres::PgRow};
use subtle::ConstantTimeEq;
use uuid::Uuid;

const EXPIRED: ApiError = ApiError(
    StatusCode::GONE,
    "QR-Anmeldung abgelaufen. Bitte einen neuen Code erstellen.",
);
const ENDED: ApiError = ApiError(
    StatusCode::UNAUTHORIZED,
    "Die Geräteverbindung wurde beendet. Bitte erneut anmelden.",
);
const MOBILE_ONLY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Eine mobile Geräteverbindung wird benötigt.",
);

fn equal(left: &str, right: &str) -> bool {
    bool::from(left.as_bytes().ct_eq(right.as_bytes()))
}

/// Shared with desktop pairing: user lock first, then the device row.
pub(super) async fn reconnect_target(
    db: &mut PgConnection,
    device: Uuid,
    owner: Uuid,
    kind: &str,
    revision: Option<i32>,
) -> Result<PgRow, ApiError> {
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(owner)
        .execute(&mut *db)
        .await?;
    let row = sqlx::query("SELECT id,kind,removed,permissions_revision,backup_disposition,capabilities FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE")
        .bind(device).bind(owner).fetch_optional(&mut *db).await?
        .filter(|row| !row.get::<bool, _>("removed"))
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Gerät nicht gefunden."))?;
    if row.try_get::<&str, _>("kind")? != kind {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte die passende Geräteart zum Wiederverbinden wählen.",
        ));
    }
    if revision.is_some_and(|value| row.get::<i32, _>("permissions_revision") != value) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Verbindung wurde inzwischen geändert. Bitte erneut starten.",
        ));
    }
    if kind == "desktop" && row.try_get::<&str, _>("backup_disposition")? == "delete" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Für diese Gerätekennung ist eine Sicherungslöschung beauftragt. Bitte als neues Gerät verbinden.",
        ));
    }
    Ok(row)
}

/// Binds the session carrying `csrf` to a new or reconnected Mobile device; returns its revoke receipt.
async fn bind(
    db: &mut PgConnection,
    owner: Uuid,
    csrf: &str,
    identity: Option<Uuid>,
    target: Option<Uuid>,
    revision: Option<i32>,
) -> Result<String, ApiError> {
    let identity = identity.unwrap_or_else(Uuid::new_v4);
    let device = target.unwrap_or(identity);
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(owner)
        .execute(&mut *db)
        .await?;
    if target.is_some() {
        reconnect_target(db, device, owner, "mobile", revision).await?;
    }
    let active: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM devices WHERE user_id=$1 AND NOT revoked AND id!=$2",
    )
    .bind(owner)
    .bind(device)
    .fetch_one(&mut *db)
    .await?;
    if active >= 20 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zuerst eine nicht mehr benötigte Geräteverbindung trennen.",
        ));
    }
    if target.is_some() {
        sqlx::query("DELETE FROM sessions WHERE device_id=$1")
            .bind(device)
            .execute(&mut *db)
            .await?;
        sqlx::query("DELETE FROM mobile_push_tokens WHERE device_id=$1")
            .bind(device)
            .execute(&mut *db)
            .await?;
        sqlx::query("UPDATE devices SET revoked=false,disconnected_at=NULL,last_seen=NULL,permissions_revision=permissions_revision+1 WHERE id=$1")
            .bind(device).execute(&mut *db).await?;
    } else {
        sqlx::query("INSERT INTO devices(id,user_id,name,token_hash,capabilities,kind) VALUES($1,$2,'Lumen Mobile',$3,$4,'mobile')")
            .bind(identity).bind(owner).bind(format!("mobile-session:{identity}")).bind(AREAS).execute(&mut *db).await?;
    }
    let revoke = token(32)?;
    let bound = sqlx::query(
        "UPDATE sessions SET device_id=$1,mobile_id=$2,revoke_hash=$3 WHERE user_id=$4 AND csrf=$5",
    )
    .bind(device)
    .bind(identity)
    .bind(hash(&revoke))
    .bind(owner)
    .bind(csrf)
    .execute(&mut *db)
    .await?;
    // A password sign-in commits its session before this transaction: ended since, and no phone stays.
    if bound.rows_affected() == 0 {
        return Err(ENDED);
    }
    Ok(revoke)
}

async fn revoke_device(
    db: &mut PgConnection,
    device: Uuid,
    owner: Option<Uuid>,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE id=$1 AND ($2::uuid IS NULL OR (user_id=$2 AND kind='mobile'))")
        .bind(device).bind(owner).execute(&mut *db).await?;
    Ok(())
}

pub(crate) async fn password(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    let (owner, session, csrf) = sign_in(&db, request).await?;
    let mut tx = db.transaction().await?;
    // The device is only in the answer, like the session: a page that has gone leaves neither (the error takes the session back).
    let bound =
        crate::telemetry::with_the_page(bind(&mut tx, owner, &csrf, None, None, None)).await;
    let revoke = match bound {
        Ok(revoke) => {
            tx.commit().await?;
            revoke
        }
        Err(error) => {
            drop(tx);
            sqlx::query("DELETE FROM sessions WHERE csrf=$1")
                .bind(&csrf)
                .execute(&db.pool)
                .await?;
            return Err(error);
        }
    };
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf,"revoke_token":revoke}),
        Some(cookie(&session, 604800, secure)),
    ))
}

pub(crate) async fn revocation(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::POST, Mobile::Any, false).await?;
    let device = mobile_device(&tx).ok_or(MOBILE_ONLY)?;
    let revoke = token(32)?;
    let (owner, csrf) = (tx.session.id, tx.session.csrf.clone());
    sqlx::query("UPDATE sessions SET revoke_hash=$1 WHERE user_id=$2 AND csrf=$3 AND device_id=$4")
        .bind(hash(&revoke))
        .bind(owner)
        .bind(csrf)
        .bind(device)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"revoke_token":revoke}), None))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let peer = anonymous(&db, &request).await?;
    let body = object(request, false).await?;
    let receipt = text(&body, "token", 0, 64, None)?;
    pattern(&receipt, 43, urlsafe)?;
    limit(&db, &peer, "mobile-revoke").await?;
    let mut tx = db.transaction().await?;
    let row: Option<(Option<Uuid>, Uuid)> =
        sqlx::query_as("SELECT device_id,user_id FROM sessions WHERE revoke_hash=$1")
            .bind(hash(&receipt))
            .fetch_optional(&mut *tx)
            .await?;
    if let Some((device, owner)) = row {
        sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
            .bind(owner)
            .execute(&mut *tx)
            .await?;
        if let Some(device) = device {
            revoke_device(&mut tx, device, None).await?;
        }
        sqlx::query("DELETE FROM sessions WHERE device_id=$1")
            .bind(device)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

pub(crate) async fn enrol(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::POST, Mobile::Deny, false).await?;
    let (owner, csrf) = (tx.session.id, tx.session.csrf.clone());
    let bound: Option<Option<Uuid>> = sqlx::query_scalar(
        "SELECT device_id FROM sessions WHERE csrf=$1 AND user_id=$2 FOR UPDATE",
    )
    .bind(&csrf)
    .bind(owner)
    .fetch_optional(tx.connection())
    .await?;
    if !matches!(bound, Some(None)) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Anmeldung ist bereits einem Gerät zugeordnet.",
        ));
    }
    let revoke = bind(tx.connection(), owner, &csrf, None, None, None).await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"revoke_token":revoke}), None))
}

fn check_code() -> Result<String, ApiError> {
    loop {
        let mut raw = [0u8; 4];
        SystemRandom::new()
            .fill(&mut raw)
            .map_err(|_| ApiError::from(super::Error::Database))?;
        let value = u32::from_be_bytes(raw);
        // Rejection sampling keeps all six-digit codes equally likely.
        if value < 4_294_000_000 {
            return Ok(format!("{:06}", value % 1_000_000));
        }
    }
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    let mut tx = user(&db, &headers, &Method::POST, Mobile::Deny, false).await?;
    let peer = super::auth_sessions::peer(&request);
    let parent = session_hash(request.headers())?;
    let target = uuid(&object(request, true).await?, "target_device_id")?;
    let owner = tx.session.id;
    let windows = limit(&db, &peer, &format!("mobile:{owner}")).await?;
    let (identity, ticket) = (Uuid::new_v4(), token(32)?);
    let mut revision = None;
    if let Some(target) = target {
        let row = reconnect_target(tx.connection(), target, owner, "mobile", None).await?;
        revision = Some(row.try_get::<i32, _>("permissions_revision")?);
        sqlx::query("DELETE FROM mobile_logins WHERE target_device_id=$1 AND NOT consumed")
            .bind(target)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("DELETE FROM mobile_logins WHERE expires<now() OR parent_hash=$1")
        .bind(&parent)
        .execute(tx.connection())
        .await?;
    let expires: Value = sqlx::query_scalar("INSERT INTO mobile_logins(id,user_id,parent_hash,token_hash,check_code,expires,target_device_id,target_revision) VALUES($1,$2,$3,$4,$5,now()+interval '2 minutes',$6,$7) RETURNING to_jsonb(expires)")
        .bind(identity).bind(owner).bind(&parent).bind(hash(&ticket)).bind(check_code()?).bind(target).bind(revision)
        .fetch_one(tx.connection()).await?;
    tx.commit().await?;
    // The person's own ten codes per ten minutes stay; a code made costs the shared address nothing.
    give_back(&db, &peer, None, &windows).await?;
    Ok(reply(
        StatusCode::OK,
        json!({"id":identity,"token":ticket,"expires":expires}),
        None,
    ))
}

struct Claim {
    token: String,
    verifier: String,
}

fn claim_body(body: &serde_json::Map<String, Value>) -> Result<Claim, ApiError> {
    let token = text(body, "token", 0, 64, None)?;
    pattern(&token, 43, urlsafe)?;
    let verifier = text(body, "verifier", 0, 64, None)?;
    pattern(&verifier, 64, |b| {
        b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
    })?;
    Ok(Claim { token, verifier })
}

async fn pending(db: &mut PgConnection, ticket: &str) -> Result<PgRow, ApiError> {
    sqlx::query("SELECT id FROM users WHERE id=(SELECT user_id FROM mobile_logins WHERE token_hash=$1) FOR UPDATE")
        .bind(ticket).execute(&mut *db).await?;
    sqlx::query("SELECT m.* FROM mobile_logins m JOIN sessions s ON s.token_hash=m.parent_hash JOIN users u ON u.id=m.user_id WHERE m.token_hash=$1 AND m.expires>now() AND s.expires>now() AND u.active AND NOT m.consumed FOR UPDATE OF m,s,u")
        .bind(ticket).fetch_optional(&mut *db).await?.ok_or(EXPIRED)
}

pub(crate) async fn claim(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let peer = anonymous(&db, &request).await?;
    let body = claim_body(&object(request, false).await?)?;
    let windows = limit(&db, &peer, "mobile-claim").await?;
    let mut tx = db.transaction().await?;
    let row = pending(&mut tx, &hash(&body.token)).await?;
    let verifier = hash(&body.verifier);
    let saved = row.try_get::<Option<String>, _>("verifier_hash")?;
    if let Some(saved) = &saved
        && !equal(saved, &verifier)
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Code wurde bereits gescannt. Bitte einen neuen erstellen.",
        ));
    }
    sqlx::query("UPDATE mobile_logins SET verifier_hash=$1 WHERE id=$2")
        .bind(verifier)
        .bind(row.try_get::<Uuid, _>("id")?)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    // Only the scan that takes the code is free; the same phone may ask again with it, counted as before.
    if saved.is_none() {
        give_back(&db, &peer, Some("mobile-claim"), &windows).await?;
    }
    Ok(reply(
        StatusCode::OK,
        json!({"check_code":row.try_get::<String, _>("check_code")?}),
        None,
    ))
}

/// An approved login becomes a session that only its caller receives: with no caller it stays unused
/// (`telemetry::with_the_page`).
pub(crate) async fn exchange(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(exchange_run(db, request)).await
}

async fn exchange_run(db: Database, request: Request) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    anonymous(&db, &request).await?;
    let body = claim_body(&object(request, false).await?)?;
    let mut tx = db.transaction().await?;
    let row = pending(&mut tx, &hash(&body.token)).await?;
    let saved: Option<String> = row.try_get("verifier_hash")?;
    if !saved.is_some_and(|saved| equal(&saved, &hash(&body.verifier))) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Ungültige Gerätebestätigung.",
        ));
    }
    if !row.try_get::<bool, _>("approved")? {
        return Ok(reply(StatusCode::ACCEPTED, json!({"pending":true}), None));
    }
    let (identity, owner): (Uuid, Uuid) = (row.try_get("id")?, row.try_get("user_id")?);
    let (session, csrf) = new_session(&mut tx, owner).await?;
    let revoke = bind(
        &mut tx,
        owner,
        &csrf,
        Some(identity),
        row.try_get("target_device_id")?,
        row.try_get("target_revision")?,
    )
    .await?;
    sqlx::query("UPDATE mobile_logins SET consumed=true WHERE id=$1")
        .bind(identity)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf,"revoke_token":revoke}),
        Some(cookie(&session, 604800, secure)),
    ))
}

pub(crate) async fn sessions(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::GET, Mobile::Deny, false).await?;
    let owner = tx.session.id;
    let rows: Value = sqlx::query_scalar("SELECT coalesce(jsonb_agg(jsonb_build_object('id',device_id,'created',created,'expires',expires) ORDER BY expires DESC),'[]') FROM sessions WHERE user_id=$1 AND mobile_id IS NOT NULL AND expires>now()")
        .bind(owner).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, rows, None))
}

pub(crate) async fn end_session(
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
    revoke_device(tx.connection(), identity, Some(owner)).await?;
    sqlx::query("DELETE FROM sessions WHERE user_id=$1 AND device_id=$2")
        .bind(owner)
        .bind(identity)
        .execute(tx.connection())
        .await?;
    sqlx::query("DELETE FROM mobile_push_tokens WHERE user_id=$1 AND device_id=$2")
        .bind(owner)
        .bind(identity)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

async fn owned(
    db: &mut PgConnection,
    identity: Uuid,
    owner: Uuid,
    parent: &str,
) -> Result<PgRow, ApiError> {
    sqlx::query("SELECT * FROM mobile_logins WHERE id=$1 AND user_id=$2 AND parent_hash=$3 AND expires>now() FOR UPDATE")
        .bind(identity).bind(owner).bind(parent).fetch_optional(&mut *db).await?.ok_or(EXPIRED)
}

pub(crate) async fn ticket(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::GET, Mobile::Deny, false).await?;
    let identity = path_id(&identity)?;
    let owner = tx.session.id;
    let row = owned(tx.connection(), identity, owner, &session_hash(&headers)?).await?;
    tx.commit().await?;
    let claimed = row.try_get::<Option<String>, _>("verifier_hash")?.is_some();
    let state = if row.try_get("consumed")? {
        "connected"
    } else if row.try_get("approved")? {
        "approved"
    } else if claimed {
        "claimed"
    } else {
        "waiting"
    };
    let code = claimed.then(|| row.get::<String, _>("check_code"));
    Ok(reply(
        StatusCode::OK,
        json!({"state":state,"check_code":code}),
        None,
    ))
}

pub(crate) async fn approve(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::POST, Mobile::Deny, false).await?;
    let identity = path_id(&identity)?;
    let owner = tx.session.id;
    let row = owned(tx.connection(), identity, owner, &session_hash(&headers)?).await?;
    if row.try_get::<Option<String>, _>("verifier_hash")?.is_none() || row.try_get("consumed")? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst mit dem iPhone scannen.",
        ));
    }
    sqlx::query("UPDATE mobile_logins SET approved=true WHERE id=$1")
        .bind(identity)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

pub(crate) async fn cancel(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::DELETE, Mobile::Deny, false).await?;
    let identity = path_id(&identity)?;
    let owner = tx.session.id;
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(owner)
        .execute(tx.connection())
        .await?;
    // Once exchanged, the phone owns the session even if the browser missed the reply.
    sqlx::query(
        "DELETE FROM mobile_logins WHERE id=$1 AND user_id=$2 AND parent_hash=$3 AND NOT consumed",
    )
    .bind(identity)
    .bind(owner)
    .bind(session_hash(&headers)?)
    .execute(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

async fn lock_device(db: &mut PgConnection, owner: Uuid, device: Uuid) -> Result<(), ApiError> {
    // Same user -> device order as pairing and permission changes.
    let active: Option<bool> =
        sqlx::query_scalar("SELECT active FROM users WHERE id=$1 FOR UPDATE")
            .bind(owner)
            .fetch_optional(&mut *db)
            .await?;
    let row: Option<(bool, String)> =
        sqlx::query_as("SELECT revoked,kind FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE")
            .bind(device)
            .bind(owner)
            .fetch_optional(&mut *db)
            .await?;
    if active != Some(true) || !row.is_some_and(|(revoked, kind)| !revoked && kind == "mobile") {
        return Err(ENDED);
    }
    Ok(())
}

pub(crate) async fn register_renewal(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    let mut tx = user(&db, &headers, &Method::PUT, Mobile::Any, false).await?;
    let device = mobile_device(&tx).ok_or(MOBILE_ONLY)?;
    let next = text(&object(request, false).await?, "token", 0, 64, None)?;
    pattern(&next, 43, urlsafe)?;
    let owner = tx.session.id;
    lock_device(tx.connection(), owner, device).await?;
    let session: String = sqlx::query_scalar("SELECT token_hash FROM sessions WHERE token_hash=$1 AND device_id=$2 AND user_id=$3 AND mobile_id IS NOT NULL AND expires>clock_timestamp() FOR UPDATE")
        .bind(session_hash(&headers)?).bind(device).bind(owner).fetch_optional(tx.connection()).await?.ok_or(ENDED)?;
    sqlx::query("INSERT INTO mobile_renewals(device_id,user_id,session_hash,token_hash) VALUES($1,$2,$3,$4) ON CONFLICT(device_id) DO UPDATE SET session_hash=excluded.session_hash,token_hash=excluded.token_hash,previous_hash=NULL,operation_id=NULL,reply_cipher=NULL,updated=clock_timestamp()")
        .bind(device).bind(owner).bind(session).bind(hash(&next)).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

pub(crate) async fn renew(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    let peer = anonymous(&db, &request).await?;
    let body = object(request, false).await?;
    let (current, next) = (
        text(&body, "token", 0, 64, None)?,
        text(&body, "next_token", 0, 64, None)?,
    );
    pattern(&current, 43, urlsafe)?;
    pattern(&next, 43, urlsafe)?;
    let device = uuid(&body, "device_id")?.ok_or_else(invalid)?;
    let operation = uuid(&body, "operation_id")?.ok_or_else(invalid)?;
    limit(&db, &peer, &format!("mobile-renew:{device}")).await?;
    let (proof, following) = (hash(&current), hash(&next));
    if equal(&proof, &following) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die neue Gerätebestätigung muss erneuert werden.",
        ));
    }
    let mut tx = db.transaction().await?;
    let owner: Uuid = sqlx::query_scalar("SELECT user_id FROM mobile_renewals WHERE device_id=$1 AND (token_hash=$2 OR previous_hash=$2)")
        .bind(device).bind(&proof).fetch_optional(&mut *tx).await?.ok_or(ENDED)?;
    lock_device(&mut tx, owner, device).await?;
    let row = sqlx::query("SELECT r.*,s.revoke_hash,s.mobile_id,s.csrf,s.expires>clock_timestamp() AS live FROM mobile_renewals r JOIN sessions s ON s.token_hash=r.session_hash AND s.device_id=r.device_id AND s.user_id=r.user_id WHERE r.device_id=$1 AND s.mobile_id IS NOT NULL FOR UPDATE OF r,s")
        .bind(device).fetch_optional(&mut *tx).await?.ok_or(ENDED)?;
    let saved: String = row.try_get("token_hash")?;
    if row
        .try_get::<Option<String>, _>("previous_hash")?
        .as_deref()
        == Some(proof.as_str())
    {
        if row.try_get::<Option<Uuid>, _>("operation_id")? != Some(operation) || saved != following
        {
            return Err(ENDED);
        }
        // Lost acknowledgement: return the same access token, never rotate twice.
        if row.try_get("live")? {
            let cipher: String = row.try_get("reply_cipher")?;
            let receipt: Value =
                serde_json::from_slice(&crate::file_storage::decrypt_secret(&cipher)?)
                    .map_err(|_| ApiError::from(super::Error::Database))?;
            let (Some(token), Some(csrf)) = (receipt["token"].as_str(), receipt["csrf"].as_str())
            else {
                return Err(super::Error::Database.into());
            };
            tx.commit().await?;
            return Ok(reply(
                StatusCode::OK,
                json!({"csrf":csrf}),
                Some(cookie(token, 604800, secure)),
            ));
        }
    } else if saved != proof {
        return Err(ENDED);
    }
    let previous: String = row.try_get("session_hash")?;
    let (token, _) = new_session(&mut tx, owner).await?;
    // A live embedded editor keeps its CSRF nonce while the access cookie rotates.
    let csrf: String = row.try_get("csrf")?;
    let current = hash(&token);
    sqlx::query("UPDATE sessions SET mobile_id=NULL,revoke_hash=NULL WHERE token_hash=$1")
        .bind(&previous)
        .execute(&mut *tx)
        .await?;
    sqlx::query(
        "UPDATE sessions SET device_id=$1,mobile_id=$2,revoke_hash=$3,csrf=$4 WHERE token_hash=$5",
    )
    .bind(device)
    .bind(row.try_get::<Option<Uuid>, _>("mobile_id")?)
    .bind(row.try_get::<Option<String>, _>("revoke_hash")?)
    .bind(&csrf)
    .bind(&current)
    .execute(&mut *tx)
    .await?;
    let receipt = crate::file_storage::encrypt_config(
        json!({"token":token,"csrf":csrf}).to_string().as_bytes(),
    )?;
    sqlx::query("UPDATE mobile_renewals SET session_hash=$1,token_hash=$2,previous_hash=$3,operation_id=$4,reply_cipher=$5,updated=clock_timestamp() WHERE device_id=$6")
        .bind(&current).bind(&following).bind(&proof).bind(operation).bind(receipt).bind(device).execute(&mut *tx).await?;
    sqlx::query("UPDATE mobile_push_tokens p SET session_hash=$1 FROM devices d WHERE p.device_id=$2 AND d.id=p.device_id AND p.session_hash=$3 AND p.permissions_revision=d.permissions_revision")
        .bind(&current).bind(device).bind(&previous).execute(&mut *tx).await?;
    sqlx::query("DELETE FROM sessions WHERE token_hash=$1")
        .bind(&previous)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf}),
        Some(cookie(&token, 604800, secure)),
    ))
}
