//! Persistent Inbox OAuth flows retain their original session and account revisions.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use base64::Engine;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use subtle::ConstantTimeEq;
use uuid::Uuid;

fn hash(raw: &str) -> String {
    Sha256::digest(raw.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect()
}
fn random(length: usize) -> Result<String, ApiError> {
    use ring::rand::SecureRandom;
    let mut bytes = vec![0; length];
    ring::rand::SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| invalid())?;
    Ok(base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes))
}
pub(crate) fn scope(provider: &str, purpose: &str) -> Result<&'static str, ApiError> {
    match (provider, purpose) {
        ("google", "mail") => Ok("openid email https://mail.google.com/"),
        ("microsoft", "mail") => Ok(
            "openid email profile offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send",
        ),
        ("google", "contacts") => {
            Ok("openid email https://www.googleapis.com/auth/contacts.readonly")
        }
        ("google", "calendar") => Ok(
            "openid email https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly",
        ),
        ("microsoft", "calendar") => Ok(
            "openid email profile offline_access https://graph.microsoft.com/Calendars.ReadWrite",
        ),
        _ => Err(invalid()),
    }
}
fn callback(db: &Database, provider: &str) -> String {
    format!(
        "{}/api/inbox/oauth/callback/{provider}",
        db.origin().trim_end_matches('/')
    )
}
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    crate::api::reject_retired_scope(uri)?;
    let mut tx = db.begin(headers, method, Scope::Area("inbox")).await?;
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(&tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    Ok(tx)
}
fn metadata(row: &Value) -> Result<Value, ApiError> {
    let cfg = if matches!(row["state"].as_str(), Some("ready" | "complete"))
        && row["config_cipher"].as_str().is_some_and(|v| !v.is_empty())
    {
        crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?
    } else {
        Value::Null
    };
    let mut result = json!({"id":row["id"],"provider":row["provider"],"state":row["state"],"account_id":row["account_id"],"address":if row["state"]=="ready" {cfg["address"].clone()} else {json!("")}});
    if !cfg.is_null() {
        result["purpose"] = cfg.get("purpose").cloned().unwrap_or(json!("mail"));
        result["calendar_id"] = cfg["calendar_id"].clone();
    }
    Ok(result)
}
pub(crate) async fn own(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f)||jsonb_build_object('expired',expires<now()) FROM inbox_oauth_flows f WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Anmeldung nicht gefunden."))?
        .0;
    if !bool::from(
        row["requester_session"]
            .as_str()
            .unwrap_or("")
            .as_bytes()
            .ct_eq(hash(&tx.session.csrf).as_bytes()),
    ) {
        return Err(ApiError(StatusCode::NOT_FOUND, "Anmeldung nicht gefunden."));
    }
    if row["expired"] == true {
        return Err(ApiError(
            StatusCode::GONE,
            "Anmeldung abgelaufen. Bitte neu beginnen.",
        ));
    }
    Ok(row)
}
pub(crate) async fn providers(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let items=["google","microsoft"].into_iter().map(|provider|json!({"id":provider,"configured":crate::mail_oauth::registration(provider).is_ok(),"redirect_uri":callback(&db,provider)})).collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(items)))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    account_id: Option<Uuid>,
    #[serde(default = "mail")]
    purpose: String,
    calendar_id: Option<Uuid>,
}
fn mail() -> String {
    "mail".into()
}

