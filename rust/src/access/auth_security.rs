//! Second factor setup and recovery; stored secrets, counters and code hashes keep their formats.
use super::auth_sessions::{
    Mobile, anonymous, base32, limit, matched, note, object, peer, reply, text, user,
};
use super::{Database, Error, digest};
use crate::api::ApiError;
use axum::{
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::json;
use sqlx::{Postgres, Row, Transaction, postgres::PgRow};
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
    method: &Method,
) -> Result<(Uuid, String), ApiError> {
    let mut tx = user(db, headers, method, Mobile::Deny, false).await?;
    let found = (tx.session.id, std::mem::take(&mut tx.session.email));
    tx.commit().await?;
    Ok(found)
}

async fn reauth(
    db: &Database,
    id: Uuid,
    password: Zeroizing<String>,
) -> Result<(Transaction<'static, Postgres>, PgRow), ApiError> {
    let turn = crate::passwords::turn().await?;
    let mut tx = db.transaction().await?;
    let row = sqlx::query(
        "SELECT password_hash,totp_cipher,totp_pending FROM users WHERE id=$1 AND active FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(&mut *tx)
    .await?;
    let valid = match &row {
        Some(row) => {
            crate::passwords::verify(turn, row.try_get("password_hash")?, password).await?
        }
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
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::GET, Mobile::Deny, false).await?;
    let id = tx.session.id;
    let active: bool = sqlx::query_scalar("SELECT totp_cipher IS NOT NULL FROM users WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    // The latest 50 second factor checks of this account, newest first.
    let log: serde_json::Value = sqlx::query_scalar("SELECT coalesce(jsonb_agg(jsonb_build_object('at',created,'event',event,'accepted',accepted,'window',matched_window) ORDER BY created DESC,id DESC),'[]') FROM (SELECT * FROM second_factor_log WHERE user_id=$1 ORDER BY created DESC,id DESC LIMIT 50) latest")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"two_factor":active,"log":log}),
        None,
    ))
}

pub(crate) async fn start(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, peer) = (request.headers().clone(), peer(&request));
    let (id, email) = browser(&db, &headers, &Method::POST).await?;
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

/// The recovery codes are handed out once, in the answer: with no caller to receive them the second factor stays
/// off and no code is made (`telemetry::with_the_page`).
pub(crate) async fn activate(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(activate_run(db, request)).await
}

async fn activate_run(db: Database, request: Request) -> Result<Response, ApiError> {
    let (headers, peer) = (request.headers().clone(), peer(&request));
    let (id, _) = browser(&db, &headers, &Method::POST).await?;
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
    let Some(found) = matched(&key, &code, now, i64::MIN) else {
        // Keeps only the log row: nothing else changed in this transaction.
        note(&mut tx, id, "activate", false, None).await?;
        tx.commit().await?;
        return Err(ApiError(StatusCode::BAD_REQUEST, "Der Code stimmt nicht."));
    };
    // The used step is the matched one, at least the current: a code of the next step that set up
    // the second factor cannot sign in a second time (sign-in only takes steps above the counter).
    sqlx::query(
        "UPDATE users SET totp_cipher=totp_pending,totp_pending=NULL,totp_counter=$1 WHERE id=$2",
    )
    .bind(found.max(now))
    .bind(id)
    .execute(&mut *tx)
    .await?;
    note(&mut tx, id, "activate", true, Some(found - now)).await?;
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
    let turn = crate::passwords::turn().await?;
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
    let encoded = crate::passwords::hash(turn, password).await?;
    sqlx::query("UPDATE users SET password_hash=$1,totp_cipher=NULL,totp_pending=NULL,totp_counter=-1 WHERE id=$2")
        .bind(encoded).bind(id).execute(&mut *tx).await?;
    for statement in [
        "DELETE FROM recovery_codes WHERE user_id=$1",
        "DELETE FROM sessions WHERE user_id=$1",
        "UPDATE devices SET revoked=true WHERE user_id=$1",
    ] {
        sqlx::query(statement).bind(id).execute(&mut *tx).await?;
    }
    // Only the accepted case: logging a refusal would write for known addresses only and so tell
    // an anonymous caller by its timing which address has an account.
    note(&mut tx, id, "disable", true, None).await?;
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
