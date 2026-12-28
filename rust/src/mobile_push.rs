//! A phone registers only its own current notification session; token bytes never enter responses.
use crate::{
    access::{Database, RequestTransaction, Scope, session_hash},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Eine aktuelle mobile Benachrichtigungsfreigabe wird benötigt.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Push-Einstellung hat sich geändert. Bitte erneut prüfen.",
);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Registration {
    token: String,
    revision: i64,
    /// The PushKit token of the same phone, under which a meeting rings it as a call. Without it the phone gets hints.
    voip_token: Option<String>,
}
fn device_token(value: &str) -> bool {
    (64..=200).contains(&value.len())
        && value.len().is_multiple_of(2)
        && value.bytes().all(|b| b.is_ascii_hexdigit())
}
fn sealed(value: &str) -> Result<String, ApiError> {
    crate::file_storage::encrypt_config(value.to_ascii_lowercase().as_bytes())
}
struct Principal {
    device: Uuid,
    permissions: i32,
    proof: String,
}
async fn actor(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<(RequestTransaction, Principal), ApiError> {
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    let proof = session_hash(headers)?;
    let row: Option<(Uuid, i32)> = sqlx::query_as(
        "SELECT device_id,permissions_revision FROM lumen_mobile_notification_session($1)",
    )
    .bind(&proof)
    .fetch_optional(tx.connection())
    .await?;
    let (device, permissions) = row.ok_or(DENIED)?;
    Ok((
        tx,
        Principal {
            device,
            permissions,
            proof,
        },
    ))
}
async fn setting(tx: &mut RequestTransaction, who: &Principal) -> Result<(i64, bool), ApiError> {
    Ok(sqlx::query_as("SELECT revision,token_cipher IS NOT NULL AND session_hash=$2 AND permissions_revision=$3 FROM mobile_push_tokens WHERE device_id=$1")
        .bind(who.device).bind(&who.proof).bind(who.permissions).fetch_optional(tx.connection()).await?.unwrap_or((0,false)))
}
async fn lock(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mobile-push:{id}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}
pub(crate) async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, who) = actor(&db, &headers, &Method::GET).await?;
    let (revision, enabled) = setting(&mut tx, &who).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"available":crate::push_provider::load().is_some(),"enabled":enabled,"revision":revision,"voip":true}),
    ))
}
pub(crate) async fn register(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 2048, Some(Scope::Profile), "notifications").await?;
    let body: Registration = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0
        || !device_token(&body.token)
        || body.voip_token.as_deref().is_some_and(|v| !device_token(v))
    {
        return Err(invalid());
    }
    let address = db.request_address(&headers).await?;
    let (mut tx, who) = actor(&db, &headers, &Method::PUT).await?;
    lock(&mut tx, who.device).await?;
    if setting(&mut tx, &who).await?.0 != body.revision {
        return Err(CHANGED);
    }
    if crate::push_provider::load().is_none() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Push ist auf diesem Server noch nicht eingerichtet.",
        ));
    }
    let cipher = sealed(&body.token)?;
    let voip = body.voip_token.as_deref().map(sealed).transpose()?;
    let revision:i64=sqlx::query_scalar("INSERT INTO mobile_push_tokens(device_id,user_id,session_hash,permissions_revision,token_cipher,voip_cipher,revision,server_address) VALUES($1,$2,$3,$4,$5,$6,1,$7) ON CONFLICT(device_id) DO UPDATE SET session_hash=excluded.session_hash,permissions_revision=excluded.permissions_revision,token_cipher=excluded.token_cipher,voip_cipher=excluded.voip_cipher,server_address=excluded.server_address,revision=mobile_push_tokens.revision+1,updated=clock_timestamp() RETURNING revision")
        .bind(who.device).bind(tx.session.id).bind(who.proof).bind(who.permissions).bind(cipher).bind(voip).bind(address).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"available":true,"enabled":true,"revision":revision}),
    ))
}
pub(crate) async fn unregister(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, who) = actor(&db, &headers, &Method::DELETE).await?;
    lock(&mut tx, who.device).await?;
    let revision:i64=sqlx::query_scalar("INSERT INTO mobile_push_tokens(device_id,user_id,session_hash,permissions_revision,token_cipher,revision) VALUES($1,$2,$3,$4,NULL,1) ON CONFLICT(device_id) DO UPDATE SET token_cipher=NULL,voip_cipher=NULL,server_address='',revision=mobile_push_tokens.revision+1,updated=clock_timestamp() RETURNING revision")
        .bind(who.device).bind(tx.session.id).bind(who.proof).bind(who.permissions).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"available":crate::push_provider::load().is_some(),"enabled":false,"revision":revision}),
    ))
}
