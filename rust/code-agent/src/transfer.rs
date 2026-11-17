//! Bounded project snapshots, the format both ends of an SSH run read and write. Links are never
//! followed while crossing a machine boundary.
use rustix::{
    fd::{AsFd, OwnedFd},
    fs::{
        AtFlags, FileType, Mode, OFlags, fchmod, fstat, mkdirat, open, openat, readlinkat,
        renameat, statat, symlinkat, unlinkat,
    },
    io::Errno,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashSet},
    fs::File,
    io::{Read, Seek, Write},
    path::Path,
};

/// A rejected value (a path, an archive entry, a budget) or a failed system call.
#[derive(Debug)]
pub enum Failure {
    Value(String),
    Io(std::io::Error),
}
pub type Outcome<T> = Result<T, Failure>;

impl Failure {
    pub fn value(detail: &str) -> Self {
        Self::Value(detail.into())
    }
}
impl From<std::io::Error> for Failure {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}
impl From<Errno> for Failure {
    fn from(error: Errno) -> Self {
        Self::Io(error.into())
    }
}

pub const MAX_BYTES: u64 = 512 * 1024 * 1024;
pub const MAX_FILES: usize = 100000;
const BUDGET: &str = "Project exceeds file transfer budget";
const DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const SOURCE: OFlags = OFlags::RDONLY
    .union(OFlags::NOFOLLOW)
    .union(OFlags::NONBLOCK)
    .union(OFlags::CLOEXEC);
const CREATED: OFlags = OFlags::WRONLY
    .union(OFlags::CREATE)
    .union(OFlags::EXCL)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);

/// Path relative to the project root -> `{"directory":true}`, `{"link":target}` or `{"sha256":…,"mode":…}`.
pub type Manifest = BTreeMap<String, Value>;

/// The components of a normalised relative path.
pub fn components(name: &str) -> Option<Vec<&str>> {
    let parts = name.split('/').collect::<Vec<_>>();
    (!name.is_empty()
        && !name.contains('\0')
        && parts.iter().all(|part| !matches!(*part, "" | "." | "..")))
    .then_some(parts)
}

pub fn parts(name: &str) -> Outcome<Vec<&str>> {
    components(name).ok_or_else(|| Failure::value("Invalid project path"))
}

/// The folder that holds `name`, reached without following a link, and the last component.
pub fn parent<'a>(root: &Path, name: &'a str, create: bool) -> Outcome<(OwnedFd, &'a str)> {
    let parts = parts(name)?;
    let mut folder = open(root, DIRECTORY, Mode::empty())?;
    for component in &parts[..parts.len() - 1] {
        if create {
            match mkdirat(&folder, *component, Mode::from_raw_mode(0o700)) {
                Ok(()) | Err(Errno::EXIST) => {}
                Err(error) => return Err(error.into()),
            }
        }
        folder = openat(&folder, *component, DIRECTORY, Mode::empty())?;
    }
    Ok((folder, parts[parts.len() - 1]))
}

/// A link may only point inside the project.
pub fn link(name: &str, target: &str) -> Outcome<()> {
    let external = || Failure::value("External project symlink");
    if target.is_empty() || target.starts_with('/') || target.contains('\0') {
        return Err(external());
    }
    let mut resolved = name.split('/').collect::<Vec<_>>();
    resolved.pop();
    for part in target.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                resolved.pop().ok_or_else(external)?;
            }
            part => resolved.push(part),
        }
    }
    if resolved.is_empty() {
        return Err(external());
    }
    Ok(())
}

fn text(name: &std::ffi::CStr) -> Outcome<&str> {
    // names outside UTF-8 are refused instead of carried through; add byte paths if a project needs them.
    name.to_str()
        .map_err(|_| Failure::value("Unsupported project entry"))
}

