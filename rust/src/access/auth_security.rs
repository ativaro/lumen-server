//! Second factor setup and recovery; stored secrets, counters and code hashes keep their formats.
use super::auth_sessions::{
    Mobile, anonymous, base32, limit, object, peer, reply, text, totp, user,
};
use super::{Database, Error, digest};
use crate::api::ApiError;
use axum::{
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::json;
use sqlx::{Postgres, Row, Transaction, postgres::PgRow};
use subtle::ConstantTimeEq;
use uuid::Uuid;
use zeroize::Zeroizing;

const ISSUER: &str = "Lumen%20Server";

fn random(bytes: usize) -> Result<Zeroizing<Vec<u8>>, ApiError> {
    let mut raw = Zeroizing::new(vec![0u8; bytes]);
    SystemRandom::new()
        .fill(&mut raw)
        .map_err(|_| ApiError::from(Error::Database))?;
    Ok(raw)
}

fn step() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |value| value.as_secs() as i64)
        / 30
}

/// `urllib.parse.quote` with its default safe set, as pyotp used for the account label.
fn quote(value: &str) -> String {
    value
        .bytes()
        .map(|byte| match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' | b'/' => {
                char::from(byte).to_string()
            }
            _ => format!("%{byte:02X}"),
        })
        .collect()
}

/// Browser sessions only; Mobile and Desktop app sessions keep their previous refusal texts.
async fn browser(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    method: &Method,
) -> Result<(Uuid, String), ApiError> {
    let mut tx = user(db, headers, uri, method, Mobile::Deny, false).await?;
    let found = (tx.session.id, std::mem::take(&mut tx.session.email));
    tx.commit().await?;
    Ok(found)
}

async fn reauth(
    db: &Database,
    id: Uuid,
    password: Zeroizing<String>,
) -> Result<(Transaction<'static, Postgres>, PgRow), ApiError> {
    let mut tx = db.transaction().await?;
    let row = sqlx::query(
        "SELECT password_hash,totp_cipher,totp_pending FROM users WHERE id=$1 AND active FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(&mut *tx)
    .await?;
    let valid = match &row {
        Some(row) => crate::passwords::verify(row.try_get("password_hash")?, password).await?,
        None => false,
    };
    match row {
        Some(row) if valid => Ok((tx, row)),
        _ => Err(ApiError(StatusCode::FORBIDDEN, "Passwort stimmt nicht.")),
    }
}

fn present(row: &PgRow, column: &str) -> Result<Option<String>, ApiError> {
    Ok(row
        .try_get::<Option<String>, _>(column)?
        .filter(|value| !value.is_empty()))
}

pub(crate) async fn state(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &uri, &Method::GET, Mobile::Deny, false).await?;
    let id = tx.session.id;
    let active: bool = sqlx::query_scalar("SELECT totp_cipher IS NOT NULL FROM users WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"two_factor":active}), None))
}

pub(crate) async fn start(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, uri, peer) = (
        request.headers().clone(),
        request.uri().clone(),
        peer(&request),
    );
    let (id, email) = browser(&db, &headers, &uri, &Method::POST).await?;
    let password = Zeroizing::new(text(
        &object(request, false).await?,
        "password",
        1,
        512,
        None,
    )?);
    limit(&db, &peer, &format!("security:{id}")).await?;
    // pyotp.random_base32(): 32 characters of the RFC 4648 alphabet; 256 % 32 keeps it uniform.
    let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
    let secret = Zeroizing::new(
        random(32)?
            .iter()
            .map(|byte| char::from(alphabet[usize::from(byte & 31)]))
            .collect::<String>(),
    );
    let (mut tx, row) = reauth(&db, id, password).await?;
    if present(&row, "totp_cipher")?.is_some() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zweiter Faktor ist bereits aktiv.",
        ));
    }
    sqlx::query("UPDATE users SET totp_pending=$1 WHERE id=$2")
        .bind(crate::file_storage::encrypt_config(secret.as_bytes())?)
        .bind(id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    let uri = format!(
        "otpauth://totp/{ISSUER}:{}?secret={}&issuer={ISSUER}",
        quote(&email),
        secret.as_str()
    );
    Ok(reply(
        StatusCode::OK,
        json!({"secret":secret.as_str(),"uri":uri}),
        None,
    ))
}

