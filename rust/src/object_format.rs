//! The Drive object format. Both the range reader and the updater authenticate
//! each record against the same object name, header and record number.
use ring::{aead, hkdf};

pub(crate) const MAGIC: &[u8; 8] = b"LUMOBJ01";
pub(crate) const CHUNK: u64 = 65536;
pub(crate) const HEADER: u64 = 48;
pub(crate) const TAG: u64 = 16;

pub(crate) fn size(header: &[u8]) -> Option<u64> {
    if header.len() != HEADER as usize || !header.starts_with(MAGIC) {
        return None;
    }
    let n = u64::from_be_bytes(header[8..16].try_into().ok()?);
    (n <= i64::MAX as u64).then_some(n)
}

pub(crate) fn stored(n: u64) -> u64 {
    HEADER + n + n.div_ceil(CHUNK).max(1) * TAG
}

pub(crate) fn length(n: u64, index: u64) -> usize {
    n.saturating_sub(index * CHUNK).min(CHUNK) as usize
}

pub(crate) fn cipher(header: &[u8], context: &[u8], secret: &[u8]) -> Option<aead::LessSafeKey> {
    size(header)?;
    let info = [b"lumen-object-v1\0".as_slice(), context].concat();
    let prk = hkdf::Salt::new(hkdf::HKDF_SHA256, &header[16..]).extract(secret);
    let key = aead::UnboundKey::from(prk.expand(&[&info], &aead::AES_256_GCM).ok()?);
    Some(aead::LessSafeKey::new(key))
}

pub(crate) fn binding(
    header: &[u8],
    context: &[u8],
    index: u64,
) -> (aead::Nonce, aead::Aad<Vec<u8>>) {
    let mut nonce = [0; 12];
    nonce[4..].copy_from_slice(&index.to_be_bytes());
    let aad = [context, header, &nonce].concat();
    (
        aead::Nonce::assume_unique_for_key(nonce),
        aead::Aad::from(aad),
    )
}

pub(crate) fn open<'a>(
    key: &aead::LessSafeKey,
    header: &[u8],
    context: &[u8],
    index: u64,
    chunk: &'a mut [u8],
) -> Option<&'a [u8]> {
    let (nonce, aad) = binding(header, context, index);
    key.open_in_place(nonce, aad, chunk).ok().map(|data| &*data)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn encrypted_empty_and_partial_records_keep_their_binding() {
        for n in [0, 1, CHUNK, CHUNK + 1] {
            let mut header = [0; HEADER as usize];
            header[..8].copy_from_slice(MAGIC);
            header[8..16].copy_from_slice(&n.to_be_bytes());
            let context = b"disk/file";
            let key = cipher(&header, context, b"synthetic").unwrap();
            let mut total = HEADER;
            for i in 0..n.div_ceil(CHUNK).max(1) {
                let plain = vec![42; length(n, i)];
                let mut data = plain.clone();
                let (nonce, aad) = binding(&header, context, i);
                key.seal_in_place_append_tag(nonce, aad, &mut data).unwrap();
                total += data.len() as u64;
                assert!(open(&key, &header, b"other", i, &mut data.clone()).is_none());
                assert_eq!(open(&key, &header, context, i, &mut data).unwrap(), plain);
            }
            assert_eq!(total, stored(n));
        }
    }
}
