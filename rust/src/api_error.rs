//! The error every handler answers with. It is part of the library; the routes are in the program (api.rs).
use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde_json::json;

use crate::access::{Database, Error};

pub struct ApiError(pub StatusCode, pub &'static str);

/// An error whose text arrived at run time (a native route's or the private runtime's own
/// bounded detail). Each distinct text is kept once for the life of the process.
pub fn carried(status: StatusCode, detail: &str, fallback: &'static str) -> ApiError {
    static TEXTS: std::sync::Mutex<std::collections::BTreeSet<&'static str>> =
        std::sync::Mutex::new(std::collections::BTreeSet::new());
    let Ok(mut texts) = TEXTS.lock() else {
        return ApiError(status, fallback);
    };
    if let Some(known) = texts.get(detail) {
        return ApiError(status, known);
    }
    // 4,096 distinct texts of at most 2,000 characters; beyond that the fallback.
    if detail.is_empty() || detail.chars().count() > 2000 || texts.len() >= 4096 {
        return ApiError(status, fallback);
    }
    let kept: &'static str = Box::leak(detail.to_owned().into_boxed_str());
    texts.insert(kept);
    ApiError(status, kept)
}

impl From<lumen_engine::Error> for ApiError {
    fn from(error: lumen_engine::Error) -> Self {
        Self(error.0, error.1)
    }
}

impl Error {
    /// A rejected credential has the route's public message. Storage failures keep their cause.
    pub fn or_denied(self, denied: ApiError) -> ApiError {
        match self {
            Self::Database | Self::DatabaseFull => self.into(),
            _ => denied,
        }
    }
}

impl From<Error> for ApiError {
    fn from(value: Error) -> Self {
        let (status, detail) = value.response();
        Self(status, detail)
    }
}

impl From<sqlx::Error> for ApiError {
    fn from(error: sqlx::Error) -> Self {
        Error::from(error).into()
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        // A busy authority or a transient database wait: the caller may simply try again.
        let busy = self.1 == crate::task_read::BUSY
            || (self.0 == StatusCode::SERVICE_UNAVAILABLE
                && [
                    crate::document_source::BUSY,
                    Error::Database.response().1,
                    Error::DatabaseFull.response().1,
                ]
                .contains(&self.1));
        let mut response = (
            self.0,
            [("cache-control", "no-store")],
            Json(json!({"detail":self.1})),
        )
            .into_response();
        if busy {
            response
                .headers_mut()
                .insert("retry-after", "1".parse().expect("constant header"));
        }
        response
    }
}

pub fn invalid() -> ApiError {
    ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Bitte prüfe deine Eingaben.",
    )
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        ApiError::from(self).into_response()
    }
}

/// The routes are built in the program above this library; it hands them down before it picks a mode. Code tools
/// call them in-process as the task's own signed caller (`code_tools`).
pub static ROUTES: std::sync::OnceLock<fn(Database) -> axum::Router> = std::sync::OnceLock::new();

pub(crate) fn router(database: Database) -> axum::Router {
    ROUTES.get().expect("the program sets the routes first")(database)
}
