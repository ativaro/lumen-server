//! `update-probe server-objects`: the stored bytes of files in external storage, for the server backup (`updater/`).
//! Only this process holds the storage credentials. The bytes leave as they are stored (an encrypted object stays
//! encrypted) and are checked against the catalogue while they pass.
//!
//! With one request as an argument only the bytes are written, and a failed check fails the command, so that restic
//! keeps nothing of it. Without, a request comes per line on standard input and each is answered with `missing`, or
//! with the length, that many bytes and `ok` or `bad`. A storage that does not answer ends the command.
use std::collections::HashMap;
use std::io::{BufRead, Write};

use axum::http::StatusCode;
use sha2::{Digest, Sha256};
use sqlx::Row;

use crate::access::Database;
use crate::file_storage::{Location, Object};
use crate::object_format::{self, CHUNK, HEADER, TAG};

type Error = Box<dyn std::error::Error>;
/// `[target, key, size, sha256, header]`, as the catalogue has the object.
type Wanted = (String, String, u64, String, Option<String>);

fn unhex(text: &str) -> Option<Vec<u8>> {
    (text.len().is_multiple_of(2) && text.is_ascii())
        .then(|| {
            (0..text.len())
                .step_by(2)
                .map(|at| u8::from_str_radix(&text[at..at + 2], 16).ok())
                .collect()
        })
        .flatten()
}

/// Writes the stored bytes of `object` to `out` and tells whether they are what the catalogue holds.
async fn copy(
    object: &mut Object,
    wanted: &Wanted,
    secret: &str,
    out: &mut impl Write,
) -> Result<bool, Error> {
    let (target, key, size, sha256, header) = wanted;
    let context = format!("{target}/{key}").into_bytes();
    let header = header
        .as_deref()
        .map(|text| unhex(text).ok_or("Invalid header"))
        .transpose()?;
    let cipher = match &header {
        Some(header) => Some(
            object_format::cipher(header, &context, secret.as_bytes()).ok_or("Invalid header")?,
        ),
        None => None,
    };
    let stored = object.size;
    let mut good = stored
        == if header.is_some() {
            object_format::stored(*size)
        } else {
            *size
        };
    let mut digest = Sha256::new();
    let (mut at, mut index) = (0, 0);
    while at < stored {
        let record = match &header {
            Some(_) if at == 0 => HEADER,
            Some(_) => CHUNK + TAG,
            None => CHUNK,
        };
        let mut data = object
            .read(at, record as usize)
            .await
            .map_err(|error| error.1)?;
        if data.is_empty() {
            return Err("The object ended early".into());
        }
        out.write_all(&data)?;
        match (&header, &cipher) {
            (Some(header), Some(cipher)) if at == 0 => good &= data == *header,
            (Some(header), Some(cipher)) => {
                match object_format::open(cipher, header, &context, index, &mut data) {
                    Some(plain) => digest.update(plain),
                    None => good = false,
                }
                index += 1;
            }
            _ => digest.update(&data),
        }
        at += if at == 0 && header.is_some() {
            HEADER
        } else {
            record.min(stored - at)
        };
    }
    let found: String = digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok(good && found == *sha256)
}

/// The object as storage holds it; `None` where the storage answers that it has none.
async fn open(
    db: &Database,
    targets: &mut HashMap<String, Option<(String, bool, String)>>,
    wanted: &Wanted,
) -> Result<Option<Object>, Error> {
    let (target, key) = (&wanted.0, &wanted.1);
    if !targets.contains_key(target) {
        let mut tx = db
            .worker_transaction()
            .await
            .map_err(|_| "Database transaction failed")?;
        let row = sqlx::query("SELECT kind,checked_at IS NOT NULL AS checked,config_cipher FROM storage_targets WHERE id=$1")
            .bind(target)
            .fetch_optional(&mut *tx)
            .await?;
        tx.commit().await?;
        let row = row
            .map(|row| {
                Ok::<_, sqlx::Error>((
                    row.try_get("kind")?,
                    row.try_get("checked")?,
                    row.try_get("config_cipher")?,
                ))
            })
            .transpose()?;
        targets.insert(target.clone(), row);
    }
    let Some((kind, checked, cipher)) = targets[target].clone() else {
        return Ok(None);
    };
    let location = Location {
        target: target.clone(),
        kind,
        checked,
        config: Some(cipher),
        key: key.clone(),
        header: None,
    };
    match Object::open(location).await {
        Ok(object) => Ok(Some(object)),
        Err(error) if error.0 == StatusCode::NOT_FOUND => Ok(None),
        Err(error) => Err(error.1.into()),
    }
}