fn digest(source: &mut File) -> Outcome<String> {
    let mut hash = Sha256::new();
    let mut buffer = vec![0; 65536];
    loop {
        let size = source.read(&mut buffer)?;
        if size == 0 {
            break;
        }
        hash.update(&buffer[..size]);
    }
    Ok(hash.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

fn header(kind: tar::EntryType, mode: u32, size: u64) -> tar::Header {
    let mut header = tar::Header::new_gnu();
    header.set_entry_type(kind);
    header.set_mode(mode);
    header.set_size(size);
    header.set_mtime(0);
    header.set_uid(0);
    header.set_gid(0);
    header
}

struct Walk<'a, W: Write> {
    archive: tar::Builder<W>,
    manifest: Manifest,
    size: u64,
    count: usize,
    include_git: bool,
    changed_from: Option<&'a Manifest>,
    metadata_only: bool,
}

impl<W: Write> Walk<'_, W> {
    fn included(&self, name: &str, entry: &Value) -> bool {
        !self.metadata_only
            && self
                .changed_from
                .is_none_or(|old| old.get(name) != Some(entry))
    }

    fn folder(&mut self, folder: &OwnedFd, prefix: &str) -> Outcome<()> {
        let mut names = Vec::new();
        for entry in rustix::fs::Dir::read_from(folder)? {
            let entry = entry?;
            let name = text(entry.file_name())?;
            if !matches!(name, "." | "..") {
                names.push(name.to_owned());
            }
        }
        names.sort();
        let mut folders = Vec::new();
        for leaf in names {
            let name = format!("{prefix}{leaf}");
            if name == ".lumen-results" || !self.include_git && name == ".git" {
                continue;
            }
            let info = statat(folder, &*leaf, AtFlags::SYMLINK_NOFOLLOW)?;
            self.count += 1;
            if self.count > MAX_FILES {
                return Err(Failure::value(BUDGET));
            }
            let mode = info.st_mode & 0o777;
            match FileType::from_raw_mode(info.st_mode) {
                FileType::Directory => {
                    let entry = json!({"directory":true});
                    if self.included(&name, &entry) {
                        self.archive.append_data(
                            &mut header(tar::EntryType::Directory, mode, 0),
                            &name,
                            std::io::empty(),
                        )?;
                    }
                    self.manifest.insert(name.clone(), entry);
                    folders.push((leaf, name));
                }
                FileType::Symlink => {
                    let target = readlinkat(folder, &*leaf, Vec::new())?;
                    let target = text(&target)?.to_owned();
                    link(&name, &target)?;
                    let entry = json!({"link":target});
                    if self.included(&name, &entry) {
                        self.archive.append_link(
                            &mut header(tar::EntryType::Symlink, mode, 0),
                            &name,
                            &target,
                        )?;
                    }
                    self.manifest.insert(name, entry);
                }
                FileType::RegularFile => {
                    let mut source = File::from(openat(folder, &*leaf, SOURCE, Mode::empty())?);
                    let current = fstat(&source)?;
                    if FileType::from_raw_mode(current.st_mode) != FileType::RegularFile {
                        return Err(Failure::value("Project entry changed"));
                    }
                    self.size += current.st_size as u64;
                    if self.size > MAX_BYTES {
                        return Err(Failure::value(BUDGET));
                    }
                    let entry =
                        json!({"sha256":digest(&mut source)?,"mode":current.st_mode & 0o777});
                    if self.included(&name, &entry) {
                        source.rewind()?;
                        self.archive.append_data(
                            &mut header(
                                tar::EntryType::Regular,
                                current.st_mode & 0o777,
                                current.st_size as u64,
                            ),
                            &name,
                            (&mut source).take(current.st_size as u64),
                        )?;
                    }
                    let after = fstat(&source)?;
                    if (after.st_mtime, after.st_mtime_nsec)
                        != (current.st_mtime, current.st_mtime_nsec)
                    {
                        return Err(Failure::value("Project changed during transfer"));
                    }
                    self.manifest.insert(name, entry);
                }
                _ => return Err(Failure::value("Unsupported project entry")),
            }
        }
        for (leaf, name) in folders {
            let inner = openat(folder, &*leaf, DIRECTORY, Mode::empty())
                .map_err(|_| Failure::value("Project entry changed"))?;
            self.folder(&inner, &format!("{name}/"))?;
        }
        Ok(())
    }
}

