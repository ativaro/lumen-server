//! Verify existing Argon2 PHC hashes off the executor, with bounded memory and concurrency.
use crate::api::ApiError;
use argon2::{
    Algorithm, Argon2, Params, Version,
    password_hash::{PasswordHasher, PasswordVerifier, phc::PasswordHash},
};
use axum::http::StatusCode;
use std::sync::{Arc, OnceLock};
use tokio::sync::Semaphore;
use zeroize::Zeroizing;

fn slots() -> &'static Arc<Semaphore> {
    static VALUE: OnceLock<Arc<Semaphore>> = OnceLock::new();
    VALUE.get_or_init(|| Arc::new(Semaphore::new(2)))
}

pub(crate) async fn verify(encoded: String, password: Zeroizing<String>) -> Result<bool, ApiError> {
    let permit = slots().clone().try_acquire_owned().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Passwortverarbeitung ausgelastet. Bitte kurz erneut versuchen.",
        )
    })?;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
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
pub(crate) async fn hash(password: Zeroizing<String>) -> Result<String, ApiError> {
    let permit = slots().clone().try_acquire_owned().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Passwortverarbeitung ausgelastet. Bitte kurz erneut versuchen.",
        )
    })?;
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
        let _permit = permit;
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
    /// Both tests use the process-wide slots; one of them holds both on purpose, so they never overlap.
    static SLOTS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

    #[tokio::test]
    async fn busy_work_fails_before_spawning_or_retaining_password() {
        let _serial = SLOTS.lock().await;
        let first = slots().clone().acquire_owned().await.unwrap();
        let second = slots().clone().acquire_owned().await.unwrap();
        let result = verify(
            "not a hash".into(),
            Zeroizing::new("not a credential".into()),
        )
        .await;
        assert!(matches!(
            result,
            Err(ApiError(StatusCode::TOO_MANY_REQUESTS, _))
        ));
        drop((first, second));
        assert!(matches!(
            verify(
                "not a hash".into(),
                Zeroizing::new("not a credential".into())
            )
            .await,
            Ok(false)
        ));
    }

    #[tokio::test]
    async fn new_hashes_keep_the_existing_phc_parameters() {
        let _serial = SLOTS.lock().await;
        let encoded = hash(Zeroizing::new("a sufficiently long test phrase".into()))
            .await
            .unwrap_or_else(|_| panic!("hash"));
        assert!(encoded.starts_with("$argon2id$v=19$m=65536,t=3,p=4$"));
        assert!(
            verify(
                encoded.clone(),
                Zeroizing::new("a sufficiently long test phrase".into())
            )
            .await
            .unwrap_or_else(|_| panic!("hash"))
        );
        assert!(
            !verify(encoded, Zeroizing::new("wrong".into()))
                .await
                .unwrap_or(true)
        );
    }
}