fn ticket(value: &str) -> bool {
    value.len() == 43
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}
fn page(message: &'static str) -> axum::response::Response {
    use axum::response::IntoResponse;
    ([("cache-control","no-store"),("referrer-policy","no-referrer"),("content-security-policy","default-src 'none'; frame-ancestors 'none'; base-uri 'none'")],
        axum::response::Html(format!("<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Lumen Inbox</title><main><h1>Lumen Inbox</h1><p>{message}</p><p>In der Desktop- oder Mobil-App öffne Lumen Inbox → Konten.</p><a href=\"/?app=inbox&amp;area=accounts&amp;oauth=review\">Lumen Inbox im Browser öffnen</a></main></html>"))).into_response()
}
pub(crate) async fn returned() -> axum::response::Response {
    page(
        "Der Anbieter hat die Anmeldung bestätigt. Schließe diesen Browser-Tab. In deiner Lumen-App steht unter Konten die Bestätigung für die erkannte Adresse bereit.",
    )
}
pub(crate) async fn launch(
    State(db): State<Database>,
    Path(value): Path<String>,
) -> Result<axum::response::Response, ApiError> {
    use axum::response::IntoResponse;
    if !ticket(&value) {
        return Err(ApiError(StatusCode::NOT_FOUND, "Anmeldung nicht gefunden."));
    }
    let (mut tx, row) = db
        .inbox_oauth_return(&hash(&value), "pending", None)
        .await?
        .ok_or(ApiError(
            StatusCode::GONE,
            "Diese Anmeldung ist abgelaufen oder bereits geöffnet.",
        ))?;
    let provider = row["provider"].as_str().ok_or_else(invalid)?;
    let cfg = crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?;
    let (client, _, tenant) = crate::mail_oauth::registration(provider)?;
    if cfg["client_id"] != client {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Anbieter-Registrierung wurde geändert. Neu beginnen.",
        ));
    }
    let challenge = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(Sha256::digest(
        cfg["verifier"].as_str().ok_or_else(invalid)?.as_bytes(),
    ));
    let url = {
        let mut params = form_urlencoded::Serializer::new(String::new());
        let callback = callback(&db, provider);
        params.extend_pairs([
            ("client_id", client.as_str()),
            ("response_type", "code"),
            ("redirect_uri", callback.as_str()),
            (
                "scope",
                scope(provider, cfg["purpose"].as_str().unwrap_or("mail"))?,
            ),
            ("state", &value),
            ("nonce", cfg["nonce"].as_str().ok_or_else(invalid)?),
            ("code_challenge", &challenge),
            ("code_challenge_method", "S256"),
            (
                "prompt",
                if provider == "google" {
                    "consent"
                } else {
                    "select_account"
                },
            ),
        ]);
        if provider == "google" {
            params.append_pair("access_type", "offline");
        }
        let destination = match provider {
            "google" => "https://accounts.google.com/o/oauth2/v2/auth".to_owned(),
            "microsoft" => {
                format!("https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize")
            }
            _ => return Err(invalid()),
        };
        format!("{destination}?{}", params.finish())
    };
    sqlx::query("UPDATE inbox_oauth_flows SET state='launched' WHERE id=$1")
        .bind(
            row["id"]
                .as_str()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(invalid)?,
        )
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok((
        [
            ("cache-control", "no-store"),
            ("referrer-policy", "no-referrer"),
        ],
        axum::response::Redirect::to(&url),
    )
        .into_response())
}

