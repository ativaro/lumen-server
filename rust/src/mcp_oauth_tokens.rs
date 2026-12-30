//! Existing MCP OAuth envelopes, bounded refresh, no implicit authorization flow.
use crate::held::Watched as _;
use crate::{api::ApiError, mcp_frames, service_config};
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use base64::Engine;
use serde_json::{Value, json};
use std::time::Duration;
use uuid::Uuid;

/// The provider ended the sign-in itself (`invalid_grant`).
const ENDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Dienst hat die Anmeldung beendet. Die Verbindung unter Dienstzugänge erneut anmelden.",
);
pub(crate) fn refused(error: &ApiError) -> bool {
    error.1 == ENDED.1
}

pub(crate) const SIGN_IN: &str =
    "Bitte die MCP-Verbindung unter Dienstverbindungen erneut anmelden.";
/// The sign-in service did not answer: this says nothing about the sign-in.
fn away() -> ApiError {
    ApiError(StatusCode::BAD_GATEWAY, AWAY)
}
pub(crate) const AWAY: &str = "Die Anmeldung der Dienstverbindung ist gerade nicht erreichbar. Bitte später erneut versuchen.";

pub(crate) fn denied() -> ApiError {
    ApiError(StatusCode::CONFLICT, SIGN_IN)
}
pub(crate) async fn lock(id: Uuid) -> tokio::sync::MutexGuard<'static, ()> {
    // Bound memory while serializing token rotation; no DB transaction remains open during network I/O.
    static LOCKS: [tokio::sync::Mutex<()>; 64] = [const { tokio::sync::Mutex::const_new(()) }; 64];
    LOCKS[(id.as_u128() % 64) as usize].lock().await
}

