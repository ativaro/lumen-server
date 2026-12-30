use std::{os::unix::fs::MetadataExt, str::FromStr, time::Duration};

use axum::http::{Request, StatusCode};
use object_store::{
    ObjectStore, PutMode, PutOptions,
    aws::AwsAuthorizer,
    client::{HttpClient, HttpRequestBody},
    multipart::{MultipartStore, PartId},
};
use rustix::fs::{AtFlags, FallocateFlags, fallocate, linkat};
use serde_json::Value;
use sqlx::{ConnectOptions, Connection, PgConnection, Row};

use tokio_stream::StreamExt;

use super::{CHANGED, Prepared, digest, encode, header, io_error};
use crate::{
    api::ApiError,
    file_storage::{
        Location, NO_BUDGET, Object, UNAVAILABLE, config, connector, local_target, s3_target,
    },
};

const EXISTS: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieses Speicherobjekt existiert bereits mit anderem Inhalt.",
);
const BUDGET: ApiError = ApiError(
    StatusCode::INSUFFICIENT_STORAGE,
    "Das Speicherbudget dieses Speicherziels ist aufgebraucht. Die Serververwaltung kann es unter „Speicherziele“ erhöhen.",
);
const RESERVE: ApiError = ApiError(
    StatusCode::INSUFFICIENT_STORAGE,
    "Auf dem Speicher ist zu wenig Platz frei. Schaffe dort Platz oder bitte die Serververwaltung darum, dann klappt das Speichern wieder.",
);

async fn verify(location: &Location, size: u64, digest: &str) -> Result<(), ApiError> {
    use sha2::{Digest, Sha256};
    let mut object = Object::open(Location {
        target: location.target.clone(),
        key: location.key.clone(),
        kind: location.kind.clone(),
        checked: location.checked,
        config: location.config.clone(),
        header: location.header.clone(),
    })
    .await?;
    if object.size != size {
        return Err(EXISTS);
    }
    let mut hash = Sha256::new();
    let mut offset = 0;
    while offset < size {
        let bytes = object.read(offset, 65536).await?;
        if bytes.is_empty() {
            return Err(EXISTS);
        }
        offset += bytes.len() as u64;
        hash.update(&bytes);
    }
    if hash
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>()
        != digest
    {
        return Err(EXISTS);
    }
    Ok(())
}

