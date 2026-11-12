//! Existing Google/Microsoft token envelopes; refresh is serialized by their current row lock.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    service_config,
};
use axum::http::StatusCode;
use futures_util::StreamExt;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn denied() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Anbieterzugang abgelaufen oder widerrufen. Konto erneut verbinden.",
    )
}
pub(crate) fn registration(provider: &str) -> Result<(String, String, String), ApiError> {
    let name = match provider {
        "google" => "GOOGLE",
        "microsoft" => "MICROSOFT",
        _ => return Err(invalid()),
    };
    let client = std::env::var(format!("LUMEN_INBOX_{name}_CLIENT_ID"))
        .unwrap_or_default()
        .trim()
        .to_owned();
    let secret = std::env::var(format!("LUMEN_INBOX_{name}_CLIENT_SECRET")).unwrap_or_default();
    if client.is_empty() || secret.is_empty() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Serververwaltung muss zuerst die Anbieter-Anwendung registrieren.",
        ));
    }
    let tenant = if provider == "microsoft" {
        std::env::var("LUMEN_INBOX_MICROSOFT_TENANT").unwrap_or_else(|_| "common".into())
    } else {
        "common".into()
    };
    let tenant = if matches!(tenant.as_str(), "common" | "consumers" | "organizations") {
        tenant
    } else {
        tenant
            .parse::<Uuid>()
            .map_err(|_| {
                ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Microsoft-Registrierung prüfen.",
                )
            })?
            .to_string()
    };
    Ok((client, secret, tenant))
}

pub(crate) fn refreshed(
    value: &Value,
    old: &Value,
    scope: &str,
    now: f64,
) -> Result<Value, ApiError> {
    if let Some(granted) = value.get("scope") {
        // A scope that is present but not a string (e.g. null) grants nothing, as in the original flow.
        let granted = granted
            .as_str()
            .unwrap_or("")
            .split_whitespace()
            .collect::<std::collections::HashSet<_>>();
        if scope
            .split_whitespace()
            .filter(|s| !matches!(*s, "openid" | "email" | "profile" | "offline_access"))
            .any(|s| {
                !granted.contains(s)
                    && !(s == "https://graph.microsoft.com/Calendars.ReadWrite"
                        && granted.contains("Calendars.ReadWrite"))
            })
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Anbieterzugriff fehlt. Konto erneut verbinden und den angeforderten Zugriff erlauben.",
            ));
        }
    }
    let access = value["access_token"].as_str().ok_or_else(denied)?;
    let refresh = value
        .get("refresh_token")
        .unwrap_or(&old["refresh_token"])
        .as_str()
        .ok_or_else(denied)?;
    let life = value["expires_in"]
        .as_u64()
        .filter(|v| (60..=86400).contains(v))
        .ok_or_else(denied)?;
    if value["token_type"]
        .as_str()
        .is_none_or(|s| !s.eq_ignore_ascii_case("bearer"))
        || [access, refresh]
            .iter()
            .any(|s| s.is_empty() || s.len() > 32768 || s.contains(['\r', '\n', '\0']))
    {
        return Err(denied());
    }
    Ok(json!({"access_token":access,"refresh_token":refresh,"expires_at":now+life as f64}))
}

async fn refresh(
    provider: &str,
    cfg: &Value,
    client: &str,
    secret: &str,
    tenant: &str,
) -> Result<Value, ApiError> {
    let scope = match provider {
        "google" => "openid email https://mail.google.com/",
        "microsoft" => {
            "openid email profile offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send"
        }
        _ => return Err(invalid()),
    };
    refresh_for(provider, cfg, client, secret, tenant, scope).await
}

pub(crate) async fn refresh_for(
    provider: &str,
    cfg: &Value,
    client: &str,
    secret: &str,
    tenant: &str,
    scope: &str,
) -> Result<Value, ApiError> {
    let value = provider_json(provider, Some(&json!({"grant_type":"refresh_token","refresh_token":cfg["refresh_token"],"client_id":client,"client_secret":secret,"scope":scope})), tenant).await?;
    refreshed(
        &value,
        cfg,
        scope,
        jiff::Timestamp::now().as_millisecond() as f64 / 1000.0,
    )
}

