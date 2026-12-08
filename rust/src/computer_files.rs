//! A file on a computer, in pieces: what a computer answers to `take` and `put`. It works on a folder that is
//! already open and a name in it, and uses nothing of the Server (std, rustix, sha2, base64, serde_json): how a
//! path leads to that folder differs per computer, this does not. Lumen Desktop needs the very same for the
//! person's own computer.
use base64::{Engine as _, engine::general_purpose::STANDARD};
use rustix::{
    fs::{AtFlags, Mode, OFlags, RenameFlags, openat, renameat_with, unlinkat},
    io::Errno,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{Read, Seek, SeekFrom, Write},
    os::fd::AsFd,
};

/// The bytes one request carries. Encoded, an answer stays within the desktop's frame of 1 MiB.
pub(crate) const PIECE: usize = 512 * 1024;
pub(crate) const MISSING: &str = "Diese Datei gibt es dort nicht, oder sie ist nicht lesbar.";
const NOT_A_FILE: &str = "Das ist dort keine gewöhnliche Datei.";
const EXISTS: &str =
    "Dort gibt es schon etwas mit diesem Namen. Nichts wird ersetzt: Wähle einen anderen Namen.";
const UNWRITABLE: &str = "Dort lässt sich die Datei nicht anlegen.";
const BROKEN: &str = "Die Übertragung ist unvollständig angekommen. Es wurde keine Datei angelegt.";

/// An existing entry, opened without following a link and without waiting on a pipe.
fn open(folder: impl AsFd, name: &str) -> Result<File, Errno> {
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    openat(folder, name, flags, Mode::empty()).map(File::from)
}

pub(crate) fn sum(file: &mut File) -> std::io::Result<String> {
    file.seek(SeekFrom::Start(0))?;
    let mut digest = Sha256::new();
    let mut buffer = vec![0; 128 * 1024];
    loop {
        match file.read(&mut buffer)? {
            0 => break,
            read => digest.update(&buffer[..read]),
        }
    }
    Ok(digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

/// `take`: the size of the file and its piece from `offset` on.
pub(crate) fn take(folder: impl AsFd, name: &str, offset: u64) -> Result<Value, &'static str> {
    let mut file = open(folder, name).map_err(|_| MISSING)?;
    let metadata = file.metadata().map_err(|_| MISSING)?;
    if !metadata.is_file() {
        return Err(NOT_A_FILE);
    }
    file.seek(SeekFrom::Start(offset)).map_err(|_| MISSING)?;
    let mut data = Vec::new();
    file.take(PIECE as u64)
        .read_to_end(&mut data)
        .map_err(|_| MISSING)?;
    Ok(json!({"name":name,"size":metadata.len(),"data":STANDARD.encode(data)}))
}

/// `put`: one piece of a file of `size` bytes. The pieces gather beside it under the name of the transfer
/// (`job`); the last one checks the sum and only then gives the file its name. Another file is never replaced;
/// where the very same bytes already lie there, that is the answer.
pub(crate) fn put(
    folder: impl AsFd,
    name: &str,
    job: &str,
    offset: u64,
    data: &[u8],
    size: u64,
    sha256: &str,
) -> Result<Value, &'static str> {
    let folder = folder.as_fd();
    if job.len() != 32 || !job.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(BROKEN);
    }
    match open(folder, name) {
        Ok(mut there) => {
            let same = there
                .metadata()
                .is_ok_and(|found| found.is_file() && found.len() == size)
                && sum(&mut there).is_ok_and(|found| found == sha256);
            return if same {
                Ok(json!({"done":true}))
            } else {
                Err(EXISTS)
            };
        }
        Err(Errno::NOENT) => {}
        Err(_) => return Err(EXISTS),
    }
    let part = format!(".lumen-{job}.part");
    let mut flags = OFlags::RDWR | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    if offset == 0 {
        flags |= OFlags::CREATE | OFlags::TRUNC;
    }
    let mut file = openat(folder, &part, flags, Mode::from_raw_mode(0o666))
        .map(File::from)
        .map_err(|_| if offset == 0 { UNWRITABLE } else { BROKEN })?;
    let end = offset + data.len() as u64;
    if file.metadata().map_err(|_| BROKEN)?.len() != offset || end > size {
        return Err(BROKEN);
    }
    file.seek(SeekFrom::Start(offset))
        .and_then(|_| file.write_all(data))
        .map_err(|_| UNWRITABLE)?;
    if end < size {
        return Ok(json!({"written":end}));
    }
    let complete = file.sync_all().is_ok() && sum(&mut file).is_ok_and(|found| found == sha256);
    let named = if complete {
        renameat_with(folder, &part, folder, name, RenameFlags::NOREPLACE).map_err(|error| {
            if error == Errno::EXIST {
                EXISTS
            } else {
                UNWRITABLE
            }
        })
    } else {
        Err(BROKEN)
    };
    if named.is_err() {
        let _ = unlinkat(folder, &part, AtFlags::empty());
    }
    named.map(|()| json!({"done":true}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn digest(bytes: &[u8]) -> String {
        Sha256::digest(bytes)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect()
    }

    #[test]
    fn a_file_goes_over_in_pieces_and_never_replaces_another() {
        let root = tempfile::tempdir().expect("root");
        let folder = File::open(root.path()).expect("folder");
        let bytes: Vec<u8> = (0..PIECE + 7).map(|i| (i % 251) as u8).collect();
        let (sha, size, job) = (digest(&bytes), bytes.len() as u64, "a".repeat(32));
        let (first, rest) = bytes.split_at(PIECE);
        let send =
            |name: &str, offset, data: &[u8]| put(&folder, name, &job, offset, data, size, &sha);
        assert_eq!(send("x.bin", 0, first), Ok(json!({"written":PIECE})));
        // Nothing bears the name before the whole file is there.
        assert!(!root.path().join("x.bin").exists());
        // A piece out of order is refused.
        assert_eq!(send("x.bin", 3, rest), Err(BROKEN));
        assert_eq!(send("x.bin", PIECE as u64, rest), Ok(json!({"done":true})));
        assert_eq!(
            std::fs::read(root.path().join("x.bin")).expect("file"),
            bytes
        );
        // The same again is the same answer; another file under the name stays as it is.
        assert_eq!(send("x.bin", 0, first), Ok(json!({"done":true})));
        std::fs::write(root.path().join("kept"), b"hers").expect("kept");
        assert_eq!(send("kept", 0, first), Err(EXISTS));
        std::os::unix::fs::symlink("elsewhere", root.path().join("link")).expect("link");
        assert_eq!(send("link", 0, first), Err(EXISTS));
        assert_eq!(take(&folder, "link", 0), Err(MISSING));
        // Wrong bytes get no name and leave nothing behind.
        assert_eq!(
            put(&folder, "y", &job, 0, b"abc", 3, &digest(b"abd")),
            Err(BROKEN)
        );
        let mut found: Vec<_> = std::fs::read_dir(root.path())
            .expect("list")
            .map(|entry| entry.expect("entry").file_name())
            .collect();
        found.sort();
        assert_eq!(found, ["kept", "link", "x.bin"]);
        let answer = take(&folder, "x.bin", PIECE as u64).expect("piece");
        assert_eq!(answer["size"], size);
        assert_eq!(
            STANDARD.decode(answer["data"].as_str().expect("data")),
            Ok(rest.to_vec())
        );
        std::fs::create_dir(root.path().join("dir")).expect("dir");
        assert_eq!(take(&folder, "dir", 0), Err(NOT_A_FILE));
    }
}