/// Write the project tree as a tar archive and return its manifest.
pub fn snapshot<W: Write>(
    root: &Path,
    output: W,
    include_git: bool,
    changed_from: Option<&Manifest>,
    metadata_only: bool,
) -> Outcome<Manifest> {
    let mut walk = Walk {
        archive: tar::Builder::new(output),
        manifest: Manifest::new(),
        size: 0,
        count: 0,
        include_git,
        changed_from,
        metadata_only,
    };
    let top = open(root, DIRECTORY, Mode::empty())?;
    walk.folder(&top, "")?;
    walk.archive.finish()?;
    Ok(walk.manifest)
}

/// What an archive entry is, with its checked name.
pub enum Member {
    Directory,
    File,
    Link(String),
}

/// Name without the directory slash, kind and mode of an entry; other entry kinds are refused by the caller.
pub fn member<R: Read>(entry: &tar::Entry<R>) -> Outcome<(String, Option<Member>, u32)> {
    let path = entry.path()?;
    let name = path
        .to_str()
        .ok_or_else(|| Failure::value("Invalid project path"))?;
    let name = name.strip_suffix('/').unwrap_or(name).to_owned();
    let kind = match entry.header().entry_type() {
        tar::EntryType::Directory => Some(Member::Directory),
        tar::EntryType::Regular | tar::EntryType::Continuous => Some(Member::File),
        tar::EntryType::Symlink => Some(Member::Link(
            entry
                .link_name()?
                .and_then(|target| target.to_str().map(str::to_owned))
                .ok_or_else(|| Failure::value("External project symlink"))?,
        )),
        _ => None,
    };
    Ok((name, kind, entry.header().mode()? & 0o777))
}

/// Create one directory; an existing one must be a real directory.
pub fn directory(folder: &impl AsFd, leaf: &str) -> Outcome<()> {
    match mkdirat(folder, leaf, Mode::from_raw_mode(0o700)) {
        Ok(()) => Ok(()),
        Err(Errno::EXIST) => {
            openat(folder, leaf, DIRECTORY, Mode::empty())?;
            Ok(())
        }
        Err(error) => Err(error.into()),
    }
}

/// Create one new file from a stream; an existing entry is never replaced.
pub fn file(folder: &impl AsFd, leaf: &str, source: &mut impl Read, mode: u32) -> Outcome<()> {
    let mut target = File::from(openat(folder, leaf, CREATED, Mode::from_raw_mode(0o600))?);
    std::io::copy(source, &mut target)?;
    fchmod(&target, Mode::from_raw_mode(mode))?;
    Ok(())
}

/// Unpack a snapshot into `root`; every parent is opened without following links.
pub fn unpack(source: impl Read, root: &Path) -> Outcome<()> {
    let (mut size, mut count, mut seen) = (0u64, 0usize, HashSet::new());
    let mut archive = tar::Archive::new(source);
    for entry in archive.entries()? {
        let mut entry = entry?;
        let (name, kind, mode) = member(&entry)?;
        parts(&name)?;
        if !seen.insert(name.clone()) {
            return Err(Failure::value("Duplicate project path"));
        }
        count += 1;
        size += entry.header().size()?;
        if count > MAX_FILES || size > MAX_BYTES {
            return Err(Failure::value(BUDGET));
        }
        let (folder, leaf) = parent(root, &name, true)?;
        match kind {
            Some(Member::Directory) => directory(&folder, leaf)?,
            Some(Member::Link(target)) => {
                link(&name, &target)?;
                symlinkat(&*target, &folder, leaf)?;
            }
            Some(Member::File) => file(&folder, leaf, &mut entry, mode)?,
            None => return Err(Failure::value("Unsupported project archive entry")),
        }
    }
    Ok(())
}

