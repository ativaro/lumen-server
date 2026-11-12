//! R21 Audio: local speech recognition/output availability. Never downloads or runs a model.
use crate::{
    access::{Database, Scope},
    api::{ApiError, reject_retired_scope},
    media_catalog,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, Uri},
};
use serde_json::Value;

/// Same session, Mobile `media` grant and Audio Studio app scope as the former Python reader.
async fn authorized(db: &Database, uri: &Uri, headers: &HeaderMap) -> Result<(), ApiError> {
    reject_retired_scope(uri)?;
    db.begin(headers, &Method::GET, Scope::Area("media"))
        .await?
        .commit()
        .await?;
    Ok(())
}

pub(crate) async fn speech_status(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    authorized(&db, &uri, &headers).await?;
    Ok(Json(media_catalog::speech_status()))
}

pub(crate) async fn voice_status(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    authorized(&db, &uri, &headers).await?;
    Ok(Json(media_catalog::voice_status()))
}
