//! Microsoft token envelopes. A token about to run out is renewed with no transaction open (`renew`).
use crate::held::Watched as _;
use crate::{
    access::{Database, RequestTransaction},
    account_sign_in,
    api::{ApiError, invalid},
    mail_folders::Principal,
    service_config,
};
use axum::http::StatusCode;
use futures_util::StreamExt;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) fn denied() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Anbieterzugang abgelaufen oder widerrufen. Konto erneut verbinden.",
    )
}
/// Microsoft turns down what this server shows as the application: a secret that is wrong or has run out. It says
/// nothing about the person's sign-in, which stays. 502, so that a released mail waits for the next secret.
pub(crate) const APP_REFUSED: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Microsoft nimmt die Angaben dieses Servers nicht an, etwa ein abgelaufenes Geheimnis. Die Serververwaltung prüft sie unter Einstellungen → „Outlook und Microsoft 365“.",
);
const UNREGISTERED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Serververwaltung muss zuerst die Anbieter-Anwendung registrieren.",
);
/// Another application than the one she signed in with. Not 409: the mail sync reads that as a renumbered folder.
const REPLACED: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Anbieter-Registrierung geändert. Konto erneut verbinden.",
);

/// What stays until the server administration or the person does something: said as it is, never as a passing
/// trouble.
pub(crate) fn lasting(error: &ApiError) -> bool {
    [APP_REFUSED, UNREGISTERED, REPLACED]
        .iter()
        .any(|known| known.1 == error.1)
}

/// The server setting for the Microsoft application (client, secret), where it is complete.
pub(crate) fn server_setting() -> Option<(String, String)> {
    let client = std::env::var("LUMEN_INBOX_MICROSOFT_CLIENT_ID")
        .unwrap_or_default()
        .trim()
        .to_owned();
    let secret = std::env::var("LUMEN_INBOX_MICROSOFT_CLIENT_SECRET").unwrap_or_default();
    (!client.is_empty() && !secret.is_empty()).then_some((client, secret))
}

/// What the server administration entered in Settings (client, secret).
pub(crate) async fn entered(
    db: &mut sqlx::PgConnection,
    provider: &str,
) -> Result<Option<(String, String)>, ApiError> {
    let cipher: Option<String> =
        sqlx::query_scalar("SELECT config_cipher FROM provider_apps WHERE provider=$1")
            .bind(provider)
            .fetch_optional(db)
            .await?;
    let Some(cipher) = cipher else {
        return Ok(None);
    };
    let value = service_config::decrypt(&cipher)?;
    let part = |name: &str| value[name].as_str().map(str::to_owned).ok_or_else(denied);
    Ok(Some((part("client_id")?, part("client_secret")?)))
}

/// The application registered at the provider: client, secret, tenant. The server setting goes before Settings.
pub async fn registration(
    db: &mut sqlx::PgConnection,
    provider: &str,
) -> Result<(String, String, String), ApiError> {
    if provider != "microsoft" {
        return Err(invalid());
    }
    let (client, secret) = match server_setting() {
        Some(set) => set,
        None => entered(db, provider).await?.ok_or(UNREGISTERED)?,
    };
    let tenant = std::env::var("LUMEN_INBOX_MICROSOFT_TENANT").unwrap_or_else(|_| "common".into());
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

pub(crate) const AWAY: &str =
    "Der Anbieter bestätigt die Anmeldung gerade nicht. Bitte später noch einmal versuchen.";
pub(crate) async fn provider_json(
    provider: &str,
    form: Option<&Value>,
    tenant: &str,
) -> Result<Value, ApiError> {
    if provider != "microsoft" {
        return Err(invalid());
    }
    let url = if form.is_some() {
        format!("https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token")
    } else {
        "https://login.microsoftonline.com/common/discovery/v2.0/keys".to_owned()
    };
    let url = crate::inbox_calendar::provider_url(url);
    // A renewal that does not get through says nothing about the sign-in: it is tried again, and only the
    // provider's own `invalid_grant` ends it. A new sign-in keeps the word it always had.
    let renewing = form.is_some_and(|form| form["grant_type"] == "refresh_token");
    let failed = || {
        if renewing {
            ApiError(StatusCode::BAD_GATEWAY, AWAY)
        } else {
            denied()
        }
    };
    let http = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(15))
        .build()
        .map_err(|_| failed())?;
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
    let response = request.watched().send().await.map_err(|_| failed())?;
    let status = response.status();
    let mut stream = response.bytes_stream();
    let mut bytes = Vec::new();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| failed())?;
        if bytes.len() + chunk.len() > 128 * 1024 {
            return Err(failed());
        }
        bytes.extend_from_slice(&chunk);
    }
    if status != reqwest::StatusCode::OK {
        let answer = crate::mcp_frames::json(&bytes).ok();
        return Err(match answer.as_ref().and_then(|v| v["error"].as_str()) {
            Some("invalid_client") => APP_REFUSED,
            Some("invalid_grant") if renewing => account_sign_in::ENDED,
            _ => failed(),
        });
    }
    let value = crate::mcp_frames::json(&bytes).map_err(|_| failed())?;
    if !value.is_object() {
        return Err(failed());
    }
    Ok(value)
}

