//! One document portion for the native worker; decoding remains offline and credential-free.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    document_source,
};
use serde_json::json;
use uuid::Uuid;

/// One portion of one file; the native worker owns `lumen.document.prepare`.
pub(crate) async fn prepare(
    db: &Database,
    file_id: Uuid,
    offset: i32,
) -> Result<serde_json::Value, ApiError> {
    if offset < 0 {
        return Err(invalid());
    }
    let Some(source) = db.document_input(file_id, offset).await? else {
        return Ok(json!({"prepared":false}));
    };
    let reading = document_source::capability(&source.row);
    let result = document_source::extract(
        db,
        source.location.clone(),
        &source.row,
        &reading,
        offset as u64,
        None,
        source.resume.clone(),
        // A job does not stand in line: a busy reader puts it back for later.
        std::time::Duration::ZERO,
        &source.languages,
    )
    .await;
    let unavailable = matches!(&result, Err(document_source::Error::Access(error))
        if error.0 == axum::http::StatusCode::SERVICE_UNAVAILABLE);
    let late = match &result {
        Ok(value) => value["coverage"]["pages_late"].is_array(),
        Err(document_source::Error::Decoder(code)) => *code == "resource_limit",
        Err(document_source::Error::Access(_)) => false,
    };
    if late && db.document_again(&source).await? {
        return Ok(json!({"prepared":false}));
    }
    let published = match result {
        Ok(value) => db.document_publish(&source, value).await?,
        Err(error) => {
            let code = match error {
                document_source::Error::Decoder(code) => code,
                document_source::Error::Access(_) => "storage_unavailable",
            };
            db.document_failure(&source, code, unavailable).await?;
            false
        }
    };
    Ok(json!({"prepared":published}))
}