/// The manifest entry of what is at `name` now; `{"unavailable":true}` behind a link or a file.
pub fn stamp(root: &Path, name: &str) -> Outcome<Option<Value>> {
    let read = || -> Result<Value, Errno> {
        let (folder, leaf) = match parent(root, name, false) {
            Ok(found) => found,
            Err(Failure::Io(error)) => {
                return Err(Errno::from_raw_os_error(error.raw_os_error().unwrap_or(5)));
            }
            Err(_) => return Err(Errno::INVAL),
        };
        let info = statat(&folder, leaf, AtFlags::SYMLINK_NOFOLLOW)?;
        Ok(match FileType::from_raw_mode(info.st_mode) {
            FileType::Directory => json!({"directory":true}),
            FileType::Symlink => {
                json!({"link":readlinkat(&folder, leaf, Vec::new())?.to_string_lossy()})
            }
            _ => {
                let mut source = File::from(openat(&folder, leaf, SOURCE, Mode::empty())?);
                if FileType::from_raw_mode(fstat(&source)?.st_mode) != FileType::RegularFile {
                    return Err(Errno::INVAL);
                }
                let digest = digest(&mut source).map_err(|_| Errno::IO)?;
                json!({"sha256":digest,"mode":info.st_mode & 0o777})
            }
        })
    };
    match read() {
        Ok(value) => Ok(Some(value)),
        Err(Errno::NOENT) => Ok(None),
        Err(Errno::LOOP | Errno::NOTDIR) => Ok(Some(json!({"unavailable":true}))),
        Err(Errno::INVAL) => Err(Failure::value("Not a project file")),
        Err(error) => Err(error.into()),
    }
}

