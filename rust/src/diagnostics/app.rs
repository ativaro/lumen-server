//! Ordinary app entry; the independent operator entry does not import this module.
use super::{Check, Report, Status, server_origin};
use axum::{Json, extract::State, http::HeaderMap};
use serde_json::{Value, json};

pub(crate) async fn report(
    State(db): State<crate::access::Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, crate::api::ApiError> {
    // Reuse the session/revocation boundary and provider configuration read. No inference call.
    let Json(provider) = crate::provider::get(State(db), headers).await?;
    let mut report = Report::basic(Check::new(
        "api",
        Status::Passed,
        "responding",
        "authenticated_api",
    ));
    report.replace(Check::new(
        "database",
        Status::Passed,
        "read_completed",
        "authenticated_database_read",
    ));
    report.replace(Check::new(
        "model",
        if provider["configured"] == true {
            Status::Passed
        } else {
            Status::Failed
        },
        if provider["configured"] == true {
            "configured_not_tested"
        } else {
            "not_configured"
        },
        "account_configuration",
    ));
    let recovery = std::env::var("LUMEN_DIAGNOSTICS_ORIGIN")
        .ok()
        .and_then(|value| server_origin(&value).ok())
        .filter(|url| url.scheme() == "https")
        .filter(|url| {
            std::env::var("LUMEN_ORIGIN")
                .ok()
                .and_then(|value| server_origin(&value).ok())
                .is_some_and(|app| app.origin() != url.origin())
        })
        .map(|url| url.origin().ascii_serialization());
    Ok(Json(json!({"report":report,"diagnostics_origin":recovery})))
}