async fn finish<F>(
    db: &Database,
    row: &Value,
    query: &[(String, String)],
    fetch: F,
) -> Result<Value, ApiError>
where
    F: std::ops::AsyncFn(&str, Option<&Value>, &str) -> Result<Value, ApiError>,
{
    let get = |name: &str| {
        query
            .iter()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.as_str())
    };
    let code = get("code")
        .filter(|v| !v.is_empty() && v.len() <= 8192)
        .ok_or_else(invalid)?;
    if get("error").is_some()
        || query.iter().filter(|(key, _)| key == "code").count() != 1
        || query.iter().filter(|(key, _)| key == "state").count() != 1
    {
        return Err(invalid());
    }
    let provider = row["provider"].as_str().ok_or_else(invalid)?;
    let cfg = crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?;
    let (client, secret, tenant) = crate::mail_oauth::registration(provider)?;
    if cfg["client_id"] != client {
        return Err(invalid());
    }
    let purpose = cfg["purpose"].as_str().unwrap_or("mail");
    let body = json!({"grant_type":"authorization_code","code":code,"redirect_uri":callback(db,provider),"code_verifier":cfg["verifier"],"client_id":client,"client_secret":secret});
    let value = fetch(provider, Some(&body), &tenant).await?;
    let keys = fetch(provider, None, &tenant).await?;
    let now = jiff::Timestamp::now().as_second();
    let (address, subject) = crate::inbox_identity::verify(
        provider,
        value["id_token"].as_str().ok_or_else(invalid)?,
        &keys,
        &client,
        &tenant,
        cfg["nonce"].as_str().ok_or_else(invalid)?,
        now,
    )?;
    let mut credentials =
        crate::mail_oauth::refreshed(&value, &Value::Null, scope(provider, purpose)?, now as f64)?;
    credentials["address"] = json!(address);
    credentials["subject"] = json!(subject);
    credentials["client_id"] = json!(client);
    credentials["purpose"] = json!(purpose);
    if purpose == "calendar" {
        credentials["calendar_id"] = cfg["calendar_id"].clone();
        credentials["calendar_revision"] = cfg["calendar_revision"].clone();
    }
    Ok(json!({"credentials":credentials,"app_return":cfg["app_return"]}))
}

pub(crate) async fn callback_return(
    State(db): State<Database>,
    Path(provider): Path<String>,
    request: Request,
) -> axum::response::Response {
    let query = request.uri().query().unwrap_or("");
    if query.len() > 20000 {
        return page(
            "Anmeldung nicht abgeschlossen. Kehre zu Lumen Inbox zurück und starte sie erneut.",
        );
    }
    let query = form_urlencoded::parse(query.as_bytes())
        .map(|(k, v)| (k.into_owned(), v.into_owned()))
        .collect::<Vec<_>>();
    crate::telemetry::owned_request(async move {
        Ok(callback_with(&db, &provider, &query, crate::mail_oauth::provider_json).await)
    })
    .await
    .unwrap_or_else(|_| {
        page("Anmeldung nicht abgeschlossen. Kehre zu Lumen Inbox zurück und starte sie erneut.")
    })
}

