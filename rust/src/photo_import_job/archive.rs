//! Two passes over an opaque ZIP. Member names never reach the filesystem.
use crate::{
    api::ApiError,
    file_copy,
    photo_catalog::FORMATS,
    photo_import_copy::{CHANGED, matches, stamp},
};
use serde::de::{DeserializeSeed, IgnoredAny, MapAccess, SeqAccess, Visitor};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::File,
    io::{Read, Seek, Write},
    os::unix::fs::FileExt,
};
use tokio::sync::{mpsc::Sender, oneshot};
use zip::unstable::read::ZipIterable;

pub(super) struct Batch {
    pub rows: Vec<Value>,
    pub file: Option<File>,
}
pub(super) enum Found {
    /// What the ZIP lists, before its entries. The answer: which of them an earlier copy of the same part brought.
    Listing(String, oneshot::Sender<HashSet<i64>>),
    Entries(Batch),
}
pub(crate) const CORRUPT: &str = "Der Eintrag ist beschädigt oder unvollständig.";
pub(crate) const NESTED: &str = "Verschachtelte ZIP-Datei.";
const UNKNOWN: &str = "Dieses Dateiformat wird nicht unterstützt.";
/// The rows of a delivery that are a photo or video, taken over or not: what was named like one has its kind.
pub(crate) const PHOTO: &str = "(role='media' OR role IS NULL AND mime<>'')";

/// The kind a file's name claims.
fn named(path: &str) -> Option<&'static str> {
    let path = path.to_ascii_lowercase();
    FORMATS
        .iter()
        .find(|(ext, _)| path.ends_with(ext))
        .map(|format| format.1)
}

/// Pictures and videos under a name Lumen does not take, and packed exports: not "other files" beside the photos, but photos that did not come.
fn lost(path: &str) -> Option<&'static str> {
    let path = path.to_ascii_lowercase();
    let ends = |list: &[&str]| list.iter().any(|ext| path.ends_with(ext));
    if ends(&[
        ".3gp", ".3g2", ".mpg", ".mpeg", ".mts", ".m2ts", ".wmv", ".flv",
    ]) {
        Some("video/x-unsupported")
    } else if ends(&[".jfif", ".jpe"]) {
        Some("image/x-unsupported")
    } else {
        ends(&[".tgz", ".tar.gz"]).then_some("application/gzip")
    }
}

/// The kind a picture says it is in its own first bytes, where only one format starts like that.
fn sniffed(head: &[u8]) -> Option<&'static str> {
    if head.get(4..8) == Some(b"ftyp") {
        return Some(match head.get(8..12)? {
            b"heic" | b"heix" | b"heim" | b"heis" => "image/heic",
            b"mif1" | b"msf1" => "image/heif",
            b"avif" | b"avis" => "image/avif",
            b"crx " => "image/x-canon-cr3",
            b"qt  " => "video/quicktime",
            _ => "video/mp4",
        });
    }
    [
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/jxl",
        "video/webm",
        "video/x-msvideo",
    ]
    .into_iter()
    .find(|mime| matches(mime, head))
}

