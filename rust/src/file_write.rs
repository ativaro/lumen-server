//! Bounded LUMOBJ01 encoding. Publication/reservation happens separately, after verification.
use axum::http::StatusCode;
use ring::{
    aead,
    rand::{SecureRandom, SystemRandom},
};
use sha2::{Digest, Sha256};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};

use crate::{
    api::ApiError,
    file_storage::{DAMAGED, object_cipher},
};

const CHUNK: usize = 65536;
const CHANGED: ApiError = ApiError(StatusCode::CONFLICT, "Übertragungsprüfung fehlgeschlagen.");

mod store;
pub use store::put;

pub fn header(size: u64) -> Result<[u8; 48], ApiError> {
    if size > i64::MAX as u64 {
        return Err(CHANGED);
    }
    let mut bytes = [0; 48];
    bytes[..8].copy_from_slice(b"LUMOBJ01");
    bytes[8..16].copy_from_slice(&size.to_be_bytes());
    SystemRandom::new()
        .fill(&mut bytes[16..])
        .map_err(|_| DAMAGED)?;
    Ok(bytes)
}

pub(crate) fn io_error(error: std::io::Error) -> ApiError {
    if matches!(error.raw_os_error(), Some(28 | 122)) {
        ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Der Zielspeicher ist voll. Es wurde keine Datei ersetzt.",
        )
    } else {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Speicherziel nicht erreichbar oder nicht beschreibbar. Verbindung und Berechtigungen prüfen.",
        )
    }
}

pub(crate) async fn digest(source: &mut tokio::fs::File) -> Result<(u64, String), ApiError> {
    source.rewind().await.map_err(io_error)?;
    let mut sha = Sha256::new();
    let mut buffer = vec![0; CHUNK];
    let mut size = 0;
    loop {
        let read = source.read(&mut buffer).await.map_err(io_error)?;
        if read == 0 {
            break;
        }
        sha.update(&buffer[..read]);
        size += read as u64;
        if size > i64::MAX as u64 {
            return Err(CHANGED);
        }
    }
    source.rewind().await.map_err(io_error)?;
    Ok((
        size,
        sha.finalize().iter().map(|b| format!("{b:02x}")).collect(),
    ))
}

struct Prepared<'a> {
    source: &'a mut tokio::fs::File,
    raw: Option<&'a [u8]>,
    context: &'a [u8],
    key: Option<aead::LessSafeKey>,
    plain_size: u64,
    size: u64,
    cached: Option<(u64, Vec<u8>)>,
}

impl<'a> Prepared<'a> {
    async fn new(
        source: &'a mut tokio::fs::File,
        raw: Option<&'a [u8]>,
        context: &'a [u8],
    ) -> Result<Self, ApiError> {
        let plain_size = source.metadata().await.map_err(io_error)?.len();
        if plain_size > i64::MAX as u64 {
            return Err(CHANGED);
        }
        let key = if let Some(raw) = raw {
            let key = object_cipher(raw, context)?;
            if u64::from_be_bytes(raw[8..16].try_into().map_err(|_| DAMAGED)?) != plain_size {
                return Err(CHANGED);
            }
            Some(key)
        } else {
            None
        };
        let size = plain_size
            + if raw.is_some() {
                48 + plain_size.div_ceil(CHUNK as u64).max(1) * 16
            } else {
                0
            };
        Ok(Self {
            source,
            raw,
            context,
            key,
            plain_size,
            size,
            cached: None,
        })
    }

    async fn read(&mut self, start: u64, count: usize) -> Result<Vec<u8>, ApiError> {
        let count = (self.size.saturating_sub(start)).min(count as u64) as usize;
        let mut output = Vec::with_capacity(count);
        let Some(raw) = self.raw else {
            output.resize(count, 0);
            self.source
                .seek(std::io::SeekFrom::Start(start))
                .await
                .map_err(io_error)?;
            self.source
                .read_exact(&mut output)
                .await
                .map_err(|_| CHANGED)?;
            return Ok(output);
        };
        let mut at = start;
        while output.len() < count {
            if at < 48 {
                let take = (count - output.len()).min(48 - at as usize);
                output.extend_from_slice(&raw[at as usize..at as usize + take]);
                at += take as u64;
                continue;
            }
            let index = (at - 48) / (CHUNK as u64 + 16);
            let offset = ((at - 48) % (CHUNK as u64 + 16)) as usize;
            if self.cached.as_ref().map(|(cached, _)| *cached) != Some(index) {
                let length = self
                    .plain_size
                    .saturating_sub(index * CHUNK as u64)
                    .min(CHUNK as u64) as usize;
                let mut record = vec![0; length];
                self.source
                    .seek(std::io::SeekFrom::Start(index * CHUNK as u64))
                    .await
                    .map_err(io_error)?;
                self.source
                    .read_exact(&mut record)
                    .await
                    .map_err(|_| CHANGED)?;
                let mut nonce = [0; 12];
                nonce[4..].copy_from_slice(&index.to_be_bytes());
                let aad = [self.context, raw, &nonce].concat();
                self.key
                    .as_ref()
                    .ok_or(DAMAGED)?
                    .seal_in_place_append_tag(
                        aead::Nonce::assume_unique_for_key(nonce),
                        aead::Aad::from(aad),
                        &mut record,
                    )
                    .map_err(|_| DAMAGED)?;
                self.cached = Some((index, record));
            }
            let record = &self.cached.as_ref().ok_or(DAMAGED)?.1;
            let take = (count - output.len()).min(record.len() - offset);
            output.extend_from_slice(&record[offset..offset + take]);
            at += take as u64;
        }
        Ok(output)
    }
}

