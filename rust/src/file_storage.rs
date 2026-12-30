//! Reads the existing storage catalogue and LUMOBJ01 format without rewriting objects.
use std::{env, io::Read, os::fd::OwnedFd, path::PathBuf, sync::OnceLock, time::Duration};

use axum::http::StatusCode;
use base64::Engine;
use object_store::{
    ClientOptions, GetOptions, GetRange, ObjectStore, ObjectStoreExt, RetryConfig,
    aws::AmazonS3Builder,
};
use ring::aead;
use rustix::fs::{Mode, OFlags, open, openat};
use serde_json::Value;
use sha2::{Digest, Sha256};
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_stream::StreamExt;

use crate::api::ApiError;

use crate::object_format::{self, CHUNK, HEADER, TAG};
pub const DAMAGED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Speicherobjekt beschädigt oder Schlüssel nicht verfügbar.",
);
pub(crate) const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Speicherziel nicht erreichbar oder nicht beschreibbar. Verbindung und Berechtigungen prüfen.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Datei nicht erreichbar.");

/// `storage_targets.budget_bytes` of a destination without a budget (migration 509): 8388607 GiB, the largest the
/// form of the earlier version takes. Whoever has no budget adds nothing up.
pub(crate) const NO_BUDGET: i64 = 8_388_607 << 30;

/// What stays free on a disk of `total` bytes, for everything that writes: a tenth, at least 2 GiB and at most
/// 10 GiB. What the administration set holds instead: bytes and percent, the larger of the two. 10 GiB with 10 percent
/// is what every storage destination (migration 061) and deployment starts with and is no setting; a fixed 10 GiB is
/// `10 GiB, 0`, a fixed share of ten percent `0, 10`.
pub(crate) fn free_floor(total: u64, bytes: u64, percent: u64) -> u64 {
    const GIB: u64 = 1 << 30;
    if (bytes, percent) == (10 * GIB, 10) {
        (total / 10).clamp(2 * GIB, 10 * GIB)
    } else {
        bytes.max(total.saturating_mul(percent) / 100)
    }
}

#[cfg(test)]
mod floor_tests {
    #[test]
    fn without_a_setting_a_disk_keeps_a_tenth_free_between_2_and_10_gib() {
        const GIB: u64 = 1 << 30;
        let floor = super::free_floor;
        // 10 GiB with 10 percent is what every storage destination and the deployment start with.
        for (total, kept) in [
            (20_000_000_000, 2 * GIB),
            (50 * GIB, 5 * GIB),
            (4_000_000_000_000, 10 * GIB),
        ] {
            assert_eq!(floor(total, 10 * GIB, 10), kept, "{total}");
        }
        // What the administration set holds, the larger of the two.
        assert_eq!(floor(20_000_000_000, 4 * GIB, 0), 4 * GIB);
        assert_eq!(floor(20_000_000_000, 10 * GIB, 0), 10 * GIB);
        assert_eq!(floor(4_000_000_000_000, 4 * GIB, 10), 400_000_000_000);
        assert_eq!(floor(4_000_000_000_000, 10 * GIB, 5), 200_000_000_000);
        assert_eq!(floor(20_000_000_000, 0, 0), 0);
    }
}

#[derive(Debug)]
pub(crate) struct Connector(pub(crate) reqwest::Client);
impl object_store::client::HttpConnector for Connector {
    fn connect(&self, _: &ClientOptions) -> object_store::Result<object_store::client::HttpClient> {
        Ok(object_store::client::HttpClient::new(self.0.clone()))
    }
}
pub(crate) fn connector() -> Result<Connector, ApiError> {
    crate::held::network();
    static CLIENT: OnceLock<reqwest::Client> = OnceLock::new();
    if CLIENT.get().is_none() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        // One bounded pool; never follow a redirect outside the deployment's S3 allowlist.
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(30))
            .pool_max_idle_per_host(8)
            .no_gzip()
            .no_brotli()
            .no_deflate()
            .no_zstd()
            .build()
            .map_err(|_| UNAVAILABLE)?;
        let _ = CLIENT.set(client);
    }
    Ok(Connector(CLIENT.get().ok_or(UNAVAILABLE)?.clone()))
}

