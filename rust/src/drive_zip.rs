//! A folder or a selection of Drive as one ZIP, written while it is sent: nothing is collected on the server and no
//! size is too large. Every file is read exactly like its single download, so the same rights apply to it.
use std::{
    collections::{HashMap, HashSet},
    io::Write,
    sync::{Arc, Mutex},
};

use axum::{
    body::{Body, Bytes},
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use percent_encoding::utf8_percent_encode;
use sqlx::Row;
use tokio::sync::mpsc;
use tokio_stream::{StreamExt, wrappers::ReceiverStream};
use uuid::Uuid;
use zip::{CompressionMethod, DateTime, ZipWriter, write::SimpleFileOptions};

use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    file_content,
    file_storage::DAMAGED,
};

/// A path inside the archive: a folder without `file`, otherwise the file of that id.
struct Entry {
    path: String,
    file: Option<Uuid>,
    size: u64,
    changed: DateTime,
}

pub(crate) async fn download(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let Query(params) =
        Query::<Vec<(String, String)>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let (mut folder, mut files) = (None, Vec::new());
    for (key, value) in params {
        let id = Uuid::parse_str(&value).map_err(|_| invalid())?;
        match key.as_str() {
            "folder" if folder.is_none() => folder = Some(id),
            "file" => files.push(id),
            _ => return Err(invalid()),
        }
    }
    files.sort_unstable();
    files.dedup();
    // Either one folder or some files.
    if folder.is_some() != files.is_empty() {
        return Err(invalid());
    }
    let (title, entries) = plan(&database, &headers, folder, files).await?;
    // Opened before the answer starts: what fails here is still told in words.
    let first = match entries.iter().find_map(|entry| entry.file) {
        Some(id) => Some(file_content::whole(database.clone(), headers.clone(), id).await?),
        None => None,
    };
    let (send, receive) = mpsc::channel::<Result<Bytes, std::io::Error>>(1);
    tokio::spawn(async move {
        if write(&send, database, headers, entries, first)
            .await
            .is_none()
        {
            // Waits for room, so the break is never lost: a short archive must not end like a whole one.
            let _ = send
                .send(Err(std::io::Error::other("Dateiübertragung beendet.")))
                .await;
        }
    });
    Response::builder()
        .header("content-type", "application/zip")
        .header("content-security-policy", "default-src 'none'; sandbox")
        .header(
            "content-disposition",
            format!(
                "attachment; filename*=UTF-8''{}",
                utf8_percent_encode(&format!("{title}.zip"), file_content::QUOTE)
            ),
        )
        .body(Body::from_stream(ReceiverStream::new(receive)))
        .map_err(|_| DAMAGED)
}

