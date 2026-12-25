//! Stream regular files from a bounded, rechecked manifest into an exclusive
//! destination in the caller's private staging directory.
use super::{MAX_DEPTH, MAX_ENTRIES, MAX_FILE, MAX_NAME_BYTES, MAX_NAME_LEN, MAX_TOTAL, Result};
use std::{
    collections::HashSet,
    ffi::OsStr,
    fs::{self, File, Metadata, OpenOptions},
    io::{self, Read},
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::{Component, Path, PathBuf},
};
use zip::{CompressionMethod, DateTime, ZipWriter, write::SimpleFileOptions};

type Identity = (u64, u64);

#[derive(PartialEq, Eq)]
struct Snapshot {
    identity: Identity,
    mode: u32,
    size: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}

impl From<&Metadata> for Snapshot {
    fn from(m: &Metadata) -> Self {
        Self {
            identity: (m.dev(), m.ino()),
            mode: m.mode(),
            size: m.len(),
            modified: (m.mtime(), m.mtime_nsec()),
            changed: (m.ctime(), m.ctime_nsec()),
        }
    }
}

fn descriptor(file: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", file.as_raw_fd()))
}

// Open only an O_PATH descriptor first; even a FIFO or device is never opened
// for I/O. Traverse each component relative to a pinned parent directory.
fn pin(path: &Path) -> io::Result<File> {
    if !path.is_absolute() {
        return Err(io::Error::other("[zip-name] Expected an absolute path"));
    }
    let mut node = File::open("/")?;
    for part in path.components().skip(1) {
        let Component::Normal(name) = part else {
            return Err(io::Error::other(
                "[zip-name] Parent directory components are not accepted",
            ));
        };
        node = pin_child(&node, name)?;
    }
    Ok(node)
}

fn pin_child(parent: &File, name: &OsStr) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_PATH | libc::O_NOFOLLOW)
        .open(descriptor(parent).join(name))?;
    if file.metadata()?.is_symlink() {
        return Err(io::Error::other(format!(
            "[zip-special] Symbolic links cannot be archived: {}",
            name.display()
        )));
    }
    Ok(file)
}

struct Member {
    name: String,
    root: usize,
    state: Snapshot,
}

impl Member {
    fn open(&self, roots: &[PathBuf]) -> Result<File> {
        // The stored name starts with the original selection's basename.
        let file = pin(&roots[self.root].with_file_name(&self.name))
            .map_err(|e| format!("[zip-changed] Cannot reopen {}: {e}", self.name))?;
        self.verify(&file)?;
        Ok(file)
    }

    fn verify(&self, file: &File) -> Result<()> {
        if self.state != Snapshot::from(&file.metadata()?) {
            return Err(format!(
                "[zip-changed] Input changed while creating the ZIP: {}",
                self.name
            )
            .into());
        }
        Ok(())
    }
}

struct Manifest {
    members: Vec<Member>,
    roots: HashSet<Identity>,
    directories: HashSet<Identity>,
    names: usize,
    bytes: u64,
    destination_parent: Identity,
}

impl Manifest {
    fn collect(paths: &[PathBuf], destination: &Metadata) -> Result<Self> {
        if paths.is_empty() || paths.len() > MAX_ENTRIES {
            return Err("[zip-limit] Select between 1 and 10000 files or folders".into());
        }
        let mut plan = Self {
            members: Vec::new(),
            roots: HashSet::new(),
            directories: HashSet::new(),
            names: 0,
            bytes: 0,
            destination_parent: (destination.dev(), destination.ino()),
        };
        let mut names = HashSet::new();
        let mut roots = Vec::with_capacity(paths.len());
        for path in paths {
            let name = path
                .file_name()
                .and_then(OsStr::to_str)
                .ok_or("[zip-name] Invalid selection name")?;
            let file = pin(path)?;
            let m = file.metadata()?;
            let identity = (m.dev(), m.ino());
            if !names.insert(name) || !plan.roots.insert(identity) {
                return Err(format!(
                    "[zip-duplicate] Selection contains a duplicate name or file: {name}"
                )
                .into());
            }
            roots.push((name, identity));
        }
        for (index, (name, expected)) in roots.into_iter().enumerate() {
            let file = pin(&paths[index])?;
            let m = file.metadata()?;
            if (m.dev(), m.ino()) != expected {
                return Err(
                    format!("[zip-changed] Selection changed before reading: {name}").into(),
                );
            }
            plan.visit(index, name.to_owned(), &file, 1)?;
        }
        plan.members.sort_unstable_by(|a, b| a.name.cmp(&b.name));
        if plan
            .members
            .windows(2)
            .any(|entries| entries[0].name == entries[1].name)
        {
            return Err(
                "[zip-changed] A folder changed while its contents were being listed".into(),
            );
        }
        Ok(plan)
    }

