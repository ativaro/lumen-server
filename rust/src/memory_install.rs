//! encoder: explicit, hash-verified installation of the memory search bundle: model, tokenizer and
//! the ONNX Runtime library from the pinned onnxruntime 1.30.0 wheel, at image build time
//! (`lumen-backend memory-install DIR`). No user data is touched; a failed or cancelled build
//! never publishes a partial file.
use crate::memory_encoder::{FILES, RUNTIME, sha256};
use sha2::{Digest, Sha256};
use std::{
    io::{Read, Write},
    path::Path,
    time::Duration,
};

const MODEL: &str = "https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/e8f8c211226b894fcb81acc59f3b34ba3efd5f42/";
const MODEL_FILES: [(&str, &str, u64); 2] = [
    ("model/model.onnx", "onnx/model_quint8_avx2.onnx", 118453870),
    ("model/tokenizer.json", "tokenizer.json", 9081518),
];
const WHEEL: (&str, &str, u64) = (
    "https://files.pythonhosted.org/packages/f1/38/8138eed225c5bc6ddfc05879ecac7dacc63c34b9b6f99be72839c1f6dc49/onnxruntime-1.30.0-cp314-cp314-manylinux_2_28_x86_64.whl",
    "8b611d24db2954545ce6bd9acd4670183cb368e4642450de7a9ab6474eb374ec",
    23586333,
);
/// Wheel members kept in the bundle: the library and its original notices.
const MEMBERS: [(&str, &str); 3] = [
    ("onnxruntime/capi/libonnxruntime.so.1.30.0", RUNTIME),
    ("onnxruntime/LICENSE", "runtime/LICENSE"),
    (
        "onnxruntime/ThirdPartyNotices.txt",
        "runtime/ThirdPartyNotices.txt",
    ),
];
const NOTICES: [(&str, &[u8]); 3] = [
    (
        "LICENSE",
        include_bytes!("../assets/memory-runtime/LICENSE"),
    ),
    (
        "MODEL.md",
        include_bytes!("../assets/memory-runtime/MODEL.md"),
    ),
    (
        "NOTICE.md",
        include_bytes!("../assets/memory-runtime/NOTICE.md"),
    ),
];
/// Resident memory of the loaded encoder as shown to administrators.
pub(crate) const RAM_MIB: u64 = 500;
pub(crate) const MODEL_BYTES: u64 = 127535388;

#[derive(Debug)]
pub(crate) enum Failure {
    /// Not installable here, already being set up, or too little space (409).
    Refused,
    /// Download, checksum or file system failure (502).
    Failed,
}

/// The model is quantized for AVX2 on Linux x86_64.
fn supported() -> bool {
    cfg!(all(target_os = "linux", target_arch = "x86_64"))
        && std::fs::read_to_string("/proc/cpuinfo")
            .is_ok_and(|info| info.split_whitespace().any(|flag| flag == "avx2"))
}

fn verified(path: &Path, expected: &str) -> bool {
    path.is_file() && sha256(path).is_ok_and(|digest| digest == expected)
}

fn expected(target: &str) -> &'static str {
    FILES
        .iter()
        .find(|(name, _)| *name == target)
        .map(|(_, digest)| *digest)
        .unwrap_or("")
}

/// Why a download did not give the expected file.
#[derive(Debug)]
pub(crate) enum Broke {
    /// Nobody answered, or the line broke off.
    Line,
    /// An answer without the file: a refusal, a redirect that is not followed, a page in its place.
    Answer,
    /// All its bytes, or more, and not the pinned ones.
    Wrong,
    /// It could not be written.
    Disk(std::io::Error),
}

/// A client for one pinned file. No limit for the whole of it: a slow line gets there too, a stalled one is left.
pub(crate) fn client(
    redirect: reqwest::redirect::Policy,
    https_only: bool,
) -> Result<reqwest::Client, Broke> {
    reqwest::Client::builder()
        .https_only(https_only)
        .redirect(redirect)
        .connect_timeout(Duration::from_secs(30))
        .read_timeout(Duration::from_secs(60))
        .build()
        .map_err(|_| Broke::Line)
}

/// Bounded download into `staging`; returns the temporary file only after size and hash match. `heard` is told how
/// many bytes are there.
pub(crate) async fn download(
    client: &reqwest::Client,
    url: &str,
    size: u64,
    digest: &str,
    staging: &Path,
    mut heard: impl FnMut(u64),
) -> Result<tempfile::NamedTempFile, Broke> {
    let mut response = client
        .get(url)
        .send()
        .await
        .map_err(|error| match error.is_redirect() {
            true => Broke::Answer,
            false => Broke::Line,
        })?
        .error_for_status()
        .map_err(|_| Broke::Answer)?;
    let mut file = tempfile::Builder::new()
        .prefix(".download-")
        .tempfile_in(staging)
        .map_err(Broke::Disk)?;
    let (mut hash, mut count) = (Sha256::new(), 0u64);
    while let Some(block) = response.chunk().await.map_err(|_| Broke::Line)? {
        count += block.len() as u64;
        if count > size {
            return Err(Broke::Wrong);
        }
        hash.update(&block);
        file.write_all(&block).map_err(Broke::Disk)?;
        heard(count);
    }
    file.as_file().sync_all().map_err(Broke::Disk)?;
    let actual: String = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
    // A connection that breaks off is an error above; this answer was complete.
    if count < size {
        return Err(Broke::Answer);
    }
    if actual != digest {
        return Err(Broke::Wrong);
    }
    Ok(file)
}