pub(crate) async fn ensure<F, Fut>(
    id: Uuid,
    current: F,
    authority: std::sync::Arc<dyn crate::mcp_transport::Authority>,
) -> Result<String, ApiError>
where
    F: Fn() -> Fut + Send + Sync,
    Fut: std::future::Future<
            Output = Result<(crate::access::RequestTransaction, Value, Value), ApiError>,
        > + Send,
{
    let _rotation = lock(id).await;
    let (mut tx, row, cfg) = current().await?;
    if cfg["oauth"] != true || cfg["vault_ref"].is_object() {
        return Err(denied());
    }
    if let Some(token) = access(&cfg, 30)? {
        tx.commit().await?;
        return Ok(token);
    }
    let (_, origin) = endpoint(&cfg)?;
    service_config::approved(&mut tx, &origin).await?;
    tx.commit().await?;
    let data = crate::mcp_transport::Watch::new(authority)
        .wait(refresh(&cfg))
        .await;
    let (mut tx, updated, mut cfg) = current().await?;
    service_config::approved(&mut tx, &origin).await?;
    if updated["config_cipher"] != row["config_cipher"] {
        // The API and the worker renew apart from each other: what the other one stored meanwhile serves as well,
        // also where the service took the old renewal token only once.
        let token = access(&cfg, 0)?.ok_or_else(denied)?;
        tx.commit().await?;
        return Ok(token);
    }
    cfg["oauth_data"] = data?;
    let token = access(&cfg, 0)?.ok_or_else(denied)?;
    let stored = async move {
        let changed=sqlx::query("UPDATE service_access SET config_cipher=$2 WHERE id=$1 AND config_cipher=$3 AND revision=$4 AND NOT revoked")
            .bind(id).bind(service_config::encrypt(&cfg)?).bind(row["config_cipher"].as_str().ok_or_else(denied)?).bind(row["revision"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(denied)?).execute(tx.connection()).await?.rows_affected();
        if changed != 1 {
            return Err(denied());
        }
        tx.commit().await?;
        Ok::<_, ApiError>(())
    }
    .await;
    match stored {
        Ok(()) => Ok(token),
        // Both processes stored at the same moment and this one lost (the database ends one of the two): what
        // stands now serves.
        Err(error) => {
            let (tx, _, cfg) = current().await?;
            tx.commit().await?;
            access(&cfg, 0)?.ok_or(error)
        }
    }
}
fn sized(value: &Value, limit: usize) -> Result<&str, ApiError> {
    value
        .as_str()
        .filter(|s| mcp_frames::text(s, limit))
        .ok_or_else(denied)
}
fn text(value: &Value) -> Result<&str, ApiError> {
    sized(value, 4096)
}
/// An access token may carry many roles or groups (a JWT): it is longer than every other value here.
fn access_text(value: &Value) -> Result<&str, ApiError> {
    sized(value, 16 * 1024)
}
pub(crate) fn access(cfg: &Value, minimum_seconds: u8) -> Result<Option<String>, ApiError> {
    let token = access_text(&cfg["oauth_data"]["tokens"]["access_token"])?;
    match &cfg["oauth_data"]["expires_at"] {
        Value::Null => Ok(Some(token.to_owned())),
        Value::Number(number) => {
            let expires = number
                .as_f64()
                .filter(|v| v.is_finite())
                .ok_or_else(denied)?;
            Ok(
                (expires > jiff::Timestamp::now().as_second() as f64 + f64::from(minimum_seconds))
                    .then(|| token.to_owned()),
            )
        }
        _ => Err(denied()),
    }
}

pub(crate) fn endpoint(cfg: &Value) -> Result<(String, String), ApiError> {
    let data = &cfg["oauth_data"];
    let url = if let Some(url) = data["metadata"]["token_endpoint"].as_str() {
        url.to_owned()
    } else {
        let base = data["auth_server_url"]
            .as_str()
            .unwrap_or(cfg["origin"].as_str().ok_or_else(denied)?);
        let mut url = reqwest::Url::parse(base).map_err(|_| denied())?;
        url.set_path("/token");
        url.set_query(None);
        url.set_fragment(None);
        url.to_string()
    };
    let offset = url.find("://").ok_or_else(denied)? + 3;
    let end = url[offset..]
        .find(['/', '?', '#'])
        .map_or(url.len(), |v| offset + v);
    let origin = url[..end].to_owned();
    service_config::url(&url, &origin, false)?;
    Ok((url, origin))
}

fn request(cfg: &Value) -> Result<(HeaderMap, String), ApiError> {
    let data = &cfg["oauth_data"];
    let client = &data["client"];
    let id = text(&client["client_id"])?;
    let token = text(&data["tokens"]["refresh_token"])?;
    let mut pairs = vec![
        ("grant_type".to_owned(), "refresh_token".to_owned()),
        ("refresh_token".into(), token.into()),
        ("client_id".into(), id.into()),
    ];
    if data["resource"].is_object() {
        let mut target = reqwest::Url::parse(text(&cfg["url"])?).map_err(|_| denied())?;
        target.set_query(None);
        target.set_fragment(None);
        let mut resource = target.to_string().trim_end_matches('/').to_owned();
        if let Some(value) = data["resource"]["resource"].as_str() {
            let candidate = reqwest::Url::parse(value).map_err(|_| denied())?;
            let base = candidate.path().trim_end_matches('/');
            if candidate.origin() == target.origin()
                && candidate.query().is_none()
                && candidate.fragment().is_none()
                && (target.path() == base
                    || target
                        .path()
                        .strip_prefix(base)
                        .is_some_and(|tail| tail.starts_with('/')))
            {
                resource = value.trim_end_matches('/').to_owned();
            }
        }
        pairs.push(("resource".into(), resource));
    }
    token_form(client, pairs)
}

pub(crate) fn token_form(
    client: &Value,
    mut pairs: Vec<(String, String)>,
) -> Result<(HeaderMap, String), ApiError> {
    let id = text(&client["client_id"])?;
    let mut headers = HeaderMap::new();
    headers.insert(
        "content-type",
        HeaderValue::from_static("application/x-www-form-urlencoded"),
    );
    headers.insert("accept-encoding", HeaderValue::from_static("identity"));
    // Without it some services answer as form data.
    headers.insert("accept", HeaderValue::from_static("application/json"));
    match client["token_endpoint_auth_method"]
        .as_str()
        .unwrap_or("none")
    {
        "none" => {}
        "client_secret_post" => pairs.push((
            "client_secret".into(),
            text(&client["client_secret"])?.into(),
        )),
        "client_secret_basic" => {
            const COMPONENT: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
                .remove(b'-')
                .remove(b'_')
                .remove(b'.')
                .remove(b'~');
            let secret = text(&client["client_secret"])?;
            let basic = format!(
                "{}:{}",
                percent_encoding::utf8_percent_encode(id, COMPONENT),
                percent_encoding::utf8_percent_encode(secret, COMPONENT)
            );
            let value = format!(
                "Basic {}",
                base64::engine::general_purpose::STANDARD.encode(basic)
            );
            headers.insert(
                "authorization",
                HeaderValue::from_str(&value).map_err(|_| denied())?,
            );
        }
        _ => return Err(denied()),
    }
    Ok((
        headers,
        form_urlencoded::Serializer::new(String::new())
            .extend_pairs(pairs)
            .finish(),
    ))
}

pub(crate) fn rotated(cfg: &Value, value: &Value) -> Result<Value, ApiError> {
    let token = access_text(&value["access_token"])?;
    let token_type = match value.get("token_type") {
        Some(value) => text(value)?,
        None => "Bearer",
    };
    if !token_type.eq_ignore_ascii_case("bearer") {
        return Err(denied());
    }
    let mut data = cfg["oauth_data"].clone();
    let mut tokens = value
        .as_object()
        .ok_or_else(denied)?
        .iter()
        .filter(|(key, _)| {
            [
                "access_token",
                "token_type",
                "expires_in",
                "refresh_token",
                "scope",
            ]
            .contains(&key.as_str())
        })
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect::<serde_json::Map<_, _>>();
    tokens.insert("access_token".into(), json!(token));
    tokens.insert("token_type".into(), json!("Bearer"));
    for field in ["refresh_token", "scope"] {
        if tokens.get(field).is_none_or(Value::is_null) {
            if let Some(old) = data["tokens"].get(field) {
                tokens.insert(field.into(), old.clone());
            }
        } else if !tokens[field].is_string() {
            return Err(denied());
        }
    }
    data["expires_at"] = match value.get("expires_in") {
        None | Some(Value::Null) => Value::Null,
        Some(number) => {
            let seconds = number.as_i64().filter(|v| *v >= 0).ok_or_else(denied)?;
            json!(
                jiff::Timestamp::now()
                    .as_second()
                    .checked_add(seconds)
                    .ok_or_else(denied)?
            )
        }
    };
    data["tokens"] = Value::Object(tokens);
    Ok(data)
}

pub(crate) struct Reply {
    pub status: StatusCode,
    pub headers: HeaderMap,
    pub body: Vec<u8>,
}

// Callers verify the exact endpoint's operator approval before entering this bounded transport.
pub(crate) async fn send(
    url: &str,
    method: reqwest::Method,
    headers: HeaderMap,
    body: Option<Vec<u8>>,
) -> Result<Reply, ApiError> {
    send_to(url, method, headers, body, None).await
}

/// `send` that accepts exactly the certificate with this fingerprint where `pin` is given.
pub(crate) async fn send_to(
    url: &str,
    method: reqwest::Method,
    mut headers: HeaderMap,
    body: Option<Vec<u8>>,
    pin: Option<&str>,
) -> Result<Reply, ApiError> {
    let offset = url.find("://").ok_or_else(denied)? + 3;
    let end = url[offset..]
        .find(['/', '?', '#'])
        .map_or(url.len(), |v| offset + v);
    let (url, addresses) = service_config::target(url, &url[..end], false).await?;
    let mut client = reqwest::Client::builder()
        .no_proxy()
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(20))
        .resolve_to_addrs(url.host_str().ok_or_else(denied)?, &addresses);
    if let Some(pin) = pin {
        client = client.tls_backend_preconfigured(crate::tls_pin::pinned(pin).ok_or_else(denied)?);
    }
    let client = client.build().map_err(|_| denied())?;
    headers.insert("accept-encoding", HeaderValue::from_static("identity"));
    let mut request = client.request(method, url).headers(headers);
    if let Some(body) = body {
        request = request.body(body);
    }
    let mut response = request.watched().send().await.map_err(|_| denied())?;
    if response
        .headers()
        .get_all("content-encoding")
        .iter()
        .count()
        > 1
        || response
            .headers()
            .get("content-encoding")
            .is_some_and(|v| v != "identity")
    {
        return Err(denied());
    }
    let status = response.status();
    let headers = response.headers().clone();
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| denied())? {
        if bytes.len() + chunk.len() > mcp_frames::LIMIT {
            return Err(denied());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(Reply {
        status,
        headers,
        body: bytes,
    })
}

pub(crate) async fn refresh(cfg: &Value) -> Result<Value, ApiError> {
    let (url, _) = endpoint(cfg)?;
    let (headers, body) = request(cfg)?;
    let response = send(
        &url,
        reqwest::Method::POST,
        headers,
        Some(body.into_bytes()),
    )
    .await
    .map_err(|_| away())?;
    if response.status.is_server_error() || response.status == StatusCode::TOO_MANY_REQUESTS {
        return Err(away());
    }
    if response.status != StatusCode::OK {
        // Only this answer says that no later try will help.
        let ended = mcp_frames::json(&response.body).is_ok_and(|v| v["error"] == "invalid_grant");
        return Err(if ended { ENDED } else { denied() });
    }
    rotated(
        cfg,
        &mcp_frames::json(&response.body).map_err(|_| denied())?,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn refresh_body_and_rotation_keep_existing_envelope_contract() {
        let cfg = json!({"url":"https://api.example/mcp?secret=hidden","origin":"https://api.example","oauth_data":{"client":{"client_id":"client +id","client_secret":"secret:/value","token_endpoint_auth_method":"client_secret_basic"},"resource":{"resource":"https://api.example"},"tokens":{"access_token":"old","refresh_token":"refresh","scope":"read"},"metadata":{"token_endpoint":"https://auth.example/token"}}});
        let (headers, body) = request(&cfg).unwrap_or_else(|_| panic!("request"));
        let pairs: std::collections::HashMap<_, _> = form_urlencoded::parse(body.as_bytes())
            .into_owned()
            .collect();
        assert_eq!(pairs["resource"], "https://api.example");
        assert!(!pairs.contains_key("client_secret"));
        let encoded = headers["authorization"]
            .to_str()
            .unwrap()
            .strip_prefix("Basic ")
            .unwrap();
        assert_eq!(
            base64::engine::general_purpose::STANDARD
                .decode(encoded)
                .unwrap(),
            b"client%20%2Bid:secret%3A%2Fvalue"
        );
        let refreshed = rotated(
            &cfg,
            &json!({"access_token":"new","token_type":"bearer","expires_in":3600}),
        )
        .unwrap_or_else(|_| panic!("rotated"));
        assert_eq!(refreshed["tokens"]["refresh_token"], "refresh");
        assert_eq!(refreshed["tokens"]["scope"], "read");
        assert_eq!(refreshed["client"], cfg["oauth_data"]["client"]);
        assert!(
            access(&json!({"oauth_data":refreshed}), 30)
                .unwrap_or_default()
                .is_some()
        );
        assert!(
            rotated(
                &cfg,
                &json!({"access_token":"bad\r\ninjection","token_type":"Bearer"})
            )
            .is_err()
        );
    }
}