#[derive(Clone)]
pub struct Location {
    pub target: String,
    pub kind: String,
    pub checked: bool,
    pub config: Option<String>,
    pub key: String,
    pub header: Option<Vec<u8>>,
}

fn field<'a>(value: &'a Value, key: &str) -> Result<&'a str, ApiError> {
    value[key].as_str().ok_or(UNAVAILABLE)
}

fn secret() -> Result<String, ApiError> {
    let value = env::var("LUMEN_SECRET_KEY").map_err(|_| DAMAGED)?;
    if value.chars().count() < 32 {
        return Err(DAMAGED);
    }
    Ok(value)
}

pub(crate) fn object_cipher(header: &[u8], context: &[u8]) -> Result<aead::LessSafeKey, ApiError> {
    object_format::cipher(header, context, secret()?.as_bytes()).ok_or(DAMAGED)
}

pub(crate) fn config(cipher: Option<&str>) -> Result<Value, ApiError> {
    let Some(cipher) = cipher.filter(|s| !s.is_empty()) else {
        return Ok(serde_json::json!({}));
    };
    // A server restore marks a destination whose objects it brought back (`updater/`): they lie in the server data.
    let (cipher, held) = match cipher.strip_prefix(HELD) {
        Some(cipher) => (cipher, true),
        None => (cipher, false),
    };
    let plain = decrypt_secret(cipher)?;
    let mut value: Value = serde_json::from_slice(&plain).map_err(|_| UNAVAILABLE)?;
    if held {
        value["held"] = Value::Bool(true);
    }
    Ok(value)
}

const HELD: &str = "held:";

/// Whether the objects of a destination are read from and written to S3.
pub(crate) fn in_s3(kind: &str, config: &Value) -> bool {
    kind == "s3" && config["held"] != true
}

pub(crate) fn decrypt_secret(cipher: &str) -> Result<zeroize::Zeroizing<Vec<u8>>, ApiError> {
    let key =
        base64::engine::general_purpose::URL_SAFE.encode(Sha256::digest(secret()?.as_bytes()));
    let plain = fernet::Fernet::new(&key)
        .ok_or(UNAVAILABLE)?
        .decrypt(cipher)
        .map_err(|_| UNAVAILABLE)?;
    Ok(zeroize::Zeroizing::new(plain))
}

pub fn encrypt_config(raw: &[u8]) -> Result<String, ApiError> {
    let key =
        base64::engine::general_purpose::URL_SAFE.encode(Sha256::digest(secret()?.as_bytes()));
    Ok(fernet::Fernet::new(&key).ok_or(UNAVAILABLE)?.encrypt(raw))
}

fn open_dir(path: impl rustix::path::Arg) -> Result<OwnedFd, ApiError> {
    open(
        path,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| UNAVAILABLE)
}