/// What Drive shows below the folder, or the chosen files side by side: each of those as its single download has it,
/// also one that got a new version or went to the trash meanwhile.
async fn plan(
    database: &Database,
    headers: &HeaderMap,
    folder: Option<Uuid>,
    files: Vec<Uuid>,
) -> Result<(String, Vec<Entry>), ApiError> {
    let mut request = database
        .begin(headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let hide_photos = request.session.device.phone_like()
        && !request.session.capabilities.iter().any(|c| c == "photos");
    let mut root = None;
    let mut folders: HashMap<Uuid, Vec<(Uuid, String)>> = HashMap::new();
    let mut ids = Vec::new();
    if let Some(folder) = folder {
        let rows = sqlx::query(
            "WITH RECURSIVE tree(id,parent_id,name) AS (
               SELECT id,NULL::uuid,name FROM file_folders WHERE id=$1 AND NOT trashed
                 AND ($2 AND id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE
               UNION SELECT d.id,d.parent_id,d.name FROM file_folders d JOIN tree t ON d.parent_id=t.id
                 WHERE NOT d.trashed AND ($2 AND d.id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
             SELECT id,parent_id,name FROM tree ORDER BY name,id",
        )
        .bind(folder)
        .bind(hide_photos)
        .fetch_all(request.connection())
        .await?;
        for row in rows {
            let (id, name): (Uuid, String) = (row.try_get("id")?, row.try_get("name")?);
            ids.push(id);
            match row.try_get::<Option<Uuid>, _>("parent_id")? {
                Some(parent) => folders.entry(parent).or_default().push((id, name)),
                None => root = Some(safe(&name)),
            }
        }
        if root.is_none() {
            return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
        }
    }
    let rows = sqlx::query(
        "SELECT id,folder_id,name,size,to_char(updated AT TIME ZONE 'UTC','YYYYMMDDHH24MISS')::bigint AS changed
           FROM files WHERE purpose='user' AND (current AND NOT trashed AND folder_id=ANY($1) OR id=ANY($2))
             AND ($3 AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE ORDER BY name,id",
    )
    .bind(&ids)
    .bind(&files)
    .bind(hide_photos)
    .fetch_all(request.connection())
    .await?;
    request.commit().await?;
    if folder.is_none() && rows.len() != files.len() {
        return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."));
    }
    // Until the tree is walked, `path` holds only the file's own name.
    let mut found: HashMap<Option<Uuid>, Vec<Entry>> = HashMap::new();
    for row in rows {
        let t: i64 = row.try_get("changed")?;
        let changed = DateTime::from_date_and_time(
            (t / 10_000_000_000) as u16,
            (t / 100_000_000 % 100) as u8,
            (t / 1_000_000 % 100) as u8,
            (t / 10_000 % 100) as u8,
            (t / 100 % 100) as u8,
            (t % 100) as u8,
        )
        .unwrap_or_default();
        let parent = match folder {
            Some(_) => row.try_get("folder_id")?,
            None => None,
        };
        found.entry(parent).or_default().push(Entry {
            path: row.try_get("name")?,
            file: Some(row.try_get("id")?),
            size: row
                .try_get::<i64, _>("size")?
                .try_into()
                .map_err(|_| DAMAGED)?,
            changed,
        });
    }
    let title = root.clone().unwrap_or_else(|| "Lumen Drive".into());
    let mut entries = Vec::new();
    let mut queue = vec![(folder, root.map(|name| name + "/").unwrap_or_default())];
    while let Some((id, path)) = queue.pop() {
        let mut taken = HashSet::new();
        if !path.is_empty() {
            entries.push(Entry {
                path: path.clone(),
                file: None,
                size: 0,
                changed: DateTime::default(),
            });
        }
        // Folders first: of two equal names the folder keeps it.
        for (sub, name) in id.and_then(|id| folders.remove(&id)).unwrap_or_default() {
            let name = free(&mut taken, safe(&name), false);
            queue.push((Some(sub), format!("{path}{name}/")));
        }
        for mut entry in found.remove(&id).unwrap_or_default() {
            entry.path = format!("{path}{}", free(&mut taken, safe(&entry.path), true));
            entries.push(entry);
        }
    }
    Ok((title, entries))
}

/// A name that unpacks on Windows, macOS and Linux and never leaves its folder.
fn safe(name: &str) -> String {
    let name: String = name
        .chars()
        .map(|c| match c {
            '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|' => '_',
            c if c.is_control() => '_',
            c => c,
        })
        .collect();
    let kept = name.trim_end_matches(['.', ' ']);
    // Windows keeps these names for its devices, whatever follows the first dot.
    let stem = kept
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    let device = matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || stem
            .strip_prefix("COM")
            .or_else(|| stem.strip_prefix("LPT"))
            .is_some_and(|n| matches!(n, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9"));
    match kept {
        "" => "_".into(),
        kept if device => format!("_{kept}"),
        kept => kept.into(),
    }
}

/// Numbers a name the folder already holds. Windows and macOS do not tell upper from lower case.
fn free(taken: &mut HashSet<String>, name: String, file: bool) -> String {
    let (stem, suffix) = match name.rfind('.') {
        Some(dot) if file && dot > 0 => name.split_at(dot),
        _ => (name.as_str(), ""),
    };
    let mut candidate = name.clone();
    let mut number = 1;
    while !taken.insert(candidate.to_lowercase()) {
        number += 1;
        candidate = format!("{stem} ({number}){suffix}");
    }
    candidate
}

/// The archive's bytes between the ZIP writer and the answer.
#[derive(Clone, Default)]
struct Written(Arc<Mutex<Vec<u8>>>);

impl Write for Written {
    fn write(&mut self, data: &[u8]) -> std::io::Result<usize> {
        self.0
            .lock()
            .map_err(|_| std::io::ErrorKind::Other)?
            .extend_from_slice(data);
        Ok(data.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl Written {
    async fn pass_on(&self, send: &mpsc::Sender<Result<Bytes, std::io::Error>>) -> Option<()> {
        let data = std::mem::take(&mut *self.0.lock().ok()?);
        if data.is_empty() {
            return Some(());
        }
        send.send(Ok(Bytes::from(data))).await.ok()
    }
}

/// `None` when a file could not be read to its end or the person stopped the download.
async fn write(
    send: &mpsc::Sender<Result<Bytes, std::io::Error>>,
    database: Database,
    headers: HeaderMap,
    entries: Vec<Entry>,
    mut first: Option<Response>,
) -> Option<()> {
    let written = Written::default();
    let mut zip = ZipWriter::new_stream(written.clone());
    // Once the archive can pass 4 GiB every file is written as ZIP64, also the small ones: otherwise Info-ZIP's
    // unzip reads a short data descriptor as a long one and refuses the archive as a "possible zip bomb".
    let room: u64 = entries
        .iter()
        .map(|entry| entry.size + 2 * entry.path.len() as u64 + 128)
        .sum();
    let large = room >= u64::from(u32::MAX);
    for entry in entries {
        // Stored: photos, videos and office files are compressed already, and nothing costs less to unpack.
        let options = SimpleFileOptions::default()
            .compression_method(CompressionMethod::Stored)
            .last_modified_time(entry.changed);
        let Some(id) = entry.file else {
            zip.add_directory(entry.path, options).ok()?;
            continue;
        };
        let response = match first.take() {
            Some(response) => response,
            None => file_content::whole(database.clone(), headers.clone(), id)
                .await
                .ok()?,
        };
        let size: u64 = response
            .headers()
            .get("content-length")?
            .to_str()
            .ok()?
            .parse()
            .ok()?;
        zip.start_file(entry.path, options.large_file(large)).ok()?;
        let mut body = response.into_body().into_data_stream();
        let mut read = 0;
        while let Some(chunk) = body.next().await {
            let chunk = chunk.ok()?;
            read += chunk.len() as u64;
            zip.write_all(&chunk).ok()?;
            written.pass_on(send).await?;
        }
        if read != size {
            return None;
        }
    }
    zip.finish().ok()?;
    written.pass_on(send).await
}