pub fn destination(
    provider: &str,
    subject: &str,
    protocol: &str,
) -> Result<(&'static str, i32, &'static str), ApiError> {
    let destination = match (provider, protocol) {
        ("microsoft", "imap") => Ok(("outlook.office365.com", 993, "ssl")),
        ("microsoft", "smtp") if subject.starts_with("9188040d-6c67-4c5b-b112-36a304b66dad:") => {
            Ok(("smtp-mail.outlook.com", 587, "starttls"))
        }
        ("microsoft", "smtp") => Ok(("smtp.office365.com", 587, "starttls")),
        _ => Err(invalid()),
    }?;
    // A fixture's OAuth token must never take the new automatic read to a
    // real mail server. As for calendar reads, bind it to the loopback peer.
    // The ordinary mail transport rejects loopback before connecting.
    #[cfg(debug_assertions)]
    if let Ok(origin) = std::env::var("LUMEN_TEST_OAUTH_PROVIDER")
        && let Some(port) = origin.strip_prefix("http://127.0.0.1:")
    {
        return Ok((
            "127.0.0.1",
            port.trim_end_matches('/').parse().map_err(|_| invalid())?,
            destination.2,
        ));
    }
    Ok(destination)
}

/// Where a provider token is kept.
#[derive(Clone, Copy)]
pub enum Store {
    Mail,
    Calendar,
    Contacts,
}
impl Store {
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Mail => "mail",
            Self::Calendar => "calendar",
            Self::Contacts => "contacts",
        }
    }
}

/// The stored envelope of this account and what it says, if the person has one.
async fn stored(
    tx: &mut RequestTransaction,
    store: Store,
    account: Uuid,
) -> Result<Option<(String, Value)>, ApiError> {
    // A disconnected account's provider is not asked any more.
    let query = match store {
        Store::Mail => {
            "SELECT t.config_cipher FROM inbox_oauth_tokens t JOIN mail_accounts a ON a.id=t.account_id WHERE t.account_id=$1 AND t.user_id=lumen_uid() AND NOT a.revoked"
        }
        Store::Calendar => {
            "SELECT t.config_cipher FROM calendar_oauth_tokens t JOIN calendar_accounts a ON a.id=t.account_id WHERE t.account_id=$1 AND t.user_id=lumen_uid() AND NOT a.revoked AND a.provider='microsoft'"
        }
        // Contacts keep no token of their own: their connection's sign-in is all there is.
        Store::Contacts => return Ok(None),
    };
    let cipher: Option<String> = sqlx::query_scalar(query)
        .bind(account)
        .fetch_optional(tx.connection())
        .await?;
    cipher
        .map(|cipher| {
            let cfg = service_config::decrypt(&cipher).map_err(|_| {
                ApiError(
                    StatusCode::LOCKED,
                    "Gespeicherten Anbieterzugang mit dem Serverschlüssel wiederherstellen.",
                )
            })?;
            Ok((cipher, cfg))
        })
        .transpose()
}

/// Longer than any reader's own margin, so that what it reads right after this is never renewed a second time.
fn fresh(cfg: &Value) -> bool {
    cfg["expires_at"]
        .as_f64()
        .is_some_and(|at| at > jiff::Timestamp::now().as_second() as f64 + 150.0)
}