/// A pinned file of the memory search bundle.
async fn fetch(
    url: &str,
    size: u64,
    digest: &str,
    staging: &Path,
) -> Result<tempfile::NamedTempFile, Failure> {
    let failed = |_| Failure::Failed;
    let client = client(reqwest::redirect::Policy::limited(5), true).map_err(failed)?;
    download(&client, url, size, digest, staging, |_| {})
        .await
        .map_err(failed)
}

/// One member of a zip archive (stored or deflated); the archive's hash was verified before.
fn member(archive: &[u8], name: &str) -> Option<Vec<u8>> {
    let u16_at = |at: usize| {
        Some(u16::from_le_bytes(
            archive.get(at..at + 2)?.try_into().ok()?,
        ))
    };
    let u32_at = |at: usize| {
        Some(u32::from_le_bytes(
            archive.get(at..at + 4)?.try_into().ok()?,
        ))
    };
    let end = (archive.len().saturating_sub(65557)..archive.len().saturating_sub(21))
        .rev()
        .find(|&at| u32_at(at) == Some(0x0605_4b50))?;
    let (count, mut at) = (u16_at(end + 10)?, u32_at(end + 16)? as usize);
    for _ in 0..count {
        if u32_at(at)? != 0x0201_4b50 {
            return None;
        }
        let (method, packed, size) = (u16_at(at + 10)?, u32_at(at + 20)?, u32_at(at + 24)?);
        let (length, extra, comment) = (
            u16_at(at + 28)? as usize,
            u16_at(at + 30)? as usize,
            u16_at(at + 32)? as usize,
        );
        if archive.get(at + 46..at + 46 + length)? == name.as_bytes() {
            let local = u32_at(at + 42)? as usize;
            if u32_at(local)? != 0x0403_4b50 {
                return None;
            }
            let start = local + 30 + u16_at(local + 26)? as usize + u16_at(local + 28)? as usize;
            let data = archive.get(start..start + packed as usize)?;
            let mut output = Vec::with_capacity(size as usize);
            match method {
                0 => output.extend_from_slice(data),
                8 => {
                    flate2::read::DeflateDecoder::new(data)
                        .take(u64::from(size) + 1)
                        .read_to_end(&mut output)
                        .ok()?;
                }
                _ => return None,
            }
            return (output.len() == size as usize).then_some(output);
        }
        at += 46 + length + extra + comment;
    }
    None
}

fn publish(staging: &Path, home: &Path, target: &str, bytes: &[u8]) -> Result<(), Failure> {
    let path = home.join(target);
    let parent = path.parent().ok_or(Failure::Failed)?;
    std::fs::create_dir_all(parent).map_err(|_| Failure::Failed)?;
    let mut file = tempfile::Builder::new()
        .prefix(".publish-")
        .tempfile_in(staging)
        .map_err(|_| Failure::Failed)?;
    file.write_all(bytes).map_err(|_| Failure::Failed)?;
    file.as_file().sync_all().map_err(|_| Failure::Failed)?;
    file.persist(&path).map_err(|_| Failure::Failed)?;
    readable(&path)
}

/// Bundle files are public, pinned artifacts; the image's runtime user must be able to read them.
fn readable(path: &Path) -> Result<(), Failure> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o644))
        .map_err(|_| Failure::Failed)
}

