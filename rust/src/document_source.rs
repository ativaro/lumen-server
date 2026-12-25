//! Pure source extraction is cached; callers recheck live source authority before every result.
use crate::{
    access::Database,
    api::ApiError,
    file_storage::{Location, Object},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use std::{collections::VecDeque, sync::Mutex, time::Duration};

/// No place of the reader came free in time; the page asks again by itself (`ApiError` in api.rs).
pub(crate) const BUSY: &str = "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.";

pub(crate) struct Reading {
    pub(crate) format: &'static str,
    pub(crate) supported: bool,
    pub(crate) reason: &'static str,
}
impl Reading {
    pub(crate) fn public(&self) -> Value {
        json!({"supported":self.supported,"inspectable":true,"readable":null,"format":self.format,
            "limits":{"characters":60000,"source_bytes":512*1024*1024,"seconds":150,"memory_bytes":1536_i64*1024*1024,"paginated":true},"reason":self.reason})
    }
}
fn office(s: &str) -> Option<&'static str> {
    Some(match s {
        "docx" => "docx",
        "docm" => "docm",
        "xlsx" => "xlsx",
        "xlsm" => "xlsm",
        "pptx" => "pptx",
        "pptm" => "pptm",
        "odt" => "odt",
        "ods" => "ods",
        "odp" => "odp",
        _ => return None,
    })
}
pub(crate) fn capability(row: &Value) -> Reading {
    let suffix = std::path::Path::new(row["name"].as_str().unwrap_or(""))
        .extension()
        .and_then(|v| v.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let mime = row["mime"].as_str().unwrap_or("");
    let office_mime = match mime {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document" => "docx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation" => "pptx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" => "xlsx",
        "application/vnd.ms-word.document.macroEnabled.12" => "docm",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.12" => "pptm",
        "application/vnd.ms-excel.sheet.macroEnabled.12" => "xlsm",
        "application/vnd.oasis.opendocument.text" => "odt",
        "application/vnd.oasis.opendocument.spreadsheet" => "ods",
        "application/vnd.oasis.opendocument.presentation" => "odp",
        _ => "",
    };
    let mut format = if mime == "application/pdf" || suffix == "pdf" {
        "pdf"
    } else if let Some(format) = office(&suffix).or_else(|| office(office_mime)) {
        format
    } else if mime.starts_with("text/")
        || mime == "application/json"
        || matches!(
            suffix.as_str(),
            "txt"
                | "md"
                | "markdown"
                | "csv"
                | "json"
                | "log"
                | "py"
                | "js"
                | "ts"
                | "yaml"
                | "yml"
                | "toml"
                | "xml"
                | "html"
                | "htm"
                | "css"
        )
    {
        "text"
    } else if matches!(
        mime,
        "image/jpeg"
            | "image/png"
            | "image/tiff"
            | "image/webp"
            | "image/bmp"
            | "image/gif"
            | "image/avif"
            | "image/heic"
            | "image/heif"
            | "image/jxl"
    ) || matches!(
        suffix.as_str(),
        "jpg" | "jpeg" | "png" | "tif" | "tiff" | "webp" | "bmp" | "avif" | "heic" | "heif" | "jxl"
    ) {
        "image"
    } else {
        ""
    };
    let supported = !format.is_empty();
    if !supported && (matches!(mime, "audio/wav" | "audio/x-wav" | "audio/wave") || suffix == "wav")
    {
        format = "wav";
    }
    let reason = if supported {
        ""
    } else if format.is_empty() && matches!(suffix.as_str(), "doc" | "xls" | "ppt") {
        "Für dieses ältere binäre Officeformat fehlt auf dem Server ein isolierter Konverter. Moderne Office- und OpenDocument-Dateien werden direkt gelesen."
    } else {
        "Für diesen Dateityp werden zunächst Dateidaten untersucht; ein Textinhalt ist damit noch nicht gelesen."
    };
    Reading {
        format,
        supported,
        reason,
    }
}

#[derive(Clone, PartialEq, Eq)]
struct Key {
    source: String,
    offset: u64,
    page: Option<u32>,
}
struct Cached {
    key: Key,
    raw: Box<[u8]>,
    next: Option<u64>,
    resume: Option<Value>,
}
static CACHE: Mutex<VecDeque<Cached>> = Mutex::new(VecDeque::new());
fn key(row: &Value, format: &str, offset: u64, page: Option<u32>) -> Option<Key> {
    row["sha256"].as_str()?;
    Some(Key {
        source: serde_json::to_string(&json!([
            row["id"],
            row["data_owner"],
            row["version"],
            row["sha256"],
            row["size"],
            format,
            row["reader"]
        ]))
        .ok()?,
        offset,
        page,
    })
}
pub(crate) fn cached(
    row: &Value,
    format: &str,
    offset: u64,
    page: Option<u32>,
) -> (Option<Value>, Option<Value>) {
    let Some(key) = key(row, format, offset, page) else {
        return (None, None);
    };
    let Ok(mut cache) = CACHE.lock() else {
        return (None, None);
    };
    if let Some(position) = cache.iter().position(|v| v.key == key) {
        let entry = cache.remove(position).expect("known cache position");
        let raw = entry.raw.clone();
        cache.push_back(entry);
        drop(cache);
        return (serde_json::from_slice(&raw).ok(), None);
    }
    let resume = cache
        .iter()
        .rev()
        .find(|v| {
            v.key.source == key.source
                && v.key.page.is_none()
                && page.is_none()
                && v.next == Some(offset)
        })
        .and_then(|v| v.resume.clone());
    (None, resume)
}
fn remember(row: &Value, format: &str, offset: u64, page: Option<u32>, value: &Value) {
    let Some(key) = key(row, format, offset, page) else {
        return;
    };
    let Ok(raw) = serde_json::to_vec(value) else {
        return;
    };
    if raw.len() > 32 * 1024 * 1024 {
        return;
    }
    let Ok(mut cache) = CACHE.lock() else { return };
    cache.retain(|v| v.key != key);
    while !cache.is_empty()
        && (cache.len() >= 128
            || cache.iter().map(|v| v.raw.len()).sum::<usize>() + raw.len() > 32 * 1024 * 1024)
    {
        cache.pop_front();
    }
    cache.push_back(Cached {
        key,
        raw: raw.into_boxed_slice(),
        next: value["next_offset"].as_u64(),
        resume: value.get("_resume").filter(|v| !v.is_null()).cloned(),
    });
}

pub(crate) enum Error {
    Access(ApiError),
    Decoder(&'static str),
}
impl Error {
    /// What the reader ended with. A place that was lent and did not come back is as busy as none at all.
    pub(crate) fn reading(code: &'static str) -> Self {
        if code == "busy" {
            ApiError(StatusCode::SERVICE_UNAVAILABLE, BUSY).into()
        } else {
            Self::Decoder(code)
        }
    }
    /// The refusal as it is answered, and the decoder's own code beside it.
    pub(crate) fn told(self) -> (ApiError, Option<&'static str>) {
        match self {
            Self::Access(error) => (error, None),
            Self::Decoder(code) => {
                let detail = crate::document_read::detail(code);
                (
                    ApiError(StatusCode::UNPROCESSABLE_ENTITY, detail),
                    Some(code),
                )
            }
        }
    }
}
impl From<sqlx::Error> for Error {
    fn from(value: sqlx::Error) -> Self {
        Self::Access(value.into())
    }
}
impl From<ApiError> for Error {
    fn from(value: ApiError) -> Self {
        Self::Access(value)
    }
}
impl From<crate::access::Error> for Error {
    fn from(value: crate::access::Error) -> Self {
        Self::Access(value.into())
    }
}

pub(crate) fn result(
    row: &Value,
    mut value: Value,
    format: &str,
    offset: u64,
) -> Result<Value, ApiError> {
    let length = value["text"]
        .as_str()
        .ok_or(crate::file_storage::DAMAGED)?
        .chars()
        .count() as u64;
    let end = offset.checked_add(length).ok_or_else(crate::api::invalid)?;
    value
        .as_object_mut()
        .ok_or(crate::file_storage::DAMAGED)?
        .remove("_resume");
    value["title"] = row["name"].clone();
    value["revision"] = row["version"].clone();
    value["evidence"] = json!({"file_id":row["id"],"version":row["version"],"sha256":row["sha256"],"format":format,"offset":offset,"end_offset":end});
    Ok(value)
}

#[allow(clippy::too_many_arguments)]
pub(crate) async fn extract(
    db: &Database,
    location: Location,
    row: &Value,
    reading: &Reading,
    offset: u64,
    page: Option<u32>,
    resume: Option<Value>,
    wait: Duration,
) -> Result<Value, Error> {
    if row["size"].as_u64().is_none_or(|v| v > 512 * 1024 * 1024) {
        return Err(Error::Decoder("resource_limit"));
    }
    // Only the job does not stand in line.
    let goes_on = offset > 0 || wait.is_zero();
    let mut place = db
        .reading_place(goes_on, wait)
        .await?
        .ok_or(ApiError(StatusCode::SERVICE_UNAVAILABLE, BUSY))?;
    let (root, output) = tokio::task::spawn_blocking(crate::file_content::scratch)
        .await
        .map_err(|_| ApiError::from(crate::access::Error::Database))??;
    let original = Object::open(location, false).await?;
    let pinned = crate::file_copy::verified(original, row, Some(output), true)
        .await?
        .ok_or(crate::file_storage::DAMAGED)?;
    let value = crate::document_read::decode(
        pinned.into_std().await,
        reading.format,
        offset,
        page,
        resume,
        &root,
        &mut place,
    )
    .await
    .map_err(Error::reading)?;
    remember(row, reading.format, offset, page, &value);
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_readers_bookmark_is_their_own() {
        let row = |reader: &str| json!({"id":"bookmark","sha256":"s","reader":reader});
        let first = json!({"next_offset":5,"_resume":{"page":2}});
        remember(&row("anna"), "pdf", 0, None, &first);
        assert_eq!(
            cached(&row("anna"), "pdf", 5, None).1,
            Some(json!({"page":2}))
        );
        assert_eq!(cached(&row("ben"), "pdf", 0, None), (None, None));
        assert_eq!(cached(&row("ben"), "pdf", 5, None), (None, None));
    }
}