/// What is read of a note or an album's file. Everything else is passed over without being held: such a file may be
/// as large as the storage allows.
#[derive(Clone, Copy)]
struct Kept(u8);
impl<'de> DeserializeSeed<'de> for Kept {
    type Value = Value;
    fn deserialize<D: serde::Deserializer<'de>>(self, from: D) -> Result<Value, D::Error> {
        from.deserialize_any(self)
    }
}
impl<'de> Visitor<'de> for Kept {
    type Value = Value;
    fn expecting(&self, out: &mut std::fmt::Formatter) -> std::fmt::Result {
        out.write_str("JSON")
    }
    fn visit_unit<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_bool<E>(self, value: bool) -> Result<Value, E> {
        Ok(value.into())
    }
    fn visit_i64<E>(self, value: i64) -> Result<Value, E> {
        Ok(value.into())
    }
    fn visit_u64<E>(self, value: u64) -> Result<Value, E> {
        Ok(value.into())
    }
    fn visit_f64<E>(self, value: f64) -> Result<Value, E> {
        Ok(value.into())
    }
    fn visit_str<E>(self, value: &str) -> Result<Value, E> {
        Ok(value.into())
    }
    // Of a list only that it is one: no field that is read is in a list.
    fn visit_seq<A: SeqAccess<'de>>(self, mut list: A) -> Result<Value, A::Error> {
        while list.next_element::<IgnoredAny>()?.is_some() {}
        Ok(Value::Array(Vec::new()))
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Value, A::Error> {
        let names: &[&str] = match self.0 {
            0 => &[
                "title",
                "description",
                "photoTakenTime",
                "geoData",
                "geoDataExif",
                "favorited",
                "archived",
                "trashed",
                "people",
                "date",
                "access",
            ],
            1 => &["timestamp", "latitude", "longitude"],
            _ => &[],
        };
        let mut fields = serde_json::Map::new();
        while let Some(name) = map.next_key::<String>()? {
            if names.contains(&name.as_str()) {
                fields.insert(name, map.next_value_seed(Kept(self.0 + 1))?);
            } else {
                map.next_value::<IgnoredAny>()?;
            }
        }
        Ok(Value::Object(fields))
    }
}
fn facts_of(file: &File) -> serde_json::Result<Value> {
    let mut read = serde_json::Deserializer::from_reader(std::io::BufReader::new(file));
    let facts = Kept(0).deserialize(&mut read)?;
    read.end()?;
    Ok(facts)
}
fn unsafe_path(path: &str) -> bool {
    path.contains('\\')
        || path.chars().any(char::is_control)
        || path.as_bytes().get(1) == Some(&b':')
        || path.split('/').any(|s| matches!(s, "" | "." | ".."))
}

fn inspect(
    mut reader: impl Read,
    row: &mut Value,
    remaining: u64,
    tx: &Sender<Found>,
) -> Result<Option<File>, ApiError> {
    let expected = row["size"].as_u64().ok_or(CHANGED)?;
    let mut head = [0; 64];
    let first = expected.min(64) as usize;
    if reader.read_exact(&mut head[..first]).is_err() {
        return Ok(None);
    }
    let head = &head[..first];
    let name = row["path"]
        .as_str()
        .unwrap_or_default()
        .to_ascii_lowercase();
    let named = named(&name);
    // The content decides the kind: exports name pictures after a format they are not in.
    let mime = named.and_then(|m| {
        Some(m)
            .filter(|m| matches(m, head))
            .or_else(|| sniffed(head))
    });
    let media = mime.is_some();
    if head.starts_with(b"\x00\x05\x16\x07") {
        row["mime"] = json!("");
        row["state"] = json!("skipped");
        row["error"] = json!("Begleitdatei von macOS, kein Bild.");
        return Ok(None);
    }
    let note =
        head.iter().find(|c| !c.is_ascii_whitespace()) == Some(&b'{') || name.ends_with(".json");
    if !media && !note {
        if named.is_some() {
            // Only what cannot be read to its end is damaged; a wrong content is not.
            let rest = expected - first as u64;
            if std::io::copy(&mut reader.take(rest + 1), &mut std::io::sink())
                .is_ok_and(|n| n == rest)
            {
                row["error"] = json!("Dateiinhalt passt nicht zum Bildformat.");
            }
        } else {
            row["state"] = json!("skipped");
            row["error"] = json!(if head.starts_with(b"PK\x03\x04") {
                NESTED
            } else {
                UNKNOWN
            });
        }
        return Ok(None);
    }
    // Larger than the whole storage, it never fits: the others go on.
    if expected > remaining {
        row["error"] = json!("Speicherlimit erreicht.");
        return Ok(None);
    }
    let mut file = tempfile::tempfile_in(super::root()?).map_err(crate::file_write::io_error)?;
    file_copy::reserve(&file, expected)?;
    let mut sha = Sha256::new();
    let mut length = 0;
    let mut data = head.chain(reader);
    let mut buf = vec![0; 128 * 1024];
    loop {
        if tx.is_closed() {
            return Err(CHANGED);
        }
        let Ok(n) = data.read(&mut buf) else {
            return Ok(None);
        };
        if n == 0 {
            break;
        }
        length += n as u64;
        if length > expected {
            return Ok(None);
        }
        file_copy::reserve(&file, n as u64)?;
        sha.update(&buf[..n]);
        file.write_all(&buf[..n])
            .map_err(crate::file_write::io_error)?;
    }
    if length != expected {
        return Ok(None);
    }
    file.rewind().map_err(crate::file_write::io_error)?;
    if media {
        row["mime"] = json!(mime);
        row["role"] = json!("media");
        row["sha256"] = json!(hex(sha));
    } else {
        let Ok(mut facts) = facts_of(&file) else {
            row["state"] = json!("skipped");
            row["error"] = json!(UNKNOWN);
            return Ok(None);
        };
        let role = if facts.get("photoTakenTime").is_some()
            || ["favorited", "archived", "trashed", "geoData", "geoDataExif"]
                .iter()
                .any(|k| facts.get(*k).is_some())
        {
            "note"
        } else if facts["title"].is_string()
            && facts["date"].is_object()
            && facts.get("access").is_some()
        {
            "album"
        } else {
            row["state"] = json!("skipped");
            row["error"] = json!(UNKNOWN);
            return Ok(None);
        };
        if let Some(fields) = facts.as_object_mut() {
            fields.retain(|k, _| {
                matches!(
                    k.as_str(),
                    "title"
                        | "description"
                        | "photoTakenTime"
                        | "geoData"
                        | "geoDataExif"
                        | "favorited"
                        | "archived"
                        | "trashed"
                        | "people"
                )
            });
            // That there were names is reported; the names are not kept.
            if let Some(people) = fields.get_mut("people") {
                *people = json!([]);
            }
        }
        if facts.to_string().contains("\\u0000") {
            return Ok(None);
        }
        row["role"] = json!(role);
        row["facts"] = facts;
        row["mime"] = json!("application/json");
    }
    row["state"] = json!("pending");
    row["error"] = json!("");
    Ok(media.then_some(file))
}