pub(crate) async fn activate(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, uri, peer) = (
        request.headers().clone(),
        request.uri().clone(),
        peer(&request),
    );
    let (id, _) = browser(&db, &headers, &uri, &Method::POST).await?;
    let body = object(request, false).await?;
    let password = Zeroizing::new(text(&body, "password", 1, 512, None)?);
    let code = text(&body, "code", 6, 6, None)?;
    limit(&db, &peer, &format!("security:{id}")).await?;
    let (mut tx, row) = reauth(&db, id, password).await?;
    let pending = match (
        present(&row, "totp_pending")?,
        present(&row, "totp_cipher")?,
    ) {
        (Some(pending), None) => pending,
        _ => {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Einrichtung zuerst starten.",
            ));
        }
    };
    let secret = crate::file_storage::decrypt_secret(&pending)?;
    let key = std::str::from_utf8(&secret)
        .ok()
        .and_then(base32)
        .map(Zeroizing::new)
        .ok_or_else(|| ApiError::from(Error::Database))?;
    let now = step();
    if ![now - 1, now, now + 1]
        .iter()
        .any(|candidate| bool::from(totp(&key, *candidate).as_bytes().ct_eq(code.as_bytes())))
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "Der Code stimmt nicht."));
    }
    sqlx::query(
        "UPDATE users SET totp_cipher=totp_pending,totp_pending=NULL,totp_counter=$1 WHERE id=$2",
    )
    .bind(now)
    .bind(id)
    .execute(&mut *tx)
    .await?;
    // secrets.token_hex(12).upper(): 24 hex digits, stored as their SHA-256 hex digest.
    let mut codes = Vec::with_capacity(8);
    for _ in 0..8 {
        let code: String = random(12)?
            .iter()
            .map(|byte| format!("{byte:02X}"))
            .collect();
        sqlx::query("INSERT INTO recovery_codes VALUES ($1,$2)")
            .bind(id)
            .bind(digest(&code))
            .execute(&mut *tx)
            .await?;
        codes.push(code);
    }
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"recovery_codes":codes}), None))
}

pub(crate) async fn recover(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let peer = anonymous(&db, &request)?;
    let body = object(request, false).await?;
    let email = text(&body, "email", 3, 254, None)?;
    let code = Zeroizing::new(text(&body, "code", 16, 80, None)?);
    let password = Zeroizing::new(text(&body, "password", 14, 512, None)?);
    limit(&db, &peer, &format!("recover:{email}")).await?;
    let mut tx = db.transaction().await?;
    let id: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM users WHERE email=$1 AND active FOR UPDATE")
            .bind(email.to_lowercase())
            .fetch_optional(&mut *tx)
            .await?;
    let used = sqlx::query(
        "DELETE FROM recovery_codes WHERE user_id=$1 AND code_hash=$2 RETURNING user_id",
    )
    .bind(id)
    .bind(digest(&code.trim().to_uppercase()))
    .fetch_optional(&mut *tx)
    .await?;
    let (Some(id), Some(_)) = (id, used) else {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Wiederherstellung nicht möglich. Eingaben prüfen.",
        ));
    };
    let encoded = crate::passwords::hash(password).await?;
    sqlx::query("UPDATE users SET password_hash=$1,totp_cipher=NULL,totp_pending=NULL,totp_counter=-1 WHERE id=$2")
        .bind(encoded).bind(id).execute(&mut *tx).await?;
    for statement in [
        "DELETE FROM recovery_codes WHERE user_id=$1",
        "DELETE FROM sessions WHERE user_id=$1",
        "UPDATE devices SET revoked=true WHERE user_id=$1",
    ] {
        sqlx::query(statement).bind(id).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

#[cfg(test)]
mod tests {
    use super::quote;

    #[test]
    fn account_label_matches_pyotp_quoting() {
        // Python: urllib.parse.quote('a.b+c@ex ample.org/ä')
        assert_eq!(
            quote("a.b+c@ex ample.org/ä"),
            "a.b%2Bc%40ex%20ample.org/%C3%A4"
        );
    }
}
