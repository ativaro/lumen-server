//! Verify existing Argon2 PHC hashes off the executor, with bounded memory and concurrency.
use crate::api::ApiError;
use argon2::{
    Argon2, Params,
    password_hash::{PasswordVerifier, phc::PasswordHash},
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

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn busy_work_fails_before_spawning_or_retaining_password() {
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
}