pub(crate) fn local_target(
    location: &Location,
    config: &Value,
    dedicated: bool,
    create: bool,
) -> Result<(OwnedFd, String), ApiError> {
    let data = PathBuf::from(env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()));
    let hashed = || -> String {
        Sha256::digest(location.key.as_bytes())
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect()
    };
    let (directory, name) = if config["held"] == true {
        // Brought back by a restore: `held/<destination>/<hash of the key>`, whatever the kind of the destination.
        // What separate storage is for, the administration asks for again (`storage_admin`).
        if location.target.is_empty()
            || location.target.contains('/')
            || location.target.contains("..")
        {
            return Err(UNAVAILABLE);
        }
        let folder = data.join("held").join(&location.target);
        if create {
            use std::os::unix::fs::DirBuilderExt;
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(&folder)
                .map_err(|_| UNAVAILABLE)?;
        }
        (open_dir(folder)?, hashed())
    } else if location.kind == "local" {
        if dedicated {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte zuerst zusätzlichen geprüften Speicher einrichten.",
            ));
        }
        if create {
            use std::os::unix::fs::DirBuilderExt;
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(data.join("files"))
                .map_err(|_| UNAVAILABLE)?;
        }
        (open_dir(data.join("files"))?, location.key.clone())
    } else if location.kind == "filesystem" {
        let roots: Value =
            serde_json::from_str(&env::var("LUMEN_STORAGE_ROOTS").unwrap_or_else(|_| "{}".into()))
                .map_err(|_| UNAVAILABLE)?;
        let root = &roots[field(config, "root")?];
        let marker = root["marker"]
            .as_str()
            .filter(|v| !v.is_empty())
            .ok_or(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Speicherfreigabe fehlt.",
            ))?;
        let directory = open_dir(field(root, "path")?)?;
        let marker_fd = openat(
            &directory,
            ".lumen-storage",
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|_| UNAVAILABLE)?;
        let marker_file = std::fs::File::from(marker_fd);
        let mut text = String::new();
        if !marker_file.metadata().map_err(|_| UNAVAILABLE)?.is_file() {
            return Err(UNAVAILABLE);
        }
        marker_file
            .take(257)
            .read_to_string(&mut text)
            .map_err(|_| UNAVAILABLE)?;
        if text.trim() != marker {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Speicherkennung fehlt oder stimmt nicht. Kein lokaler Ersatzspeicher wird verwendet.",
            ));
        }
        if create {
            if location.target.is_empty()
                || location.target.contains('/')
                || location.target.contains("..")
            {
                return Err(UNAVAILABLE);
            }
            if let Err(error) = rustix::fs::mkdirat(
                &directory,
                location.target.as_str(),
                Mode::from_raw_mode(0o700),
            ) && error != rustix::io::Errno::EXIST
            {
                return Err(UNAVAILABLE);
            }
        }
        let child = openat(
            &directory,
            location.target.as_str(),
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|_| UNAVAILABLE)?;
        if dedicated {
            if create {
                use std::os::unix::fs::DirBuilderExt;
                // Match the existing storage policy before comparing the two devices.
                std::fs::DirBuilder::new()
                    .recursive(true)
                    .mode(0o700)
                    .create(&data)
                    .map_err(|_| UNAVAILABLE)?;
            }
            let local = open_dir(&data)?;
            if rustix::fs::fstat(&local).map_err(|_| UNAVAILABLE)?.st_dev
                == rustix::fs::fstat(&child).map_err(|_| UNAVAILABLE)?.st_dev
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Dieses Verzeichnis liegt auf der System-Datenpartition. Bitte ein separates Volume oder Netzwerkziel wählen.",
                ));
            }
        }
        (child, hashed())
    } else {
        return Err(UNAVAILABLE);
    };
    Ok((directory, name))
}

fn local_file(location: &Location, config: &Value) -> Result<std::fs::File, ApiError> {
    let (directory, name) = local_target(location, config, false, false)?;
    // Walk relative components by descriptor; neither a symlink nor an absolute key escapes the root.
    let mut directory = directory;
    let parts: Vec<_> = name.split('/').collect();
    for part in &parts[..parts.len() - 1] {
        directory = openat(
            &directory,
            *part,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|_| MISSING)?;
    }
    let fd = openat(
        &directory,
        parts[parts.len() - 1],
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|e| {
        if matches!(e, rustix::io::Errno::NOENT | rustix::io::Errno::LOOP) {
            MISSING
        } else {
            UNAVAILABLE
        }
    })?;
    let file = std::fs::File::from(fd);
    if !file.metadata().map_err(|_| UNAVAILABLE)?.is_file() {
        return Err(MISSING);
    }
    Ok(file)
}

pub(crate) fn s3_target(
    location: &Location,
    config: &Value,
) -> Result<(object_store::aws::AmazonS3, object_store::path::Path), ApiError> {
    let endpoint = field(config, "endpoint")?;
    if !env::var("LUMEN_STORAGE_S3_ORIGINS")
        .unwrap_or_default()
        .split(',')
        .any(|s| !s.trim().is_empty() && s.trim().trim_end_matches('/') == endpoint)
    {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "S3-Adresse ist nicht mehr freigegeben.",
        ));
    }
    s3_object(
        config,
        &[
            config["prefix"].as_str().unwrap_or(""),
            "lumen",
            &location.target,
            &location.key,
        ],
    )
}