/// A token about to run out is renewed before the caller opens the transaction it takes it from: no database
/// connection is held while the provider answers. Two renewals of one account may overlap; the one that stores second
/// finds the envelope changed and takes what is there, so it never replaces what a new connection of the account stored.
pub(crate) async fn renew(
    db: &Database,
    principal: Principal<'_>,
    store: Store,
    account: Uuid,
) -> Result<(), ApiError> {
    let mut tx = principal.begin(db).await?;
    let Some((cipher, mut cfg)) = stored(&mut tx, store, account).await? else {
        return Ok(());
    };
    if fresh(&cfg) {
        return Ok(tx.commit().await?);
    }
    // A sign-in that ended is not asked about again.
    account_sign_in::check(&mut tx, store, account).await?;
    let actor = tx.session.id;
    let provider = cfg["provider"].as_str().unwrap_or_default().to_owned();
    let app = registration(tx.connection(), &provider).await;
    tx.commit().await?;
    let (client, secret, tenant) = app?;
    if cfg["client_id"] != client {
        // The reader says that the account has to be connected again.
        return Ok(());
    }
    let updated = match store {
        Store::Mail => {
            let scope = crate::inbox_oauth::scope(&provider, "mail")?;
            refresh_for(&provider, &cfg, &client, &secret, &tenant, scope).await
        }
        Store::Calendar => {
            let scope = crate::calendar_oauth::scope(&provider)?;
            refresh_for(&provider, &cfg, &client, &secret, &tenant, scope).await
        }
        Store::Contacts => return Ok(()),
    };
    if updated.as_ref().is_err_and(account_sign_in::is_ended) {
        account_sign_in::ended(db, actor, store, account, &cipher).await;
    }
    let mut tx = principal.begin(db).await?;
    if let Ok(updated) = &updated {
        cfg.as_object_mut()
            .ok_or_else(denied)?
            .extend(updated.as_object().ok_or_else(denied)?.clone());
        let query = match store {
            Store::Mail => {
                "UPDATE inbox_oauth_tokens SET config_cipher=$1 WHERE account_id=$2 AND config_cipher=$3"
            }
            Store::Calendar => {
                "UPDATE calendar_oauth_tokens SET config_cipher=$1 WHERE account_id=$2 AND config_cipher=$3"
            }
            Store::Contacts => return Ok(()),
        };
        let changed = sqlx::query(query)
            .bind(service_config::encrypt(&cfg)?)
            .bind(account)
            .bind(&cipher)
            .execute(tx.connection())
            .await?
            .rows_affected();
        if changed == 1 {
            tx.commit().await?;
            return Ok(());
        }
    }
    // Refused, or stored by somebody else in the meantime: what is there now counts.
    match stored(&mut tx, store, account).await? {
        Some((_, now)) if fresh(&now) => Ok(()),
        _ => Err(updated.err().unwrap_or_else(denied)),
    }
}

/// The stored token of this mail account for this mail server. `renew` runs before the caller opens `tx`: a token
/// that has run out here is refused, no provider is waited for with a transaction open.
pub(crate) async fn access_token(
    tx: &mut RequestTransaction,
    account: Uuid,
    provider: &str,
    target: &Value,
) -> Result<String, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM inbox_oauth_tokens t JOIN mail_accounts a ON a.id=t.account_id WHERE t.account_id=$1 AND t.user_id=lumen_uid() AND a.auth_provider=$2 AND NOT a.revoked FOR SHARE OF t").bind(account).bind(provider).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Anbieterzugang nicht mehr freigegeben.",
        ))?
        .0;
    let cfg = service_config::decrypt(row["config_cipher"].as_str().ok_or_else(denied)?).map_err(
        |_| {
            ApiError(
                StatusCode::LOCKED,
                "Gespeicherten Anbieterzugang mit dem Serverschlüssel wiederherstellen.",
            )
        },
    )?;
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
    let (client, _, _) = registration(tx.connection(), provider).await?;
    if cfg["client_id"] != client {
        return Err(REPLACED);
    }
    if cfg["expires_at"].as_f64().ok_or_else(denied)?
        < jiff::Timestamp::now().as_millisecond() as f64 / 1000.0 + 90.0
    {
        return Err(denied());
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
        let result = refreshed(
            &good,
            &old,
            "openid https://outlook.office.com/SMTP.Send",
            1000.0,
        )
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
            assert!(
                refreshed(&value, &old, "https://outlook.office.com/SMTP.Send", 1000.0).is_err()
            );
        }
    }

    #[tokio::test]
    #[ignore = "Uses the existing isolated PostgreSQL fixture through test_rust_mail_oauth.py"]
    async fn existing_token_contract() {
        use crate::access::{Database, Scope};
        use axum::http::{HeaderMap, Method};
        // The renewal below asks the test's provider over HTTP.
        let _ = rustls::crypto::ring::default_provider().install_default();
        let path = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
        let fixture: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let url = fixture["url"].as_str().unwrap();
        let parsed = reqwest::Url::parse(url).unwrap();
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
            access_token(&mut tx, id, provider, &fixture["target"])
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
        renew(&db, Principal::Inbox(&headers), Store::Mail, id)
            .await
            .unwrap_or_else(|_| panic!("native token rotation failed"));
        let mut tx = db
            .begin(&headers, &Method::GET, Scope::Area("inbox"))
            .await
            .unwrap();
        let fresh = access_token(&mut tx, id, provider, &fixture["target"])
            .await
            .unwrap_or_else(|_| panic!("renewed token rejected"));
        assert!(fresh == "native-refreshed");
        drop(tx);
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