/// Install missing or damaged bundle files into `home`, staging in `staging` (same file system).
pub(crate) async fn install(home: &Path, staging: &Path) -> Result<(), Failure> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, fstatvfs, open};
    if !supported() {
        return Err(Failure::Refused);
    }
    std::fs::create_dir_all(home).map_err(|_| Failure::Failed)?;
    let lock = open(
        home.join("setup.lock"),
        OFlags::CREATE | OFlags::WRONLY | OFlags::APPEND | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )
    .map_err(|_| Failure::Failed)?;
    flock(&lock, FlockOperation::NonBlockingLockExclusive).map_err(|_| Failure::Refused)?;
    let space = fstatvfs(&lock).map_err(|_| Failure::Failed)?;
    if space.f_bavail.saturating_mul(space.f_frsize) < 1024 * 1024 * 1024 {
        return Err(Failure::Refused);
    }
    if !verified(&home.join(RUNTIME), expected(RUNTIME)) {
        let wheel = fetch(WHEEL.0, WHEEL.2, WHEEL.1, staging).await?;
        let archive = std::fs::read(wheel.path()).map_err(|_| Failure::Failed)?;
        let library = member(&archive, MEMBERS[0].0).ok_or(Failure::Failed)?;
        let digest: String = Sha256::digest(&library)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if digest != expected(RUNTIME) {
            return Err(Failure::Failed);
        }
        for (name, target) in &MEMBERS[1..] {
            publish(
                staging,
                home,
                target,
                &member(&archive, name).ok_or(Failure::Failed)?,
            )?;
        }
        publish(staging, home, RUNTIME, &library)?;
    }
    for (target, remote, size) in MODEL_FILES {
        let path = home.join(target);
        if !verified(&path, expected(target)) {
            let file = fetch(&format!("{MODEL}{remote}"), size, expected(target), staging).await?;
            std::fs::create_dir_all(path.parent().ok_or(Failure::Failed)?)
                .map_err(|_| Failure::Failed)?;
            file.persist(&path).map_err(|_| Failure::Failed)?;
            readable(&path)?;
        }
    }
    for (name, bytes) in NOTICES {
        publish(staging, home, name, bytes)?;
    }
    if !FILES
        .iter()
        .all(|(name, digest)| verified(&home.join(name), digest))
    {
        return Err(Failure::Failed);
    }
    Ok(())
}

/// `lumen-backend memory-install DIR`: bundle the search runtime and model at image build time.
pub async fn run(target: &str) -> Result<(), Box<dyn std::error::Error>> {
    let home = std::path::absolute(target)?;
    std::fs::create_dir_all(&home)?;
    let staging = tempfile::Builder::new()
        .prefix(".setup-")
        .tempdir_in(&home)?;
    install(&home, staging.path())
        .await
        .map_err(|error| format!("Memory search bundle failed: {error:?}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn archive(entries: &[(&str, &[u8], bool)]) -> Vec<u8> {
        let (mut body, mut directory) = (Vec::new(), Vec::new());
        for (name, data, deflate) in entries {
            let packed = if *deflate {
                let mut encoder =
                    flate2::write::DeflateEncoder::new(Vec::new(), flate2::Compression::default());
                encoder.write_all(data).unwrap();
                encoder.finish().unwrap()
            } else {
                data.to_vec()
            };
            let method: u16 = if *deflate { 8 } else { 0 };
            let offset = body.len() as u32;
            body.extend(0x0403_4b50u32.to_le_bytes());
            body.extend([0u8; 22]);
            body.extend((name.len() as u16).to_le_bytes());
            body.extend(0u16.to_le_bytes());
            body.extend(name.as_bytes());
            body.extend(&packed);
            directory.extend(0x0201_4b50u32.to_le_bytes());
            directory.extend([0u8; 6]);
            directory.extend(method.to_le_bytes());
            directory.extend([0u8; 8]);
            directory.extend((packed.len() as u32).to_le_bytes());
            directory.extend((data.len() as u32).to_le_bytes());
            directory.extend((name.len() as u16).to_le_bytes());
            directory.extend([0u8; 12]);
            directory.extend(offset.to_le_bytes());
            directory.extend(name.as_bytes());
        }
        let start = body.len() as u32;
        let size = directory.len() as u32;
        body.extend(directory);
        body.extend(0x0605_4b50u32.to_le_bytes());
        body.extend([0u8; 6]);
        body.extend((entries.len() as u16).to_le_bytes());
        body.extend(size.to_le_bytes());
        body.extend(start.to_le_bytes());
        body.extend([0u8; 2]);
        body
    }

    #[test]
    fn wheel_members_are_extracted_exactly() {
        let library = b"ELF library bytes ".repeat(500);
        let zip = archive(&[
            ("onnxruntime/LICENSE", b"MIT", false),
            ("onnxruntime/capi/libonnxruntime.so.1.30.0", &library, true),
        ]);
        assert_eq!(member(&zip, "onnxruntime/LICENSE").unwrap(), b"MIT");
        assert_eq!(
            member(&zip, "onnxruntime/capi/libonnxruntime.so.1.30.0").unwrap(),
            library
        );
        assert!(member(&zip, "missing").is_none());
        assert!(member(&zip[..zip.len() - 30], "onnxruntime/LICENSE").is_none());
    }

    #[test]
    fn published_files_replace_atomically_and_leave_no_staging_rest() {
        let root = tempfile::tempdir().unwrap();
        let (home, staging) = (root.path().join("home"), root.path().join("stage"));
        std::fs::create_dir_all(&staging).unwrap();
        publish(&staging, &home, "runtime/LICENSE", b"one").unwrap();
        publish(&staging, &home, "runtime/LICENSE", b"two").unwrap();
        assert_eq!(std::fs::read(home.join("runtime/LICENSE")).unwrap(), b"two");
        assert_eq!(std::fs::read_dir(&staging).unwrap().count(), 0);
        assert!(!verified(&home.join("runtime/LICENSE"), expected(RUNTIME)));
    }
}
