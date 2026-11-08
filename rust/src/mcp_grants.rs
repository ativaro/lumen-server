//! Vault delegates one live login in RAM. Persistent service rows contain references only.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mcp_sessions, service_config,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::{
    collections::HashMap,
    sync::{Arc, Mutex, OnceLock},
    time::{Duration, Instant},
};
use uuid::Uuid;

pub(crate) struct Grant {
    pub user: Uuid,
    pub revision: i64,
    pub session_hash: String,
    pub deadline: Instant,
    pub expires: String,
    pub url: String,
    pub token: String,
    pub nonce: Uuid,
    pub catalogue_version: Uuid,
    pub entry: String,
    pub origin: String,
}
#[derive(Default)]
pub(crate) struct Hub {
    grants: Mutex<HashMap<Uuid, Arc<Grant>>>,
    pub sessions: mcp_sessions::Shared,
}

pub(crate) fn hub() -> &'static Arc<Hub> {
    static VALUE: OnceLock<Arc<Hub>> = OnceLock::new();
    VALUE.get_or_init(|| {
        let hub = Arc::new(Hub::default());
        let weak = Arc::downgrade(&hub);
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(1)).await;
                let Some(hub) = weak.upgrade() else {
                    break;
                };
                hub.prune();
            }
        });
        hub
    })
}

pub(crate) fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Vault-Sitzungsfreigabe ist beendet. Im Tresor erneut freigeben.",
    )
}
impl Hub {
    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<Uuid, Arc<Grant>>> {
        self.grants.lock().unwrap_or_else(|e| e.into_inner())
    }
    pub fn prune(&self) {
        let mut values = self.lock();
        values.retain(|_, grant| {
            if grant.deadline <= Instant::now() {
                mcp_sessions::forget(&self.sessions, &grant.nonce.to_string());
                false
            } else {
                true
            }
        });
    }
    pub fn get(&self, id: Uuid) -> Result<Arc<Grant>, ApiError> {
        self.prune();
        self.lock().get(&id).cloned().ok_or_else(ended)
    }
    pub fn discard(&self, id: Uuid, nonce: Option<Uuid>, through: Option<i64>) {
        let mut values = self.lock();
        if values.get(&id).is_some_and(|g| {
            nonce.is_none_or(|v| v == g.nonce) && through.is_none_or(|v| g.revision <= v)
        }) && let Some(grant) = values.remove(&id)
        {
            mcp_sessions::forget(&self.sessions, &grant.nonce.to_string());
        }
    }
    pub fn install(&self, id: Uuid, grant: Grant) -> Result<(), ApiError> {
        self.prune();
        let mut values = self.lock();
        if values.len() >= 512 && !values.contains_key(&id) {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Zu viele aktive Sitzungsfreigaben.",
            ));
        }
        if values.get(&id).is_some_and(|g| g.revision > grant.revision) {
            return Err(ended());
        }
        if let Some(old) = values.insert(id, Arc::new(grant)) {
            mcp_sessions::forget(&self.sessions, &old.nonce.to_string());
        }
        Ok(())
    }
    pub fn catalogue(&self, user: Uuid, version: Option<Uuid>, entries: &Value) {
        self.lock().retain(|_, grant| {
            let keep = grant.user != user
                || (version == Some(grant.catalogue_version)
                    && entries.as_array().is_some_and(|values| {
                        values.iter().any(|v| {
                            v["id"] == grant.entry
                                && v["kind"] == "token"
                                && v["origin"] == grant.origin
                        })
                    }));
            if !keep {
                mcp_sessions::forget(&self.sessions, &grant.nonce.to_string());
            }
            keep
        });
    }
}

pub(crate) async fn entry(
    tx: &mut RequestTransaction,
    reference: &Value,
    origin: &str,
) -> Result<(), ApiError> {
    if reference["scope"] != "personal" {
        return Err(ended());
    }
    let version = reference["version_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(ended)?;
    let entry = reference["entry_id"].as_str().ok_or_else(ended)?;
    // Both rows remain locked through consent/service updates; metadata alone never grants access.
    let current: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM vault_versions WHERE current AND id=$1 FOR SHARE")
            .bind(version)
            .fetch_optional(tx.connection())
            .await?;
    let published: Option<Json<Value>> = sqlx::query_scalar(
        "SELECT entries FROM vault_catalogues WHERE scope='personal' AND version_id=$1 FOR SHARE",
    )
    .bind(version)
    .fetch_optional(tx.connection())
    .await?;
    if current.is_none()
        || published.is_none_or(|v| {
            v.0.as_array().is_none_or(|a| {
                !a.iter()
                    .any(|e| e["id"] == entry && e["kind"] == "token" && e["origin"] == origin)
            })
        })
    {
        return Err(ended());
    }
    Ok(())
}

pub(crate) async fn service(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<(Value, Value), ApiError> {
    let sql = if write {
        "SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE"
    } else {
        "SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE"
    };
    let row: Option<Json<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Vault-Verbindung wurde nicht gefunden.",
        ))?
        .0;
    let cfg = service_config::config(&row)?;
    if row["data_owner"] != json!(crate::file_upload::Owner(tx.session.id, None).key())
        || cfg["kind"] != "remote_mcp"
    {
        return Err(ended());
    }
    Ok((row, cfg))
}