/// Which of the damaged files `(size, sha256)` this whole ZIP begins with: the same download, then cut off. Only a
/// cut behind the first entry proves it, for every ZIP starts alike.
pub(super) fn begins(
    file: &File,
    first: u64,
    mut damaged: Vec<(i64, String)>,
    tx: &Sender<Found>,
) -> Result<Vec<String>, ApiError> {
    damaged.sort_unstable();
    let (mut sha, mut at, mut found) = (Sha256::new(), 0, Vec::new());
    let mut buf = vec![0; 128 * 1024];
    let length = file.metadata().map_err(crate::file_write::io_error)?.len();
    for (size, expected) in damaged {
        let size = size.max(0) as u64;
        if size < first || size > length {
            continue;
        }
        while at < size {
            if tx.is_closed() {
                return Err(CHANGED);
            }
            let n = (size - at).min(buf.len() as u64) as usize;
            file.read_exact_at(&mut buf[..n], at)
                .map_err(crate::file_write::io_error)?;
            sha.update(&buf[..n]);
            at += n as u64;
        }
        if hex(sha.clone()) == expected {
            found.push(expected);
        }
    }
    Ok(found)
}

fn hex(sha: Sha256) -> String {
    sha.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

// Validate offsets before accepting any member, including aliases among repeated names. The answer is what the
// directory lists.
fn layout(zip: &mut ZipIterable<File>, file: &File, tx: &Sender<Found>) -> Option<(String, u64)> {
    let files = zip.files().ok()?;
    let mut ranges = Vec::new();
    let mut listing = Sha256::new();
    let mut end = u64::MAX;
    for entry in files {
        let e = entry.ok()?;
        if tx.is_closed() {
            return None;
        }
        listing.update(e.name_raw());
        listing.update([0]);
        listing.update(e.size().to_le_bytes());
        listing.update(e.crc32().to_le_bytes());
        let start = e.header_start();
        end = end.min(e.central_header_start());
        let mut lengths = [0; 4];
        file.read_exact_at(&mut lengths, start.saturating_add(26))
            .ok()?;
        let header = 30
            + u64::from(u16::from_le_bytes([lengths[0], lengths[1]]))
            + u64::from(u16::from_le_bytes([lengths[2], lengths[3]]));
        let next = start
            .checked_add(header)
            .and_then(|v| v.checked_add(e.compressed_size()))?;
        ranges.push((start, next));
    }
    ranges.sort_unstable();
    let apart = ranges.windows(2).all(|w| w[0].1 <= w[1].0);
    (apart && ranges.last().is_none_or(|r| r.1 <= end))
        .then(|| (hex(listing), ranges.first().map_or(0, |r| r.1)))
}

/// `None`: not readable. Otherwise what a ZIP lists and where its first entry ends; empty and 0 for a loose file.
pub(super) fn read(
    file: File,
    expected: Value,
    name: &str,
    after: i64,
    remaining: u64,
    tx: Sender<Found>,
) -> Result<Option<(String, u64)>, ApiError> {
    if stamp(&file)? != expected {
        return Err(CHANGED);
    }
    let Ok(zip) = ZipIterable::try_new(
        file.try_clone().map_err(crate::file_write::io_error)?,
        Default::default(),
    ) else {
        // Loose files use exactly the same inspection and accounting as ZIP members.
        let mut prefix = [0; 4];
        if file.read_exact_at(&mut prefix, 0).is_ok() && prefix.starts_with(b"PK")
            || name.to_ascii_lowercase().ends_with(".zip")
        {
            return Ok(None);
        }
        if after < 0 {
            let mut file = file;
            file.rewind().map_err(crate::file_write::io_error)?;
            let mut row = json!({"ordinal":0,"path":name,"size":expected[2],"mime":named(name).or_else(|| lost(name)).unwrap_or_default(),"state":"failed","error":CORRUPT});
            let original = inspect(&file, &mut row, remaining, &tx)?;
            if stamp(&file)? != expected {
                return Err(CHANGED);
            }
            tx.blocking_send(Found::Entries(Batch {
                rows: vec![row],
                file: original,
            }))
            .map_err(|_| CHANGED)?;
        }
        return Ok(Some((String::new(), 0)));
    };
    let mut zip = zip.enforce_header_consistency(true);
    let Some((listing, first)) = layout(&mut zip, &file, &tx) else {
        return Ok(None);
    };
    let (answer, arrived) = oneshot::channel();
    tx.blocking_send(Found::Listing(listing.clone(), answer))
        .map_err(|_| CHANGED)?;
    let arrived = arrived.blocking_recv().map_err(|_| CHANGED)?;
    let Ok(files) = zip.files() else {
        return Ok(None);
    };
    let mut rows = Vec::new();
    let mut ordinal = -1;
    while let Some(entry) = files.next() {
        let Ok(e) = entry else { return Ok(None) };
        ordinal += 1;
        if tx.is_closed() {
            return Err(CHANGED);
        }
        if ordinal <= after || arrived.contains(&ordinal) || e.is_dir() {
            continue;
        }
        let path = e.name().ok().map(|v| v.into_owned()).unwrap_or_default();
        let reason = if unsafe_path(&path) || e.is_symlink() {
            "Unsicherer Pfad oder Verknüpfung."
        } else if e.encrypted() {
            "Verschlüsselter Eintrag."
        } else {
            ""
        };
        let mut row = json!({"ordinal":ordinal,"path":path.replace('\0',"�"),"size":i64::try_from(e.size()).unwrap_or(0),"mime":named(&path).or_else(|| lost(&path)).unwrap_or_default(),"state":"failed","error":CORRUPT});
        let mut original = None;
        if !reason.is_empty() {
            row["state"] = json!("skipped");
            row["error"] = json!(reason);
        } else if let Ok(reader) = e.with_reader(files.reader_mut(), Default::default()) {
            original = inspect(reader, &mut row, remaining, &tx)?;
        }
        rows.push(row);
        if original.is_some() || rows.len() >= 256 {
            tx.blocking_send(Found::Entries(Batch {
                rows: std::mem::take(&mut rows),
                file: original,
            }))
            .map_err(|_| CHANGED)?;
        }
    }
    if !rows.is_empty() {
        tx.blocking_send(Found::Entries(Batch { rows, file: None }))
            .map_err(|_| CHANGED)?;
    }
    if stamp(&file)? != expected {
        return Err(CHANGED);
    }
    Ok(Some((listing, first)))
}
