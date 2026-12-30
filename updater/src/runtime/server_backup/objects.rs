//! Files in external storage (S3 or a mounted folder) go into the repository in portions of their own: snapshots
//! tagged `part:objects` that belong to no run. No stand owns them, retention leaves them, and a first pass that was
//! cut off goes on where it was. A path names the bytes: `objects/<destination>/<digest of size, hash and
//! header>/<key>`. Only the application holds the storage credentials and hands the stored bytes out, checked
//! against its catalogue (`update-probe server-objects`).
use super::*;
use crate::object_format;
use std::os::unix::fs::{DirBuilderExt, MetadataExt};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, BufReader};

pub(super) const PART: &str = "objects";
/// The work folder, unless `LUMEN_BACKUP_WORK_BYTES` in the installation's `.env` says otherwise. It limits how much
/// lies on the disk at once, not how large a file may be: a larger one goes to the repository as it is read.
const WORK: u64 = 5 << 30;
const WORK_SETTING: &str = "LUMEN_BACKUP_WORK_BYTES=";
/// With less free than that, portions get smaller, but not so small that every file is a snapshot of its own.
const LEAST: u64 = 256 << 20;
const BACKEND: &str = "/usr/local/bin/lumen-backend";

/// One object of the catalogue.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(from = "(String, String, u64, String, Option<String>)")]
pub(super) struct Wanted {
    pub target: String,
    pub key: String,
    pub size: u64,
    pub sha256: String,
    pub header: Option<String>,
}
impl From<(String, String, u64, String, Option<String>)> for Wanted {
    fn from(
        (target, key, size, sha256, header): (String, String, u64, String, Option<String>),
    ) -> Self {
        Self {
            target,
            key,
            size,
            sha256,
            header,
        }
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}
fn digest(text: &str) -> String {
    hex(ring::digest::digest(&ring::digest::SHA256, text.as_bytes()).as_ref())
}
/// Where a destination a restore brought back keeps an object, below the installation.
pub(super) fn held_path(target: &str, key: &str) -> String {
    format!("app/held/{target}/{}", digest(key))
}

impl Wanted {
    /// Where the bytes lie in the repository.
    pub(super) fn path(&self) -> String {
        let header = self.header.as_deref().unwrap_or("");
        let identity = digest(&format!("{}\n{}\n{header}", self.size, self.sha256));
        format!("objects/{}/{identity}/{}", self.target, self.key)
    }
    pub(super) fn stored(&self) -> u64 {
        if self.header.is_some() {
            object_format::stored(self.size)
        } else {
            self.size
        }
    }
    /// The names become paths here and on a restore.
    fn safe(&self) -> bool {
        !self.target.contains('/')
            && inventory::relative(&self.target)
            && inventory::relative(&self.key)
    }
    fn request(&self) -> String {
        json!([self.target, self.key, self.size, self.sha256, self.header]).to_string()
    }
}

/// Path in the repository to the snapshot holding it and its size.
pub(super) type Stored = BTreeMap<String, (String, u64)>;
pub(super) fn holds(stored: &Stored, object: &Wanted) -> bool {
    stored
        .get(&object.path())
        .is_some_and(|(_, size)| *size == object.stored())
}

/// restic 0.19 writes a tree it cannot read into its JSON answer, in two lines. What lies in it is not listed, so it
/// is not stored: the next night brings it again, and a restore names what it cannot give back.
fn without_warnings(mut answer: String) -> String {
    while let Some(start) = answer.find("Unable to load tree ") {
        let end = answer[start..]
            .match_indices('\n')
            .nth(1)
            .map_or(answer.len(), |(at, _)| start + at + 1);
        answer.replace_range(start..end, "");
    }
    answer
}

/// The object the application stopped at is left out of this run; after three in a row without an answer, the whole
/// destination is: one unreadable file must not keep the others out night after night.
fn unanswered(object: &Wanted, failures: &mut u8, given_up: &mut BTreeSet<String>) {
    given_up.insert(object.path());
    *failures = failures.saturating_add(1);
    if *failures >= 3 {
        given_up.insert(object.target.clone());
    }
}

/// What a run has learnt of external storage, from its first pass to its last.
pub(super) struct Reading {
    /// Destinations and paths that could not be read; what is missing then is named as a gap.
    pub(super) given_up: BTreeSet<String>,
    /// The stand is due then: nothing more is started, as soon as something has come.
    due: tokio::time::Instant,
    came: bool,
    /// Destinations that was too late for.
    pub(super) late: BTreeSet<String>,
}
impl Reading {
    pub(super) fn new(patience: Duration) -> Self {
        Self {
            given_up: BTreeSet::new(),
            due: tokio::time::Instant::now() + patience,
            came: false,
            late: BTreeSet::new(),
        }
    }
    fn too_late(&mut self, target: &str) -> bool {
        let late = self.came && tokio::time::Instant::now() >= self.due;
        if late {
            self.late.insert(target.into());
        }
        late
    }
}

impl ResticRepo<'_> {
    pub(super) async fn stored_objects(&self) -> Result<Stored> {
        #[derive(Deserialize)]
        struct Found {
            snapshot: String,
            matches: Vec<Match>,
        }
        #[derive(Deserialize)]
        struct Match {
            path: String,
            #[serde(rename = "type")]
            kind: String,
            #[serde(default)]
            size: u64,
        }
        let tags = format!("lumen-server,part:{PART}");
        let out = self
            .restic(&["find", "--host", &self.sheet.host, "--tag", &tags, "*"])
            .await?;
        // the whole answer at once, about 800 bytes an object; read it in pieces when that gets too much.
        let found: Vec<Found> = serde_json::from_str(&without_warnings(out))
            .ok()
            .context(DIFFERENT)?;
        let mut stored = Stored::new();
        for snapshot in found {
            for file in snapshot.matches {
                if file.kind == "file"
                    && let Some(path) = file.path.strip_prefix('/')
                {
                    stored.insert(path.to_owned(), (snapshot.snapshot.clone(), file.size));
                }
            }
        }
        Ok(stored)
    }

    /// One folder per repository: destinations are saved at the same time.
    pub(super) fn work(&self) -> PathBuf {
        self.runtime
            .backup_dir()
            .join(format!("{}.work", self.sheet.repository))
    }