pub(crate) async fn live(db: &Database, id: Uuid, revision: i64) -> Result<Arc<Grant>, ApiError> {
    let grants = hub();
    let grant = grants.get(id)?;
    if grant.revision != revision {
        return Err(ended());
    }
    let result = async {
        let mut tx = db
            .grant_session(&grant.session_hash, grant.user)
            .await
            .map_err(|error| {
                if error == crate::access::Error::Database {
                    ApiError::from(error)
                } else {
                    ended()
                }
            })?;
        let (row, cfg) = service(&mut tx, id, false).await?;
        if row["revision"] != grant.revision || cfg["enabled"] != true || cfg["allow_tools"] != true
        {
            return Err(ended());
        }
        let origin = row["origin"].as_str().ok_or_else(invalid)?;
        entry(&mut tx, &cfg["vault_ref"], origin).await?;
        service_config::approved(&mut tx, origin).await?;
        prune_task_scopes(&mut tx, &grant.nonce.to_string()).await?;
        tx.commit().await?;
        let current = grants.get(id)?;
        if current.nonce != grant.nonce {
            return Err(ended());
        }
        Ok(grant.clone())
    }
    .await;
    if result.is_err() {
        grants.discard(id, Some(grant.nonce), None);
    }
    result
}

/// Finished task generations must not keep remote session handles alive.
pub(crate) async fn prune_task_scopes(
    tx: &mut RequestTransaction,
    key: &str,
) -> Result<(), ApiError> {
    let sessions = &hub().sessions;
    let candidates = mcp_sessions::task_keys(sessions, key)
        .into_iter()
        .filter(|value| {
            value.split_once(':').is_some_and(|(id, generation)| {
                id.parse::<Uuid>().is_ok() && generation.parse::<i64>().is_ok()
            })
        })
        .collect::<std::collections::HashSet<_>>();
    if !candidates.is_empty() {
        let keys = candidates.iter().cloned().collect::<Vec<_>>();
        let active: Vec<String> = sqlx::query_scalar("SELECT id::text||':'||generation::text FROM tasks WHERE actor_id=lumen_uid() AND state='running' AND lease_until>clock_timestamp() AND (id::text||':'||generation::text)=ANY($1)")
            .bind(keys).fetch_all(tx.connection()).await?;
        let active = active.into_iter().collect::<std::collections::HashSet<_>>();
        mcp_sessions::forget_tasks(
            sessions,
            key,
            &candidates.difference(&active).cloned().collect(),
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn grant(revision: i64) -> Grant {
        Grant {
            user: Uuid::new_v4(),
            revision,
            session_hash: "a".repeat(64),
            deadline: Instant::now() + Duration::from_secs(3600),
            expires: "later".into(),
            url: "https://test.invalid/mcp".into(),
            token: "synthetic".into(),
            nonce: Uuid::new_v4(),
            catalogue_version: Uuid::new_v4(),
            entry: "test-entry".into(),
            origin: "https://test.invalid".into(),
        }
    }
    #[test]
    fn renewal_and_expiry_cannot_restore_old_handles() {
        let hub = Hub::default();
        let id = Uuid::new_v4();
        let first = grant(1);
        let scope = mcp_sessions::Scope {
            grant: first.nonce.to_string(),
            task: "task".into(),
        };
        hub.install(id, first).unwrap_or_else(|_| panic!("install"));
        let alias = mcp_sessions::bind(&hub.sessions, &scope, "private", false)
            .unwrap_or_else(|_| panic!("handle"));
        hub.install(id, grant(2))
            .unwrap_or_else(|_| panic!("renew"));
        assert!(mcp_sessions::resolve(&hub.sessions, &scope, &alias, false).is_err());
        assert!(hub.install(id, grant(1)).is_err());
        hub.discard(id, None, Some(1));
        assert!(hub.get(id).is_ok());
        let mut expired = grant(3);
        expired.deadline = Instant::now();
        hub.install(id, expired)
            .unwrap_or_else(|_| panic!("expire"));
        assert!(hub.get(id).is_err());
    }
}