/// The header of what is reserved under this key already; only the same content may be written there again.
async fn reserved(
    db: &mut PgConnection,
    target: &str,
    key: &str,
    size: u64,
    sha: &str,
    encrypt: bool,
) -> Result<Option<Option<Vec<u8>>>, ApiError> {
    let Some(item) =
        sqlx::query("SELECT size,sha256,header FROM storage_objects WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(key)
            .fetch_optional(db)
            .await?
    else {
        return Ok(None);
    };
    let header: Option<Vec<u8>> = item.try_get("header")?;
    if item.try_get::<i64, _>("size")? != size as i64
        || item.try_get::<String, _>("sha256")? != sha
        || (encrypt && header.is_none())
    {
        return Err(EXISTS);
    }
    Ok(Some(header))
}

/// Internal storage boundary. Caller holds the authorized publication transaction/GC marker.
/// Never expose `target` or `key` as an unauthenticated write endpoint.
pub async fn put(
    url: &str,
    target: &str,
    key: &str,
    source: std::fs::File,
    encrypt: bool,
) -> Result<(), ApiError> {
    let mut phase = std::time::Instant::now();
    if !valid_key(key) {
        return Err(CHANGED);
    }
    let options = sqlx::postgres::PgConnectOptions::from_str(url)
        .map_err(|_| UNAVAILABLE)?
        .disable_statement_logging()
        .application_name("lumen-rust-storage-writer");
    // A session advisory lock spans the committed reservation. This connection must never be pooled, so as many of
    // them are open at once as there are places (`database_budget`).
    let writer = crate::database_budget::WRITER_PLACES
        .acquire()
        .await
        .map_err(|_| UNAVAILABLE)?;
    let mut db = tokio::time::timeout(Duration::from_secs(3), PgConnection::connect_with(&options))
        .await
        .map_err(|_| UNAVAILABLE)?
        .map_err(|_| UNAVAILABLE)?;
    sqlx::raw_sql("SET statement_timeout='5s'; SET lock_timeout='2s'; SET idle_in_transaction_session_timeout='15s'").execute(&mut db).await?;
    crate::telemetry::photo_phase("storage.connect", &mut phase);
    let row = sqlx::query("SELECT kind,checked_at IS NOT NULL AS checked,config_cipher,encryption_enabled,budget_bytes,reserve_bytes,reserve_percent FROM storage_targets WHERE id=$1")
        .bind(target).fetch_optional(&mut db).await?.ok_or(UNAVAILABLE)?;
    let mut location = Location {
        target: target.into(),
        key: key.into(),
        kind: row.try_get("kind")?,
        checked: row.try_get("checked")?,
        config: row.try_get("config_cipher")?,
        header: None,
    };
    let cfg = config(location.config.as_deref())?;
    if !matches!(location.kind.as_str(), "local" | "filesystem" | "s3") {
        return Err(UNAVAILABLE);
    }
    let dedicated = crate::storage_admin::external_only();
    if dedicated && (!location.checked || location.kind == "local") {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst zusätzlichen geprüften Speicher einrichten.",
        ));
    }
    let local = if !crate::file_storage::in_s3(&location.kind, &cfg) {
        Some(local_target(&location, &cfg, dedicated, true)?)
    } else {
        None
    };
    let resource = match &local {
        Some((dir, _)) => format!(
            "filesystem:{}",
            rustix::fs::fstat(dir).map_err(|_| UNAVAILABLE)?.st_dev
        ),
        None => format!("s3:{target}"),
    };
    let mut source = tokio::fs::File::from_std(source);
    if !source.metadata().await.map_err(io_error)?.is_file() {
        return Err(CHANGED);
    }
    // Reading needs no turn: the source, and what lies there already, take as long as they are large.
    let (size, sha) = digest(&mut source).await?;
    crate::telemetry::photo_phase("storage.digest", &mut phase);
    if let Some(kept) = reserved(&mut db, target, key, size, &sha, encrypt).await? {
        location.header = kept;
        match verify(&location, size, &sha).await {
            Ok(()) => return Ok(()),
            Err(error) if error.0 == StatusCode::NOT_FOUND => (),
            Err(error) => return Err(error),
        }
    }
    // One writer per disk or bucket takes its room. The others wait on their own connection; PostgreSQL grants the lock
    // in the order asked. Closing this connection gives it back.
    sqlx::raw_sql(crate::waiting::wait_for_locks("SET"))
        .execute(&mut db)
        .await?;
    sqlx::query("SELECT pg_advisory_lock(hashtextextended($1,0))")
        .bind(resource)
        .execute(&mut db)
        .await
        .map_err(|error| {
            let waited_out = error
                .as_database_error()
                .is_some_and(|e| e.code().as_deref() == Some("55P03"));
            if waited_out {
                ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Speicher ist beschäftigt. Bitte später erneut versuchen.",
                )
            } else {
                error.into()
            }
        })?;
    sqlx::raw_sql("SET statement_timeout='5s'; SET lock_timeout='2s'")
        .execute(&mut db)
        .await?;
    crate::telemetry::photo_phase("storage.authorize", &mut phase);
    // Asked again in the turn: another writer may have reserved the key meanwhile.
    let item = reserved(&mut db, target, key, size, &sha, encrypt).await?;
    let fresh = item.is_none();
    location.header = match item {
        Some(kept) => kept,
        None if encrypt || row.try_get::<bool, _>("encryption_enabled")? => {
            Some(header(size)?.to_vec())
        }
        None => None,
    };
    let needed = size
        + if location.header.is_some() {
            48 + size.div_ceil(65536).max(1) * 16
        } else {
            0
        };
    let budget: i64 = row.try_get("budget_bytes")?;
    if fresh && budget < NO_BUDGET {
        let used: i64 = sqlx::query_scalar("SELECT coalesce(sum(size+CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0)::bigint FROM storage_objects WHERE target_id=$1")
            .bind(target).fetch_one(&mut db).await?;
        if (used as u64).saturating_add(needed) > budget as u64 {
            return Err(BUDGET);
        }
    }
    if let Some((dir, _)) = &local {
        let stats = rustix::fs::fstatvfs(dir).map_err(|_| UNAVAILABLE)?;
        let reserve = crate::file_storage::free_floor(
            stats.f_blocks * stats.f_frsize,
            row.try_get::<i64, _>("reserve_bytes")? as u64,
            row.try_get::<i32, _>("reserve_percent")? as u64,
        );
        if stats.f_bavail * stats.f_frsize < needed.saturating_add(reserve) {
            return Err(RESERVE);
        }
    }
    if fresh {
        sqlx::query(
            "INSERT INTO storage_objects(target_id,key,size,sha256,header) VALUES($1,$2,$3,$4,$5)",
        )
        .bind(target)
        .bind(key)
        .bind(size as i64)
        .bind(&sha)
        .bind(&location.header)
        .execute(&mut db)
        .await?;
    }
    let context = format!("{target}/{key}");
    // Where the disk gives the file its whole room at once, nobody has to wait while it is written: the next writer and
    // the check of the transfers see the disk as full as it will be. Where it cannot (some network shares), the turn
    // stays until the file is there.
    let local = match local {
        Some((dir, name)) => {
            let path = format!("/proc/self/fd/{}", std::os::fd::AsRawFd::as_raw_fd(&dir));
            let temporary = tempfile::Builder::new()
                .prefix(".upload-")
                .tempfile_in(path)
                .map_err(io_error)?;
            let file = temporary.reopen().map_err(io_error)?;
            let taken = tokio::task::spawn_blocking(move || {
                fallocate(&file, FallocateFlags::empty(), 0, needed).is_ok()
                    && file
                        .metadata()
                        .is_ok_and(|held| held.blocks() >= needed.div_ceil(512))
            })
            .await
            .map_err(|_| UNAVAILABLE)?;
            Some((dir, name, temporary, taken))
        }
        None => None,
    };
    // S3 has no disk of this server's to keep: what is reserved counts against the budget already.
    if local.as_ref().is_none_or(|(.., taken)| *taken) {
        let _ = db.close().await;
        drop(writer);
    }
    crate::telemetry::photo_phase("storage.reserve", &mut phase);
    if let Some((dir, name, temporary, _)) = local {
        let mut output = tokio::fs::File::from_std(temporary.reopen().map_err(io_error)?);
        if let Some(raw) = &location.header {
            encode(&mut source, &mut output, raw, context.as_bytes(), &sha).await?;
        } else {
            tokio::io::copy(&mut source, &mut output)
                .await
                .map_err(io_error)?;
            output.sync_all().await.map_err(io_error)?;
        }
        let basename = temporary.path().file_name().ok_or(UNAVAILABLE)?;
        match linkat(&dir, basename, &dir, name, AtFlags::empty()) {
            Ok(()) => rustix::fs::fsync(&dir).map_err(|_| UNAVAILABLE)?,
            Err(error) if error == rustix::io::Errno::EXIST => (),
            Err(error) => return Err(io_error(error.into())),
        }
    } else {
        let (store, path) = s3_target(&location, &cfg)?;
        let mut prepared =
            Prepared::new(&mut source, location.header.as_deref(), context.as_bytes()).await?;
        let result = s3_create(&store, &path, &cfg, &mut prepared, &sha).await;
        if result.is_err() {
            // Completion can succeed despite a lost reply. Readback decides, never overwrite/replay.
            if verify(&location, size, &sha).await.is_ok() {
                return Ok(());
            }
            result?;
        }
    }
    crate::telemetry::photo_phase("storage.write", &mut phase);
    let result = verify(&location, size, &sha).await;
    crate::telemetry::photo_phase("storage.verify", &mut phase);
    result
}