pub(crate) async fn provider_json(
    provider: &str,
    form: Option<&Value>,
    tenant: &str,
) -> Result<Value, ApiError> {
    let url = match (provider, form.is_some()) {
        ("google", true) => "https://oauth2.googleapis.com/token".to_owned(),
        ("microsoft", true) => {
            format!("https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token")
        }
        ("google", false) => "https://www.googleapis.com/oauth2/v3/certs".to_owned(),
        ("microsoft", false) => {
            "https://login.microsoftonline.com/common/discovery/v2.0/keys".to_owned()
        }
        _ => return Err(invalid()),
    };
    let url = crate::inbox_calendar::provider_url(url);
    let http = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(15))
        .build()
        .map_err(|_| denied())?;
    let request = if let Some(form) = form {
        let mut body = form_urlencoded::Serializer::new(String::new());
        for (key, value) in form.as_object().ok_or_else(invalid)? {
            body.append_pair(key, value.as_str().ok_or_else(invalid)?);
        }
        http.post(url)
            .header("content-type", "application/x-www-form-urlencoded")
            .body(body.finish())
    } else {
        http.get(url)
    };
    let response = request.send().await.map_err(|_| denied())?;
    if response.status() != reqwest::StatusCode::OK {
        return Err(denied());
    }
    let mut stream = response.bytes_stream();
    let mut bytes = Vec::new();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| denied())?;
        if bytes.len() + chunk.len() > 128 * 1024 {
            return Err(denied());
        }
        bytes.extend_from_slice(&chunk);
    }
    let value = crate::mcp_frames::json(&bytes).map_err(|_| denied())?;
    if !value.is_object() {
        return Err(denied());
    }
    Ok(value)
}

pub(crate) fn destination(
    provider: &str,
    subject: &str,
    protocol: &str,
) -> Result<(&'static str, i32, &'static str), ApiError> {
    match (provider, protocol) {
        ("google", "imap") => Ok(("imap.gmail.com", 993, "ssl")),
        ("google", "smtp") => Ok(("smtp.gmail.com", 465, "ssl")),
        ("microsoft", "imap") => Ok(("outlook.office365.com", 993, "ssl")),
        ("microsoft", "smtp") if subject.starts_with("9188040d-6c67-4c5b-b112-36a304b66dad:") => {
            Ok(("smtp-mail.outlook.com", 587, "starttls"))
        }
        ("microsoft", "smtp") => Ok(("smtp.office365.com", 587, "starttls")),
        _ => Err(invalid()),
    }
}

pub(crate) async fn access_token(
    tx: &mut RequestTransaction,
    account: Uuid,
    provider: &str,
    target: &Value,
) -> Result<String, ApiError> {
    token_with(tx, account, provider, target, refresh).await
}

