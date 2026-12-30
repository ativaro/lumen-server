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
    let mut reading = document_source::capability(&source.row);
    // Old preparations carry no information about form fields. Inspect the verified
    // original once behind the reader sandbox, without rendering or recognising pages.
    let (offset, bookmark) = if source.check_form {
        reading.format = "pdf-forms";
        (0, None)
    } else {
        (offset as u64, source.resume.clone())
    };
    let result = document_source::extract(
        db,
        source.location.clone(),
        &source.row,
        &reading,
        offset,
        None,
        bookmark,
        // A job does not stand in line: a busy reader puts it back for later.
        std::time::Duration::ZERO,
        &source.languages,
    )
    .await;
    let unavailable = matches!(&result, Err(document_source::Error::Access(error))
        if error.0 == axum::http::StatusCode::SERVICE_UNAVAILABLE);
    // A check of an old PDF uses the same bounded delay for an unavailable
    // store as for a timeout. A missing or mismatched object is conclusive.
    let late = match &result {
        Ok(value) => value["coverage"]["pages_late"].is_array(),
        Err(document_source::Error::Decoder(code)) => *code == "resource_limit",
        // No reading place means the old PDF has not been checked yet.
        Err(document_source::Error::Access(error))
            if source.check_form && error.1 == document_source::BUSY =>
        {
            return Ok(json!({"prepared":false}));
        }
        Err(document_source::Error::Access(_)) => source.check_form && unavailable,
    };
    if late && db.document_again(&source).await? {
        return Ok(json!({"prepared":false}));
    }
    if source.check_form {
        // Only a positive result requests a reread. Preserve the previous
        // sections and status even when the last attempt failed.
        db.document_form_checked(&source, result.is_ok_and(|found| found == true))
            .await?;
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