fn valid_key(key: &str) -> bool {
    uuid::Uuid::parse_str(key).is_ok()
        // backups-admin: restic repository objects of one owner device.
        || crate::backups_admin::object_key(key)
        // vault: explicit verified migration keeps its established `vault-migrate-<uuid>` keys.
        || key
            .strip_prefix("vault-migrate-")
            .and_then(|id| uuid::Uuid::parse_str(id).ok())
            .is_some_and(|id| key == format!("vault-migrate-{id}"))
        // vault2: encrypt-existing keeps its established `encrypted-<uuid>` keys.
        || key
            .strip_prefix("encrypted-")
            .and_then(|id| uuid::Uuid::parse_str(id).ok())
            .is_some_and(|id| key == format!("encrypted-{id}"))
        || ["inbox-attachment-", "inbox-edit-", "inbox-", "vault-"]
            .iter()
            .any(|prefix| {
                key.strip_prefix(prefix).is_some_and(|id| {
                    id.len() == 32
                        && id
                            .bytes()
                            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
                })
            })
}

async fn s3_create(
    store: &object_store::aws::AmazonS3,
    path: &object_store::path::Path,
    cfg: &Value,
    source: &mut Prepared<'_>,
    expected_sha: &str,
) -> Result<(), ApiError> {
    let size = source.size;
    if size <= 8 * 1024 * 1024 {
        let bytes = source.read(0, size as usize).await?;
        if digest(source.source).await?.1 != expected_sha {
            return Err(CHANGED);
        }
        return store
            .put_opts(
                path,
                bytes.into(),
                PutOptions {
                    mode: PutMode::Create,
                    ..Default::default()
                },
            )
            .await
            .map(|_| ())
            .map_err(|error| match error {
                object_store::Error::AlreadyExists { .. }
                | object_store::Error::Precondition { .. } => EXISTS,
                _ => UNAVAILABLE,
            });
    }
    let part_size = (8 * 1024 * 1024u64).max(size.div_ceil(10000));
    // shortcut: bounded part buffer; larger-than-312-GiB uploads need a streaming part transport.
    if part_size > 32 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Datei überschreitet die sichere Multipart-Grenze.",
        ));
    }
    let id = store
        .create_multipart(path)
        .await
        .map_err(|_| UNAVAILABLE)?;
    let result = async {
        let mut parts = Vec::new();
        let mut offset = 0;
        while offset < size {
            let data = source
                .read(offset, (size - offset).min(part_size) as usize)
                .await?;
            offset += data.len() as u64;
            parts.push(
                store
                    .put_part(path, &id, parts.len(), data.into())
                    .await
                    .map_err(|_| UNAVAILABLE)?,
            );
        }
        if digest(source.source).await?.1 != expected_sha {
            return Err(CHANGED);
        }
        complete(store, path, cfg, &id, &parts).await
    }
    .await;
    if result.is_err() {
        let _ = store.abort_multipart(path, &id).await;
    }
    result
}

