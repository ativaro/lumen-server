//! Pure source extraction is cached; callers recheck live source authority before every result.
use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
    file_storage::{Location, Object},
    text_languages::Languages,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use std::{collections::VecDeque, sync::Mutex, time::Duration};

/// No place of the reader came free in time; the page asks again by itself (`ApiError` in api.rs).
pub(crate) const BUSY: &str = "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.";

pub struct Reading {
    pub format: &'static str,
    pub supported: bool,
    pub(crate) reason: &'static str,
}
impl Reading {
    pub fn public(&self) -> Value {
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
pub fn capability(row: &Value) -> Reading {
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
        || mime == "application/ics"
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
                | "ics"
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
fn key(
    row: &Value,
    format: &str,
    offset: u64,
    page: Option<u32>,
    languages: &Languages,
) -> Option<Key> {
    row["sha256"].as_str()?;
    Some(Key {
        source: serde_json::to_string(&json!([
            row["id"],
            row["data_owner"],
            row["version"],
            row["sha256"],
            row["size"],
            format,
            row["reader"],
            // What recognition found belongs to the languages it looked for.
            languages.as_str()
        ]))
        .ok()?,
        offset,
        page,
    })
}
pub fn cached(
    row: &Value,
    format: &str,
    offset: u64,
    page: Option<u32>,
    languages: &Languages,
) -> (Option<Value>, Option<Value>) {
    let Some(key) = key(row, format, offset, page, languages) else {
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
fn remember(
    row: &Value,
    format: &str,
    offset: u64,
    page: Option<u32>,
    languages: &Languages,
    value: &Value,
) {
    let Some(key) = key(row, format, offset, page, languages) else {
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

pub enum Error {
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
    pub fn told(self) -> (ApiError, Option<&'static str>) {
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

pub fn result(row: &Value, mut value: Value, format: &str, offset: u64) -> Result<Value, ApiError> {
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
    if let Some(pages) = value["coverage"]["pages_unreadable"]
        .as_array()
        .filter(|pages| !pages.is_empty())
    {
        value["evidence"]["pages_unreadable"] = json!(pages);
    }
    Ok(value)
}

/// What of a file is held from its start: the sections of the prepared index and portions read before.
pub(crate) struct Whole {
    value: Option<Value>,
    /// Where the rest begins, and the reader's bookmark for it.
    from: u64,
    resume: Option<Value>,
    complete: bool,
    /// What the rest is read in.
    languages: Languages,
}

impl Whole {
    fn add(&mut self, part: Value) {
        let Some(whole) = self.value.as_mut() else {
            self.value = Some(part);
            return;
        };
        if let (Some(Value::String(text)), Some(more)) =
            (whole.get_mut("text"), part["text"].as_str())
        {
            text.push_str(more);
        }
        if let (Some(blocks), Some(more)) = (
            whole.get_mut("blocks").and_then(Value::as_array_mut),
            part["blocks"].as_array(),
        ) {
            blocks.extend(more.iter().cloned());
        }
        // The pages an earlier portion named stay named.
        for list in ["pages_without_text", "pages_unreadable", "pages_late"] {
            if let Some(more) = part["coverage"][list].as_array() {
                let mut pages = whole["coverage"][list]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                pages.extend(
                    more.iter()
                        .filter(|page| !pages.contains(page))
                        .cloned()
                        .collect::<Vec<_>>(),
                );
                whole["coverage"][list] = json!(pages);
            }
        }
        whole["next_offset"] = part["next_offset"].clone();
        whole["truncated"] = part["truncated"].clone();
    }

    /// `Some` where nothing is left to read.
    pub(crate) fn take(&mut self) -> Option<Value> {
        let mut value = self.value.take_if(|_| self.complete)?;
        mark_unread(&mut value);
        Some(value)
    }
}

/// A page that could not be read must not be missing without a word: the text says so where it stood.
fn mark_unread(value: &mut Value) {
    let mut pages: Vec<u64> = value["coverage"]["pages_unreadable"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_u64)
        .collect();
    if pages.is_empty() {
        return;
    }
    pages.sort_unstable();
    let mut text: Vec<char> = value["text"].as_str().unwrap_or("").chars().collect();
    let Some(blocks) = value["blocks"].as_array_mut() else {
        return;
    };
    for page in pages {
        let next = blocks
            .iter()
            .position(|block| block["location"]["page"].as_u64().is_some_and(|p| p > page))
            .unwrap_or(blocks.len());
        let at = blocks
            .get(next)
            .and_then(|block| block["start"].as_u64())
            .map_or(text.len(), |at| (at as usize).min(text.len()));
        let note: Vec<char> = format!("[Page {page} could not be read.]\n")
            .chars()
            .collect();
        let length = note.len() as u64;
        text.splice(at..at, note);
        for block in &mut blocks[next..] {
            for edge in ["start", "end"] {
                if let Some(value) = block[edge].as_u64() {
                    block[edge] = json!(value + length);
                }
            }
        }
        // A block of its own: what rebuilds a PDF from its pages keeps it.
        blocks.insert(
            next,
            json!({"location":{"page":page},"method":"unread","start":at,"end":at as u64 + length}),
        );
    }
    value["text"] = json!(text.into_iter().collect::<String>());
}

pub(crate) async fn held(
    tx: &mut RequestTransaction,
    row: &Value,
    format: &str,
    languages: &Languages,
) -> Result<Whole, ApiError> {
    let mut whole = Whole {
        languages: languages.clone(),
        value: None,
        from: 0,
        resume: None,
        complete: false,
    };
    loop {
        let prepared = crate::document_index::prepared(tx, row, format, whole.from).await?;
        let (cached, resume) = cached(row, format, whole.from, None, languages);
        let Some(part) = prepared.or(cached) else {
            whole.resume = match resume {
                None if whole.from > 0 => {
                    crate::document_index::bookmark(tx, row, format, whole.from).await?
                }
                resume => resume,
            };
            return Ok(whole);
        };
        let next = part["next_offset"].as_u64();
        whole.add(part);
        match next {
            None => whole.complete = true,
            Some(next) if next > whole.from => {
                whole.from = next;
                continue;
            }
            Some(_) => return Err(crate::file_storage::DAMAGED),
        }
        return Ok(whole);
    }
}

#[allow(clippy::too_many_arguments)]
pub async fn extract(
    db: &Database,
    location: Location,
    row: &Value,
    reading: &Reading,
    offset: u64,
    page: Option<u32>,
    resume: Option<Value>,
    wait: Duration,
    languages: &Languages,
) -> Result<Value, Error> {
    read(
        db, location, row, reading, offset, page, resume, wait, false, languages,
    )
    .await
}

/// The whole text: what is `held` of it, and the rest in one reading (`document_read::decode`).
pub(crate) async fn extract_whole(
    db: &Database,
    location: Location,
    row: &Value,
    reading: &Reading,
    mut held: Whole,
    wait: Duration,
) -> Result<Value, Error> {
    let (from, resume) = (held.from, held.resume.take());
    let languages = held.languages.clone();
    let rest = read(
        db, location, row, reading, from, None, resume, wait, true, &languages,
    )
    .await?;
    held.add(rest);
    held.complete = true;
    Ok(held.take().ok_or(crate::file_storage::DAMAGED)?)
}

#[allow(clippy::too_many_arguments)]
async fn read(
    db: &Database,
    location: Location,
    row: &Value,
    reading: &Reading,
    offset: u64,
    page: Option<u32>,
    resume: Option<Value>,
    wait: Duration,
    whole: bool,
    languages: &Languages,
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
    let original = Object::open(location).await?;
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
        whole,
        languages,
    )
    .await
    .map_err(Error::reading)?;
    // The cache holds portions: a whole reading is none.
    if !whole && reading.format != "pdf-forms" {
        remember(row, reading.format, offset, page, languages, &value);
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_readers_bookmark_is_their_own() {
        let row = |reader: &str| json!({"id":"bookmark","sha256":"s","reader":reader});
        let first = json!({"next_offset":5,"_resume":{"page":2}});
        let read = Languages::of_preparation(&Value::Null);
        let other = Languages::of_preparation(&json!({"languages":"rus+eng"}));
        remember(&row("anna"), "pdf", 0, None, &read, &first);
        assert_eq!(
            cached(&row("anna"), "pdf", 5, None, &read).1,
            Some(json!({"page":2}))
        );
        assert_eq!(cached(&row("anna"), "pdf", 0, None, &other), (None, None));
        assert_eq!(cached(&row("ben"), "pdf", 0, None, &read), (None, None));
        assert_eq!(cached(&row("ben"), "pdf", 5, None, &read), (None, None));
    }

    #[test]
    fn portions_join_and_a_page_not_read_is_named_where_it_stood() {
        let portion = |page: u64, start: u64, unread: Value, next: Value| {
            json!({"text":format!("p{page}\n"),
                "blocks":[{"location":{"page":page},"start":start,"end":start + 3}],
                "coverage":{"pages_unreadable":unread},"next_offset":next,"truncated":false})
        };
        let mut held = Whole {
            value: None,
            from: 0,
            resume: None,
            complete: false,
            languages: Languages::of_preparation(&Value::Null),
        };
        held.add(portion(1, 0, json!([]), json!(3)));
        // The gap lies in the second portion, another behind the last page.
        held.add(portion(3, 3, json!([2, 4]), Value::Null));
        assert!(held.take().is_none(), "not whole yet");
        held.complete = true;
        let value = held.take().unwrap();
        let text: Vec<char> = value["text"].as_str().unwrap().chars().collect();
        let parts: Vec<String> = value["blocks"]
            .as_array()
            .unwrap()
            .iter()
            .map(|block| {
                let edge = |name: &str| block[name].as_u64().unwrap() as usize;
                text[edge("start")..edge("end")].iter().collect()
            })
            .collect();
        assert_eq!(
            parts,
            [
                "p1\n",
                "[Page 2 could not be read.]\n",
                "p3\n",
                "[Page 4 could not be read.]\n"
            ]
        );
    }
}
