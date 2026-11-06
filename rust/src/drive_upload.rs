//! Resumable transfer endpoints retain the same principal and advisory lock as Python.
use crate::{
    access::{Database, Scope},
    api::{ApiError, reject_retired_scope},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use rustix::fs::{AtFlags, Mode, OFlags, fsync, mkdirat, open, openat, unlinkat};
use serde_json::{Value, json};
use uuid::Uuid;

pub(crate) async fn cancel(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = if uri.path().starts_with("/bridge/") {
        database.begin_device(&headers, "drive").await?
    } else {
        database
            .begin(&headers, &Method::DELETE, Scope::Area("drive"))
            .await?
    };
    // A disconnected HTTP request must not release its transfer lock halfway through unlink/fsync.
    tokio::spawn(async move {
        let completed = tx.cancel_transfer(id).await?;
        tx.commit().await?;
        Ok(Json(json!({"cancelled":true,"completed":completed})))
    })
    .await
    .map_err(|_| ApiError::from(crate::access::Error::Database))?
}

pub(crate) fn discard(id: Uuid) -> Result<(), ApiError> {
    let failure = || {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Zwischenspeicher ist nicht verfügbar. Bitte erneut versuchen.",
        )
    };
    let data = std::path::PathBuf::from(
        std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
    );
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let parent = open(&data, flags, Mode::empty()).map_err(|_| failure())?;
    if let Err(error) = mkdirat(&parent, "drive-uploads", Mode::from_raw_mode(0o700))
        && error != rustix::io::Errno::EXIST
    {
        return Err(failure());
    }
    fsync(&parent).map_err(|_| failure())?;
    let directory =
        openat(&parent, "drive-uploads", flags, Mode::empty()).map_err(|_| failure())?;
    if let Err(error) = unlinkat(&directory, id.to_string(), AtFlags::empty())
        && error != rustix::io::Errno::NOENT
    {
        return Err(failure());
    }
    fsync(&directory).map_err(|_| failure())?;
    Ok(())
}