    async fn work_limit(&self) -> Result<u64> {
        let set = if self.runtime.cluster.is_some() {
            std::env::var("LUMEN_BACKUP_WORK_BYTES")
                .ok()
                .and_then(|s| s.parse().ok())
                .filter(|b| *b > 0)
        } else {
            fs::read_to_string(self.runtime.root.join(".env"))
                .ok()
                .and_then(|env| {
                    env.lines().find_map(|line| {
                        line.strip_prefix(WORK_SETTING)?
                            .trim()
                            .trim_matches('"')
                            .parse()
                            .ok()
                    })
                })
        }
        .unwrap_or(WORK);
        // Only what is really free. A disk that cannot be measured is not a full one: that ends the run.
        let Err(error) = self.reserve(BTreeMap::from([("updater", set)])).await else {
            return Ok(set);
        };
        let Some(missing) = error.downcast_ref::<restore::MissingSpace>() else {
            return Err(error);
        };
        Ok(set.saturating_sub(missing.0).max(LEAST.min(set)))
    }

    /// Brings what the repository lacks of `wanted` into it, until the stand is due: the next run goes on. Returns the
    /// bytes asked for.
    pub(super) async fn fetch(
        &self,
        wanted: &[Wanted],
        stored: &Stored,
        reading: &mut Reading,
    ) -> Result<u64> {
        let missing: Vec<&Wanted> = wanted
            .iter()
            .filter(|object| {
                object.safe()
                    && !reading.given_up.contains(&object.target)
                    && !reading.given_up.contains(&object.path())
                    && !holds(stored, object)
            })
            .collect();
        if missing.is_empty() {
            return Ok(0);
        }
        self.progress(PART, 0, 0)?;
        let limit = self.work_limit().await?;
        let work = self.work();
        let mut total = 0;
        for group in missing.chunk_by(|a, b| a.target == b.target) {
            let target = &group[0].target;
            let (small, large): (Vec<&Wanted>, Vec<&Wanted>) =
                group.iter().copied().partition(|o| o.stored() <= limit);
            let mut portions: Vec<Vec<&Wanted>> = Vec::new();
            let mut bytes = 0;
            for object in small {
                if portions.is_empty() || bytes + object.stored() > limit {
                    portions.push(Vec::new());
                    bytes = 0;
                }
                bytes += object.stored();
                portions.last_mut().unwrap().push(object);
            }
            let mut failures = 0;
            for batch in &portions {
                if reading.too_late(target) {
                    break;
                }
                total += batch.iter().map(|o| o.stored()).sum::<u64>();
                self.portion(&work, batch, &mut failures, &mut reading.given_up)
                    .await?;
                reading.came = true;
            }
            for object in large {
                if reading.given_up.contains(target) || reading.too_late(target) {
                    break;
                }
                total += object.stored();
                if self.streamed(object).await.is_ok() {
                    failures = 0;
                } else {
                    unanswered(object, &mut failures, &mut reading.given_up);
                }
                reading.came = true;
            }
        }
        if work.try_exists()? {
            fs::remove_dir_all(&work)?;
        }
        Ok(total)
    }

    /// Reads the objects of one destination into the work folder and saves what came as one snapshot.
    async fn portion(
        &self,
        work: &Path,
        batch: &[&Wanted],
        failures: &mut u8,
        given_up: &mut BTreeSet<String>,
    ) -> Result<()> {
        if work.try_exists()? {
            fs::remove_dir_all(work)?;
        }
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(work)?;
        let mut rest = batch;
        while let Some(first) = rest.first() {
            if given_up.contains(&first.target) {
                break;
            }
            let mut answered = 0;
            let whole = self.receive(work, rest, &mut answered, given_up).await?;
            if answered > 0 {
                *failures = 0;
            }
            if whole {
                break;
            }
            if let Some(object) = rest.get(answered) {
                unanswered(object, failures, given_up);
            }
            rest = rest.get(answered + 1..).unwrap_or_default();
        }
        if work.join(PART).try_exists()? {
            self.upload(None, PART, work, &[PART], None).await?;
        }
        Ok(())
    }

    /// Writes what the application answers for `batch` into the work folder and counts the answers; only whole,
    /// checked files stay. `false` once it stops answering; an error is one of this disk.
    async fn receive(
        &self,
        work: &Path,
        batch: &[&Wanted],
        answered: &mut usize,
        given_up: &mut BTreeSet<String>,
    ) -> Result<bool> {
        let mut child = self
            .runtime
            .service_command("api", &[BACKEND, "update-probe", "server-objects"])?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let requests: String = batch.iter().map(|o| o.request() + "\n").collect();
        let mut input = child.stdin.take().unwrap();
        let mut answers = BufReader::new(child.stdout.take().unwrap());
        // Only a stall ends it: a large file on a slow line takes as long as it takes.
        let stall = self.runtime.minute * 10;
        // What it does not take any more, it does not answer either.
        let write = async move {
            let _ = input.write_all(requests.as_bytes()).await;
        };
        let read = async {
            let mut buffer = vec![0; 1 << 16];
            let mut line = String::new();
            macro_rules! read {
                ($from:expr) => {
                    match tokio::time::timeout(stall, $from).await {
                        Ok(Ok(count)) if count > 0 => count,
                        _ => return Ok(false),
                    }
                };
            }
            for object in batch {
                line.clear();
                read!(answers.read_line(&mut line));
                if line == "missing\n" {
                    given_up.insert(object.path());
                    *answered += 1;
                    continue;
                }
                let mut left: u64 = line.strip_suffix('\n').context(DIFFERENT)?.parse()?;
                let whole = left == object.stored();
                let path = work.join(object.path());
                fs::create_dir_all(path.parent().context(DIFFERENT)?)?;
                let part = work.join("part");
                let mut file = whole.then(|| fs::File::create(&part)).transpose()?;
                while left > 0 {
                    let room = buffer
                        .len()
                        .min(usize::try_from(left).unwrap_or(usize::MAX));
                    let count = read!(answers.read(&mut buffer[..room]));
                    if let Some(file) = &mut file {
                        file.write_all(&buffer[..count])?;
                    }
                    left -= count as u64;
                }
                line.clear();
                read!(answers.read_line(&mut line));
                ensure!(line == "ok\n" || line == "bad\n", DIFFERENT);
                if line == "ok\n" && whole {
                    fs::rename(&part, &path)?;
                } else {
                    given_up.insert(object.path());
                    if whole {
                        fs::remove_file(&part)?;
                    }
                }
                *answered += 1;
            }
            Ok::<_, anyhow::Error>(true)
        };
        // An application that stalls must not leave the requests waiting for it.
        tokio::pin!(read);
        tokio::select! {
            whole = &mut read => whole,
            () = write => read.await,
        }
    }