async fn complete(
    store: &object_store::aws::AmazonS3,
    path: &object_store::path::Path,
    cfg: &Value,
    id: &str,
    parts: &[PartId],
) -> Result<(), ApiError> {
    let mut xml = String::from("<CompleteMultipartUpload>");
    for (i, part) in parts.iter().enumerate() {
        xml.push_str(&format!(
            "<Part><PartNumber>{}</PartNumber><ETag>{}</ETag></Part>",
            i + 1,
            quick_xml::escape::escape(&part.content_id)
        ));
    }
    xml.push_str("</CompleteMultipartUpload>");
    let mut url = reqwest::Url::parse(cfg["endpoint"].as_str().ok_or(UNAVAILABLE)?)
        .map_err(|_| UNAVAILABLE)?;
    {
        let mut segments = url.path_segments_mut().map_err(|_| UNAVAILABLE)?;
        segments
            .pop_if_empty()
            .push(cfg["bucket"].as_str().ok_or(UNAVAILABLE)?);
        for part in path.as_ref().split('/') {
            segments.push(part);
        }
    }
    url.query_pairs_mut().append_pair("uploadId", id);
    let mut request = Request::builder()
        .method("POST")
        .uri(url.as_str())
        .header("if-none-match", "*")
        .header("content-type", "application/xml")
        .body(HttpRequestBody::from(xml))
        .map_err(|_| UNAVAILABLE)?;
    let credential = store
        .credentials()
        .get_credential()
        .await
        .map_err(|_| UNAVAILABLE)?;
    AwsAuthorizer::new(
        &credential,
        "s3",
        cfg["region"].as_str().ok_or(UNAVAILABLE)?,
    )
    .try_authorize(&mut request, None)
    .map_err(|_| UNAVAILABLE)?;
    let response = tokio::time::timeout(
        Duration::from_secs(30),
        HttpClient::new(connector()?.0).execute(request),
    )
    .await
    .map_err(|_| UNAVAILABLE)?
    .map_err(|_| UNAVAILABLE)?;
    if response.status() == StatusCode::PRECONDITION_FAILED {
        return Err(EXISTS);
    }
    if response.status() != StatusCode::OK {
        return Err(UNAVAILABLE);
    }
    let mut stream = response.into_body().bytes_stream();
    let mut bytes = Vec::new();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| UNAVAILABLE)?;
        if bytes.len() + chunk.len() > 65536 {
            return Err(UNAVAILABLE);
        }
        bytes.extend_from_slice(&chunk);
    }
    // S3 can return HTTP 200 with an Error body. Require the actual success root and valid XML.
    let mut reader = quick_xml::Reader::from_reader(bytes.as_slice());
    let mut root = false;
    let mut closed = false;
    loop {
        match reader.read_event().map_err(|_| UNAVAILABLE)? {
            quick_xml::events::Event::Start(e) if !root => {
                if e.local_name().as_ref() != b"CompleteMultipartUploadResult" {
                    return Err(UNAVAILABLE);
                }
                root = true;
            }
            quick_xml::events::Event::End(e)
                if e.local_name().as_ref() == b"CompleteMultipartUploadResult" =>
            {
                closed = true
            }
            quick_xml::events::Event::Eof => break,
            _ => (),
        }
    }
    if !root || !closed {
        return Err(UNAVAILABLE);
    }
    Ok(())
}