fn returned_entry(
    root: &Path,
    destination: &str,
    result: &Path,
    name: &str,
    value: Option<&Value>,
) -> Outcome<()> {
    let (folder, leaf) = parent(root, destination, true)?;
    let is_directory = match statat(&folder, leaf, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(info) => FileType::from_raw_mode(info.st_mode) == FileType::Directory,
        Err(Errno::NOENT) => false,
        Err(error) => return Err(error.into()),
    };
    let remove = |directory: bool| {
        unlinkat(
            &folder,
            leaf,
            if directory {
                AtFlags::REMOVEDIR
            } else {
                AtFlags::empty()
            },
        )
    };
    let Some(value) = value else {
        return Ok(remove(is_directory)?);
    };
    if value["directory"] == true {
        if !is_directory {
            match remove(false) {
                Ok(()) | Err(Errno::NOENT) => {}
                Err(error) => return Err(error.into()),
            }
            mkdirat(&folder, leaf, Mode::from_raw_mode(0o700))?;
        }
        return Ok(());
    }
    if is_directory {
        remove(true)?;
    }
    let mut suffix = [0u8; 16];
    if rustix::rand::getrandom(&mut suffix, rustix::rand::GetRandomFlags::empty())? != suffix.len()
    {
        return Err(Failure::value("random source unavailable"));
    }
    let temporary = format!(
        ".lumen-transfer-{}",
        suffix
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
    );
    let written = (|| -> Outcome<()> {
        if let Some(target) = value["link"].as_str() {
            link(destination, target)?;
            symlinkat(target, &folder, &*temporary)?;
        } else {
            let (source_folder, source_leaf) = parent(result, name, false)?;
            let mut source = File::from(openat(
                &source_folder,
                source_leaf,
                OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?);
            let mode = value["mode"]
                .as_u64()
                .ok_or_else(|| Failure::value("Invalid project manifest"))?;
            file(&folder, &temporary, &mut source, mode as u32)?;
        }
        Ok(renameat(&folder, &*temporary, &folder, leaf)?)
    })();
    let _ = unlinkat(&folder, &*temporary, AtFlags::empty());
    written
}

/// Take over the entries a remote run changed; local edits and both sides of a conflict are kept.
pub fn receive(
    root: &Path,
    result: &Path,
    before: &Manifest,
    after: &Manifest,
    identity: &str,
) -> Outcome<Vec<String>> {
    let mut conflicts: Vec<String> = Vec::new();
    let mut changed = before
        .keys()
        .chain(after.keys())
        .filter(|name| before.get(*name) != after.get(*name))
        .collect::<Vec<_>>();
    changed.sort();
    changed.dedup();
    // Remove children before parents, then create parents before their children.
    changed.sort_by_key(|name| {
        let depth = name.split('/').count() as i64;
        let kept = after.contains_key(*name);
        (kept, if kept { depth } else { -depth }, (*name).clone())
    });
    for name in changed {
        let current = stamp(root, name)?;
        if current.as_ref() == after.get(name) {
            continue;
        }
        let mut destination = name.clone();
        if current.as_ref() != before.get(name) {
            conflicts.push(name.clone());
            if !after.contains_key(name) {
                continue;
            }
            destination = format!(".lumen-results/{identity}/{name}");
        }
        match returned_entry(root, &destination, result, name, after.get(name)) {
            Ok(()) => {}
            Err(Failure::Io(error))
                if destination == *name
                    && matches!(
                        error.raw_os_error().map(Errno::from_raw_os_error),
                        Some(Errno::NOTEMPTY | Errno::EXIST | Errno::NOTDIR | Errno::ISDIR)
                    ) =>
            {
                if !conflicts.contains(name) {
                    conflicts.push(name.clone());
                }
                if let Some(value) = after.get(name) {
                    returned_entry(
                        root,
                        &format!(".lumen-results/{identity}/{name}"),
                        result,
                        name,
                        Some(value),
                    )?;
                }
            }
            Err(error) => return Err(error),
        }
    }
    let deleted = conflicts
        .iter()
        .filter(|name| !after.contains_key(*name))
        .collect::<Vec<_>>();
    if !deleted.is_empty() {
        let record = format!(".lumen-results/{identity}/deleted.json");
        let (folder, leaf) = parent(root, &record, true)?;
        let mut output = File::from(openat(&folder, leaf, CREATED, Mode::from_raw_mode(0o600))?);
        output.write_all(json!(deleted).to_string().as_bytes())?;
    }
    Ok(conflicts)
}

/// The changed entries of `after` together with the folders that hold them.
pub fn delta_manifest(before: &Manifest, after: &Manifest) -> Manifest {
    let mut names = after
        .iter()
        .filter(|(name, value)| before.get(*name) != Some(value))
        .map(|(name, _)| name.as_str())
        .collect::<HashSet<_>>();
    for name in names.clone() {
        let mut path = name;
        while let Some((folder, _)) = path.rsplit_once('/') {
            if after.contains_key(folder) {
                names.insert(folder);
            }
            path = folder;
        }
    }
    after
        .iter()
        .filter(|(name, _)| names.contains(name.as_str()))
        .map(|(name, value)| (name.clone(), value.clone()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};

    fn tree() -> tempfile::TempDir {
        let root = tempfile::tempdir().expect("root");
        std::fs::create_dir_all(root.path().join("src/empty")).expect("folders");
        std::fs::write(root.path().join("src/main.py"), b"print(1)\n").expect("file");
        std::fs::write(root.path().join("run.sh"), b"#!/bin/sh\n").expect("file");
        std::fs::set_permissions(root.path().join("run.sh"), PermissionsExt::from_mode(0o755))
            .expect("mode");
        symlink("run.sh", root.path().join("start")).expect("link");
        std::fs::create_dir(root.path().join(".git")).expect("git");
        std::fs::write(root.path().join(".git/HEAD"), b"ref\n").expect("git");
        std::fs::create_dir(root.path().join(".lumen-results")).expect("results");
        root
    }

    #[test]
    fn snapshot_round_trips_modes_links_and_empty_folders() {
        let root = tree();
        let mut archive = Vec::new();
        let manifest = snapshot(root.path(), &mut archive, false, None, false).expect("snapshot");
        assert_eq!(
            manifest.keys().collect::<Vec<_>>(),
            ["run.sh", "src", "src/empty", "src/main.py", "start"]
        );
        assert_eq!(manifest["run.sh"]["mode"], 0o755);
        assert_eq!(manifest["start"], json!({"link":"run.sh"}));
        let target = tempfile::tempdir().expect("target");
        unpack(archive.as_slice(), target.path()).expect("unpack");
        let mut copied = Vec::new();
        assert_eq!(
            snapshot(target.path(), &mut copied, false, None, false).expect("copy"),
            manifest
        );
        // The archive of one tree is reproducible; folder modes are not carried over a transfer.
        let mut again = Vec::new();
        snapshot(root.path(), &mut again, false, None, false).expect("again");
        assert_eq!(again, archive);
        assert!(
            snapshot(root.path(), Vec::new(), true, None, true)
                .expect("git")
                .contains_key(".git/HEAD")
        );
    }

    #[test]
    fn links_and_paths_cannot_leave_the_project() {
        let root = tree();
        symlink("/etc/passwd", root.path().join("outside")).expect("link");
        assert!(matches!(
            snapshot(root.path(), Vec::new(), false, None, true),
            Err(Failure::Value(_))
        ));
        assert!(link("a/b", "../c").is_ok());
        assert!(link("a/b", "../../c").is_err());
        assert!(link("a", "..").is_err());
        for name in ["", ".", "/a", "a//b", "a/../b", "a/", "./a"] {
            assert!(parts(name).is_err(), "{name}");
        }
        let outside = tempfile::tempdir().expect("outside");
        let mut archive = tar::Builder::new(Vec::new());
        archive
            .append_link(
                &mut header(tar::EntryType::Symlink, 0o777, 0),
                "escape",
                outside.path(),
            )
            .expect("link");
        archive
            .append_data(
                &mut header(tar::EntryType::Regular, 0o644, 1),
                "escape/file",
                &b"x"[..],
            )
            .expect("file");
        let target = tempfile::tempdir().expect("target");
        assert!(unpack(archive.into_inner().expect("tar").as_slice(), target.path()).is_err());
        assert!(!outside.path().join("file").exists());
    }

    #[test]
    fn receive_keeps_local_edits_next_to_the_returned_result() {
        let (root, result) = (tree(), tree());
        let before = snapshot(root.path(), Vec::new(), false, None, true).expect("before");
        std::fs::write(result.path().join("src/main.py"), b"print(2)\n").expect("remote edit");
        std::fs::write(result.path().join("new.txt"), b"new\n").expect("remote file");
        std::fs::remove_file(result.path().join("start")).expect("remote delete");
        let after = snapshot(result.path(), Vec::new(), false, None, true).expect("after");
        assert_eq!(
            delta_manifest(&before, &after).keys().collect::<Vec<_>>(),
            ["new.txt", "src", "src/main.py"]
        );
        let conflicts = receive(root.path(), result.path(), &before, &after, "run").expect("clean");
        assert!(conflicts.is_empty());
        assert_eq!(
            std::fs::read(root.path().join("src/main.py")).expect("file"),
            b"print(2)\n"
        );
        assert!(root.path().join("new.txt").is_file() && !root.path().join("start").exists());

        std::fs::write(root.path().join("run.sh"), b"local\n").expect("local edit");
        std::fs::write(result.path().join("run.sh"), b"remote\n").expect("remote edit");
        let later = snapshot(result.path(), Vec::new(), false, None, true).expect("later");
        let conflicts =
            receive(root.path(), result.path(), &after, &later, "second").expect("conflict");
        assert_eq!(conflicts, ["run.sh"]);
        assert_eq!(
            std::fs::read(root.path().join("run.sh")).expect("local"),
            b"local\n"
        );
        assert_eq!(
            std::fs::read(root.path().join(".lumen-results/second/run.sh")).expect("returned"),
            b"remote\n"
        );
    }

    /// The manifest of a tree and a copy of it, as a run starts from.
    fn copied(source: &Path) -> (Manifest, tempfile::TempDir) {
        let mut archive = Vec::new();
        let manifest = snapshot(source, &mut archive, true, None, false).expect("snapshot");
        let copy = tempfile::tempdir().expect("copy");
        unpack(archive.as_slice(), copy.path()).expect("unpack");
        (manifest, copy)
    }

    fn manifest(root: &Path) -> Manifest {
        snapshot(root, std::io::sink(), true, None, true).expect("manifest")
    }

    #[test]
    fn untrusted_archives_cannot_escape_or_link_host_files() {
        for (name, kind, target) in [
            ("../escape", tar::EntryType::Regular, ""),
            ("/escape", tar::EntryType::Regular, ""),
            ("alias", tar::EntryType::Symlink, "/etc"),
            ("alias", tar::EntryType::Symlink, "../../outside"),
            ("alias", tar::EntryType::Link, "file"),
        ] {
            let mut entry = header(kind, 0o644, 0);
            // Written byte by byte: the builder refuses such names itself.
            entry.as_old_mut().name[..name.len()].copy_from_slice(name.as_bytes());
            entry.as_old_mut().linkname[..target.len()].copy_from_slice(target.as_bytes());
            entry.set_cksum();
            let mut archive = entry.as_bytes().to_vec();
            archive.extend([0u8; 1024]);
            let root = tempfile::tempdir().expect("root");
            assert!(unpack(archive.as_slice(), root.path()).is_err(), "{name}");
            assert_eq!(
                std::fs::read_dir(root.path()).expect("root").count(),
                0,
                "{name}"
            );
        }
    }

    #[test]
    fn returned_folders_keep_new_local_children_and_type_changes() {
        let source = tempfile::tempdir().expect("source");
        std::fs::create_dir(source.path().join("old")).expect("old");
        std::fs::write(source.path().join("old/remove"), b"unchanged").expect("file");
        std::fs::write(source.path().join("entry"), b"before").expect("entry");
        let (before, result) = copied(source.path());
        std::fs::remove_dir_all(result.path().join("old")).expect("remote delete");
        std::fs::create_dir_all(result.path().join("new/empty")).expect("remote folder");
        std::fs::remove_file(result.path().join("entry")).expect("remote type change");
        std::fs::create_dir_all(result.path().join("entry/empty")).expect("remote folder");
        std::fs::write(source.path().join("old/keep"), b"new local work").expect("local");
        let after = manifest(result.path());
        assert_eq!(
            receive(source.path(), result.path(), &before, &after, "folders").expect("receive"),
            ["old"]
        );
        assert_eq!(
            std::fs::read(source.path().join("old/keep")).expect("kept"),
            b"new local work"
        );
        assert!(
            source.path().join("new/empty").is_dir() && source.path().join("entry/empty").is_dir()
        );
        // And back from a folder to a file.
        std::fs::remove_dir_all(result.path().join("entry")).expect("remote");
        std::fs::write(result.path().join("entry"), b"after").expect("remote file");
        let last = manifest(result.path());
        assert!(
            receive(source.path(), result.path(), &after, &last, "file")
                .expect("file")
                .is_empty()
        );
        assert_eq!(
            std::fs::read(source.path().join("entry")).expect("entry"),
            b"after"
        );
    }

    #[test]
    fn a_new_folder_next_to_a_new_local_file_keeps_both() {
        let source = tempfile::tempdir().expect("source");
        let (before, result) = copied(source.path());
        std::fs::create_dir(result.path().join("entry")).expect("remote folder");
        std::fs::write(result.path().join("entry/file"), b"remote").expect("remote file");
        std::fs::write(source.path().join("entry"), b"local").expect("local file");
        let mut conflicts = receive(
            source.path(),
            result.path(),
            &before,
            &manifest(result.path()),
            "conflict",
        )
        .expect("receive");
        conflicts.sort();
        assert_eq!(conflicts, ["entry", "entry/file"]);
        assert_eq!(
            std::fs::read(source.path().join("entry")).expect("local"),
            b"local"
        );
        assert_eq!(
            std::fs::read(source.path().join(".lumen-results/conflict/entry/file"))
                .expect("remote"),
            b"remote"
        );
    }
}
