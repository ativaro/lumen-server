//! Password change, second factor setup and recovery; stored secrets, counters and code hashes keep their formats.
use super::auth_sessions::{
    Mobile, anonymous, base32, forgive, limit, matched, note, object, peer, reply, second_factor,
    text, user,
};
use super::{Database, Error, digest, session_hash};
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

/// secrets.token_hex(12).upper(): 24 hex digits, stored as their SHA-256 hex digest.
fn recovery_code() -> Result<String, ApiError> {
    Ok(random(12)?
        .iter()
        .map(|byte| format!("{byte:02X}"))
        .collect())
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
        "SELECT password_hash,totp_cipher,totp_pending,totp_counter FROM users WHERE id=$1 AND active FOR UPDATE",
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
    // Her sign-in protocol, newest first: the latest 50 second factor checks, and who of the administration made a
    // link for a new password of hers.
    let log: serde_json::Value = sqlx::query_scalar("SELECT coalesce(jsonb_agg(entry ORDER BY created DESC,id DESC),'[]') FROM ((SELECT created,id,jsonb_build_object('at',created,'event',event,'accepted',accepted,'window',matched_window) AS entry FROM second_factor_log WHERE user_id=$1 ORDER BY created DESC,id DESC LIMIT 50) UNION ALL (SELECT h.created,h.id,jsonb_build_object('at',h.created,'event',h.kind,'accepted',true,'window',NULL,'by',u.name) FROM people_history h JOIN users u ON u.id=h.actor_id WHERE h.target_id=$1 AND h.kind='password_link' ORDER BY h.id DESC LIMIT 50)) latest")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    // The codes she keeps; the hour-long one of a password link is not among them.
    let codes: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM recovery_codes WHERE user_id=$1 AND expires IS NULL",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"two_factor":active,"codes":codes,"log":log}),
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
    let mut codes = Vec::with_capacity(8);
    for _ in 0..8 {
        let code = recovery_code()?;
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

/// The open links for a new password that she made for others, in the administration. Only where hers is the latest
/// link of the last hour for that account, so a newer one of somebody else stays. The server command writes no
/// history: a link of it made after hers goes too, and is simply made again.
pub(super) const END_HER_LINKS: &str = "DELETE FROM recovery_codes c WHERE c.expires IS NOT NULL AND (SELECT h.actor_id FROM people_history h WHERE h.target_id=c.user_id AND h.kind='password_link' AND h.created>now()-interval '1 hour' ORDER BY h.id DESC LIMIT 1)=$1";

/// What could still let somebody in later ends with a new password: every recovery code, an open password link
/// among them, the open links she made for others, and every computer that was asked for and not confirmed yet.
const END_OPEN_ACCESS: [&str; 3] = [
    "DELETE FROM recovery_codes WHERE user_id=$1",
    END_HER_LINKS,
    "UPDATE device_pairings SET state='declined' WHERE user_id=$1 AND state='pending'",
];

/// One more code to keep, with or without a second factor; the earlier ones stay valid. Handed out once, like
/// those of `activate`. A kept code stands in for the second factor, so with one it takes that too.
pub(crate) async fn add_code(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(add_code_run(db, request)).await
}

async fn add_code_run(db: Database, request: Request) -> Result<Response, ApiError> {
    let (headers, peer) = (request.headers().clone(), peer(&request));
    let (id, _) = browser(&db, &headers, &Method::POST).await?;
    let body = object(request, false).await?;
    let password = Zeroizing::new(text(&body, "password", 1, 512, None)?);
    let factor = Zeroizing::new(text(&body, "code", 0, 80, Some(""))?);
    limit(&db, &peer, &format!("security:{id}")).await?;
    let code = recovery_code()?;
    let (mut tx, row) = reauth(&db, id, password).await?;
    let (cipher, used) = (present(&row, "totp_cipher")?, row.try_get("totp_counter")?);
    if !second_factor(&mut tx, id, cipher, used, &factor).await? {
        // Keeps only the log row, as at a sign-in.
        tx.commit().await?;
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Zweiten Faktor oder Wiederherstellungscode prüfen.",
        ));
    }
    sqlx::query("INSERT INTO recovery_codes VALUES ($1,$2)")
        .bind(id)
        .bind(digest(&code))
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"recovery_codes":[code]}),
        None,
    ))
}