// The caller authorises the endpoint. Drive still requires its deployment
// allowlist. A backup checks only a new random object below its own prefix.
pub(crate) fn s3_object(
    config: &Value,
    components: &[&str],
) -> Result<(object_store::aws::AmazonS3, object_store::path::Path), ApiError> {
    let endpoint = field(config, "endpoint")?;
    let store = AmazonS3Builder::new()
        .with_endpoint(endpoint)
        .with_region(field(config, "region")?)
        .with_bucket_name(field(config, "bucket")?)
        .with_access_key_id(field(config, "access_key")?)
        .with_secret_access_key(field(config, "secret_key")?)
        .with_virtual_hosted_style_request(false)
        .with_http_connector(connector()?)
        .with_client_options(
            ClientOptions::new()
                .with_allow_http(endpoint.starts_with("http://"))
                .with_connect_timeout(Duration::from_secs(5))
                .with_timeout(Duration::from_secs(30))
                .with_pool_max_idle_per_host(8),
        )
        .with_retry(RetryConfig {
            max_retries: 2,
            retry_timeout: Duration::from_secs(30),
            ..Default::default()
        })
        .build()
        .map_err(|_| UNAVAILABLE)?;
    let name = components
        .iter()
        .copied()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("/");
    let path = object_store::path::Path::parse(name).map_err(|_| UNAVAILABLE)?;
    Ok((store, path))
}

enum Raw {
    File(tokio::fs::File),
    Memory(Vec<u8>),
    S3 {
        store: object_store::aws::AmazonS3,
        path: object_store::path::Path,
        etag: String,
        size: u64,
        cached: (u64, Vec<u8>),
        window: u64,
    },
}

impl Raw {
    async fn read(&mut self, start: u64, count: usize) -> Result<Vec<u8>, ApiError> {
        match self {
            Self::Memory(data) => Ok(data[start as usize..start as usize + count].to_vec()),
            Self::File(file) => {
                file.seek(std::io::SeekFrom::Start(start))
                    .await
                    .map_err(|_| UNAVAILABLE)?;
                let mut data = vec![0; count];
                file.read_exact(&mut data).await.map_err(|_| DAMAGED)?;
                Ok(data)
            }
            Self::S3 {
                store,
                path,
                etag,
                size,
                cached,
                window,
            } => {
                let mut position = start;
                let mut result = Vec::with_capacity(count);
                while result.len() < count {
                    if position < cached.0 || position >= cached.0 + cached.1.len() as u64 {
                        let sequential =
                            *window != 0 && position == cached.0 + cached.1.len() as u64;
                        *window = if sequential {
                            (*window * 2).min(4 * 1024 * 1024)
                        } else {
                            1024 * 1024
                        };
                        let offset = if sequential {
                            position
                        } else {
                            position / (1024 * 1024) * (1024 * 1024)
                        };
                        let end = (offset + *window).min(*size);
                        if offset >= end {
                            return Err(DAMAGED);
                        }
                        let response = store
                            .get_opts(
                                path,
                                GetOptions {
                                    range: Some(GetRange::Bounded(offset..end)),
                                    if_match: Some(etag.clone()),
                                    ..Default::default()
                                },
                            )
                            .await
                            .map_err(|_| UNAVAILABLE)?;
                        if response.range != (offset..end) {
                            return Err(DAMAGED);
                        }
                        let mut stream = response.into_stream();
                        let mut data = Vec::with_capacity((end - offset) as usize);
                        while let Some(chunk) = stream.next().await {
                            let chunk = chunk.map_err(|_| UNAVAILABLE)?;
                            if data.len() as u64 + chunk.len() as u64 > end - offset {
                                return Err(DAMAGED);
                            }
                            data.extend_from_slice(&chunk);
                        }
                        if data.len() as u64 != end - offset {
                            return Err(DAMAGED);
                        }
                        *cached = (offset, data);
                    }
                    let offset = (position - cached.0) as usize;
                    let length = (count - result.len()).min(cached.1.len() - offset);
                    result.extend_from_slice(&cached.1[offset..offset + length]);
                    position += length as u64;
                }
                Ok(result)
            }
        }
    }
}

struct Encryption {
    key: aead::LessSafeKey,
    header: Vec<u8>,
    context: Vec<u8>,
    cached: Option<(u64, Vec<u8>)>,
}