async fn callback_with<F>(
    db: &Database,
    provider: &str,
    query: &[(String, String)],
    fetch: F,
) -> axum::response::Response
where
    F: std::ops::AsyncFn(&str, Option<&Value>, &str) -> Result<Value, ApiError>,
{
    use axum::response::IntoResponse;
    static RETURNS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let Ok(_slot) = RETURNS.try_acquire() else {
        return page(
            "Eine Anmeldung wird gerade verarbeitet. Kehre zu Lumen Inbox zurück und versuche es erneut.",
        );
    };
    let state = query
        .iter()
        .find(|(k, _)| k == "state")
        .map(|(_, v)| v.as_str())
        .unwrap_or("");
    let failure =
        "Anmeldung nicht abgeschlossen. Kehre zu Lumen Inbox zurück und starte sie erneut.";
    if !ticket(state) || scope(provider, "mail").is_err() {
        return page(failure);
    }
    let Ok(Some((mut tx, row))) = db
        .inbox_oauth_return(&hash(state), "launched", Some(provider))
        .await
    else {
        return page(failure);
    };
    let id = row["id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
    let Some(id) = id else {
        return page(failure);
    };
    match finish(db, &row, query, fetch).await {
        Ok(result) => {
            let Ok(cipher) = crate::service_config::encrypt(&result["credentials"]) else {
                return page(failure);
            };
            if sqlx::query(
                "UPDATE inbox_oauth_flows SET state='ready',config_cipher=$1 WHERE id=$2",
            )
            .bind(cipher)
            .bind(id)
            .execute(tx.connection())
            .await
            .is_err()
                || tx.commit().await.is_err()
            {
                return page(failure);
            }
            let destination = if result["app_return"] == true {
                "/api/inbox/oauth/returned"
            } else {
                "/?app=inbox&area=accounts&oauth=review"
            };
            (
                [
                    ("cache-control", "no-store"),
                    ("referrer-policy", "no-referrer"),
                ],
                axum::response::Redirect::to(destination),
            )
                .into_response()
        }
        Err(error) => {
            let failure = if error.1
                == "Anbieterzugriff fehlt. Konto erneut verbinden und den angeforderten Zugriff erlauben."
            {
                let purpose =
                    crate::service_config::decrypt(row["config_cipher"].as_str().unwrap_or(""))
                        .ok()
                        .and_then(|v| v["purpose"].as_str().map(str::to_owned));
                match purpose.as_deref() {
                    Some("contacts") => {
                        "Kontaktzugriff fehlt. Starte die Kontaktverbindung erneut und erlaube den Lesezugriff auf Google-Kontakte."
                    }
                    Some("calendar") => {
                        "Kalenderzugriff fehlt. Kalenderverbindung erneut starten und die Kalenderfreigabe beim Anbieter prüfen."
                    }
                    _ => {
                        "Postfachzugriff fehlt. Starte die Anmeldung in Lumen Inbox erneut und erlaube beim Anbieter den Zugriff auf deine E-Mails."
                    }
                }
            } else {
                failure
            };
            if sqlx::query(
                "UPDATE inbox_oauth_flows SET state='failed',config_cipher='' WHERE id=$1",
            )
            .bind(id)
            .execute(tx.connection())
            .await
            .is_ok()
            {
                let _ = tx.commit().await;
            }
            page(failure)
        }
    }
}
pub(crate) async fn start(
    State(db): State<Database>,
    Path(provider): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16384, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Start = serde_json::from_value(value).map_err(|_| invalid())?;
    scope(&provider, &body.purpose)?;
    if (body.purpose == "contacts" && (provider != "google" || body.account_id.is_none()))
        || (body.calendar_id.is_some() && body.purpose != "calendar")
        || (body.account_id.is_some() && body.purpose == "calendar")
    {
        return Err(invalid());
    }
    let (client, _, _) = crate::mail_oauth::registration(&provider)?;
    let id = Uuid::new_v4();
    let state = random(32)?;
    let verifier = random(48)?;
    let nonce = random(32)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=begin(&db,&headers,&Method::POST,&uri).await?;
        let actor=tx.session.id;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail-oauth:{actor}")).execute(tx.connection()).await?;
        sqlx::query("DELETE FROM inbox_oauth_flows WHERE expires<now()").execute(tx.connection()).await?;
        let count:i64=sqlx::query_scalar("SELECT count(*) FROM inbox_oauth_flows").fetch_one(tx.connection()).await?;
        if count>=20 {return Err(ApiError(StatusCode::TOO_MANY_REQUESTS,"Zu viele Anmeldeversuche. Bitte später erneut versuchen."));}
        let account=if let Some(id)=body.account_id {
            let row:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('revision',revision,'auth_provider',auth_provider) FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Mailkonto nicht gefunden."))?;
            if row.0["auth_provider"]!=provider {return Err(ApiError(StatusCode::CONFLICT,"Dieses Konto verwendet eine andere Anmeldemethode."));}row.0
        } else {Value::Null};
        let calendar=if let Some(id)=body.calendar_id {
            let row:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('revision',revision,'provider',provider) FROM calendar_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Kalenderkonto nicht gefunden."))?;
            if row.0["provider"]!=provider {return Err(ApiError(StatusCode::CONFLICT,"Dieser Kalenderzugang verwendet einen anderen Anbieter."));}row.0
        } else {Value::Null};
        let mut cfg=json!({"verifier":verifier,"nonce":nonce,"client_id":client,"purpose":body.purpose,"app_return":tx.session.device!=Device::Browser});
        if body.purpose=="calendar" {cfg["calendar_id"]=json!(body.calendar_id);cfg["calendar_revision"]=calendar["revision"].clone();}
        sqlx::query("INSERT INTO inbox_oauth_flows(id,user_id,requester_session,provider,state_hash,account_id,account_revision,config_cipher) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7)")
            .bind(id).bind(hash(&tx.session.csrf)).bind(&provider).bind(hash(&state)).bind(body.account_id).bind(account["revision"].as_i64().and_then(|n|i32::try_from(n).ok())).bind(crate::service_config::encrypt(&cfg)?).execute(tx.connection()).await?;
        tx.commit().await?;
        Ok(Json(json!({"id":id,"launch_url":format!("{}/api/inbox/oauth/launch/{state}",db.origin().trim_end_matches('/'))})))
    }).await
}
pub(crate) async fn ready(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let digest = hash(&tx.session.csrf);
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM inbox_oauth_flows f WHERE user_id=lumen_uid() AND requester_session=$1 AND state='ready' AND expires>now() ORDER BY created DESC,id").bind(digest).fetch_all(tx.connection()).await?;
    let result = rows
        .into_iter()
        .map(|row| metadata(&row.0))
        .collect::<Result<Vec<_>, _>>()?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}
pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let result = metadata(&own(&mut tx, id).await?)?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn cancel(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let row = own(&mut tx, id).await?;
    if row["state"] != "complete" {
        sqlx::query("UPDATE inbox_oauth_flows SET state='cancelled',config_cipher='' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    #[ignore = "The isolated signed-provider fixture supplies a temporary PostgreSQL database"]
    async fn native_callback_contract() {
        let path = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
        let fixture: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let url = fixture["url"].as_str().unwrap();
        let parsed = reqwest::Url::parse(url).unwrap();
        assert_eq!(parsed.host_str(), Some("127.0.0.1"));
        assert_eq!(parsed.port(), Some(18672));
        let suffix = parsed
            .path()
            .strip_prefix("/lumen_acceptance_test_")
            .filter(|v| v.len() == 12)
            .or_else(|| {
                parsed
                    .path()
                    .strip_prefix("/lumen_case_")
                    .filter(|v| v.len() == 32)
            })
            .unwrap();
        assert!(suffix.bytes().all(|b| b.is_ascii_hexdigit()));
        let db = Database::connect(url, "http://testserver").await.unwrap();
        let query = vec![
            (
                "state".to_owned(),
                fixture["state"].as_str().unwrap().to_owned(),
            ),
            ("code".to_owned(), "synthetic-single-use-code".to_owned()),
        ];
        let calls = std::sync::atomic::AtomicUsize::new(0);
        let result = callback_with(
            &db,
            fixture["provider"].as_str().unwrap(),
            &query,
            async |_, body, _| {
                calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                if let Some(body) = body {
                    assert!(
                        body["code"] == "synthetic-single-use-code"
                            && body["client_secret"] == "synthetic-client-secret"
                    );
                    Ok(fixture["tokens"].clone())
                } else {
                    Ok(fixture["keys"].clone())
                }
            },
        )
        .await;
        assert_eq!(calls.load(std::sync::atomic::Ordering::SeqCst), 2);
        assert_eq!(
            result.status(),
            if fixture["valid"] == true {
                StatusCode::SEE_OTHER
            } else {
                StatusCode::OK
            }
        );
        if fixture["valid"] == true {
            assert_eq!(
                result.headers()["location"],
                if fixture["app_return"] == true {
                    "/api/inbox/oauth/returned"
                } else {
                    "/?app=inbox&area=accounts&oauth=review"
                }
            );
        }
        assert_eq!(result.headers()["cache-control"], "no-store");
        let replay = callback_with(
            &db,
            fixture["provider"].as_str().unwrap(),
            &query,
            async |_, _, _| {
                panic!("callback must not exchange twice");
            },
        )
        .await;
        assert_eq!(replay.status(), StatusCode::OK);
    }
}