/// Her own sign-in stays. The other browsers and the iPhones are signed out; a paired computer hangs on its
/// pairing, not on the password, so its open app windows stay as well.
pub(crate) async fn change_password(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let (headers, peer) = (request.headers().clone(), peer(&request));
    let (id, _) = browser(&db, &headers, &Method::POST).await?;
    let body = object(request, false).await?;
    let password = Zeroizing::new(text(&body, "password", 1, 512, None)?);
    let new = Zeroizing::new(text(&body, "new_password", 14, 512, None)?);
    limit(&db, &peer, &format!("security:{id}")).await?;
    // Hashed before the account is locked: a turn is never waited for inside a transaction.
    let encoded = crate::passwords::hash(crate::passwords::turn().await?, new).await?;
    let own = session_hash(&headers)?;
    let (mut tx, _) = reauth(&db, id, password).await?;
    sqlx::query("UPDATE users SET password_hash=$1 WHERE id=$2")
        .bind(encoded)
        .bind(id)
        .execute(&mut *tx)
        .await?;
    for statement in END_OPEN_ACCESS.into_iter().chain([
        "DELETE FROM mobile_push_tokens WHERE user_id=$1",
        "UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE user_id=$1 AND kind='mobile' AND NOT revoked",
    ]) {
        sqlx::query(statement).bind(id).execute(&mut *tx).await?;
    }
    sqlx::query("DELETE FROM sessions WHERE user_id=$1 AND token_hash<>$2 AND NOT EXISTS(SELECT 1 FROM devices d WHERE d.id=sessions.device_id AND d.kind='desktop')")
        .bind(id)
        .bind(own)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

pub(crate) async fn recover(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let peer = anonymous(&db, &request).await?;
    let body = object(request, false).await?;
    let email = text(&body, "email", 3, 254, None)?;
    let code = Zeroizing::new(text(&body, "code", 16, 80, None)?);
    let password = Zeroizing::new(text(&body, "password", 14, 512, None)?);
    let [window, _] = limit(&db, &peer, &format!("recover:{email}")).await?;
    let turn = crate::passwords::turn().await?;
    let mut tx = db.transaction().await?;
    let account: Option<(Uuid, bool)> = sqlx::query_as(
        "SELECT id,totp_cipher IS NOT NULL FROM users WHERE email=$1 AND active FOR UPDATE",
    )
    .bind(email.to_lowercase())
    .fetch_optional(&mut *tx)
    .await?;
    let used = sqlx::query(
        "DELETE FROM recovery_codes WHERE user_id=$1 AND code_hash=$2 AND (expires IS NULL OR expires>clock_timestamp()) RETURNING user_id",
    )
    .bind(account.map(|found| found.0))
    .bind(digest(&code.trim().to_uppercase()))
    .fetch_optional(&mut *tx)
    .await?;
    let (Some((id, second_factor)), Some(_)) = (account, used) else {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Wiederherstellung nicht möglich. Eingaben prüfen.",
        ));
    };
    let encoded = crate::passwords::hash(turn, password).await?;
    sqlx::query("UPDATE users SET password_hash=$1,totp_cipher=NULL,totp_pending=NULL,totp_counter=-1 WHERE id=$2")
        .bind(encoded).bind(id).execute(&mut *tx).await?;
    for statement in END_OPEN_ACCESS.into_iter().chain([
        "DELETE FROM sessions WHERE user_id=$1",
        "UPDATE devices SET revoked=true WHERE user_id=$1",
    ]) {
        sqlx::query(statement).bind(id).execute(&mut *tx).await?;
    }
    // Only the accepted case: logging a refusal would write for known addresses only and so tell
    // an anonymous caller by its timing which address has an account.
    if second_factor {
        note(&mut tx, id, "disable", true, None).await?;
    }
    tx.commit().await?;
    // The sign-ins tried before she reached for the code must not keep her out now. only those of
    // this address are known (the counters are hashes of address and account); others end with their window.
    forgive(&db, &peer, &email, &window).await?;
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

/// A link for a new password: a recovery code that lasts one hour and replaces the one of an earlier link. Only its
/// hash is kept, so the link is with whoever asked for it and nowhere else.
pub(super) async fn new_link(
    connection: &mut sqlx::PgConnection,
    user: Uuid,
    origin: &str,
) -> Result<String, ApiError> {
    let code = recovery_code()?;
    sqlx::query("DELETE FROM recovery_codes WHERE user_id=$1 AND expires IS NOT NULL")
        .bind(user)
        .execute(&mut *connection)
        .await?;
    sqlx::query("INSERT INTO recovery_codes VALUES ($1,$2,clock_timestamp()+interval '1 hour')")
        .bind(user)
        .bind(digest(&code))
        .execute(connection)
        .await?;
    Ok(format!("{origin}/#recover={code}"))
}

/// `lumen-backend password-link [EMAIL]`, for when nobody can sign in: whoever operates the server gets a link with
/// which the person sets a new password (`new_link`). It shows and sets none. Without an address it is for the only
/// administrator.
pub async fn password_link(
    url: &str,
    origin: &str,
    email: Option<&str>,
    english: bool,
) -> Result<String, Box<dyn std::error::Error>> {
    let say = |german| crate::english::say(english, german);
    let db = Database::connect(url, origin)
        .await
        .map_err(|e| say(e.response().1))?;
    let mut tx = db.pool.begin().await?;
    let accounts: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT id,email FROM users WHERE active AND CASE WHEN $1::text IS NULL THEN admin ELSE email=$1 END ORDER BY email FOR UPDATE",
    )
    .bind(email.map(|address| address.trim().to_lowercase()))
    .fetch_all(&mut *tx)
    .await?;
    let [(id, account)] = accounts.as_slice() else {
        let names: Vec<_> = accounts.iter().map(|found| found.1.as_str()).collect();
        return Err(if names.is_empty() {
            say("Kein passendes aktives Konto gefunden.")
        } else {
            say("Es gibt mehrere Verwaltungskonten, nenne eine Adresse: {0}")
                .replace("{0}", &names.join(", "))
        }
        .into());
    };
    let main = Database::main_on(&mut *tx, origin).await?;
    let link = new_link(&mut tx, *id, &main)
        .await
        .map_err(|refused| say(refused.1))?;
    tx.commit().await?;
    Ok(format!(
        "{}\n\n{link}\n\n{}",
        say("Link für ein neues Passwort für {0}. Er gilt eine Stunde und nur einmal:")
            .replace("{0}", account),
        say(
            "Mit dem neuen Passwort wird das Konto überall abgemeldet, verbundene Geräte werden getrennt, zweiter Faktor und alte Codes verfallen; der Tresor behält seine eigene Passphrase."
        )
    ))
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