    /// A file larger than the work folder goes from the application into the repository without touching the disk.
    /// restic keeps nothing where the command fails.
    async fn streamed(&self, object: &Wanted) -> Result<()> {
        let command = self.runtime.service_args(
            "api",
            &[BACKEND, "update-probe", "server-objects", &object.request()],
        )?;
        let path = object.path();
        let mut args = vec!["--stdin-from-command", "--stdin-filename", &path, "--"];
        args.extend(command.iter().map(String::as_str));
        self.upload(None, PART, &self.runtime.root, &args, None)
            .await?;
        Ok(())
    }

    /// What the application's catalogue names outside right now.
    pub(super) async fn live_objects(&self) -> Result<Vec<Wanted>> {
        let rows = self
            .runtime
            .backup_sql(
                "SELECT json_build_array(o.target_id,o.key,o.size,o.sha256,encode(o.header,'hex'))
                FROM storage_objects o JOIN storage_targets t ON t.id=o.target_id
                WHERE t.kind IN ('s3','filesystem') AND t.config_cipher NOT LIKE 'held:%'
                AND o.key !~ '^backups/[^/]+/[^/]+/locks/' ORDER BY o.target_id,o.key",
            )
            .await?;
        rows.lines()
            .map(|row| serde_json::from_str(row).ok().context(DIFFERENT))
            .collect()
    }

    /// Puts the objects of a stand where the application reads them for a destination marked as held. The bytes come
    /// back under the server data; nothing is written to the storage they came from.
    pub(super) async fn restore_objects(
        &self,
        objects: &[(Wanted, String)],
        stored: &Stored,
    ) -> Result<()> {
        if objects.is_empty() {
            return Ok(());
        }
        let app = folder(&self.runtime.root, "app")?;
        let owner = fs::metadata(&app)?;
        let staging = app.join(".objects-staging");
        if staging.try_exists()? {
            fs::remove_dir_all(&staging)?;
        }
        fs::DirBuilder::new().mode(0o700).create(&staging)?;
        let mut snapshots: BTreeMap<&str, Vec<&Wanted>> = BTreeMap::new();
        for (object, snapshot) in objects {
            snapshots.entry(snapshot).or_default().push(object);
        }
        // restic matches every file of a snapshot against every line of a list: it gets the shorter one, what to take
        // or what to leave, and none where all of a portion is wanted.
        let taken: BTreeSet<String> = objects.iter().map(|(object, _)| object.path()).collect();
        let mut others: BTreeMap<&str, Vec<String>> = BTreeMap::new();
        for (path, (snapshot, _)) in stored {
            if !taken.contains(path) {
                others.entry(snapshot).or_default().push(path.clone());
            }
        }
        let list = self.runtime.private_backup_dir()?.join("restore.list");
        let own = |path: &Path| chown(path, Some(owner.uid()), Some(owner.gid()));
        for (snapshot, wanted) in snapshots {
            let from = format!("{snapshot}:/{PART}");
            let target = staging.to_str().context(DIFFERENT)?;
            let mut ways = Vec::new();
            let left = others.remove(snapshot).unwrap_or_default();
            if left.len() < wanted.len() {
                ways.push(("--exclude-file", left));
            }
            // Last, and after a failure: only with this one restic stays out of a part it cannot read and nobody wants.
            ways.push(("--include-file", wanted.iter().map(|o| o.path()).collect()));
            for (tried, (flag, paths)) in ways.iter().enumerate() {
                let lines: String = paths
                    .iter()
                    .map(|path| format!("{}\n", &path[PART.len()..]))
                    .collect();
                let mut args = vec![
                    "restore",
                    &from,
                    "--target",
                    target,
                    "--verify",
                    "--overwrite",
                    "always",
                ];
                if !lines.is_empty() {
                    atomic(&list, lines.as_bytes())?;
                    args.extend([*flag, list.to_str().context(DIFFERENT)?]);
                }
                match self.restic(&args).await {
                    Ok(_) => break,
                    Err(error) if tried + 1 == ways.len() => return Err(error),
                    Err(_) => {}
                }
            }
            // Before the next snapshot: what it brings of the same name must not replace what belongs to this one.
            for object in wanted {
                let found = staging.join(&object.path()[PART.len() + 1..]);
                let info = fs::symlink_metadata(&found)?;
                ensure!(info.is_file() && info.len() == object.stored(), DIFFERENT);
                let place = self
                    .runtime
                    .root
                    .join(held_path(&object.target, &object.key));
                let target = place.parent().context(DIFFERENT)?;
                fs::DirBuilder::new()
                    .recursive(true)
                    .mode(0o700)
                    .create(target)?;
                own(target.parent().context(DIFFERENT)?)?;
                own(target)?;
                fs::set_permissions(&found, fs::Permissions::from_mode(0o600))?;
                own(&found)?;
                fs::rename(found, place)?;
            }
        }
        if list.try_exists()? {
            fs::remove_file(&list)?;
        }
        fs::remove_dir_all(&staging)?;
        Ok(())
    }

