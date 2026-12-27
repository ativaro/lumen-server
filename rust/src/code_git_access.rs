//! The person's own access to a private Git host, saved encrypted like every access to a service and handed to the
//! clone of a Code project only (`coderun::git::sign_in`). It is entered with a clone and removed in the Git tab.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config,
};
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, Method},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// Never derive `Debug`: the token must not reach a log.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Access {
    #[serde(default)]
    username: String,
    token: String,
}

impl Access {
    /// Single lines of printable text: the credential protocol of Git reads one value per line.
    pub(crate) fn check(&self) -> Result<(), ApiError> {
        let plain = |v: &str, max| v.len() <= max && v.bytes().all(|b| (32..=126).contains(&b));
        if self.token.is_empty() || !plain(&self.token, 4000) || !plain(&self.username, 200) {
            return Err(ApiError(
                axum::http::StatusCode::BAD_REQUEST,
                "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.",
            ));
        }
        Ok(())
    }
}

/// `https://host[:port]` of a clone address: the only place an access is sent to.
pub(crate) fn origin(remote: &str) -> Option<String> {
    reqwest::Url::parse(remote)
        .ok()
        .filter(|url| url.scheme() == "https" && url.host_str().is_some())
        .map(|url| url.origin().ascii_serialization())
}

fn opened(cipher: &str, user: &str, origin: &str) -> Option<Access> {
    let value = service_config::decrypt(cipher).ok()?;
    (value["user"] == user && value["origin"] == origin)
        .then(|| serde_json::from_value(value["access"].clone()).ok())
        .flatten()
}

/// The saved access for this host. One that no longer opens counts as none: entering it anew replaces it.
pub(crate) async fn saved(
    tx: &mut RequestTransaction,
    origin: &str,
) -> Result<Option<Access>, ApiError> {
    let cipher: Option<String> = sqlx::query_scalar(
        "SELECT config_cipher FROM code_git_access WHERE user_id=lumen_uid() AND origin=$1",
    )
    .bind(origin)
    .fetch_optional(tx.connection())
    .await?;
    Ok(cipher.and_then(|cipher| opened(&cipher, &tx.session.id.to_string(), origin)))
}

pub(crate) async fn save(
    tx: &mut RequestTransaction,
    origin: &str,
    access: &Access,
) -> Result<(), ApiError> {
    service_config::prepare(tx).await?;
    let cipher = service_config::encrypt(
        &json!({"user": tx.session.id.to_string(), "origin": origin, "access": access}),
    )?;
    sqlx::query("INSERT INTO code_git_access(user_id,origin,config_cipher) VALUES(lumen_uid(),$1,$2) ON CONFLICT(user_id,origin) DO UPDATE SET config_cipher=excluded.config_cipher")
        .bind(origin)
        .bind(cipher)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// GET /api/code-git-access: the hosts with a saved access and the user name, never the token.
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let rows: Vec<(String, String)> = sqlx::query_as(
        "SELECT origin,config_cipher FROM code_git_access WHERE user_id=lumen_uid() ORDER BY origin",
    )
    .fetch_all(tx.connection())
    .await?;
    let user = tx.session.id.to_string();
    let items: Vec<Value> = rows
        .iter()
        .map(|(origin, cipher)| {
            let username = opened(cipher, &user, origin).map(|access| access.username);
            json!({"origin": origin, "username": username})
        })
        .collect();
    tx.commit().await?;
    Ok(Json(json!({"items": items})))
}

/// DELETE /api/code-git-access `{origin}`
pub(crate) async fn remove(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::DELETE, Scope::Profile).await?;
    let body: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
    let origin = body["origin"].as_str().ok_or_else(invalid)?;
    sqlx::query("DELETE FROM code_git_access WHERE user_id=lumen_uid() AND origin=$1")
        .bind(origin)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_access_goes_to_one_https_host_and_stays_on_its_line() {
        assert_eq!(
            origin("https://Git.Example.org:8443/a/b.git").as_deref(),
            Some("https://git.example.org:8443")
        );
        assert_eq!(origin("http://git.example.org/a.git"), None);
        assert_eq!(origin("git@example.org:a.git"), None);
        let access = |token: &str| Access {
            username: String::new(),
            token: token.into(),
        };
        assert!(access("abc123").check().is_ok());
        assert!(access("").check().is_err());
        assert!(access("abc\nhost=other").check().is_err());
    }
}