async fn token_with<F>(
    tx: &mut RequestTransaction,
    account: Uuid,
    provider: &str,
    target: &Value,
    exchange: F,
) -> Result<String, ApiError>
where
    F: std::ops::AsyncFnOnce(&str, &Value, &str, &str, &str) -> Result<Value, ApiError>,
{
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM inbox_oauth_tokens t JOIN mail_accounts a ON a.id=t.account_id WHERE t.account_id=$1 AND t.user_id=lumen_uid() AND a.auth_provider=$2 AND NOT a.revoked FOR UPDATE OF t").bind(account).bind(provider).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Anbieterzugang nicht mehr freigegeben.",
        ))?
        .0;
    let mut cfg = service_config::decrypt(row["config_cipher"].as_str().ok_or_else(denied)?)
        .map_err(|_| {
            ApiError(
                StatusCode::LOCKED,
                "Gespeicherten Anbieterzugang mit dem Serverschlüssel wiederherstellen.",
            )
        })?;
    let protocol = target["protocol"].as_str().ok_or_else(invalid)?;
    let (host, port, tls) = destination(
        provider,
        cfg["subject"].as_str().ok_or_else(invalid)?,
        protocol,
    )?;
    if target["host"] != host
        || target["port"] != port
        || target["tls"] != tls
        || target["revoked"] == true
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Anbieterzugang darf nur zum zugehörigen Mailserver.",
        ));
    }
    if cfg["account_id"] != json!(account)
        || cfg["user_id"] != json!(tx.session.id)
        || cfg["provider"] != provider
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ungültige Zuordnung des Anbieterzugangs.",
        ));
    }
    let (client, secret, tenant) = registration(provider)?;
    if cfg["client_id"] != client {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Anbieter-Registrierung geändert. Konto erneut verbinden.",
        ));
    }
    if cfg["expires_at"].as_f64().ok_or_else(denied)?
        < jiff::Timestamp::now().as_millisecond() as f64 / 1000.0 + 90.0
    {
        let updated = exchange(provider, &cfg, &client, &secret, &tenant).await?;
        cfg.as_object_mut()
            .ok_or_else(denied)?
            .extend(updated.as_object().ok_or_else(denied)?.clone());
        sqlx::query("UPDATE inbox_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
            .bind(service_config::encrypt(&cfg)?)
            .bind(account)
            .execute(tx.connection())
            .await?;
    }
    let token = cfg["access_token"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 32768 && !s.contains(['\r', '\n', '\0']))
        .ok_or_else(denied)?;
    Ok(token.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn token_rotation_and_consent_are_checked() {
        let old = json!({"refresh_token":"old"});
        let good = json!({"access_token":"access","token_type":"Bearer","expires_in":3600});
        let result = refreshed(&good, &old, "openid https://mail.google.com/", 1000.0)
            .unwrap_or_else(|_| panic!("valid token"));
        assert_eq!(result["refresh_token"], "old");
        assert_eq!(result["expires_at"], 4600.0);
        for change in [
            json!({"scope":"openid"}),
            json!({"token_type":"Basic"}),
            json!({"expires_in":true}),
            json!({"access_token":"bad\n"}),
            json!({"refresh_token":null}),
        ] {
            let mut value = good.clone();
            value
                .as_object_mut()
                .unwrap()
                .extend(change.as_object().unwrap().clone());
            assert!(refreshed(&value, &old, "https://mail.google.com/", 1000.0).is_err());
        }
    }

    #[tokio::test]
    #[ignore = "Uses the existing isolated PostgreSQL fixture through test_rust_mail_oauth.py"]
    async fn existing_token_contract() {
        use crate::access::{Database, Scope};
        use axum::http::{HeaderMap, Method};
        let path = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
        let fixture: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let url = fixture["url"].as_str().unwrap();
        let parsed = reqwest::Url::parse(url).unwrap();
        assert_eq!(parsed.host_str(), Some("127.0.0.1"));
        assert!(crate::access::isolated_test_port(parsed.port()));
        let name = parsed.path().strip_prefix('/').unwrap();
        let suffix = name
            .strip_prefix("lumen_acceptance_test_")
            .filter(|s| s.len() == 12)
            .or_else(|| name.strip_prefix("lumen_case_").filter(|s| s.len() == 32))
            .unwrap();
        assert!(suffix.bytes().all(|b| b.is_ascii_hexdigit()));
        let db = Database::connect(url, "http://testserver").await.unwrap();
        let mut headers = HeaderMap::new();
        headers.insert(
            "cookie",
            fixture["cookie"].as_str().unwrap().parse().unwrap(),
        );
        let id = fixture["account"]
            .as_str()
            .unwrap()
            .parse::<Uuid>()
            .unwrap();
        let provider = fixture["provider"].as_str().unwrap();
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        let before: String =
            sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .unwrap();
        let token = access_token(&mut tx, id, provider, &fixture["target"])
            .await
            .unwrap_or_else(|_| panic!("existing encrypted token rejected"));
        assert!(token == "synthetic-access");
        let after: String =
            sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .unwrap();
        assert!(before == after);
        let mut wrong = fixture["target"].clone();
        wrong["host"] = json!("unrelated.example");
        assert!(
            access_token(&mut tx, id, provider, &wrong)
                .await
                .is_err_and(|e| e.0 == StatusCode::FORBIDDEN)
        );
        let mut cfg = service_config::decrypt(&before)
            .unwrap_or_else(|_| panic!("fixture token cannot decrypt"));
        cfg["user_id"] = json!(Uuid::new_v4());
        sqlx::query("UPDATE inbox_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
            .bind(
                service_config::encrypt(&cfg)
                    .unwrap_or_else(|_| panic!("fixture token cannot encrypt")),
            )
            .bind(id)
            .execute(tx.connection())
            .await
            .unwrap();
        assert!(
            access_token(&mut tx, id, provider, &fixture["target"])
                .await
                .is_err_and(|e| e.0 == StatusCode::CONFLICT)
        );
        drop(tx);
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        let mut cfg = service_config::decrypt(&before)
            .unwrap_or_else(|_| panic!("fixture token cannot decrypt"));
        cfg["expires_at"] = json!(0);
        let expired = service_config::encrypt(&cfg)
            .unwrap_or_else(|_| panic!("fixture token cannot encrypt"));
        sqlx::query("UPDATE inbox_oauth_tokens SET config_cipher=$1 WHERE account_id=$2")
            .bind(&expired)
            .bind(id)
            .execute(tx.connection())
            .await
            .unwrap();
        tx.commit().await.unwrap();
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        assert!(
            token_with(
                &mut tx,
                id,
                provider,
                &fixture["target"],
                async |_, _, _, _, _| Err(denied())
            )
            .await
            .is_err()
        );
        let untouched: String =
            sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .unwrap();
        assert!(untouched == expired);
        drop(tx);
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        let fresh=token_with(&mut tx,id,provider,&fixture["target"],async |selected,old,client,secret,_| {
            assert!(selected==provider);assert!(client=="synthetic-client" && secret=="synthetic-client-secret");
            assert!(old["refresh_token"]=="synthetic-refresh");
            refreshed(&json!({"access_token":"native-refreshed","refresh_token":"native-rotated","expires_in":3600,"token_type":"Bearer"}),old,"",jiff::Timestamp::now().as_millisecond() as f64/1000.0)
        }).await.unwrap_or_else(|_|panic!("native token rotation failed"));
        assert!(fresh == "native-refreshed");
        tx.commit().await.unwrap();
        headers.insert(
            "cookie",
            fixture["other_cookie"].as_str().unwrap().parse().unwrap(),
        );
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        assert!(
            access_token(&mut tx, id, provider, &fixture["target"])
                .await
                .is_err_and(|e| e.0 == StatusCode::FORBIDDEN)
        );
    }
}
