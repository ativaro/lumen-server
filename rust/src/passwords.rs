//! Verify existing Argon2 PHC hashes off the executor, with bounded memory and concurrency.
use crate::api::ApiError;
use argon2::{
    Algorithm, Argon2, Params, Version,
    password_hash::{PasswordHasher, PasswordVerifier, phc::PasswordHash},
};
use axum::http::StatusCode;
use std::sync::{Arc, OnceLock};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use zeroize::Zeroizing;

fn slots() -> &'static Arc<Semaphore> {
    static VALUE: OnceLock<Arc<Semaphore>> = OnceLock::new();
    VALUE.get_or_init(|| Arc::new(Semaphore::new(2)))
}

/// One of the two password checks that run at once, each with 64 MiB.
pub(crate) struct Turn(OwnedSemaphorePermit);

/// Who finds both taken waits in line, so that many people signing in at the same moment all get in. Taken before a
/// transaction begins: whoever waits keeps no connection of the pool.
// a line of 100 and `waiting::WAIT`, sized for 70 people on one server; more than two at once costs 64 MiB each.
pub(crate) async fn turn() -> Result<Turn, ApiError> {
    static LINE: Semaphore = Semaphore::const_new(100);
    crate::waiting::turn(slots(), &LINE, crate::waiting::WAIT)
        .await
        .map(Turn)
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Passwortverarbeitung ausgelastet. Bitte kurz erneut versuchen.",
        ))
}

pub(crate) async fn verify(
    turn: Turn,
    encoded: String,
    password: Zeroizing<String>,
) -> Result<bool, ApiError> {
    tokio::task::spawn_blocking(move || {
        let _permit = turn.0;
        if encoded.len() > 1024 || password.chars().count() > 512 {
            return false;
        }
        let Ok(hash) = PasswordHash::new(&encoded) else {
            return false;
        };
        let Ok(params) = Params::try_from(&hash) else {
            return false;
        };
        if params.m_cost() > 262144 || params.t_cost() > 10 || params.p_cost() > 16 {
            return false;
        }
        Argon2::default()
            .verify_password(password.as_bytes(), &hash)
            .is_ok()
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Passwortprüfung ist vorübergehend nicht verfügbar.",
        )
    })
}

/// New PHC hashes use the argon2-cffi defaults existing accounts were created with.
pub(crate) async fn hash(turn: Turn, password: Zeroizing<String>) -> Result<String, ApiError> {
    let unavailable = || {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Passwortprüfung ist vorübergehend nicht verfügbar.",
        )
    };
    let mut salt = [0u8; 16];
    ring::rand::SecureRandom::fill(&ring::rand::SystemRandom::new(), &mut salt)
        .map_err(|_| unavailable())?;
    tokio::task::spawn_blocking(move || {
        let _permit = turn.0;
        let params = Params::new(65536, 3, 4, Some(32)).ok()?;
        Argon2::new(Algorithm::Argon2id, Version::V0x13, params)
            .hash_password_with_salt(password.as_bytes(), &salt)
            .ok()
            .map(|hash| hash.to_string())
    })
    .await
    .ok()
    .flatten()
    .ok_or_else(unavailable)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;
    /// Both tests use the process-wide slots; one of them holds both on purpose, so they never overlap.
    static SLOTS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

    async fn free() -> Turn {
        turn().await.unwrap_or_else(|_| panic!("turn"))
    }

    #[tokio::test]
    async fn a_third_check_waits_for_its_turn() {
        let _serial = SLOTS.lock().await;
        let both = (free().await, free().await);
        let third = tokio::spawn(free());
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(!third.is_finished());
        drop(both);
        let third = third.await.unwrap();
        assert!(matches!(
            verify(
                third,
                "not a hash".into(),
                Zeroizing::new("not a credential".into())
            )
            .await,
            Ok(false)
        ));
    }

    #[tokio::test]
    async fn a_check_that_waits_too_long_is_refused_before_an_app_gives_up() {
        let _serial = SLOTS.lock().await;
        let _both = (free().await, free().await);
        let started = std::time::Instant::now();
        let refused = turn().await;
        assert!(matches!(
            refused,
            Err(ApiError(StatusCode::TOO_MANY_REQUESTS, _))
        ));
        // The desktop service waits 15 s for an answer, the iPhone 20 s, the web 30 s.
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[tokio::test]
    async fn new_hashes_keep_the_existing_phc_parameters() {
        let _serial = SLOTS.lock().await;
        let encoded = hash(
            free().await,
            Zeroizing::new("a sufficiently long test phrase".into()),
        )
        .await
        .unwrap_or_else(|_| panic!("hash"));
        assert!(encoded.starts_with("$argon2id$v=19$m=65536,t=3,p=4$"));
        assert!(
            verify(
                free().await,
                encoded.clone(),
                Zeroizing::new("a sufficiently long test phrase".into())
            )
            .await
            .unwrap_or_else(|_| panic!("hash"))
        );
        assert!(
            !verify(free().await, encoded, Zeroizing::new("wrong".into()))
                .await
                .unwrap_or(true)
        );
    }
}
