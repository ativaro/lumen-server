//! Deferred object deletion: only objects explicitly deleted or replaced after verification,
//! never guessed orphans. A publication always wins over a stale cleanup marker.
use crate::{
    api::ApiError,
    file_storage::{Location, config, in_s3, local_target, s3_target},
};
use axum::http::StatusCode;
use sqlx::Row;

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Speicherziel nicht erreichbar oder nicht beschreibbar. Verbindung und Berechtigungen prüfen.",
);

fn valid(key: &str) -> bool {
    (1..=240).contains(&key.len())
        && !key.contains("..")
        && key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b'_' | b'.' | b'-'))
}

async fn delete(location: Location, hold: std::fs::File) -> Result<(), ApiError> {
    let settings = config(location.config.as_deref())?;
    if in_s3(&location.kind, &settings) {
        use object_store::ObjectStoreExt;
        let (store, path) = s3_target(&location, &settings)?;
        return match store.delete(&path).await {
            Ok(()) | Err(object_store::Error::NotFound { .. }) => Ok(()),
            Err(_) => Err(UNAVAILABLE),
        };
    }
    tokio::task::spawn_blocking(move || {
        let _hold = hold;
        let (directory, name) = local_target(&location, &settings, false, false)?;
        match rustix::fs::unlinkat(&directory, name.as_str(), rustix::fs::AtFlags::empty()) {
            Ok(()) | Err(rustix::io::Errno::NOENT) => Ok(()),
            Err(_) => Err(UNAVAILABLE),
        }
    })
    .await
    .map_err(|_| UNAVAILABLE)?
}

pub(super) const BATCH: usize = 10;

pub(crate) async fn collect(db: &crate::access::Database) -> Result<usize, ApiError> {
    let Some(hold) = crate::storage_hold::deletion() else {
        return Ok(0);
    };
    let mut tx = db.worker_transaction().await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='120s'")
        .execute(&mut *tx)
        .await?;
    let rows = sqlx::query("SELECT g.target_id,g.key,t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,EXISTS(SELECT 1 FROM files f WHERE f.storage_target=g.target_id AND coalesce(f.storage_key,f.id::text)=g.key) AS referenced FROM storage_gc g JOIN storage_targets t ON t.id=g.target_id ORDER BY g.created FOR UPDATE OF g SKIP LOCKED LIMIT $1").bind(BATCH as i64)
        .fetch_all(&mut *tx).await?;
    let mut collected = 0;
    for row in rows {
        let target: String = row.try_get("target_id")?;
        let key: String = row.try_get("key")?;
        if !row.try_get::<bool, _>("referenced")? {
            if !valid(&key) {
                continue;
            }
            let location = Location {
                target: target.clone(),
                kind: row.try_get("kind")?,
                checked: row.try_get("checked")?,
                config: row.try_get("config_cipher")?,
                key: key.clone(),
                header: None,
            };
            // An unreachable target keeps its marker for the next pass.
            if delete(location, hold.try_clone().map_err(|_| UNAVAILABLE)?)
                .await
                .is_err()
            {
                continue;
            }
            sqlx::query("DELETE FROM storage_objects WHERE target_id=$1 AND key=$2")
                .bind(&target)
                .bind(&key)
                .execute(&mut *tx)
                .await?;
        }
        sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
            .bind(&target)
            .bind(&key)
            .execute(&mut *tx)
            .await?;
        collected += 1;
    }
    tx.commit().await?;
    Ok(collected)
}
