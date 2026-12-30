//! Host keys accepted by Lumen for SSH connections.
use base64::{Engine, engine::general_purpose::STANDARD};
use ring::digest::{SHA256, digest};

fn field<'a>(blob: &mut &'a [u8]) -> Option<&'a [u8]> {
    let size = u32::from_be_bytes(blob.get(..4)?.try_into().ok()?) as usize;
    let value = blob.get(4..4 + size)?;
    *blob = &blob[4 + size..];
    Some(value)
}

/// The canonical `type base64` form of an independently checked host key.
pub fn host_key(text: &str) -> Option<String> {
    let mut words = text.split_ascii_whitespace();
    let (kind, encoded) = (words.next()?, words.next()?);
    let blob = STANDARD.decode(encoded).ok()?;
    let mut rest = blob.as_slice();
    if field(&mut rest)? != kind.as_bytes() {
        return None;
    }
    match kind {
        "ssh-ed25519" => (field(&mut rest)?.len() == 32).then_some(())?,
        "ecdsa-sha2-nistp256" | "ecdsa-sha2-nistp384" | "ecdsa-sha2-nistp521" => {
            (field(&mut rest)? == &kind.as_bytes()[11..]).then_some(())?;
            (field(&mut rest)?.first() == Some(&4)).then_some(())?;
        }
        "ssh-rsa" => {
            field(&mut rest)?;
            let modulus = field(&mut rest)?;
            let digits = modulus
                .iter()
                .skip_while(|byte| **byte == 0)
                .collect::<Vec<_>>();
            let bits = digits.len() * 8 - digits.first().map_or(0, |b| b.leading_zeros() as usize);
            (bits >= 3072).then_some(())?;
        }
        _ => return None,
    }
    rest.is_empty()
        .then(|| format!("{kind} {}", STANDARD.encode(&blob)))
}

/// The SHA256 fingerprint of a canonical host key, as `ssh-keygen -l` prints it.
pub fn fingerprint(host_key: &str) -> String {
    let blob = STANDARD
        .decode(host_key.split(' ').nth(1).unwrap_or_default())
        .unwrap_or_default();
    format!(
        "SHA256:{}",
        STANDARD
            .encode(digest(&SHA256, &blob))
            .trim_end_matches('=')
    )
}