    /// Marks the destinations whose objects came back: the application reads and writes them on this server from now
    /// on. The destination keeps its kind and its stored access.
    pub(super) async fn hold_targets(&self, objects: &[(Wanted, String)]) -> Result<()> {
        let targets: BTreeSet<&str> = objects.iter().map(|(o, _)| o.target.as_str()).collect();
        if targets.is_empty() {
            return Ok(());
        }
        let list: Vec<String> = targets.iter().map(|id| format!("'{id}'")).collect();
        // The ids passed `safe`: letters, digits, dot, dash and underscore.
        self.runtime
            .backup_sql(&format!(
                "UPDATE storage_targets SET config_cipher='held:'||config_cipher WHERE id IN ({})
                AND config_cipher<>'' AND config_cipher NOT LIKE 'held:%'",
                list.join(",")
            ))
            .await?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn what_restic_cannot_read_is_not_stored_and_does_not_break_the_answer() {
        let (rt, sheet) = crate::runtime::server_backup::schedule::tests::fixture("find-warnings");
        let id = "a".repeat(64);
        let warning = format!("Unable to load tree {id}\n ... which belongs to snapshot {id}\n");
        let answer = format!(
            r#"{warning}[{{"matches":[{{"path":"/objects/t","type":"dir"}},{{"path":"/objects/t/d/k","type":"file","size":3}}{warning}],"hits":2,"snapshot":"{id}"}}]"#
        );
        fs::write(rt.root.join("found"), answer).unwrap();
        fs::write(rt.root.join("restic"), "#!/bin/sh\ncat found\n").unwrap();
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        let stored = repo.stored_objects().await.unwrap();
        assert_eq!(stored["objects/t/d/k"], (id, 3));
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[test]
    fn a_stand_with_outside_files_says_so_and_one_without_reads_as_before() {
        // What a package from before knows of a stand; anything else makes it refuse the stand.
        let stand = json!({"origin":"","format":1,"release":{"payload":"","signature":""},"secret":"s",
            "database_bytes":1,"contract":{},"missing":[],"fallback":{}});
        let mut config: super::Configuration = serde_json::from_value(stand.clone()).unwrap();
        assert!(!config.outside);
        assert_eq!(serde_json::to_value(&config).unwrap(), stand);
        config.outside = true;
        assert_eq!(serde_json::to_value(&config).unwrap()["outside"], true);
    }

    #[test]
    fn a_path_names_the_bytes_and_the_destination() {
        let object = |target: &str, sha: &str, header: Option<&str>| Wanted {
            target: target.into(),
            key: "backups/owner/device/config".into(),
            size: 3,
            sha256: sha.into(),
            header: header.map(Into::into),
        };
        let plain = object("one", "a", None);
        assert!(
            plain.path().starts_with("objects/one/")
                && plain.path().ends_with("/backups/owner/device/config")
        );
        for other in [
            object("two", "a", None),
            object("one", "b", None),
            object("one", "a", Some("4c")),
        ] {
            assert_ne!(plain.path(), other.path());
        }
        assert!(
            plain.safe() && !object("..", "a", None).safe() && !object("a/b", "a", None).safe()
        );
        let row: Wanted = serde_json::from_str(&plain.request()).unwrap();
        assert_eq!(row, plain);
    }
}

/// Whole nights and restores with a real repository in a local folder, and stand-ins for Docker, the database and the
/// application's object command. Needs `LUMEN_TEST_RESTIC`, the restic of the update service's image.
#[cfg(test)]
mod repository_tests {
    use super::*;
    use std::sync::Arc;

    const APP: &str = include_str!("objects_docker.sh");
    const SECRET_KEY: &str = "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd";

    /// `(destination, kind, key, content, encrypted)`
    type Outside = (&'static str, &'static str, &'static str, Vec<u8>, bool);

    fn restic() -> Option<String> {
        let found = std::env::var("LUMEN_TEST_RESTIC").ok();
        if found.is_none() {
            eprintln!("LUMEN_TEST_RESTIC is not set: the repository scenario did not run");
        }
        found
    }

    fn row(object: &Outside) -> Wanted {
        let (target, _, key, content, encrypted) = object;
        let (size, header) = if *encrypted {
            let header = &content[..48];
            (object_format::size(header).unwrap(), Some(hex(header)))
        } else {
            (content.len() as u64, None)
        };
        Wanted {
            target: (*target).into(),
            key: (*key).into(),
            size,
            sha256: hex(ring::digest::digest(&ring::digest::SHA256, content).as_ref()),
            header,
        }
    }

    /// Stored form of an encrypted object of `size` bytes: header, records and their tags. The stand-in application
    /// only compares the header; whether records open is the application's own test.
    fn sealed(seed: u8, size: usize) -> Vec<u8> {
        let mut stored = bytes(seed, object_format::stored(size as u64) as usize);
        stored[..8].copy_from_slice(b"LUMOBJ01");
        stored[8..16].copy_from_slice(&(size as u64).to_be_bytes());
        stored
    }

    /// The answer of the database, ordered as the query orders it.
    fn live(outside: &[Outside]) -> String {
        let mut rows: Vec<Wanted> = outside.iter().map(row).collect();
        rows.sort_by(|a, b| (&a.target, &a.key).cmp(&(&b.target, &b.key)));
        rows.iter().map(|w| w.request() + "\n").collect()
    }

    /// What the database and the external storage hold.
    fn holding(rt: &Runtime, outside: &[Outside]) {
        let mut targets = BTreeMap::new();
        for (target, kind, _, _, _) in outside {
            targets.insert(*target, *kind);
        }
        let mut copy = String::new();
        for table in inventory::TABLES {
            let (columns, rows) = match *table {
                "storage_targets" => (
                    "id, kind, name, config_cipher",
                    targets
                        .iter()
                        .map(|(id, kind)| format!("{id}\t{kind}\tName {id}\tsealed\n"))
                        .collect::<String>(),
                ),
                "files" => (
                    "storage_target, storage_key, id, name, size, sha256",
                    outside
                        .iter()
                        .map(|object| {
                            let w = row(object);
                            format!(
                                "{0}\t{1}\t{1}\t{1}.txt\t{2}\t{3}\n",
                                w.target, w.key, w.size, w.sha256
                            )
                        })
                        .collect(),
                ),
                "storage_objects" => (
                    "target_id, key, size, sha256, header",
                    outside
                        .iter()
                        .map(|object| {
                            let w = row(object);
                            let header = w.header.map_or(r"\N".into(), |h| format!(r"\\x{h}"));
                            format!(
                                "{}\t{}\t{}\t{}\t{header}\n",
                                w.target, w.key, w.size, w.sha256
                            )
                        })
                        .collect(),
                ),
                _ => ("id", String::new()),
            };
            copy.push_str(&format!(
                "COPY public.{table} ({columns}) FROM stdin;\n{rows}\\.\n"
            ));
        }
        copy.push_str("-- PostgreSQL database dump complete\n");
        fs::write(rt.root.join("catalogue"), copy).unwrap();
        fs::write(rt.root.join("live"), live(outside)).unwrap();
        fs::write(
            rt.root.join("contract"),
            json!({"users":0,"files":outside.len()}).to_string(),
        )
        .unwrap();
        for (target, _, key, content, _) in outside {
            let path = rt.root.join("storage").join(target).join(key);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, content).unwrap();
        }
    }

    fn server(name: &str, repository: &Path, restic: &str, limit: u64) -> (Arc<Runtime>, Sheet) {
        let (mut rt, sheet) = crate::runtime::server_backup::schedule::tests::fixture(name);
        let _ = crate::runtime::server_backup::tests::installed(Arc::get_mut(&mut rt).unwrap(), 7);
        let root = rt.root.clone();
        fs::write(
            root.join(".lumen-install.json"),
            json!({"format":1,"host_dir":root,"name":"synthetic","origin":"https://a",
                "secrets":{"LUMEN_SECRET_KEY":SECRET_KEY}})
            .to_string(),
        )
        .unwrap();
        fs::write(
            root.join(".env"),
            format!("LUMEN_SECRET_KEY=\"{SECRET_KEY}\"\nLUMEN_BACKUP_WORK_BYTES={limit}\n"),
        )
        .unwrap();
        fs::write(root.join("compose.yaml"), "services:\n  api:\n").unwrap();
        for tree in ["app", "keys/meetings", "backups", "caddy-data", "db"] {
            fs::create_dir_all(root.join(tree)).unwrap();
        }
        fs::write(root.join("keys/key"), "ours").unwrap();
        fs::write(root.join("keys/meetings/key"), "ours").unwrap();
        // A sheet with access "b" is a second destination.
        let wrapper = format!(
            "#!/bin/sh\necho \"$*\" >> {0}/restic-calls\nif [ -e {0}/no-walk ]; then case \"$*\" in *:/objects*--include-file*) ;; *:/objects*) exit 1 ;; esac; fi\nr={1}\n[ \"$AWS_ACCESS_KEY_ID\" != b ] || r={1}/second\nRESTIC_REPOSITORY=$r exec {restic} \"$@\"\n",
            root.display(),
            repository.display()
        );
        fs::write(root.join("restic"), wrapper).unwrap();
        let docker = APP.replace("@ROOT@", root.to_str().unwrap());
        fs::write(root.join("docker"), docker).unwrap();
        (rt, sheet)
    }

    /// A source server with its repository; `None` without restic.
    async fn source(name: &str, limit: u64) -> Option<(Arc<Runtime>, Sheet, String, PathBuf)> {
        let restic = restic()?;
        let repository =
            std::env::temp_dir().join(format!("lumen-repo-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&repository);
        let (rt, mut sheet) = server(name, &repository, &restic, limit);
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        repo.restic(&["init"]).await.unwrap();
        let identity = repo.identity().await.unwrap();
        drop(repo);
        sheet.repository = identity;
        Some((rt, sheet, restic, repository))
    }

    async fn night(rt: &Runtime, sheet: &Sheet) -> Result<Value> {
        ResticRepo::new(rt, sheet)?.save_server(true).await
    }

    fn asked(rt: &Runtime) -> Vec<String> {
        let mut lines: Vec<String> = fs::read_to_string(rt.root.join("asked"))
            .unwrap_or_default()
            .lines()
            .map(str::to_owned)
            .collect();
        let _ = fs::remove_file(rt.root.join("asked"));
        lines.sort();
        lines
    }

    fn bytes(seed: u8, length: usize) -> Vec<u8> {
        (0..length)
            .map(|n| (n / 251) as u8 ^ (n as u8).wrapping_mul(seed))
            .collect()
    }

    fn files() -> Vec<Outside> {
        vec![
            // The same key in two destinations.
            ("bucket", "s3", "same", bytes(3, 400_000), false),
            ("nas", "filesystem", "same", bytes(5, 300_000), false),
            // Larger than the work folder.
            ("nas", "filesystem", "large", bytes(7, 3_000_000), false),
            ("nas", "filesystem", "sealed", sealed(11, 500_000), true),
            ("nas", "filesystem", "more", bytes(13, 500_000), false),
            (
                "bucket",
                "s3",
                "backups/u/d/data/00/pack",
                bytes(17, 200_000),
                false,
            ),
        ]
    }

    /// The restic calls since the last look.
    fn called(rt: &Runtime) -> String {
        let calls = fs::read_to_string(rt.root.join("restic-calls")).unwrap_or_default();
        let _ = fs::remove_file(rt.root.join("restic-calls"));
        calls
    }

    fn cleared(paths: &[&Path]) {
        for path in paths {
            let _ = fs::remove_dir_all(path);
        }
    }

    #[tokio::test]
    async fn files_of_external_storage_are_saved_in_portions_and_come_back_byte_for_byte() {
        let Some((rt, sheet, restic, repository)) = source("portions", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        // Proton and the APNs key are not part of a stand. That is said, and is no gap.
        fs::write(
            rt.root.join("services"),
            r#"{"services":{"bridge":{"labels":{"org.lumen.bridge":"proton_mail"}}}}"#,
        )
        .unwrap();
        fs::write(rt.root.join("apns"), "configured").unwrap();
        let saved = night(&rt, &sheet).await.unwrap();
        assert_eq!(saved["missing"], json!([]));
        assert_eq!(saved["left"], json!(["apns", "proton"]));
        let listed = ResticRepo::new(&rt, &sheet)
            .unwrap()
            .stands()
            .await
            .unwrap();
        assert_eq!(listed[0]["left"], json!(["apns", "proton"]));
        // The files outside count towards what a restore brings back.
        assert!(listed[0]["size"].as_u64().unwrap() > 4_900_000, "{listed}");
        assert_eq!(asked(&rt).len(), 6);
        assert!(!rt.backup_dir().join("work").exists());
        let rows = ResticRepo::new(&rt, &sheet).unwrap().rows().await.unwrap();
        let portions: Vec<&Value> = rows
            .iter()
            .filter(|r| tag(r, "part:") == Some(PART))
            .collect();
        // Small ones per destination in as many portions as the folder needs, the large one by itself.
        assert!(portions.len() >= 4, "{}", portions.len());
        assert!(portions.iter().all(|r| tag(r, "run:").is_none()));
        // The next night reads nothing again, and still has a complete stand.
        called(&rt);
        let next = night(&rt, &sheet).await.unwrap();
        let calls = called(&rt);
        assert_eq!(calls.matches(" find ").count(), 2, "{calls}");
        assert_eq!(next["missing"], json!([]));
        assert_eq!(asked(&rt), Vec::<String>::new());
        // The clean-up lets the older stand go and keeps every portion.
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        let held = |rows: Vec<Value>| -> Vec<Value> {
            rows.into_iter()
                .filter(|r| tag(r, "part:") == Some(PART))
                .map(|r| r["id"].clone())
                .collect()
        };
        let had = held(repo.rows().await.unwrap());
        let runs = repo.runs("later").await.unwrap();
        let proven = runs.latest.as_ref().unwrap().0.clone();
        let later = chrono::Utc::now().timestamp() + 60;
        repo.retain(later, Some(&proven), &runs).await.unwrap();
        let left = repo.stands().await.unwrap();
        assert_eq!(left.as_array().unwrap().len(), 1, "{left}");
        assert_eq!(left[0]["id"], next["id"]);
        assert_eq!(held(repo.rows().await.unwrap()), had);
        drop(repo);

        let (new, _) = server("portions-new", &repository, &restic, 1 << 20);
        // A fresh server has no folder for backups yet. The one a restore makes there is private.
        fs::remove_dir_all(new.backup_dir()).unwrap();
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        let id = next["id"].as_str().unwrap();
        let restored = new.restore_selected(&sheet, id).await.unwrap();
        assert_eq!(restored["restored"], true);
        for (target, _, key, content, _) in files() {
            let place = new.root.join(held_path(target, key));
            assert!(fs::read(&place).unwrap() == content, "{target}/{key}");
        }
        assert!(!new.root.join("app/.objects-staging").exists());
        // Everything of each portion is wanted: restic gets no list to match every file against.
        let calls = called(&new);
        assert!(
            !calls.contains("--include-file") && !calls.contains("--exclude-file"),
            "{calls}"
        );
        let sql = fs::read_to_string(new.root.join("sql")).unwrap();
        assert!(
            sql.contains("SET config_cipher='held:'||config_cipher WHERE id IN ('bucket','nas')"),
            "{sql}"
        );
        cleared(&[&rt.root, &new.root, &repository]);
    }

    #[tokio::test]
    async fn a_first_run_that_was_cut_off_goes_on_where_it_was() {
        let Some((rt, sheet, _, repository)) = source("cut", 500_100).await else {
            return;
        };
        holding(&rt, &files());
        // The application stops answering between the two portions of the first destination, and the run ends before
        // its database.
        fs::write(rt.root.join("cut"), "1").unwrap();
        fs::write(rt.root.join("break-dump"), "").unwrap();
        assert!(night(&rt, &sheet).await.is_err());
        let first = asked(&rt);
        assert_eq!(first, ["bucket/backups/u/d/data/00/pack"]);
        fs::remove_file(rt.root.join("break-dump")).unwrap();
        fs::remove_file(rt.root.join("cut")).unwrap();
        assert_eq!(night(&rt, &sheet).await.unwrap()["missing"], json!([]));
        let second = asked(&rt);
        // Only what had not arrived is read.
        assert_eq!(second.len(), 5, "{second:?}");
        assert!(!second.contains(&first[0]), "{second:?}");
        cleared(&[&rt.root, &repository]);
    }

    #[tokio::test]
    async fn a_silent_storage_and_damaged_bytes_are_named_gaps_and_the_rest_is_saved() {
        let Some((rt, sheet, restic, repository)) = source("away", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        fs::write(rt.root.join("storage/nas/more"), bytes(1, 500_000)).unwrap();
        fs::write(rt.root.join("away"), "bucket").unwrap();
        let saved = night(&rt, &sheet).await.unwrap();
        assert_eq!(
            saved["missing"],
            json!(["Name bucket", "more.txt (Name nas/more)"])
        );
        // Each file of the silent destination is tried once in the whole run.
        let calls = fs::read_to_string(rt.root.join("tried")).unwrap();
        assert_eq!(
            calls.lines().filter(|l| *l == "bucket").count(),
            2,
            "{calls}"
        );
        // The storage answers again, except for one file. The first stand named that destination as a whole, as every
        // stand of an earlier version does: it still passes its restore test, and a restore leaves the destination
        // where it is, although the repository holds a part of it by now.
        fs::remove_file(rt.root.join("away")).unwrap();
        fs::write(rt.root.join("broken"), "bucket/same").unwrap();
        night(&rt, &sheet).await.unwrap();
        let id = saved["id"].as_str().unwrap();
        ResticRepo::new(&rt, &sheet)
            .unwrap()
            .probe(id, &rt.root.join("record"), 0)
            .await
            .unwrap();
        let (new, _) = server("away-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        let restored = new.restore_selected(&sheet, id).await.unwrap();
        assert_eq!(restored["restored"], true);
        let sql = fs::read_to_string(new.root.join("sql")).unwrap();
        assert!(sql.contains("WHERE id IN ('nas')"), "{sql}");
        assert!(!new.root.join("app/held/bucket").exists());
        cleared(&[&rt.root, &new.root, &repository]);
    }

    /// One night of the service itself, for a destination as its file says.
    async fn scheduled(rt: &Arc<Runtime>, sheet: &Sheet, day: &str, locations: Option<bool>) {
        fs::write(
            rt.root.join("access"),
            json!({"sheet":sheet,"day":day,"next":2100000000}).to_string(),
        )
        .unwrap();
        // Without the field it is the file as the version before wrote it.
        let mut state = json!({"format":1,"name":"test","cipher":"test","policy":{},"next":1,"retry":0,
            "probe_due":2100000000,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":false});
        if let Some(locations) = locations {
            state["locations"] = json!(locations);
        }
        fs::create_dir_all(rt.backup_dir()).unwrap();
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        fs::write(&path, state.to_string()).unwrap();
        rt.clone().once().await.unwrap();
        let state: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        assert_eq!(state["failed"], false, "{state}");
    }

    async fn newest(rt: &Runtime, sheet: &Sheet, day: &str) -> String {
        let night = format!("night:{day}");
        let rows = ResticRepo::new(rt, sheet).unwrap().rows().await.unwrap();
        let row = rows
            .iter()
            .find(|r| tag(r, "night:") == Some(day) && tag(r, "part:") == Some("commit"));
        row.unwrap_or_else(|| panic!("no stand of {night}"))["id"]
            .as_str()
            .unwrap()
            .to_owned()
    }

    #[tokio::test]
    async fn storage_locations_are_read_only_for_a_destination_that_has_them_switched_on() {
        let Some((rt, sheet, restic, repository)) = source("switch", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        let destinations = json!(["Name bucket", "Name nas"]);
        let missing = async |day: &str| {
            let id = newest(&rt, &sheet, day).await;
            let config = ResticRepo::new(&rt, &sheet)
                .unwrap()
                .configuration(&id)
                .await;
            json!(config.unwrap().missing)
        };
        // Off where the file of the destination says nothing: nothing outside is read, and the stand is there.
        called(&rt);
        scheduled(&rt, &sheet, "one", None).await;
        assert!(!rt.root.join("tried").exists());
        let calls = called(&rt);
        assert!(
            !calls.contains(" find ") && !calls.contains("part:objects"),
            "{calls}"
        );
        assert_eq!(missing("one").await, destinations);
        // Switched on they come along.
        scheduled(&rt, &sheet, "two", Some(true)).await;
        assert_eq!(asked(&rt).len(), 6);
        assert_eq!(missing("two").await, json!([]));
        // Off again: the portions stay where they are, and the stand does not count them.
        scheduled(&rt, &sheet, "three", Some(false)).await;
        assert_eq!(asked(&rt), Vec::<String>::new());
        assert_eq!(missing("three").await, destinations);
        let id = newest(&rt, &sheet, "three").await;
        ResticRepo::new(&rt, &sheet)
            .unwrap()
            .probe(&id, &rt.root.join("record"), 0)
            .await
            .unwrap();
        let (new, _) = server("switch-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        new.restore_selected(&sheet, &id).await.unwrap();
        let sql = fs::read_to_string(new.root.join("sql")).unwrap_or_default();
        assert!(!sql.contains("held:"), "{sql}");
        assert!(!new.root.join("app/held").exists());
        cleared(&[&rt.root, &new.root, &repository]);
    }

    #[tokio::test]
    async fn a_storage_given_up_on_the_way_stays_where_it_is_on_a_restore() {
        let Some((rt, sheet, restic, repository)) = source("gone", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        night(&rt, &sheet).await.unwrap();
        // Three new files, and their storage answers no more: the repository has what an earlier night brought.
        let mut more = files();
        for (n, key) in ["new-a", "new-b", "new-c"].into_iter().enumerate() {
            more.push(("nas", "filesystem", key, bytes(31 + n as u8, 1000), false));
        }
        holding(&rt, &more);
        fs::write(rt.root.join("away"), "nas").unwrap();
        let saved = night(&rt, &sheet).await.unwrap();
        assert_eq!(saved["missing"], json!(["Name nas"]));
        let (new, _) = server("gone-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        new.restore_selected(&sheet, saved["id"].as_str().unwrap())
            .await
            .unwrap();
        let sql = fs::read_to_string(new.root.join("sql")).unwrap();
        assert!(sql.contains("WHERE id IN ('bucket')"), "{sql}");
        assert!(!new.root.join("app/held/nas").exists());
        cleared(&[&rt.root, &new.root, &repository]);
    }

    #[tokio::test]
    async fn one_unreadable_file_does_not_keep_the_others_out() {
        let Some((rt, sheet, _, repository)) = source("broken", 1 << 22).await else {
            return;
        };
        holding(&rt, &files());
        // The application ends at this file, as at a read error of the storage.
        fs::write(rt.root.join("broken"), "nas/more").unwrap();
        let saved = night(&rt, &sheet).await.unwrap();
        assert_eq!(saved["missing"], json!(["more.txt (Name nas/more)"]));
        assert_eq!(asked(&rt).len(), 5);
        cleared(&[&rt.root, &repository]);
    }

    #[tokio::test]
    async fn deleting_does_not_wait_for_the_storage_outside() {
        let Some((rt, sheet, _, repository)) = source("hold", 1 << 20).await else {
            return;
        };
        // At the first pass the database still has `same` of the bucket, whose bytes are deleted before their turn,
        // and the old row of `more`, whose bytes are changed by then. It does not have `late` yet: that one arrives
        // between the last pass and the lock and is read under it, slowly.
        let mut dumped = files();
        let gone = dumped.remove(0);
        dumped.iter_mut().find(|o| o.2 == "more").unwrap().3 = bytes(23, 400_000);
        let late: Outside = ("nas", "filesystem", "late", bytes(19, 1000), false);
        dumped.push(late);
        holding(&rt, &dumped);
        fs::write(rt.root.join("live"), live(&files())).unwrap();
        assert!(!rt.root.join("storage").join(gone.0).join(gone.2).exists());
        let hook = format!(
            "[ \"$2\" = late ] || exit 0\nfor i in $(seq 100); do flock -n -x {0}/app true && {{ touch {0}/freed; exit 0; }}; sleep 0.2; done\n",
            rt.root.display()
        );
        fs::write(rt.root.join("hook"), hook).unwrap();
        assert_eq!(night(&rt, &sheet).await.unwrap()["missing"], json!([]));
        assert!(
            rt.root.join("freed").exists(),
            "the lock was held while the storage was read"
        );
        cleared(&[&rt.root, &repository]);
    }

    #[tokio::test]
    async fn too_little_room_for_the_files_leaves_their_destinations_and_restores_the_rest() {
        let Some((rt, sheet, restic, repository)) = source("room", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        let saved = night(&rt, &sheet).await.unwrap();
        let id = saved["id"].as_str().unwrap();
        let (new, _) = server("room-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        // Room for the folders and the floor that stays free, but not for the files that were outside.
        fs::write(
            new.root.join("free"),
            ((2u64 << 30) + 1_000_000).to_string(),
        )
        .unwrap();
        // Cut off after the first write: the resumed restore keeps the decision, however much room there is by then.
        fs::write(new.root.join("break-load"), "").unwrap();
        assert!(new.restore_selected(&sheet, id).await.is_err());
        assert!(new.restoring().unwrap());
        fs::remove_file(new.root.join("break-load")).unwrap();
        fs::remove_file(new.root.join("free")).unwrap();
        let restored = new.restore_selected(&sheet, id).await.unwrap();
        assert_eq!(restored["restored"], true);
        assert!(!new.root.join("app/held").exists());
        let sql = fs::read_to_string(new.root.join("sql")).unwrap_or_default();
        assert!(!sql.contains("held:"), "{sql}");
        // Not even room for the rest: refused before anything closes.
        let (none, _) = server("room-none", &repository, &restic, 1 << 20);
        fs::write(none.root.join("free"), (1u64 << 30).to_string()).unwrap();
        let error = none.restore_selected(&sheet, id).await.unwrap_err();
        assert!(
            error.downcast_ref::<restore::MissingSpace>().is_some(),
            "{error:#}"
        );
        assert!(!none.restoring().unwrap() && !none.root.join("updater-api/maintenance").exists());
        cleared(&[&rt.root, &new.root, &none.root, &repository]);
    }

    #[tokio::test]
    async fn two_destinations_saved_at_once_do_not_share_the_work_folder() {
        let Some((rt, sheet, _, repository)) = source("two", 1 << 22).await else {
            return;
        };
        holding(&rt, &files());
        let mut second: Sheet =
            serde_json::from_value(serde_json::to_value(&sheet).unwrap()).unwrap();
        second.target.credentials("b".into(), "s".into());
        let repo = ResticRepo::new(&rt, &second).unwrap();
        repo.restic(&["init"]).await.unwrap();
        let identity = repo.identity().await.unwrap();
        drop(repo);
        second.repository = identity;
        // The first run stops in the middle of its first portion, with one file in its folder, until the second one
        // is through.
        let hook = format!(
            "[ \"$1/$2\" = bucket/same ] && mkdir {0}/first 2>/dev/null || exit 0\nfor i in $(seq 300); do [ -e {0}/second ] && break; sleep 0.1; done\n",
            rt.root.display()
        );
        fs::write(rt.root.join("hook"), hook).unwrap();
        let other = async {
            while !rt.root.join("first").exists() {
                tokio::time::sleep(std::time::Duration::from_millis(20)).await;
            }
            let saved = night(&rt, &second).await;
            fs::write(rt.root.join("second"), "").unwrap();
            saved
        };
        let (first, other) = tokio::join!(night(&rt, &sheet), other);
        assert_eq!(first.unwrap()["missing"], json!([]));
        assert_eq!(other.unwrap()["missing"], json!([]));
        // Six files for each destination, each read once: neither run lost what it had already read.
        assert_eq!(asked(&rt).len(), 12);
        cleared(&[&rt.root, &repository]);
    }

    #[tokio::test]
    async fn a_nearly_full_disk_still_gets_portions_and_a_left_work_folder_goes() {
        let Some((rt, sheet, _, repository)) = source("full", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        // Less free than the floor that stays free anyway.
        fs::write(rt.root.join("free"), (1u64 << 30).to_string()).unwrap();
        assert_eq!(night(&rt, &sheet).await.unwrap()["missing"], json!([]));
        let rows = ResticRepo::new(&rt, &sheet).unwrap().rows().await.unwrap();
        let portions = rows
            .iter()
            .filter(|r| tag(r, "part:") == Some(PART))
            .count();
        assert_eq!(portions, 4, "one snapshot for each file");
        // What a killed run left in its work folder goes, also where nothing is missing.
        let left = rt.backup_dir().join(format!("{}.work", sheet.repository));
        fs::create_dir_all(left.join("objects")).unwrap();
        night(&rt, &sheet).await.unwrap();
        assert!(!left.exists());
        // A disk that cannot be measured ends the run; it is not the same as a full one.
        let mut more = files();
        more.push(("nas", "filesystem", "new", bytes(29, 1000), false));
        holding(&rt, &more);
        fs::write(rt.root.join("no-df"), "").unwrap();
        assert!(night(&rt, &sheet).await.is_err());
        cleared(&[&rt.root, &repository]);
    }

    #[tokio::test]
    async fn a_portion_the_repository_no_longer_lists_refuses_the_restore_before_anything_closes() {
        let Some((rt, sheet, restic, repository)) = source("lost", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        let saved = night(&rt, &sheet).await.unwrap();
        let id = saved["id"].as_str().unwrap();
        let (new, _) = server("lost-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        let portions: Vec<String> = repo
            .rows()
            .await
            .unwrap()
            .iter()
            .filter(|r| tag(r, "part:") == Some(PART))
            .map(|r| r["id"].as_str().unwrap().to_owned())
            .collect();
        // First one portion, then every one: with none listed the stand must not look like an old one.
        for gone in [&portions[..1], &portions[1..]] {
            let mut forget = vec!["forget"];
            forget.extend(gone.iter().map(String::as_str));
            repo.restic(&forget).await.unwrap();
            let error = new.restore_selected(&sheet, id).await.unwrap_err();
            assert!(error.to_string().contains("Name "), "{error:#}");
            assert!(
                !new.restoring().unwrap() && !new.root.join("updater-api/maintenance").exists()
            );
        }
        drop(repo);
        cleared(&[&rt.root, &new.root, &repository]);
    }

    #[tokio::test]
    async fn a_stand_does_not_wait_for_a_long_first_transfer() {
        let Some((rt, sheet, restic, repository)) = source("slow", 1 << 20).await else {
            return;
        };
        holding(&rt, &files());
        // No time at all: each night still brings one portion, or one large file, and has its stand.
        let hurried = || {
            let mut repo = ResticRepo::new(&rt, &sheet).unwrap();
            repo.patience = std::time::Duration::ZERO;
            async move { repo.save_server(true).await.unwrap() }
        };
        let first = hurried().await;
        // What is not all there yet is named as a whole, like a storage that did not answer.
        assert_eq!(first["missing"], json!(["Name nas"]));
        assert_eq!(asked(&rt).len(), 2);
        let mut nights = 1;
        loop {
            let saved = hurried().await;
            nights += 1;
            assert!(!asked(&rt).is_empty() && nights < 6, "{nights}");
            if saved["missing"] == json!([]) {
                break;
            }
        }
        assert_eq!(nights, 4);
        // Its restore leaves such a destination where it is.
        let id = first["id"].as_str().unwrap();
        ResticRepo::new(&rt, &sheet)
            .unwrap()
            .probe(id, &rt.root.join("record"), 0)
            .await
            .unwrap();
        let (new, _) = server("slow-new", &repository, &restic, 1 << 20);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        new.restore_selected(&sheet, id).await.unwrap();
        let sql = fs::read_to_string(new.root.join("sql")).unwrap();
        assert!(sql.contains("WHERE id IN ('bucket')"), "{sql}");
        cleared(&[&rt.root, &new.root, &repository]);
    }

    #[tokio::test]
    async fn a_file_that_is_no_longer_wanted_is_left_out_of_the_restore() {
        let Some((rt, sheet, restic, repository)) = source("extra", 1 << 23).await else {
            return;
        };
        let mut outside = files();
        holding(&rt, &outside);
        night(&rt, &sheet).await.unwrap();
        // Deleted in Lumen: its bytes stay in the portion, a newer stand does not want them.
        outside.retain(|object| object.2 != "more");
        holding(&rt, &outside);
        let saved = night(&rt, &sheet).await.unwrap();
        let (new, _) = server("extra-new", &repository, &restic, 1 << 23);
        fs::copy(rt.root.join("contract"), new.root.join("contract")).unwrap();
        called(&new);
        new.restore_selected(&sheet, saved["id"].as_str().unwrap())
            .await
            .unwrap();
        // The short list is the one of what to leave out.
        let calls = called(&new);
        assert!(
            calls.contains("--exclude-file") && !calls.contains("--include-file"),
            "{calls}"
        );
        for (target, _, key, content, _) in &outside {
            assert!(fs::read(new.root.join(held_path(target, key))).unwrap() == *content);
        }
        assert!(!new.root.join(held_path("nas", "more")).exists());
        assert!(!new.root.join("app/.objects-staging").exists());
        // Without the include list restic walks all of a snapshot and fails on a part it cannot read, also where
        // nobody wants it. The include list keeps it out of there.
        let (damaged, _) = server("extra-damaged", &repository, &restic, 1 << 23);
        fs::copy(rt.root.join("contract"), damaged.root.join("contract")).unwrap();
        fs::write(damaged.root.join("no-walk"), "").unwrap();
        damaged
            .restore_selected(&sheet, saved["id"].as_str().unwrap())
            .await
            .unwrap();
        for (target, _, key, content, _) in &outside {
            assert!(fs::read(damaged.root.join(held_path(target, key))).unwrap() == *content);
        }
        cleared(&[&rt.root, &new.root, &damaged.root, &repository]);
    }
}