pub struct Object {
    raw: Raw,
    encryption: Option<Encryption>,
    pub size: u64,
}

impl Object {
    pub fn memory(data: Vec<u8>) -> Self {
        Self {
            size: data.len() as u64,
            raw: Raw::Memory(data),
            encryption: None,
        }
    }
    pub fn snapshot(file: tokio::fs::File, size: u64) -> Self {
        Self {
            size,
            raw: Raw::File(file),
            encryption: None,
        }
    }
    pub async fn open(location: Location) -> Result<Self, ApiError> {
        if location.key.is_empty()
            || location.key.len() > 240
            || location.key.contains("..")
            || location.key.split('/').any(|s| s.is_empty() || s == ".")
            || !location
                .key
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"/_.-".contains(&b))
            || location.target.contains('/')
            || location.target.contains("..")
        {
            return Err(UNAVAILABLE);
        }
        let config = config(location.config.as_deref())?;
        let (raw, length) = if in_s3(&location.kind, &config) {
            let (store, path) = s3_target(&location, &config)?;
            let meta = store.head(&path).await.map_err(|e| {
                if matches!(e, object_store::Error::NotFound { .. }) {
                    MISSING
                } else {
                    UNAVAILABLE
                }
            })?;
            let size = meta.size;
            (
                Raw::S3 {
                    store,
                    path,
                    etag: meta.e_tag.ok_or(UNAVAILABLE)?,
                    size,
                    cached: (0, Vec::new()),
                    window: 0,
                },
                size,
            )
        } else {
            let file = tokio::task::spawn_blocking(move || {
                local_file(&location, &config).map(|file| (file, location))
            })
            .await
            .map_err(|_| UNAVAILABLE)??;
            return Self::from_file(file.0, file.1).await;
        };
        Self::decode(raw, length, &location).await
    }

    async fn from_file(file: std::fs::File, location: Location) -> Result<Self, ApiError> {
        let size = file.metadata().map_err(|_| UNAVAILABLE)?.len();
        Self::decode(Raw::File(tokio::fs::File::from_std(file)), size, &location).await
    }

    async fn decode(raw: Raw, length: u64, location: &Location) -> Result<Self, ApiError> {
        let mut result = Self {
            raw,
            encryption: None,
            size: length,
        };
        if let Some(header) = &location.header {
            let size = object_format::size(header).ok_or(DAMAGED)?;
            if length != object_format::stored(size)
                || result.raw.read(0, HEADER as usize).await? != *header
            {
                return Err(DAMAGED);
            }
            let context = format!("{}/{}", location.target, location.key).into_bytes();
            result.size = size;
            result.encryption = Some(Encryption {
                key: object_cipher(header, &context)?,
                header: header.clone(),
                context,
                cached: None,
            });
            result.record(0).await?;
        }
        Ok(result)
    }

    async fn record(&mut self, index: u64) -> Result<&[u8], ApiError> {
        let encryption = self.encryption.as_mut().ok_or(DAMAGED)?;
        if encryption.cached.as_ref().map(|c| c.0) != Some(index) {
            let count = object_format::length(self.size, index);
            let mut data = self
                .raw
                .read(HEADER + index * (CHUNK + TAG), count + TAG as usize)
                .await?;
            object_format::open(
                &encryption.key,
                &encryption.header,
                &encryption.context,
                index,
                &mut data,
            )
            .ok_or(DAMAGED)?;
            data.truncate(count);
            encryption.cached = Some((index, data));
        }
        Ok(&encryption.cached.as_ref().ok_or(DAMAGED)?.1)
    }

    pub async fn read(&mut self, start: u64, count: usize) -> Result<Vec<u8>, ApiError> {
        let count = count
            .min(128 * 1024)
            .min(self.size.saturating_sub(start) as usize);
        if self.encryption.is_none() {
            return self.raw.read(start, count).await;
        }
        let mut output = Vec::with_capacity(count);
        let mut position = start;
        while output.len() < count {
            let record = self.record(position / CHUNK).await?;
            let offset = (position % CHUNK) as usize;
            let length = (count - output.len()).min(record.len() - offset);
            output.extend_from_slice(&record[offset..offset + length]);
            position += length as u64;
        }
        Ok(output)
    }
}