#[cfg(test)]
mod key_tests {
    use super::valid_key;

    #[test]
    fn accepts_only_immutable_object_keys() {
        assert!(valid_key("72c6193c-a953-4082-b6de-93c6548f8338"));
        assert!(valid_key(
            "inbox-attachment-72c6193ca9534082b6de93c6548f8338"
        ));
        assert!(valid_key("inbox-72c6193ca9534082b6de93c6548f8338"));
        assert!(valid_key("inbox-edit-72c6193ca9534082b6de93c6548f8338"));
        assert!(valid_key("vault-72c6193ca9534082b6de93c6548f8338"));
        assert!(valid_key(
            "vault-migrate-72c6193c-a953-4082-b6de-93c6548f8338"
        ));
        for key in [
            "inbox-attachment-",
            "inbox-attachment-../private",
            "inbox-attachment-72c6193c-a953-4082-b6de-93c6548f8338",
            "inbox-attachment-72C6193CA9534082B6DE93C6548F8338",
            "inbox-../private",
            "inbox-edit-72c6193c-a953-4082-b6de-93c6548f8338",
            "inbox-72c6193ca9534082b6de93c6548f8338/extra",
            "vault-../private",
            "vault-migrate-72C6193C-A953-4082-B6DE-93C6548F8338",
            "vault-migrate-72c6193ca9534082b6de93c6548f8338",
        ] {
            assert!(!valid_key(key), "{key}");
        }
    }
}

#[tokio::test]
async fn a_writer_waits_for_its_place_before_it_takes_a_connection() {
    let places = &crate::database_budget::WRITER_PLACES;
    let held = places
        .acquire_many(places.available_permits() as u32)
        .await
        .unwrap();
    let file = std::fs::File::open("/dev/null").unwrap();
    // Nobody listens there: a writer that went on would be refused at once.
    let key = uuid::Uuid::nil().to_string();
    let writing = put(
        "postgresql://lumen@127.0.0.1:1/lumen",
        "target",
        &key,
        file,
        false,
    );
    let waited = tokio::time::timeout(Duration::from_millis(500), writing).await;
    assert!(
        waited.is_err(),
        "it went for a connection: {:?}",
        waited.ok().map(|r| r.err().map(|e| e.0))
    );
    drop(held);
}
