//! Real project trees; every Git process runs through the project's cancellable Git runner.
use super::{
    Failure, Outcome,
    git::{Git, Running},
    transfer::{self, Member},
};
use rustix::{
    fd::OwnedFd,
    fs::{
        AtFlags, FileType, FlockOperation, Mode, OFlags, fchmod, flock, fstat, fsync, mkdirat,
        open, openat, renameat, statat, symlinkat, unlinkat,
    },
    io::Errno,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{Read, Write},
    os::unix::fs::DirBuilderExt,
    path::{Path, PathBuf},
    sync::Arc,
};
use uuid::Uuid;

const DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const REPLACED: &str = "Die Projektdatei wurde inzwischen ersetzt.";

/// The components of a relative project path.
pub(crate) fn relative(value: &str) -> Outcome<Vec<&str>> {
    if value.is_empty() || value.contains('\0') {
        return Err(Failure::http(
            422,
            "Bitte einen relativen Projektpfad angeben.",
        ));
    }
    transfer::components(value)
        .ok_or_else(|| Failure::http(422, "Der Pfad liegt außerhalb des Projekts."))
}

fn hex(hash: Sha256) -> String {
    hash.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

fn folder(path: &Path) -> Outcome<()> {
    Ok(std::fs::DirBuilder::new().mode(0o700).create(path)?)
}

const CLONE: &str = "Das Repository wurde nicht geklont. Prüfe die Adresse und bei einem privaten Repository Benutzername und Token.";

pub(crate) struct Repository {
    pub(crate) root: PathBuf,
    pub(crate) saved: PathBuf,
    pub(crate) working: PathBuf,
    /// The head the database owns for this request; absent, the project's own branch decides.
    pub(crate) saved_head: Option<String>,
    git: Arc<Git>,
}

impl Repository {
    pub(crate) fn new(root: &Path, git: Arc<Git>, saved_head: Option<String>) -> Self {
        Self {
            root: root.into(),
            saved: root.join("saved"),
            working: root.join("working"),
            saved_head,
            git,
        }
    }

    /// The project's exclusive lock, held until the returned descriptor is dropped.
    pub(crate) fn locked(&self, initializing: bool) -> Outcome<OwnedFd> {
        if !std::fs::symlink_metadata(&self.root).is_ok_and(|info| info.is_dir()) {
            return Err(Failure::http(409, "Das Projekt ist noch nicht geöffnet."));
        }
        let lock = open(
            self.root.join(".lock"),
            OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::from_raw_mode(0o600),
        )?;
        flock(&lock, FlockOperation::LockExclusive)?;
        if !initializing && !self.root.join(".ready").is_file() {
            return Err(Failure::http(409, "Das Projekt wird noch importiert."));
        }
        Ok(lock)
    }

    pub(crate) fn execute(&self, args: &[&str], cwd: &Path) -> Outcome<Vec<u8>> {
        self.git.execute(args, cwd, &[])
    }

    fn git(&self, cwd: &Path, args: &[&str], index: Option<&Path>) -> Outcome<String> {
        let (saved, working) = (
            format!("--git-dir={}", self.saved.display()),
            format!("--work-tree={}", self.working.display()),
        );
        let mut command = vec![
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "user.name=Lumen",
            "-c",
            "user.email=code@lumen.invalid",
            &saved,
            &working,
        ];
        command.extend(args);
        let env = index
            .map(|index| vec![("GIT_INDEX_FILE", index.display().to_string())])
            .unwrap_or_default();
        let output = self.git.execute(&command, cwd, &env)?;
        Ok(String::from_utf8_lossy(&output).trim().to_owned())
    }

    /// Create the project: empty, cloned from an HTTPS remote, or from an uploaded folder archive. `access` is the
    /// person's user name and token for the remote's host; it is part of neither the project nor the import note.
    pub(crate) fn create(
        &self,
        remote: Option<&str>,
        archive: Option<&mut dyn Read>,
        access: Option<(&str, &str)>,
    ) -> Outcome<String> {
        if let Some(remote) = remote {
            let valid = reqwest::Url::parse(remote).is_ok_and(|url| {
                url.scheme() == "https"
                    && url.host_str().is_some_and(|host| !host.is_empty())
                    && url.username().is_empty()
                    && url.password().is_none()
                    && url.fragment().is_none()
            });
            if !valid {
                return Err(Failure::http(
                    422,
                    "Bitte eine HTTPS-Git-Adresse ohne eingebettete Zugangsdaten angeben.",
                ));
            }
        }
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&self.root)?;
        let _lock = self.locked(true)?;
        let intent = self.root.join(".create.json");
        let description = if archive.is_some() {
            json!({"imported":true})
        } else {
            json!({"remote":remote})
        };
        if intent.exists()
            && serde_json::from_slice::<Value>(&std::fs::read(&intent)?)
                .ok()
                .as_ref()
                != Some(&description)
        {
            return Err(Failure::http(
                409,
                "Dieser Import wurde bereits anders begonnen.",
            ));
        }
        let ready = self.root.join(".ready");
        if ready.is_file() {
            return Ok(std::fs::read_to_string(ready)?.trim().to_owned());
        }
        if !intent.exists() {
            for entry in std::fs::read_dir(&self.root)? {
                if entry?.file_name() != ".lock" {
                    return Err(Failure::http(
                        409,
                        "Vorhandene Projektdateien ohne Importbeleg werden nicht ersetzt.",
                    ));
                }
            }
        }
        std::fs::write(&intent, super::python(&description))?;
        // Only an unfinished, identical import can reach this reset; file writes require .ready.
        for path in [&self.saved, &self.working] {
            if path.exists() {
                std::fs::remove_dir_all(path)?;
            }
            folder(path)?;
        }
        let (saved, working) = (
            self.saved.display().to_string(),
            self.working.display().to_string(),
        );
        if let Some(remote) = remote {
            let sign_in = access
                .and_then(|(username, token)| {
                    let url = reqwest::Url::parse(remote).ok()?;
                    let host = url.origin().ascii_serialization();
                    Some(super::git::sign_in(&host, username, token))
                })
                .unwrap_or_default();
            self.git
                .execute(
                    &[
                        "git",
                        "-c",
                        "core.hooksPath=/dev/null",
                        "clone",
                        "--",
                        remote,
                        &working,
                    ],
                    &self.root,
                    &sign_in,
                )
                .map_err(|_| {
                    // Nothing was imported: a corrected address or another way to start stays possible. The note goes last.
                    if [&self.working, &self.saved]
                        .iter()
                        .all(|path| std::fs::remove_dir_all(path).is_ok())
                    {
                        let _ = std::fs::remove_file(&intent);
                    }
                    Failure::http(409, CLONE)
                })?;
        }
        if let Some(archive) = archive {
            self.unpack(archive)?;
        }
        self.execute(
            &["git", "init", "--bare", "--initial-branch=lumen", &saved],
            &self.root,
        )?;
        self.git(&self.working, &["read-tree", "--empty"], None)?;
        self.git(&self.working, &["add", "--all"], None)?;
        let tree = self.git(&self.working, &["write-tree"], None)?;
        let commit = self.git(
            &self.saved,
            &["commit-tree", &tree, "-m", "Projekt erstellt"],
            None,
        )?;
        self.git(
            &self.saved,
            &["update-ref", "refs/heads/lumen", &commit],
            None,
        )?;
        std::fs::write(ready, &commit)?;
        Ok(commit)
    }

    /// The import has no engine yet. Every parent is still opened without following links.
    fn unpack(&self, source: &mut dyn Read) -> Outcome<()> {
        let mut archive = tar::Archive::new(source);
        let mut directories = Vec::new();
        for entry in archive.entries()? {
            let mut entry = entry?;
            let (name, kind, mode) = transfer::member(&entry)?;
            let name = name.strip_prefix("./").unwrap_or(&name);
            if matches!(name, "" | ".") {
                continue;
            }
            let (parent, leaf) = self.parent(name, true)?;
            match kind {
                Some(Member::Directory) => {
                    transfer::directory(&parent, leaf)?;
                    directories.push((name.to_owned(), mode));
                }
                Some(Member::File) => transfer::file(&parent, leaf, &mut entry, mode)?,
                Some(Member::Link(target)) => symlinkat(&*target, &parent, leaf)?,
                None => {
                    return Err(Failure::http(
                        422,
                        "Der Ordner enthält einen nicht unterstützten Dateityp.",
                    ));
                }
            }
        }
        for (name, mode) in directories.iter().rev() {
            let (parent, leaf) = self.parent(name, false)?;
            // The archive's folder rights, but the runtime keeps entering its own folders; a folder it could
            // no longer list would drop out of every later snapshot and export.
            fchmod(
                openat(&parent, leaf, DIRECTORY, Mode::empty())?,
                Mode::from_raw_mode(*mode | 0o700),
            )?;
        }
        // Consume the upload's end before the imported tree is published.
        std::io::copy(&mut archive.into_inner(), &mut std::io::sink())?;
        Ok(())
    }

    /// The folder that holds `value`, reached without following a link, and the last component.
    pub(crate) fn parent<'a>(&self, value: &'a str, create: bool) -> Outcome<(OwnedFd, &'a str)> {
        let parts = relative(value)?;
        let mut descriptor = open(&self.working, DIRECTORY, Mode::empty())?;
        let unsafe_path =
            |_| Failure::http(409, "Der Projektpfad ist nicht mehr sicher erreichbar.");
        for component in &parts[..parts.len() - 1] {
            if create {
                match mkdirat(&descriptor, *component, Mode::from_raw_mode(0o700)) {
                    Ok(()) | Err(Errno::EXIST) => {}
                    Err(error) => return Err(unsafe_path(error)),
                }
            }
            descriptor =
                openat(&descriptor, *component, DIRECTORY, Mode::empty()).map_err(|error| {
                    match error {
                        // Gone is not unsafe: the page keeps what she wrote for a file below a folder that is gone.
                        Errno::NOENT => Failure::Missing,
                        _ => unsafe_path(error),
                    }
                })?;
        }
        Ok((descriptor, parts[parts.len() - 1]))
    }

    fn open_file(&self, parent: &OwnedFd, leaf: &str) -> Outcome<OwnedFd> {
        openat(
            parent,
            leaf,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|error| match error {
            Errno::NOENT => Failure::Missing,
            _ => Failure::http(409, REPLACED),
        })
    }

    /// One regular project file, opened without following a link.
    pub(crate) fn source(&self, name: &str) -> Outcome<File> {
        let (parent, leaf) = self.parent(name, false)?;
        let source = File::from(self.open_file(&parent, leaf)?);
        if FileType::from_raw_mode(fstat(&source)?.st_mode) != FileType::RegularFile {
            return Err(Failure::http(
                422,
                "Dieser Projektpfad ist keine reguläre Datei.",
            ));
        }
        Ok(source)
    }

    pub(crate) fn read(&self, name: &str) -> Outcome<Vec<u8>> {
        let mut content = Vec::new();
        self.source(name)?.read_to_end(&mut content)?;
        Ok(content)
    }

    /// Replace a file's content if it still has the expected digest; an interrupted upload changes nothing.
    pub(crate) fn write(
        &self,
        name: &str,
        content: &mut dyn Read,
        expected: Option<&str>,
        executable: Option<bool>,
    ) -> Outcome<String> {
        let _lock = self.locked(false)?;
        let (parent, leaf) = self.parent(name, true)?;
        let current = || -> Outcome<Option<String>> {
            let mut source = match self.open_file(&parent, leaf) {
                Ok(descriptor) => File::from(descriptor),
                Err(Failure::Missing) => return Ok(None),
                Err(error) => return Err(error),
            };
            let info = fstat(&source)?;
            if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile || info.st_nlink != 1
            {
                return Err(Failure::http(409, REPLACED));
            }
            let mut hash = Sha256::new();
            super::hash_from(&mut source, &mut hash)?;
            Ok(Some(hex(hash)))
        };
        if current()?.as_deref() != expected {
            return Err(Failure::http(
                409,
                "Die Datei wurde inzwischen geändert. Bitte neu laden.",
            ));
        }
        let temporary = format!(".lumen-write-{}", Uuid::new_v4().simple());
        let written = (|| -> Outcome<String> {
            let mut output = File::from(openat(
                &parent,
                &*temporary,
                OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::from_raw_mode(0o600),
            )?);
            let mode = match (executable, statat(&parent, leaf, AtFlags::SYMLINK_NOFOLLOW)) {
                (Some(true), _) => 0o700,
                (Some(false), _) | (None, Err(Errno::NOENT)) => 0o600,
                (None, Ok(info)) => info.st_mode & 0o7777,
                (None, Err(error)) => return Err(error.into()),
            };
            fchmod(&output, Mode::from_raw_mode(mode))?;
            let mut hash = Sha256::new();
            let mut buffer = vec![0; 65536];
            loop {
                let size = content.read(&mut buffer)?;
                if size == 0 {
                    break;
                }
                output.write_all(&buffer[..size])?;
                hash.update(&buffer[..size]);
            }
            output.flush()?;
            fsync(&output)?;
            if current()?.as_deref() != expected {
                return Err(Failure::http(
                    409,
                    "Die Datei wurde während des Speicherns geändert.",
                ));
            }
            renameat(&parent, &*temporary, &parent, leaf)?;
            fsync(&parent)?;
            Ok(hex(hash))
        })();
        let _ = unlinkat(&parent, &*temporary, AtFlags::empty());
        written
    }

    /// The entries of one project folder, folders first.
    pub(crate) fn list(&self, name: &str) -> Outcome<Vec<Value>> {
        let inside = if name.is_empty() {
            ".lumen-directory".to_owned()
        } else {
            format!("{name}/.lumen-directory")
        };
        let (folder, _) = self.parent(&inside, false)?;
        let mut entries = Vec::new();
        for entry in rustix::fs::Dir::read_from(&folder)? {
            let entry = entry?;
            let leaf = entry.file_name().to_string_lossy().into_owned();
            if matches!(leaf.as_str(), "." | ".." | ".git") {
                continue;
            }
            let info = statat(&folder, entry.file_name(), AtFlags::SYMLINK_NOFOLLOW)?;
            let kind = FileType::from_raw_mode(info.st_mode);
            entries.push((
                kind != FileType::Directory,
                leaf,
                kind == FileType::Symlink,
                info.st_size,
            ));
        }
        entries.sort();
        Ok(entries
            .into_iter()
            .map(|(file, name, symlink, size)| {
                json!({"name":name,"directory":!file,"symlink":symlink,"size":size})
            })
            .collect())
    }

    pub(crate) fn head(&self) -> Outcome<String> {
        match &self.saved_head {
            Some(head) => Ok(head.clone()),
            None => self.git(&self.saved, &["rev-parse", "HEAD"], None),
        }
    }

    /// The tree of the working folder as it is now, written without touching the project's own index.
    pub(crate) fn tree(&self) -> Outcome<String> {
        let folder = self.root.join("tmp");
        if !folder.is_dir() {
            self::folder(&folder)?;
        }
        let index = folder.join(format!("review-index-{}", Uuid::new_v4().simple()));
        let tree = (|| {
            self.git(&self.working, &["read-tree", &self.head()?], Some(&index))?;
            self.git(&self.working, &["add", "--all"], Some(&index))?;
            self.git(&self.working, &["write-tree"], Some(&index))
        })();
        let _ = std::fs::remove_file(index);
        tree
    }

    pub(crate) fn changes(&self) -> Outcome<bool> {
        let saved = self.git(
            &self.saved,
            &["rev-parse", &format!("{}^{{tree}}", self.head()?)],
            None,
        )?;
        Ok(saved != self.tree()?)
    }

    pub(crate) fn diff_stream(&self, tree: &str) -> Outcome<Running> {
        if !(40..=64).contains(&tree.len())
            || !tree.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err(Failure::http(422, "Ungültige Prüffassung."));
        }
        self.git.stream(
            &[
                "git",
                &format!("--git-dir={}", self.saved.display()),
                &format!("--work-tree={}", self.working.display()),
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                &self.head()?,
                tree,
                "--",
            ],
            &self.working,
            &[],
        )
    }

    /// One page of the review diff from a byte position.
    pub(crate) fn diff(&self, tree: &str, offset: u64) -> Outcome<Value> {
        const LIMIT: usize = 65536;
        let mut stream = self.diff_stream(tree)?;
        let (mut position, mut output) = (0u64, Vec::new());
        while let Some(chunk) = stream.chunk()? {
            let following = position + chunk.len() as u64;
            if following > offset {
                output.extend_from_slice(&chunk[offset.saturating_sub(position) as usize..]);
            }
            position = following;
            if output.len() > LIMIT {
                break;
            }
        }
        let more = output.len() > LIMIT;
        output.truncate(LIMIT);
        Ok(json!({
            "output":String::from_utf8_lossy(&output),
            "offset":offset,
            "next":more.then_some(offset + LIMIT as u64),
        }))
    }

    /// Save the reviewed working tree as the next version.
    pub(crate) fn apply(
        &self,
        expected_head: &str,
        expected_tree: Option<&str>,
    ) -> Outcome<String> {
        let _lock = self.locked(false)?;
        if self.head()? != expected_head {
            return Err(Failure::http(
                409,
                "Die gespeicherte Fassung wurde inzwischen geändert.",
            ));
        }
        let tree = self.tree()?;
        if expected_tree.is_some_and(|expected| expected != tree) {
            return Err(Failure::http(
                409,
                "Die Prüffassung wurde inzwischen geändert. Bitte erneut prüfen.",
            ));
        }
        let following = self.git(
            &self.working,
            &[
                "commit-tree",
                &tree,
                "-p",
                expected_head,
                "-m",
                "Geprüfte Änderungen",
            ],
            None,
        )?;
        self.git(
            &self.saved,
            &[
                "update-ref",
                &format!("refs/lumen-history/{following}"),
                &following,
            ],
            None,
        )?;
        if self.saved_head.is_none() {
            self.git(
                &self.saved,
                &["update-ref", "refs/heads/lumen", &following, expected_head],
                None,
            )?;
        }
        Ok(following)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};

    fn project() -> (tempfile::TempDir, Repository) {
        let root = tempfile::tempdir().expect("root");
        let folder = root.path().join("actor/project");
        let repository = Repository::new(&folder, Git::new(root.path()), None);
        (root, repository)
    }

    fn status(result: Outcome<impl Sized>) -> u16 {
        match result {
            Err(Failure::Http(status, _)) => status,
            Err(other) => panic!("unexpected failure {other:?}"),
            Ok(_) => panic!("unexpected success"),
        }
    }

    fn write(
        repo: &Repository,
        name: &str,
        content: &[u8],
        expected: Option<&str>,
    ) -> Outcome<String> {
        repo.write(name, &mut &content[..], expected, None)
    }

    fn digest(content: &[u8]) -> String {
        let mut hash = Sha256::new();
        hash.update(content);
        hex(hash)
    }

    #[test]
    fn folder_import_keeps_empty_folders_modes_and_links_and_stays_inside() {
        let (root, repo) = project();
        let mut archive = tar::Builder::new(Vec::new());
        let entry = |kind, mode, size| {
            let mut header = tar::Header::new_gnu();
            header.set_entry_type(kind);
            header.set_mode(mode);
            header.set_size(size);
            header
        };
        archive
            .append_data(
                &mut entry(tar::EntryType::Directory, 0o755, 0),
                "empty",
                std::io::empty(),
            )
            .expect("folder");
        archive
            .append_data(
                &mut entry(tar::EntryType::Regular, 0o755, 10),
                "./start.sh",
                &b"#!/bin/sh\n"[..],
            )
            .expect("file");
        archive
            .append_link(
                &mut entry(tar::EntryType::Symlink, 0o777, 0),
                "start",
                "start.sh",
            )
            .expect("link");
        let data = archive.into_inner().expect("tar");
        repo.create(None, Some(&mut data.as_slice()), None)
            .expect("import");
        assert!(repo.working.join("empty").is_dir());
        assert_ne!(
            std::fs::metadata(repo.working.join("start.sh"))
                .expect("file")
                .permissions()
                .mode()
                & 0o111,
            0
        );
        assert_eq!(
            std::fs::read_link(repo.working.join("start")).expect("link"),
            Path::new("start.sh")
        );

        let outside = tempfile::tempdir().expect("outside");
        let escape = Repository::new(
            &root.path().join("actor/escape"),
            Git::new(root.path()),
            None,
        );
        let mut archive = tar::Builder::new(Vec::new());
        archive
            .append_link(
                &mut entry(tar::EntryType::Symlink, 0o777, 0),
                "outside",
                outside.path(),
            )
            .expect("link");
        archive
            .append_data(
                &mut entry(tar::EntryType::Regular, 0o644, 1),
                "outside/escape",
                &b"x"[..],
            )
            .expect("file");
        let data = archive.into_inner().expect("tar");
        assert_eq!(
            status(escape.create(None, Some(&mut data.as_slice()), None)),
            409
        );
        assert!(!outside.path().join("escape").exists());
        assert!(!escape.root.join(".ready").exists());
    }

    #[test]
    fn candidate_never_changes_the_saved_head_until_explicit_apply() {
        let (_root, repo) = project();
        let initial = repo.create(None, None, None).expect("create");
        write(&repo, "main.py", b"print(1)\n", None).expect("write");
        for index in 0..30 {
            write(
                &repo,
                &format!("src/modules/{index}.txt"),
                b"content\n",
                None,
            )
            .expect("module");
        }
        assert_eq!(repo.list("src/modules").expect("list").len(), 30);
        assert_eq!(repo.list("").expect("root")[0]["name"], "src");
        assert_eq!(repo.head().expect("head"), initial);
        assert!(repo.changes().expect("changes"));
        let previous = repo.apply(&initial, None).expect("apply");
        assert!(previous != initial && !repo.changes().expect("clean"));
        write(
            &repo,
            "main.py",
            b"print(2)\n",
            Some(&digest(b"print(1)\n")),
        )
        .expect("edit");
        assert_eq!(status(repo.apply(&initial, None)), 409);
        assert_eq!(repo.head().expect("head"), previous);
        assert_eq!(repo.read("main.py").expect("read"), b"print(2)\n");
        // An identical initialisation retry keeps the files; a different one is refused.
        assert_eq!(repo.create(None, None, None).expect("retry"), initial);
        assert_eq!(
            status(repo.create(Some("https://example.invalid/other.git"), None, None)),
            409
        );
        assert_eq!(
            status(repo.create(Some("https://user@example.invalid/x.git"), None, None)),
            422
        );
        assert_eq!(repo.read("main.py").expect("kept"), b"print(2)\n");
    }

    #[test]
    fn stale_or_interrupted_write_preserves_the_previous_file() {
        struct Broken(bool);
        impl Read for Broken {
            fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
                if std::mem::replace(&mut self.0, true) {
                    return Err(std::io::Error::other("synthetic interrupted upload"));
                }
                buffer[..7].copy_from_slice(b"partial");
                Ok(7)
            }
        }
        let (_root, repo) = project();
        repo.create(None, None, None).expect("create");
        write(&repo, "main.txt", b"original", None).expect("write");
        assert_eq!(
            status(write(&repo, "main.txt", b"wrong", Some(&"0".repeat(64)))),
            409
        );
        assert!(matches!(
            repo.write(
                "main.txt",
                &mut Broken(false),
                Some(&digest(b"original")),
                None
            ),
            Err(Failure::Io(_))
        ));
        assert_eq!(repo.read("main.txt").expect("read"), b"original");
        assert_eq!(repo.list("").expect("list").len(), 1);
        for path in [
            "../other.txt",
            "/etc/passwd",
            "src/../../other",
            "src//main.py",
        ] {
            assert_eq!(status(write(&repo, path, b"no", None)), 422, "{path}");
        }
        write(&repo, r"src/example\name.txt", b"actual file", None).expect("backslash");
        assert!(repo.working.join(r"src/example\name.txt").is_file());
        let large = vec![b'x'; 10 * 1024 * 1024];
        assert_eq!(
            write(&repo, "assets/large.bin", &large, None).expect("large"),
            digest(&large)
        );
        repo.apply(
            &repo.head().expect("head"),
            Some(&repo.tree().expect("tree")),
        )
        .expect("apply");
    }

    #[test]
    fn external_symlink_cannot_be_read_or_overwritten() {
        let (root, repo) = project();
        repo.create(None, None, None).expect("create");
        let outside = root.path().join("outside.txt");
        std::fs::write(&outside, "private").expect("outside");
        symlink(&outside, repo.working.join("outside")).expect("link");
        assert_eq!(status(repo.read("outside")), 409);
        assert_eq!(status(write(&repo, "outside", b"overwrite", None)), 409);
        assert_eq!(std::fs::read_to_string(outside).expect("kept"), "private");
        assert!(matches!(repo.read("absent.txt"), Err(Failure::Missing)));
    }

    #[test]
    fn a_folder_that_is_gone_is_missing_and_anything_in_its_place_stays_refused() {
        let (root, repo) = project();
        repo.create(None, None, None).expect("create");
        assert!(matches!(repo.list("gone"), Err(Failure::Missing)));
        assert!(matches!(repo.read("gone/notes.txt"), Err(Failure::Missing)));
        assert!(matches!(
            repo.read("gone/deeper/notes.txt"),
            Err(Failure::Missing)
        ));
        symlink(root.path(), repo.working.join("link")).expect("link");
        write(&repo, "file", b"x", None).expect("file");
        for name in ["link", "file"] {
            assert_eq!(status(repo.list(name)), 409, "{name}");
            assert_eq!(
                status(repo.read(&format!("{name}/notes.txt"))),
                409,
                "{name}"
            );
        }
    }

    #[test]
    fn review_contains_untracked_files_and_rejects_a_changed_tree() {
        let (_root, repo) = project();
        let head = repo.create(None, None, None).expect("create");
        write(&repo, "new.txt", b"reviewed\n", None).expect("write");
        let reviewed = repo.tree().expect("tree");
        assert!(
            repo.diff(&reviewed, 0).expect("diff")["output"]
                .as_str()
                .is_some_and(|output| output.contains("+reviewed"))
        );
        assert_eq!(status(repo.diff("not-a-tree", 0)), 422);
        write(&repo, "later.txt", b"not reviewed\n", None).expect("later");
        assert_eq!(status(repo.apply(&head, Some(&reviewed))), 409);
        assert_eq!(repo.head().expect("head"), head);
        // The project's own Git history and index are not touched by a review.
        repo.execute(
            &["git", "init", "--initial-branch=my-branch"],
            &repo.working,
        )
        .expect("init");
        write(&repo, "staged.txt", b"keep staged\n", None).expect("staged");
        repo.execute(&["git", "add", "staged.txt"], &repo.working)
            .expect("add");
        let before = (
            repo.read(".git/index").expect("index"),
            repo.read(".git/HEAD").expect("head"),
        );
        repo.apply(&head, Some(&repo.tree().expect("tree")))
            .expect("apply");
        assert_eq!(
            before,
            (
                repo.read(".git/index").expect("index"),
                repo.read(".git/HEAD").expect("head")
            )
        );
    }

    #[test]
    fn database_owned_head_does_not_move_the_project_branch() {
        let (_root, repo) = project();
        let initial = repo.create(None, None, None).expect("create");
        write(&repo, "reviewed.txt", b"new source", None).expect("write");
        let request = Repository::new(&repo.root, repo.git.clone(), Some(initial.clone()));
        let result = request
            .apply(&initial, Some(&request.tree().expect("tree")))
            .expect("apply");
        assert_ne!(result, initial);
        assert_eq!(repo.head().expect("head"), initial);
        let published = Repository::new(&repo.root, repo.git.clone(), Some(result));
        assert!(!published.changes().expect("changes"));
    }
}
