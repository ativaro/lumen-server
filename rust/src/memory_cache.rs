//! Revoke model-derived vectors in place, including caches held open by the model worker.
use crate::api::ApiError;
use axum::http::StatusCode;
use sqlx::{Connection, SqliteConnection, sqlite::SqliteConnectOptions};
use std::{os::unix::fs::MetadataExt, path::Path, time::Duration};

static WRITER: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(1);

fn unavailable() -> ApiError {
    ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Die Suchdaten konnten nicht sicher aktualisiert werden. Bitte erneut versuchen.",
    )
}

pub(crate) async fn revoke(data: &Path) -> Result<(), ApiError> {
    purge(data, None).await
}

/// Takes one document out of every account's index: it may no longer be searched by someone who could before. The
/// rest of each index stays. A change that takes no right away needs neither: an index is scored only for entries
/// authorized at that search whose revision and text it was made from.
pub(crate) async fn forget(data: &Path, document: uuid::Uuid) -> Result<(), ApiError> {
    purge(data, Some(document)).await
}

async fn purge(data: &Path, document: Option<uuid::Uuid>) -> Result<(), ApiError> {
    let _permit = tokio::time::timeout(Duration::from_secs(2), WRITER.acquire())
        .await
        .map_err(|_| unavailable())?
        .map_err(|_| unavailable())?;
    let accounts = data.join("memory-index/accounts");
    let metadata = match tokio::fs::symlink_metadata(&accounts).await {
        Ok(value) => value,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(_) => return Err(unavailable()),
    };
    if !metadata.is_dir() {
        return Err(unavailable());
    }
    let mut users = tokio::fs::read_dir(accounts)
        .await
        .map_err(|_| unavailable())?;
    while let Some(user) = users.next_entry().await.map_err(|_| unavailable())? {
        if uuid::Uuid::parse_str(&user.file_name().to_string_lossy()).is_err() {
            continue;
        }
        if !user.file_type().await.map_err(|_| unavailable())?.is_dir() {
            return Err(unavailable());
        }
        let mut files = tokio::fs::read_dir(user.path())
            .await
            .map_err(|_| unavailable())?;
        while let Some(file) = files.next_entry().await.map_err(|_| unavailable())? {
            let path = file.path();
            if path.extension().is_none_or(|s| s != "sqlite3") {
                continue;
            }
            let metadata = tokio::fs::symlink_metadata(&path)
                .await
                .map_err(|_| unavailable())?;
            if !metadata.is_file() || metadata.nlink() != 1 {
                return Err(unavailable());
            }
            let options = SqliteConnectOptions::new()
                .filename(&path)
                .create_if_missing(false)
                .foreign_keys(true)
                .busy_timeout(Duration::from_secs(2))
                .pragma("secure_delete", "ON")
                .pragma("trusted_schema", "OFF");
            let mut db = SqliteConnection::connect_with(&options)
                .await
                .map_err(|_| unavailable())?;
            if let Some(document) = document {
                // Looked at first: an index that never held it is not locked for writing.
                let held: bool =
                    sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM records WHERE id=?)")
                        .bind(document.to_string())
                        .fetch_one(&mut db)
                        .await
                        .map_err(|_| unavailable())?;
                if held {
                    // The vectors go with their record.
                    sqlx::query("DELETE FROM records WHERE id=?")
                        .bind(document.to_string())
                        .execute(&mut db)
                        .await
                        .map_err(|_| unavailable())?;
                }
                db.close().await.map_err(|_| unavailable())?;
                continue;
            }
            // Keep SQLite's own journals and writer locks; never unlink an open cache database.
            let mut tx = db
                .begin_with("BEGIN IMMEDIATE")
                .await
                .map_err(|_| unavailable())?;
            sqlx::query("DELETE FROM vectors")
                .execute(&mut *tx)
                .await
                .map_err(|_| unavailable())?;
            sqlx::query("DELETE FROM records")
                .execute(&mut *tx)
                .await
                .map_err(|_| unavailable())?;
            tx.commit().await.map_err(|_| unavailable())?;
            db.close().await.map_err(|_| unavailable())?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    static TEST: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

    async fn fixture(root: &Path) -> (std::path::PathBuf, SqliteConnection) {
        let directory = root
            .join("memory-index/accounts")
            .join(uuid::Uuid::new_v4().to_string());
        tokio::fs::create_dir_all(&directory).await.unwrap();
        let path = directory.join(format!("{}.sqlite3", "a".repeat(64)));
        let options = SqliteConnectOptions::new()
            .filename(&path)
            .create_if_missing(true)
            .foreign_keys(true);
        let mut db = SqliteConnection::connect_with(&options).await.unwrap();
        sqlx::raw_sql("CREATE TABLE records(id TEXT PRIMARY KEY,revision TEXT,digest TEXT,complete INT); CREATE TABLE vectors(id TEXT REFERENCES records(id) ON DELETE CASCADE,position INT,vector BLOB,PRIMARY KEY(id,position)); INSERT INTO records VALUES('snapshot','1','digest',1); INSERT INTO vectors VALUES('snapshot',0,x'1234')")
            .execute(&mut db).await.unwrap();
        (path, db)
    }

    #[tokio::test]
    async fn live_index_handle_cannot_restore_revoked_vectors() {
        let _guard = TEST.lock().await;
        let root = tempfile::tempdir().unwrap();
        let (path, mut worker) = fixture(root.path()).await;
        let inode = std::fs::metadata(&path).unwrap().ino();
        assert!(revoke(root.path()).await.is_ok());
        assert_eq!(inode, std::fs::metadata(&path).unwrap().ino());
        for table in ["records", "vectors"] {
            let query = format!("SELECT count(*) FROM {table}");
            let count: i64 = sqlx::query_scalar(sqlx::AssertSqlSafe(query))
                .fetch_one(&mut worker)
                .await
                .unwrap();
            assert_eq!(count, 0);
        }
        let old_job=sqlx::query("INSERT INTO vectors SELECT id,1,x'ffff' FROM records WHERE id='snapshot' AND revision='1'").execute(&mut worker).await.unwrap();
        assert_eq!(old_job.rows_affected(), 0);
        worker.close().await.unwrap();
    }

    #[tokio::test]
    async fn unrelated_files_and_symlink_targets_are_unchanged() {
        let _guard = TEST.lock().await;
        let root = tempfile::tempdir().unwrap();
        let (path, worker) = fixture(root.path()).await;
        worker.close().await.unwrap();
        let target = root.path().join("outside.sqlite3");
        tokio::fs::rename(&path, &target).await.unwrap();
        std::os::unix::fs::symlink(&target, &path).unwrap();
        assert!(revoke(root.path()).await.is_err());
        let mut other =
            SqliteConnection::connect_with(&SqliteConnectOptions::new().filename(&target))
                .await
                .unwrap();
        assert_eq!(
            sqlx::query_scalar::<_, i64>("SELECT count(*) FROM vectors")
                .fetch_one(&mut other)
                .await
                .unwrap(),
            1
        );
        other.close().await.unwrap();
    }

    #[tokio::test]
    async fn busy_cache_fails_without_removing_live_data() {
        let _guard = TEST.lock().await;
        let root = tempfile::tempdir().unwrap();
        let (_, mut worker) = fixture(root.path()).await;
        let mut tx = worker.begin_with("BEGIN IMMEDIATE").await.unwrap();
        assert!(revoke(root.path()).await.is_err());
        assert_eq!(
            sqlx::query_scalar::<_, i64>("SELECT count(*) FROM records")
                .fetch_one(&mut *tx)
                .await
                .unwrap(),
            1
        );
        tx.rollback().await.unwrap();
        assert!(revoke(root.path()).await.is_ok());
        worker.close().await.unwrap();
    }
}
