//! Calendar consent uses its own existing token envelope, never a mailbox token.
use crate::{access::RequestTransaction, api::ApiError, service_config};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

fn denied() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Kalenderzugang geändert oder abgelaufen. Kalender erneut verbinden.",
    )
}

pub(crate) fn scope(provider: &str) -> Result<&'static str, ApiError> {
    match provider {
        "microsoft" => Ok(
            "openid email profile offline_access https://graph.microsoft.com/Calendars.ReadWrite",
        ),
        _ => Err(denied()),
    }
}
/// The stored token of this calendar account. `mail_oauth::renew` runs before the caller opens `tx`: a token that has
/// run out here is refused.
pub(crate) async fn access_token(
    tx: &mut RequestTransaction,
    account: &Value,
) -> Result<String, ApiError> {
    let id = account["id"]
        .as_str()
        .and_then(|s| s.parse::<uuid::Uuid>().ok())
        .ok_or_else(denied)?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM calendar_oauth_tokens t WHERE account_id=$1 AND user_id=lumen_uid() FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(denied)?.0;
    let cfg = service_config::decrypt(row["config_cipher"].as_str().ok_or_else(denied)?)?;
    let provider = account["provider"].as_str().ok_or_else(denied)?;
    // Google's own sign-in is gone: such an account rests.
    if provider == "google" {
        return Err(crate::account_sign_in::MOVED);
    }
    scope(provider)?;
    let (client, _, _) = crate::mail_oauth::registration(tx.connection(), provider).await?;
    if cfg["id"] != account["id"]
        || cfg["user_id"] != json!(tx.session.id)
        || cfg["provider"] != account["provider"]
        || cfg["subject"] != account["oauth_subject"]
        || cfg["revision"] != account["revision"]
        || cfg["purpose"] != "calendar"
        || cfg["client_id"] != client
    {
        return Err(denied());
    }
    if cfg["expires_at"]
        .as_f64()
        .filter(|v| v.is_finite())
        .ok_or_else(denied)?
        <= jiff::Timestamp::now().as_millisecond() as f64 / 1000.0 + 60.0
    {
        return Err(denied());
    }
    cfg["access_token"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 32768 && !s.contains(['\r', '\n', '\0']))
        .map(str::to_owned)
        .ok_or_else(denied)
}
