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

#[cfg(test)]
pub(crate) async fn test_contract(fixture: &Value) {
    use crate::access::{Database, Scope};
    use axum::http::{HeaderMap, Method};
    let url = fixture["url"].as_str().unwrap();
    let parsed = reqwest::Url::parse(url).unwrap();
    assert_eq!(parsed.host_str(), Some("127.0.0.1"));
    assert!(crate::access::isolated_test_port(parsed.port()));
    let name = parsed.path();
    let suffix = name
        .strip_prefix("/lumen_acceptance_test_")
        .filter(|s| s.len() == 12)
        .or_else(|| name.strip_prefix("/lumen_case_").filter(|s| s.len() == 32))
        .unwrap();
    assert!(suffix.bytes().all(|c| c.is_ascii_hexdigit()));
    let db = Database::connect(url, "http://testserver").await.unwrap();
    let id = fixture["account"]
        .as_str()
        .unwrap()
        .parse::<uuid::Uuid>()
        .unwrap();
    let mut headers = HeaderMap::new();
    headers.insert(
        "cookie",
        fixture["cookie"].as_str().unwrap().parse().unwrap(),
    );
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await
        .unwrap();
    let (row, _, _) = crate::calendar_remote::state(&mut tx, id)
        .await
        .unwrap_or_else(|_| panic!("calendar state rejected"));
    let before: String =
        sqlx::query_scalar("SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap();
    assert!(
        access_token(&mut tx, &row)
            .await
            .unwrap_or_else(|_| panic!("calendar token rejected"))
            == "synthetic-access"
    );
    let after: String =
        sqlx::query_scalar("SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap();
    assert!(before == after);
    let original =
        service_config::decrypt(&before).unwrap_or_else(|_| panic!("calendar envelope rejected"));
    for (key, value) in [
        ("purpose", json!("mail")),
        ("subject", json!("another")),
        ("revision", json!(999)),
        ("client_id", json!("another")),
        ("user_id", json!(uuid::Uuid::new_v4())),
    ] {
        let mut changed = original.clone();
        changed[key] = value;
        sqlx::query("UPDATE calendar_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
            .bind(
                service_config::encrypt(&changed)
                    .unwrap_or_else(|_| panic!("test encryption failed")),
            )
            .bind(id)
            .execute(tx.connection())
            .await
            .unwrap();
        assert!(access_token(&mut tx, &row).await.is_err());
    }
    let mut expired = original;
    expired["expires_at"] = json!(0);
    sqlx::query("UPDATE calendar_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
        .bind(
            service_config::encrypt(&expired).unwrap_or_else(|_| panic!("test encryption failed")),
        )
        .bind(id)
        .execute(tx.connection())
        .await
        .unwrap();
    let result=token_with(&mut tx,&row,async |_,old,_,_,_| {
        assert!(old["refresh_token"]=="synthetic-refresh");
        Ok(json!({"access_token":"calendar-refreshed","refresh_token":"calendar-rotated","expires_at":jiff::Timestamp::now().as_second()+3600}))
    }).await.unwrap_or_else(|_|panic!("calendar refresh rejected"));
    assert!(result == "calendar-refreshed");
    tx.commit().await.unwrap();
    headers.insert(
        "cookie",
        fixture["other_cookie"].as_str().unwrap().parse().unwrap(),
    );
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await
        .unwrap();
    assert!(access_token(&mut tx, &row).await.is_err());
}
fn scope(provider: &str) -> Result<&'static str, ApiError> {
    match provider {
        "google" => Ok(
            "openid email https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly",
        ),
        "microsoft" => Ok(
            "openid email profile offline_access https://graph.microsoft.com/Calendars.ReadWrite",
        ),
        _ => Err(denied()),
    }
}
pub(crate) async fn access_token(
    tx: &mut RequestTransaction,
    account: &Value,
) -> Result<String, ApiError> {
    token_with(
        tx,
        account,
        async |provider, old, client, secret, tenant| {
            crate::mail_oauth::refresh_for(provider, old, client, secret, tenant, scope(provider)?)
                .await
        },
    )
    .await
}
async fn token_with<F>(
    tx: &mut RequestTransaction,
    account: &Value,
    exchange: F,
) -> Result<String, ApiError>
where
    F: std::ops::AsyncFnOnce(&str, &Value, &str, &str, &str) -> Result<Value, ApiError>,
{
    let id = account["id"]
        .as_str()
        .and_then(|s| s.parse::<uuid::Uuid>().ok())
        .ok_or_else(denied)?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM calendar_oauth_tokens t WHERE account_id=$1 AND user_id=lumen_uid() FOR UPDATE").bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(denied)?.0;
    let mut cfg = service_config::decrypt(row["config_cipher"].as_str().ok_or_else(denied)?)?;
    let provider = account["provider"].as_str().ok_or_else(denied)?;
    scope(provider)?;
    let (client, secret, tenant) = crate::mail_oauth::registration(provider)?;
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
        let value = exchange(provider, &cfg, &client, &secret, &tenant).await?;
        cfg.as_object_mut()
            .ok_or_else(denied)?
            .extend(value.as_object().ok_or_else(denied)?.clone());
        sqlx::query("UPDATE calendar_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
            .bind(service_config::encrypt(&cfg)?)
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    cfg["access_token"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 32768 && !s.contains(['\r', '\n', '\0']))
        .map(str::to_owned)
        .ok_or_else(denied)
}
