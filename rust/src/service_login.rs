//! A service that wants a sign-in first (OAuth 2.0 "client credentials"): before a call the sender fetches a token with
//! the application ID and secret and sends it as a bearer token. The sign-in stands at an address of its own, approved
//! like the service's (`service_config::approved_access`). Tokens live in memory only.
use crate::{api::ApiError, mcp_frames, mcp_oauth_protocol, mcp_oauth_tokens};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{Mutex, OnceLock},
    time::Duration,
};
use uuid::Uuid;

/// The `auth` of an access that signs in first.
pub(crate) const KIND: &str = "client_credentials";

const fn failed(text: &'static str) -> ApiError {
    ApiError(StatusCode::FAILED_DEPENDENCY, text)
}
const REFUSED: ApiError =
    failed("Die Anmeldung wurde abgelehnt. Prüfe Anwendungs-ID, Geheimnis und Umfang.");
/// The sign-in is busy or gone. That passes, unlike a refused or a strange answer.
pub(crate) const AWAY: ApiError = failed("Die Adresse der Anmeldung ist nicht erreichbar.");
const STRANGE: ApiError = failed("Die Anmeldung hat unverständlich geantwortet.");

/// The last token of each access that says when it ends, with a mark of what it was fetched with: another address,
/// ID, secret or scope signs in anew.
type Kept = HashMap<Uuid, (Vec<u8>, Value)>;
fn kept() -> std::sync::MutexGuard<'static, Kept> {
    static KEPT: OnceLock<Mutex<Kept>> = OnceLock::new();
    KEPT.get_or_init(Default::default)
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn text<'a>(cfg: &'a Value, key: &str) -> &'a str {
    cfg[key].as_str().unwrap_or_default()
}
fn access_id(cfg: &Value) -> Option<Uuid> {
    text(cfg, "id").parse().ok()
}

/// The token for the access `cfg`: the kept one while it lasts, else a new sign-in. Calls that arrive together wait
/// for one. `pin` is the certificate held fast for the system; it counts for a sign-in at the system's own address only.
pub(crate) async fn token(cfg: &Value, pin: Option<&str>) -> Result<String, ApiError> {
    let id = access_id(cfg).ok_or(STRANGE)?;
    let mark = ["token_url", "token_id", "token_secret", "scope"]
        .iter()
        .fold(Sha256::new(), |mark, key| {
            mark.chain_update(text(cfg, key)).chain_update([0])
        })
        .finalize()
        .to_vec();
    let own = mcp_oauth_protocol::origin(text(cfg, "token_url"))
        .is_ok_and(|origin| origin == text(cfg, "origin"));
    tokio::time::timeout(Duration::from_secs(30), async {
        let _one = mcp_oauth_tokens::lock(id).await;
        if let Some((of, data)) = kept().get(&id)
            && *of == mark
            && let Ok(Some(token)) = mcp_oauth_tokens::access(&json!({"oauth_data":data}), 30)
        {
            return Ok(token);
        }
        let data = sign_in(cfg, pin.filter(|_| own), own).await?;
        let token = data["tokens"]["access_token"]
            .as_str()
            .ok_or(STRANGE)?
            .to_owned();
        // Without an end nothing says how long it lasts: then it is used once.
        if data["expires_at"].is_number() {
            kept().insert(id, (mark, data));
        }
        Ok(token)
    })
    .await
    .map_err(|_| away(own))?
}

/// The service refused `token`: the next call signs in again.
pub(crate) fn forget(cfg: &Value, token: &str) {
    if let Some(id) = access_id(cfg) {
        let mut kept = kept();
        if kept
            .get(&id)
            .is_some_and(|(_, data)| data["tokens"]["access_token"] == token)
        {
            kept.remove(&id);
        }
    }
}

/// The access is gone, and its token with it.
pub(crate) fn drop_token(id: Uuid) {
    kept().remove(&id);
}

/// A sign-in at the service's own address that cannot be reached is the service that cannot be reached.
fn away(own: bool) -> ApiError {
    if own {
        crate::service_decision::UNREACHED
    } else {
        AWAY
    }
}

async fn sign_in(cfg: &Value, pin: Option<&str>, own: bool) -> Result<Value, ApiError> {
    // The secret in the form first; a sign-in that takes it only as Basic says `invalid_client`.
    for method in ["client_secret_post", "client_secret_basic"] {
        let client = json!({"client_id":text(cfg, "token_id"),"client_secret":text(cfg, "token_secret"),
            "token_endpoint_auth_method":method});
        let mut pairs = vec![("grant_type".to_owned(), "client_credentials".to_owned())];
        if !text(cfg, "scope").is_empty() {
            pairs.push(("scope".into(), text(cfg, "scope").into()));
        }
        if method == "client_secret_post" {
            pairs.push(("client_id".into(), text(cfg, "token_id").into()));
        }
        let (headers, body) = mcp_oauth_tokens::token_form(&client, pairs).map_err(|_| REFUSED)?;
        let reply = mcp_oauth_tokens::send_to(
            text(cfg, "token_url"),
            reqwest::Method::POST,
            headers,
            Some(body.into_bytes()),
            pin,
        )
        .await
        .map_err(|_| away(own))?;
        let answer = mcp_frames::json(&reply.body);
        match reply.status.as_u16() {
            200 => return answer.and_then(tokens).map_err(|_| STRANGE),
            400 | 401 | 403 => {
                if !answer.is_ok_and(|answer| answer["error"] == "invalid_client") {
                    break;
                }
            }
            // It answered, so a system it stands on is there.
            429 | 500.. => return Err(AWAY),
            _ => return Err(STRANGE),
        }
    }
    Err(REFUSED)
}

fn tokens(mut answer: Value) -> Result<Value, ApiError> {
    // Some sign-ins write the lifetime as a text or with a fraction; one that cannot be read counts as none given.
    if let Some(given) = answer.get("expires_in").cloned() {
        let seconds = given
            .as_f64()
            .or_else(|| given.as_str()?.trim().parse().ok());
        answer["expires_in"] = json!(seconds.map(|seconds| seconds as i64));
    }
    mcp_oauth_tokens::rotated(&json!({"oauth_data":{}}), &answer)
}
