//! Full-body document pages have one bounded encoder and transfer, with live grants.
use crate::{
    access::{Database, Scope},
    api::ApiError,
};
use axum::{
    body::{Body, Bytes},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use std::time::Duration;
use uuid::Uuid;
static PAGES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(1);
// Small transfers may overlap without retaining multiple large document pages.
static SMALL_PAGES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(16);
pub(crate) async fn slot() -> Result<tokio::sync::SemaphorePermit<'static>, ApiError> {
    tokio::time::timeout(Duration::from_secs(2), PAGES.acquire())
        .await
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))
}
pub(crate) async fn response(
    db: Database,
    headers: HeaderMap,
    ids: Vec<Uuid>,
    area: &'static str,
    kind: &'static str,
    encoded: Vec<u8>,
    slot: tokio::sync::SemaphorePermit<'static>,
) -> Result<Response, ApiError> {
    let slot = if encoded.len() <= 128 * 1024 {
        let small = tokio::time::timeout(Duration::from_secs(2), SMALL_PAGES.acquire())
            .await
            .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?
            .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?;
        drop(slot);
        small
    } else {
        slot
    };
    visible(&db, &headers, &ids, area, kind).await?;
    let length = encoded.len();
    let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(2);
    tokio::spawn(async move {
        let _slot = slot;
        let transfer = async {
            for chunk in encoded.chunks(64 * 1024) {
                if send.is_closed() {
                    return;
                }
                if visible(&db, &headers, &ids, area, kind).await.is_err() {
                    let _ = send.try_send(Err(std::io::Error::new(
                        std::io::ErrorKind::PermissionDenied,
                        "Notizfreigabe nicht mehr gültig.",
                    )));
                    return;
                }
                if send.send(Ok(Bytes::copy_from_slice(chunk))).await.is_err() {
                    return;
                }
            }
        };
        if tokio::time::timeout(Duration::from_secs(30), transfer)
            .await
            .is_err()
        {
            let _ = send.try_send(Err(std::io::Error::new(
                std::io::ErrorKind::TimedOut,
                "Notizübertragung abgelaufen.",
            )));
        }
    });
    Ok(Response::builder()
        .header("content-type", "application/json")
        .header("cache-control", "no-store")
        .header("content-length", length)
        .body(Body::from_stream(
            tokio_stream::wrappers::ReceiverStream::new(receive),
        ))
        .expect("constant response headers"))
}
async fn visible(
    db: &Database,
    headers: &HeaderMap,
    ids: &[Uuid],
    area: &'static str,
    kind: &'static str,
) -> Result<(), ApiError> {
    let mut tx = db.begin(headers, &Method::GET, Scope::Area(area)).await?;
    let count: i64 =
        sqlx::query_scalar("SELECT count(*) FROM documents WHERE kind=$2 AND id=ANY($1)")
            .bind(ids)
            .bind(kind)
            .fetch_one(tx.connection())
            .await?;
    if count != ids.len() as i64 {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok(())
}