    fn visit(&mut self, root: usize, name: String, file: &File, depth: usize) -> Result<()> {
        let leaf = name.rsplit('/').next().unwrap_or("");
        if !super::safe_component(leaf) {
            return Err(format!(
                "[zip-name] Name cannot be represented safely in this ZIP: {leaf:?}"
            )
            .into());
        }
        self.names += name.len();
        if self.members.len() >= MAX_ENTRIES
            || self.names > MAX_NAME_BYTES
            || name.len() > MAX_NAME_LEN
            || depth > MAX_DEPTH
        {
            return Err("[zip-limit] ZIP directory exceeds the preview limit".into());
        }
        let m = file.metadata()?;
        let state = Snapshot::from(&m);
        if depth > 1 && self.roots.contains(&state.identity) {
            return Err(format!(
                "[zip-overlap] Selection contains both a folder and its contents: {name}"
            )
            .into());
        }
        if m.is_file() {
            if m.len() > MAX_FILE {
                return Err(
                    format!("[zip-limit] File exceeds the 200 MiB ZIP limit: {name}").into(),
                );
            }
            self.bytes += m.len();
            if self.bytes > MAX_TOTAL {
                return Err("[zip-limit] ZIP selection exceeds 512 MiB".into());
            }
        } else if m.is_dir() {
            if state.identity == self.destination_parent {
                return Err(
                    "[zip-destination] The ZIP destination is inside a selected folder".into(),
                );
            }
            if !self.directories.insert(state.identity) {
                return Err(format!(
                    "[zip-overlap] Folder occurs more than once in the selection: {name}"
                )
                .into());
            }
            // Reserve this directory's entry budget before descending.
            self.members.push(Member {
                name: name.clone(),
                root,
                state,
            });
            for child in fs::read_dir(descriptor(file))
                .map_err(|e| format!("Cannot read folder {name}: {e}"))?
            {
                let child = child?.file_name();
                let part = child
                    .to_str()
                    .ok_or_else(|| format!("[zip-name] A filename in {name} is not valid UTF-8"))?;
                let node = pin_child(file, &child)?;
                self.visit(root, format!("{name}/{part}"), &node, depth + 1)?;
            }
            return Ok(());
        } else {
            return Err(format!(
                "[zip-special] Only regular files and folders can be archived: {name}"
            )
            .into());
        }
        self.members.push(Member { name, root, state });
        Ok(())
    }
}

// DOS timestamps in ZIP have a two-second resolution and a 1980–2107 range.
// Preserve the modification time in UTC and clamp only unrepresentable dates.
fn zip_time(seconds: i64) -> DateTime {
    let seconds = seconds.clamp(315_532_800, 4_354_819_199) - 315_532_800;
    let mut days = seconds / 86400;
    let mut year = 1980;
    let leap = |y| y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    while days >= 365 + i64::from(leap(year)) {
        days -= 365 + i64::from(leap(year));
        year += 1;
    }
    let months = [
        31,
        28 + i64::from(leap(year)),
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let mut month = 1;
    for length in months {
        if days < length {
            break;
        }
        days -= length;
        month += 1;
    }
    DateTime::from_date_and_time(
        year,
        month,
        (days + 1) as u8,
        (seconds / 3600 % 24) as u8,
        (seconds / 60 % 60) as u8,
        (seconds % 60) as u8,
    )
    .expect("clamped ZIP timestamp")
}

pub(super) fn run(destination: &Path, sources: &[String]) -> Result<()> {
    let parent = destination
        .parent()
        .ok_or("[zip-destination] ZIP destination needs a parent directory")?;
    let filename = destination
        .file_name()
        .ok_or("[zip-destination] Invalid ZIP destination")?;
    let folder = pin(parent)?;
    if !folder.metadata()?.is_dir() {
        return Err("[zip-destination] ZIP destination needs a directory".into());
    }
    let paths: Vec<_> = sources.iter().map(PathBuf::from).collect();
    let manifest = Manifest::collect(&paths, &folder.metadata()?)?;
    let output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(descriptor(&folder).join(filename))
        .map_err(|e| format!("[zip-destination] Cannot create new ZIP file: {e}"))?;
    let mut zip = ZipWriter::new(output);
    for member in &manifest.members {
        let file = member.open(&paths)?;
        let options = SimpleFileOptions::default()
            .last_modified_time(zip_time(member.state.modified.0))
            .unix_permissions(member.state.mode & 0o777);
        if file.metadata()?.is_dir() {
            zip.add_directory(&member.name, options)?;
        } else {
            zip.start_file(
                &member.name,
                options
                    .compression_method(CompressionMethod::Deflated)
                    .compression_level(Some(3)),
            )?;
            let mut source = File::open(descriptor(&file))
                .map_err(|e| format!("Cannot read {}: {e}", member.name))?
                .take(member.state.size + 1);
            if io::copy(&mut source, &mut zip)? != member.state.size {
                return Err(format!(
                    "[zip-changed] File size changed during compression: {}",
                    member.name
                )
                .into());
            }
            member.verify(&file)?;
        }
    }
    let complete = zip.finish()?;
    if complete.metadata()?.len() > MAX_TOTAL {
        return Err("[zip-limit] Compressed ZIP exceeds 512 MiB".into());
    }
    complete.sync_all()?;
    for member in &manifest.members {
        member.open(&paths)?;
    }
    let published = pin(destination).ok().and_then(|file| file.metadata().ok());
    let written = complete.metadata()?;
    if !published.is_some_and(|m| (m.dev(), m.ino()) == (written.dev(), written.ino())) {
        return Err("[zip-changed] ZIP destination changed during compression".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests;