/// Writes only into a private temporary file. An error must discard it, never publish it.
/// Reused headers require the same reserved plaintext digest; check before encrypting.
pub async fn encode(
    source: &mut tokio::fs::File,
    output: &mut tokio::fs::File,
    raw: &[u8],
    context: &[u8],
    expected_sha256: &str,
) -> Result<(), ApiError> {
    let (size, sha) = digest(source).await?;
    if sha != expected_sha256 {
        return Err(CHANGED);
    }
    let mut prepared = Prepared::new(source, Some(raw), context).await?;
    output.rewind().await.map_err(io_error)?;
    output.set_len(0).await.map_err(io_error)?;
    let mut offset = 0;
    while offset < prepared.size {
        let bytes = prepared.read(offset, CHUNK).await?;
        offset += bytes.len() as u64;
        output.write_all(&bytes).await.map_err(io_error)?;
    }
    if digest(prepared.source).await? != (size, sha) {
        return Err(CHANGED);
    }
    output.sync_all().await.map_err(io_error)?;
    output.rewind().await.map_err(io_error)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;
    use std::{env, fs};

    #[tokio::test]
    #[ignore = "Python-issued codec vectors required"]
    async fn python_codec_vectors() {
        let fixture: Value = serde_json::from_slice(
            &fs::read(env::var("LUMEN_RUST_TEST_FIXTURE").unwrap()).unwrap(),
        )
        .unwrap();
        for case in fixture["cases"].as_array().unwrap() {
            let mut source = tokio::fs::File::open(case["source"].as_str().unwrap())
                .await
                .unwrap();
            let mut output = tokio::fs::File::create(case["output"].as_str().unwrap())
                .await
                .unwrap();
            let raw = fs::read(case["header"].as_str().unwrap()).unwrap();
            encode(
                &mut source,
                &mut output,
                &raw,
                case["context"].as_str().unwrap().as_bytes(),
                case["sha256"].as_str().unwrap(),
            )
            .await
            .map_err(|e| e.1)
            .unwrap();
            let random = header(source.metadata().await.unwrap().len())
                .map_err(|e| e.1)
                .unwrap();
            assert_ne!(
                random,
                header(source.metadata().await.unwrap().len())
                    .map_err(|e| e.1)
                    .unwrap()
            );
            assert_eq!(&random[..16], &raw[..16]);
            assert_eq!(
                encode(
                    &mut source,
                    &mut output,
                    &raw,
                    b"any context",
                    "wrong digest"
                )
                .await
                .err()
                .unwrap()
                .0,
                StatusCode::CONFLICT
            );
        }
        assert!(header(i64::MAX as u64 + 1).is_err());
    }

    #[tokio::test]
    #[ignore = "isolated PostgreSQL/storage fixtures required"]
    async fn storage_probe() {
        let f: Value = serde_json::from_slice(
            &fs::read(env::var("LUMEN_RUST_TEST_FIXTURE").unwrap()).unwrap(),
        )
        .unwrap();
        let result = put(
            f["url"].as_str().unwrap(),
            f["target"].as_str().unwrap(),
            f["key"].as_str().unwrap(),
            fs::File::open(f["source"].as_str().unwrap()).unwrap(),
            f["encrypted"].as_bool().unwrap(),
            false,
        )
        .await;
        let status = result.err().map(|error| error.0.as_u16()).unwrap_or(200);
        fs::write(f["result"].as_str().unwrap(), status.to_string()).unwrap();
    }
}