pub(super) async fn command(one: Option<&str>) -> Result<(), Error> {
    let url = std::env::var("LUMEN_DATABASE_URL")?;
    let origin = std::env::var("LUMEN_ORIGIN")?;
    let secret = std::env::var("LUMEN_SECRET_KEY")?;
    let db = Database::connect(&url, &origin)
        .await
        .map_err(|_| "Database initialization failed")?;
    let mut targets = HashMap::new();
    let mut out = std::io::stdout().lock();
    if let Some(request) = one {
        let wanted: Wanted = serde_json::from_str(request)?;
        let mut object = open(&db, &mut targets, &wanted)
            .await?
            .ok_or("The object is missing")?;
        let good = copy(&mut object, &wanted, &secret, &mut out).await?;
        out.flush()?;
        if !good {
            return Err("The object does not match its catalogue entry".into());
        }
    } else {
        for line in std::io::stdin().lock().lines() {
            let wanted: Wanted = serde_json::from_str(&line?)?;
            match open(&db, &mut targets, &wanted).await? {
                Some(mut object) => {
                    writeln!(out, "{}", object.size)?;
                    let good = copy(&mut object, &wanted, &secret, &mut out).await?;
                    out.write_all(if good { b"ok\n" } else { b"bad\n" })?;
                }
                None => out.write_all(b"missing\n")?,
            }
            out.flush()?;
        }
    }
    db.close().await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECRET: &str = "synthetic-server-key-of-at-least-32-characters";

    fn hex(data: &[u8]) -> String {
        data.iter().map(|byte| format!("{byte:02x}")).collect()
    }

    async fn checked(bytes: Vec<u8>, wanted: &Wanted) -> (bool, Vec<u8>) {
        let mut out = Vec::new();
        let good = copy(&mut Object::memory(bytes), wanted, SECRET, &mut out)
            .await
            .unwrap();
        (good, out)
    }

    #[tokio::test]
    async fn stored_bytes_pass_unchanged_and_say_whether_they_match_the_catalogue() {
        // Plain: one byte more than a record.
        let plain: Vec<u8> = (0..CHUNK + 1).map(|n| n as u8).collect();
        let sha = hex(&Sha256::digest(&plain));
        let wanted = (
            "disk".into(),
            "file".into(),
            plain.len() as u64,
            sha.clone(),
            None,
        );
        assert_eq!(checked(plain.clone(), &wanted).await, (true, plain.clone()));
        let mut changed = plain.clone();
        changed[3] ^= 1;
        assert_eq!(
            checked(changed.clone(), &wanted).await,
            (false, changed.clone())
        );
        assert!(!checked(plain[1..].to_vec(), &wanted).await.0);

        // Encrypted: the same content as LUMOBJ01, an empty one and two records.
        for content in [Vec::new(), plain] {
            let mut header = [0; HEADER as usize];
            header[..8].copy_from_slice(object_format::MAGIC);
            header[8..16].copy_from_slice(&(content.len() as u64).to_be_bytes());
            let context = b"disk/sealed";
            let key = object_format::cipher(&header, context, SECRET.as_bytes()).unwrap();
            let mut stored = header.to_vec();
            for index in 0..(content.len() as u64).div_ceil(CHUNK).max(1) {
                let start = (index * CHUNK) as usize;
                let length = object_format::length(content.len() as u64, index);
                let mut data = content[start..start + length].to_vec();
                let (nonce, aad) = object_format::binding(&header, context, index);
                key.seal_in_place_append_tag(nonce, aad, &mut data).unwrap();
                stored.extend(data);
            }
            let wanted = (
                "disk".into(),
                "sealed".into(),
                content.len() as u64,
                hex(&Sha256::digest(&content)),
                Some(hex(&header)),
            );
            assert_eq!(
                checked(stored.clone(), &wanted).await,
                (true, stored.clone())
            );
            let last = stored.len() - 1;
            stored[last] ^= 1;
            assert!(!checked(stored, &wanted).await.0);
        }
    }
}
