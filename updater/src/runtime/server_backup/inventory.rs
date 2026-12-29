//! Read the selected custom archive, never a second view of a moving database.
//! Keep only published references and storage metadata, not object bodies.
use super::*;
use crate::object_format::{self, CHUNK, HEADER, TAG};
use tokio::io::{AsyncBufRead, AsyncBufReadExt, BufReader};

fn relative(path: &str) -> bool {
    path.split('/').all(|p| {
        !matches!(p, "" | "." | "..")
            && p.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
    })
}
#[derive(Default)]
pub(super) struct SourceErrors {
    seen: bool,
    invalid: bool,
    ended: bool,
}
impl SourceErrors {
    pub(super) fn push(&mut self, root: &Path, line: &str) {
        if self.invalid || self.ended {
            self.invalid = true;
            return;
        }
        let Ok(row) = serde_json::from_str::<Value>(line) else {
            self.invalid = true;
            return;
        };
        if row["message_type"] == "exit_error"
            && row["code"] == 3
            && row["message"] == "Warning: at least one source file could not be read"
        {
            self.ended = true;
            return;
        }
        self.seen = true;
        self.invalid = !Self::disappeared(root, &row);
    }
    fn disappeared(root: &Path, row: &Value) -> bool {
        let Some(item) = row["item"].as_str() else {
            return false;
        };
        let path = Path::new(item);
        let relative = path.strip_prefix(root).unwrap_or(path);
        if row["message_type"] != "error"
            || !relative
                .components()
                .all(|c| matches!(c, std::path::Component::Normal(_)))
            || !["app", "backups", "caddy-data"]
                .iter()
                .any(|tree| relative.starts_with(tree) && relative != Path::new(tree))
        {
            return false;
        }
        let Some(message) = row["error"]["message"]
            .as_str()
            .and_then(|s| s.strip_suffix(": no such file or directory"))
        else {
            return false;
        };
        let Some((op, file)) = message.split_once(' ') else {
            return false;
        };
        matches!(op, "lstat" | "stat" | "open" | "readlink")
            && (Path::new(file) == relative || Path::new(file) == root.join(relative))
    }
    pub(super) fn vanished(&self) -> bool {
        self.seen && !self.invalid
    }
}

pub(super) const APNS: &str = "APNs-Einrichtung für mobile Mitteilungen";
const TABLES: &[&str] = &[
    "users",
    "files",
    "storage_objects",
    "devices",
    "storage_targets",
    "storage_classes",
    "storage_backup_objects",
    "backup_snapshots",
    "mobile_push_tokens",
    "code_native_turns",
    "vault_versions",
    "shared_vault_versions",
    "tasks",
    "inbox_tasks",
    "inbox_task_edits",
    "inbox_draft_attachments",
];

#[derive(Default)]
struct Inventory {
    users: u64,
    files: u64,
    paths: BTreeMap<String, Object>,
    missing: BTreeSet<String>,
}
#[derive(Default)]
struct Dump {
    targets: BTreeMap<String, (String, String)>,
    used: BTreeSet<String>,
    objects: BTreeMap<(String, String), (u64, String, Option<String>)>,
    references: Vec<Object>,
    devices: BTreeMap<String, (String, String)>,
    backups: Vec<Object>,
    snapshots: Vec<(String, String)>,
    turns: BTreeMap<String, Value>,
    result: Inventory,
}
#[derive(Default)]
struct Object {
    target: String,
    key: String,
    name: String,
    size: Option<u64>,
    hash: String,
    header: Option<Vec<u8>>,
    history: Option<Value>,
}
impl Object {
    fn fits(&self, row: &Value) -> bool {
        row["size"]
            .as_u64()
            .is_some_and(|n| self.stored().map_or(n > 0, |expected| expected == n))
    }
    fn stored(&self) -> Option<u64> {
        self.size.map(|size| {
            if self.header.is_some() {
                object_format::stored(size)
            } else {
                size
            }
        })
    }
}

// pg_dump text COPY escapes backslashes and control characters, including
// tabs/newlines. It never emits literal tabs inside a field.
fn decode(text: &str) -> Result<String> {
    let mut value = String::new();
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        value.push(if c != '\\' {
            c
        } else {
            match chars.next().context(DIFFERENT)? {
                'n' => '\n',
                't' => '\t',
                'r' => '\r',
                'b' => '\x08',
                'v' => '\x0b',
                'f' => '\x0c',
                '\\' => '\\',
                _ => bail!(DIFFERENT),
            }
        });
    }
    Ok(value)
}

impl Dump {
    fn row(&mut self, table: &str, names: &[String], line: &str) -> Result<()> {
        let cols: Vec<_> = line.split('\t').collect();
        ensure!(cols.len() == names.len(), DIFFERENT);
        let opt = |k: &str| -> Result<Option<&str>> {
            let index = names.iter().position(|v| v == k).context(DIFFERENT)?;
            Ok((cols[index] != r"\N").then_some(cols[index]))
        };
        let get = |k: &str| opt(k)?.context(DIFFERENT);
        let object = |target: &str, key: &str, name: &str, prefix: &str| -> Result<Object> {
            Ok(Object {
                target: get(target)?.into(),
                key: key.into(),
                name: decode(name)?,
                size: Some(get(&format!("{prefix}size"))?.parse()?),
                hash: get(&format!("{prefix}sha256"))?.into(),
                header: None,
                history: None,
            })
        };
        if table == "users" {
            self.result.users += 1;
        }
        if table == "files" {
            self.result.files += 1;
        }
        let reference = match table {
            "storage_targets" => {
                self.targets.insert(
                    get("id")?.into(),
                    (get("kind")?.into(), decode(get("name")?)?),
                );
                None
            }
            "storage_classes" => {
                self.used.insert(get("target_id")?.into());
                None
            }
            "storage_objects" => {
                self.objects.insert(
                    (get("target_id")?.into(), get("key")?.into()),
                    (
                        get("size")?.parse()?,
                        get("sha256")?.into(),
                        opt("header")?.map(str::to_owned),
                    ),
                );
                None
            }
            "files" => Some(object(
                "storage_target",
                opt("storage_key")?.unwrap_or(get("id")?),
                get("name")?,
                "",
            )?),
            "vault_versions" | "shared_vault_versions" if opt("storage_target")?.is_some() => Some(
                object("storage_target", get("object_key")?, get("object_key")?, "")?,
            ),
            "inbox_tasks" => Some(object(
                "body_target",
                get("body_key")?,
                get("body_key")?,
                "body_",
            )?),
            "inbox_task_edits" if get("state")? == "pending" => Some(object(
                "target_id",
                get("object_key")?,
                get("object_key")?,
                "body_",
            )?),
            "inbox_draft_attachments" if get("ready")? == "t" && get("removed")? == "f" => {
                Some(object("target_id", get("object_key")?, get("name")?, "")?)
            }
            "devices" => {
                self.devices.insert(
                    get("id")?.into(),
                    (get("user_id")?.into(), get("backup_target")?.into()),
                );
                None
            }
            "backup_snapshots" => {
                self.snapshots
                    .push((get("device_id")?.into(), get("snapshot_id")?.into()));
                None
            }
            "mobile_push_tokens"
                if opt("token_cipher")?.is_some() || opt("voip_cipher")?.is_some() =>
            {
                self.result.missing.insert(APNS.into());
                None
            }
            "code_native_turns" => {
                let hex = get("contract_hash")?
                    .strip_prefix(r"\\x")
                    .context(DIFFERENT)?;
                ensure!(hex.len() == 64 && hex.is_ascii(), DIFFERENT);
                let contract = (0..64)
                    .step_by(2)
                    .map(|n| u8::from_str_radix(&hex[n..n + 2], 16))
                    .collect::<Result<Vec<_>, _>>()?;
                self.turns.insert(get("task_id")?.into(),json!({"entry":get("entry_id")?,"account":get("owner_id")?,
                    "project":opt("entry_project_id")?,"session":get("session_id")?,"contract":contract}));
                None
            }
            "storage_backup_objects" => {
                if !get("path")?.starts_with("locks/") {
                    self.backups
                        .push(object("device_id", get("path")?, get("path")?, "")?);
                }
                None
            }
            "tasks" if opt("engine_trace")?.is_some() => {
                let trace: Value = serde_json::from_str(&decode(get("engine_trace")?)?)
                    .ok()
                    .context(DIFFERENT)?;
                if let Some(write) = trace["code_snapshot"].as_str() {
                    let path = format!(
                        "app/engines/{}/account/runtime/history-{}/{write}",
                        get("actor_id")?,
                        get("id")?
                    );
                    ensure!(relative(&path), DIFFERENT);
                    self.result.paths.insert(
                        path,
                        Object {
                            name: format!("Code-Verlauf {}", get("id")?),
                            history:Some(json!({"task":get("id")?,"write":write,"actor":get("actor_id")?,"generation":get("generation")?.parse::<i32>()?})),
                            ..Default::default()
                        },
                    );
                }
                None
            }
            _ => None,
        };
        if let Some(item) = reference {
            self.references.push(item);
        }
        Ok(())
    }

    fn finish(mut self) -> Result<Inventory> {
        for obj in self.result.paths.values_mut() {
            if let Some(data) = &mut obj.history {
                let task = data["task"].as_str().context(DIFFERENT)?;
                if let Some(turn) = self
                    .turns
                    .get(task)
                    .filter(|t| t["account"] == data["actor"])
                {
                    data.as_object_mut()
                        .unwrap()
                        .extend(turn.as_object().unwrap().clone());
                }
            }
        }
        for (device, snapshot) in self.snapshots {
            let (user, target) = self.devices.get(&device).context(DIFFERENT)?;
            self.used.insert(target.clone());
            let kind = &self.targets.get(target).context(DIFFERENT)?.0;
            if matches!(kind.as_str(), "rest" | "local") {
                validate_id(&snapshot)?;
                let prefix = if kind == "local" { "app/files/" } else { "" };
                let base = format!("{prefix}backups/{user}/{device}");
                ensure!(relative(&base), DIFFERENT);
                // The REST service keeps encrypted packs, outside storage_objects.
                // The catalogue gives exact snapshot ids but no pack membership.
                for suffix in [
                    "config",
                    "keys/",
                    "index/",
                    "data/",
                    &format!("snapshots/{snapshot}"),
                ] {
                    self.result
                        .paths
                        .entry(format!("{base}/{suffix}"))
                        .or_insert_with(|| Object {
                            name: format!("Gerätesicherung {device}"),
                            ..Default::default()
                        });
                }
            }
        }
        for mut item in self.backups {
            let (user, target) = self.devices.get(&item.target).context(DIFFERENT)?;
            item.key = format!("backups/{user}/{}/{}", item.target, item.key);
            item.target = target.clone();
            self.references.push(item);
        }
        for mut item in self.references {
            self.used.insert(item.target.clone());
            let kind = &self.targets.get(&item.target).context(DIFFERENT)?.0;
            let path = match kind.as_str() {
                "local" => format!("app/files/{}", item.key),
                "rest" if item.key.starts_with("backups/") => item.key.clone(),
                _ => continue,
            };
            ensure!(relative(&path), DIFFERENT);
            if let Some((size, hash, header)) =
                self.objects.get(&(item.target.clone(), item.key.clone()))
            {
                // The size of the object is the catalogue's: a locked photo leaves rows of size 0 that point at it.
                ensure!(hash == &item.hash, DIFFERENT);
                item.size = Some(*size);
                if let Some(header) = header {
                    let hex = header.strip_prefix(r"\\x").context(DIFFERENT)?;
                    ensure!(
                        hex.len() == HEADER as usize * 2 && hex.is_ascii(),
                        DIFFERENT
                    );
                    let raw = (0..hex.len())
                        .step_by(2)
                        .map(|n| u8::from_str_radix(&hex[n..n + 2], 16))
                        .collect::<Result<Vec<_>, _>>()?;
                    ensure!(object_format::size(&raw) == Some(*size), DIFFERENT);
                    item.header = Some(raw);
                }
            }
            self.result.paths.insert(path, item);
        }
        for id in self.used {
            let (kind, name) = self.targets.get(&id).context(DIFFERENT)?;
            if !matches!(kind.as_str(), "local" | "rest") {
                self.result.missing.insert(name.clone());
            }
        }
        Ok(self.result)
    }
}

async fn inventory(input: impl AsyncBufRead + Unpin) -> Result<Inventory> {
    let mut lines = input.lines();
    let mut dump = Dump::default();
    let mut seen = BTreeSet::new();
    let mut complete = false;
    while let Some(line) = lines.next_line().await? {
        if line == "-- PostgreSQL database dump complete" {
            complete = true;
        }
        let Some(header) = line.strip_prefix("COPY public.") else {
            continue;
        };
        let (table, cols) = header.split_once(" (").context(DIFFERENT)?;
        let names: Vec<_> = cols
            .strip_suffix(") FROM stdin;")
            .context(DIFFERENT)?
            .split(", ")
            .map(|s| s.trim_matches('"').to_owned())
            .collect();
        let needed = TABLES.contains(&table);
        if needed {
            ensure!(seen.insert(table.to_owned()), DIFFERENT);
        }
        loop {
            let next = lines.next_line().await?.context(DIFFERENT)?;
            if next == r"\." {
                break;
            }
            if needed {
                dump.row(table, &names, &next)
                    .with_context(|| format!("Tabelle {table}"))?;
            }
        }
    }
    ensure!(
        complete && seen.len() == TABLES.len(),
        "Dump-Ende {complete}, Tabellen {}",
        seen.len()
    );
    dump.finish().context("Zuordnung")
}
impl S3<'_> {
    async fn inventory(&self, id: &str) -> Result<Inventory> {
        let mut dump = self
            .command(&["dump", id, "/database.dump"])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut pg = self
            .runtime
            .database(&[
                "pg_restore",
                "--file=-",
                "--data-only",
                "--no-owner",
                "--no-privileges",
            ])?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut data = dump.stdout.take().unwrap();
        let mut stdin = pg.stdin.take().unwrap();
        let stream = BufReader::new(pg.stdout.take().unwrap());
        let feed = async move {
            tokio::io::copy(&mut data, &mut stdin).await?;
            drop(stdin);
            Ok::<_, anyhow::Error>(())
        };
        let (_, found) = tokio::try_join!(feed, inventory(stream))?;
        let (read, parsed) = tokio::try_join!(dump.wait(), pg.wait())?;
        ensure!(read.success() && parsed.success(), DIFFERENT);
        Ok(found)
    }
    async fn listing(&self, id: &str, inventory: &Inventory) -> Result<BTreeMap<String, Value>> {
        let mut child = self
            .command(&["ls", "--long", id])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
        let mut keys = BTreeSet::new();
        let mut files = BTreeMap::new();
        while let Some(line) = lines.next_line().await? {
            let row: Value = serde_json::from_str(&line).ok().context(DIFFERENT)?;
            if row["type"] != "file" {
                continue;
            }
            let path = row["path"]
                .as_str()
                .and_then(|v| v.strip_prefix('/'))
                .context(DIFFERENT)?;
            if KEYS.contains(&path) && row["size"].as_u64().unwrap_or(0) > 0 {
                keys.insert(path.to_owned());
            }
            if (path.starts_with("backups/") || path.starts_with("app/files/backups/"))
                && row["size"].as_u64().unwrap_or(0) > 0
            {
                for (i, _) in path.match_indices('/') {
                    let prefix = &path[..=i];
                    if inventory.paths.contains_key(prefix) {
                        files.entry(prefix.into()).or_insert_with(|| row.clone());
                    }
                }
            }
            if inventory.paths.contains_key(path) {
                files.insert(path.to_owned(), row);
            }
        }
        ensure!(
            child.wait().await?.success() && keys.len() == KEYS.len(),
            DIFFERENT
        );
        Ok(files)
    }
    pub(super) async fn compare(
        &self,
        db: &str,
        before: &str,
        after: &str,
        secret: &str,
        contract: &mut Value,
        proven: &mut BTreeMap<String, Value>,
    ) -> Result<(BTreeSet<String>, BTreeMap<String, u64>)> {
        let mut found = self.inventory(db).await?;
        contract["users"] = json!(found.users);
        contract["files"] = json!(found.files);
        let first = self.listing(before, &found).await?;
        let last = self.listing(after, &found).await?;
        let mut fallback = BTreeMap::new();
        // A history proven once stays proven while its file and its turn are the same.
        let known = std::mem::take(proven);
        for (path, item) in found.paths {
            // The normal case is an immutable object. A replacement under the
            // same key or a candidate from the earlier pass needs byte proof.
            if path.ends_with('/') {
                if !last.contains_key(&path) {
                    found.missing.insert(format!("{} ({path})", item.name));
                }
                continue;
            }
            if let Some(turn) = item.history.as_ref() {
                if let Some(row) = last.get(&path)
                    && item.fits(row)
                {
                    let mark = json!([turn, row["size"], row["inode"], row["mtime"], row["ctime"]]);
                    if known.get(&path) == Some(&mark)
                        || self.history(after, &path, row, turn).await?
                    {
                        proven.insert(path, mark);
                        continue;
                    }
                }
                if let Some(row) = first.get(&path)
                    && item.fits(row)
                    && self.history(before, &path, row, turn).await?
                {
                    fallback.insert(path, row["size"].as_u64().context(DIFFERENT)?);
                } else {
                    found.missing.insert(format!("{} ({path})", item.name));
                }
                continue;
            }
            if item.size.is_none() {
                if !last.get(&path).is_some_and(|row| item.fits(row)) {
                    found.missing.insert(format!("{} ({path})", item.name));
                }
                continue;
            }
            if let Some(row) = last.get(&path)
                && item.fits(row)
                && (first.get(&path).is_none_or(|prior| {
                    ["inode", "mtime", "ctime"]
                        .iter()
                        .all(|k| prior[k] == row[k])
                }) || self.matches(after, &path, &item, secret).await?)
            {
                continue;
            }
            if let Some(row) = first.get(&path)
                && item.fits(row)
                && self.matches(before, &path, &item, secret).await?
            {
                fallback.insert(path, row["size"].as_u64().unwrap_or(0));
            } else {
                // Missing bytes are a named gap. Where the later snapshot has the
                // name with other bytes, they are restored as they are (as with a
                // code history without proof): the gap says so, nothing is lost.
                found.missing.insert(if last.contains_key(&path) {
                    format!(
                        "Beschädigt, kommt beschädigt zurück: {} ({path})",
                        item.name
                    )
                } else {
                    format!("{} ({path})", item.name)
                });
            }
        }
        Ok((found.missing, fallback))
    }
    async fn history(&self, id: &str, path: &str, row: &Value, turn: &Value) -> Result<bool> {
        if !turn["entry"].is_string() {
            return Ok(false);
        }
        let mut data = turn.clone();
        data["length"] = row["size"].clone();
        let mut reader = self
            .runtime
            .service_command(
                "api",
                &[
                    "/usr/local/bin/lumen-backend",
                    "update-probe",
                    "server-history",
                ],
            )?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut dump = self
            .command(&["dump", id, &format!("/{path}")])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut input = reader.stdin.take().unwrap();
        input.write_all(format!("{data}\n").as_bytes()).await?;
        let mut bytes = dump.stdout.take().unwrap();
        let copied = tokio::io::copy(&mut bytes, &mut input).await;
        drop(input);
        if copied.is_err() {
            tokio::io::copy(&mut bytes, &mut tokio::io::sink()).await?;
        }
        ensure!(dump.wait().await?.success(), DIFFERENT);
        let answer = reader.capture().await?;
        Ok(serde_json::from_slice::<bool>(&answer)? && copied.is_ok())
    }
    async fn matches(&self, id: &str, path: &str, obj: &Object, secret: &str) -> Result<bool> {
        use tokio::io::AsyncReadExt;
        let mut child = self
            .command(&["dump", id, &format!("/{path}")])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut reader = child.stdout.take().unwrap();
        let mut sha = ring::digest::Context::new(&ring::digest::SHA256);
        let mut buffer = vec![0; (CHUNK + TAG) as usize];
        let mut valid = true;
        if let Some(header) = &obj.header {
            reader.read_exact(&mut buffer[..HEADER as usize]).await?;
            valid = &buffer[..HEADER as usize] == header;
            let context = format!("{}/{}", obj.target, obj.key);
            let key = object_format::cipher(header, context.as_bytes(), secret.as_bytes())
                .context(DIFFERENT)?;
            let size = obj.size.context(DIFFERENT)?;
            for i in 0..size.div_ceil(CHUNK).max(1) {
                let chunk = &mut buffer[..object_format::length(size, i) + TAG as usize];
                reader.read_exact(chunk).await?;
                match object_format::open(&key, header, context.as_bytes(), i, chunk) {
                    Some(plain) => sha.update(plain),
                    None => valid = false,
                }
            }
        } else {
            loop {
                let n = reader.read(&mut buffer).await?;
                if n == 0 {
                    break;
                }
                sha.update(&buffer[..n]);
            }
        }
        ensure!(child.wait().await?.success(), DIFFERENT);
        let hash: String = sha
            .finish()
            .as_ref()
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect();
        Ok(valid && (obj.size.is_none() || hash == obj.hash))
    }
}

pub(super) fn safe_fallback(path: &str) -> bool {
    relative(path)
        && (path.starts_with("app/files/")
            || path.starts_with("backups/")
            || path.starts_with("app/engines/"))
}

#[cfg(test)]
mod tests {
    use super::*;
    const COPY: &str = r#"COPY public.users (id) FROM stdin;
u
\.
COPY public.storage_targets (id, kind, name) FROM stdin;
disk	local	Local
other	s3	External store
rest	rest	Local backup
\.
COPY public.storage_classes (target_id) FROM stdin;
other
\.
COPY public.files (storage_target, storage_key, id, name, size, sha256) FROM stdin;
disk	\N	f	First.txt	3	hash
disk	new	f2	Second.txt	4	hash
\.
COPY public.vault_versions (storage_target, object_key, size, sha256) FROM stdin;
disk	v	123	hash
\N	\N	200	hash
\.
COPY public.shared_vault_versions (storage_target, object_key, size, sha256) FROM stdin;
disk	sv	123	hash
\.
COPY public.inbox_tasks (body_target, body_key, body_size, body_sha256) FROM stdin;
disk	task	42	hash
\.
COPY public.inbox_task_edits (target_id, object_key, body_size, body_sha256, state) FROM stdin;
disk	edit	42	hash	pending
disk	stale	42	hash	conflict
\.
COPY public.inbox_draft_attachments (target_id, object_key, name, ready, removed, size, sha256) FROM stdin;
disk	att	A	t	f	5	hash
disk	removed	B	t	t	4	hash
disk	upload	C	f	f	3	hash
\.
COPY public.devices (id, user_id, backup_target) FROM stdin;
d	u	rest
\.
COPY public.storage_backup_objects (device_id, path, size, sha256) FROM stdin;
d	data/00/test	42	hash
\.
COPY public.backup_snapshots (device_id, snapshot_id) FROM stdin;
d	aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
\.
COPY public.mobile_push_tokens (device_id, token_cipher, voip_cipher) FROM stdin;
d	test	\N
\.
COPY public.code_native_turns (task_id, owner_id, entry_id, entry_project_id, session_id, contract_hash) FROM stdin;
t	u	e	\N	ses_s	\\x0000000000000000000000000000000000000000000000000000000000000000
\.
COPY public.tasks (id, actor_id, generation, engine_trace) FROM stdin;
t	u	1	{"code_snapshot":"write"}
\.
COPY public.storage_objects (target_id, key, size, sha256, header) FROM stdin;
disk	f	3	hash	\N
disk	reserved	8	hash	\N
\.
COPY public.storage_gc (target_id, key) FROM stdin;
disk	f
\.
-- PostgreSQL database dump complete
"#;
    // Locking a photo points its earlier rows, with size 0, at the sealed object.
    #[tokio::test]
    async fn rows_of_a_locked_photo_take_the_size_of_the_sealed_object() {
        let sealed = "disk\tsealed\tl\tsealed.lumen-photo\t8\thash";
        let emptied = "disk\tsealed\tp\tp.lumen-photo\t0\thash";
        for rows in [[sealed, emptied], [emptied, sealed]] {
            let dump = COPY
                .replace("disk\tnew\tf2\tSecond.txt\t4\thash", &rows.join("\n"))
                .replace("disk\treserved\t8\thash", "disk\tsealed\t8\thash");
            let found = inventory(dump.as_bytes()).await.unwrap();
            assert_eq!(found.paths["app/files/sealed"].size, Some(8));
        }
        // Another content under the key is still refused.
        let dump = COPY.replace("disk\tf\t3\thash", "disk\tf\t3\tother");
        assert!(inventory(dump.as_bytes()).await.is_err());
    }
    #[tokio::test]
    async fn publication_wins_and_all_writers_have_paths() {
        let found = inventory(COPY.as_bytes()).await.unwrap();
        assert_eq!((found.users, found.files), (1, 2));
        assert_eq!(found.paths.len(), 14);
        for path in [
            "app/files/f",
            "app/files/new",
            "app/files/v",
            "app/files/sv",
            "app/files/task",
            "app/files/edit",
            "app/files/att",
            "backups/u/d/data/00/test",
            "app/engines/u/account/runtime/history-t/write",
        ] {
            assert!(found.paths.contains_key(path), "{path}");
        }
        assert!(found.missing.contains("External store"));
    }
    #[tokio::test]
    async fn rest_catalogue_demands_config_and_every_snapshot() {
        let found = inventory(COPY.as_bytes()).await.unwrap();
        assert!(found.paths.contains_key("backups/u/d/config"));
        assert!(
            found
                .paths
                .contains_key(&format!("backups/u/d/snapshots/{}", "a".repeat(64)))
        );
    }
    #[tokio::test]
    async fn catalogue_also_checks_the_drive_backed_repository() {
        let objects = COPY.replace("d\tu\trest", "d\tu\tdisk");
        let found = inventory(objects.as_bytes()).await.unwrap();
        assert!(found.paths.contains_key(&format!(
            "app/files/backups/u/d/snapshots/{}",
            "a".repeat(64)
        )));
    }
    #[tokio::test]
    async fn missing_push_configuration_is_visible() {
        assert!(
            inventory(COPY.as_bytes())
                .await
                .unwrap()
                .missing
                .iter()
                .any(|m| m.contains("APNs"))
        );
    }
    #[test]
    fn pending_recordings_survive() {
        assert!(!EXCLUDES.contains(&"app/meeting-recordings"));
    }
    #[tokio::test]
    async fn empty_history_is_not_a_saved_object() {
        let found = inventory(COPY.as_bytes()).await.unwrap();
        let obj = &found.paths["app/engines/u/account/runtime/history-t/write"];
        assert!(!obj.fits(&json!({"size":0})));
        assert_eq!(obj.history.as_ref().unwrap()["entry"], "e");
    }

    // A history that was proven is not read again while its file and its turn stay as they were.
    #[tokio::test]
    async fn an_unchanged_history_is_proven_once() {
        use std::os::unix::fs::PermissionsExt;
        let (rt, sheet) = crate::runtime::server_backup::schedule::tests::fixture("history-once");
        let docker = "#!/bin/sh\ncase \"$*\" in *server-history*) cat >/dev/null; echo h >> asked; echo true;; *) cat >/dev/null; cat dump.copy;; esac\n";
        let restic = "#!/bin/sh\ncase \"$7\" in ls) cat listing;; dump) echo x;; esac\n";
        for (name, script) in [("docker", docker), ("restic", restic)] {
            std::fs::write(rt.root.join(name), script).unwrap();
            std::fs::set_permissions(rt.root.join(name), std::fs::Permissions::from_mode(0o700))
                .unwrap();
        }
        std::fs::write(rt.root.join("dump.copy"), COPY).unwrap();
        let repo = S3::new(&rt, &sheet).unwrap();
        let mut proven = BTreeMap::new();
        // The second night sees the same file, the third one a changed file.
        for changed in [1, 1, 2] {
            let listing: String = [
                "keys/key",
                "keys/meetings/key",
                "app/engines/u/account/runtime/history-t/write",
            ]
            .map(|path| {
                format!(
                    "{}\n",
                    json!({"type":"file","path":format!("/{path}"),"size":9,"inode":1,"mtime":"m","ctime":changed})
                )
            })
            .concat();
            std::fs::write(rt.root.join("listing"), listing).unwrap();
            let (missing, _) = repo
                .compare(
                    "db",
                    "before",
                    "after",
                    "secret",
                    &mut json!({}),
                    &mut proven,
                )
                .await
                .unwrap();
            assert!(!missing.iter().any(|name| name.contains("history-t")));
        }
        let asked = std::fs::read_to_string(rt.root.join("asked")).unwrap();
        assert_eq!(asked.lines().count(), 2);
        std::fs::remove_dir_all(&rt.root).unwrap();
    }

    // A file that no longer has the length the directory names is a gap like any other: the rest is saved.
    #[tokio::test]
    async fn a_file_of_another_length_is_a_named_gap() {
        use std::os::unix::fs::PermissionsExt;
        let (rt, sheet) = crate::runtime::server_backup::schedule::tests::fixture("wrong-length");
        let docker = "#!/bin/sh\ncat >/dev/null; cat dump.copy\n";
        let restic = "#!/bin/sh\ncase \"$7\" in ls) cat listing;; dump) echo x;; esac\n";
        for (name, script) in [("docker", docker), ("restic", restic)] {
            std::fs::write(rt.root.join(name), script).unwrap();
            std::fs::set_permissions(rt.root.join(name), std::fs::Permissions::from_mode(0o700))
                .unwrap();
        }
        std::fs::write(rt.root.join("dump.copy"), COPY).unwrap();
        let listing: String = [
            ("keys/key", 9),
            ("keys/meetings/key", 9),
            ("app/files/f", 2),
        ]
        .map(|(path, size)| {
            format!(
                "{}\n",
                json!({"type":"file","path":format!("/{path}"),"size":size})
            )
        })
        .concat();
        std::fs::write(rt.root.join("listing"), listing).unwrap();
        let repo = S3::new(&rt, &sheet).unwrap();
        let (missing, _) = repo
            .compare(
                "db",
                "before",
                "after",
                "secret",
                &mut json!({}),
                &mut BTreeMap::new(),
            )
            .await
            .unwrap();
        // It is restored as it is, so it must not read like a file that is gone.
        assert!(missing.contains("Beschädigt, kommt beschädigt zurück: First.txt (app/files/f)"));
        assert!(!missing.contains("First.txt (app/files/f)"));
        assert!(missing.contains("Second.txt (app/files/new)"));
        std::fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn truncated_or_unrecognised_copy_is_never_a_dump() {
        for bad in [
            COPY.split("-- PostgreSQL").next().unwrap().to_string(),
            COPY.replace("public.files", "public.renamed"),
            COPY.replace("data/00/test", "../key"),
        ] {
            assert!(inventory(bad.as_bytes()).await.is_err());
        }
    }
    #[test]
    fn vanished_is_only_for_proven_disappearances() {
        let vanished = |s: &str| {
            let mut errors = SourceErrors::default();
            for line in s.lines() {
                errors.push(Path::new("/install"), line);
            }
            errors.vanished()
        };
        let valid = r#"{"message_type":"error","error":{"message":"lstat /install/app/files/test: no such file or directory"},"item":"app/files/test"}"#;
        let end = r#"{"message_type":"exit_error","code":3,"message":"Warning: at least one source file could not be read"}"#;
        assert!(vanished(valid));
        assert!(vanished(&format!("{valid}\n{end}")));
        assert!(!vanished(end));
        for error in [
            String::new(),
            format!("{valid}\nunexpected"),
            valid.replace("no such file or directory", "permission denied"),
            valid.replace("app/files/test", "keys/key"),
            valid.replace("app/files/test", "../test"),
        ] {
            assert!(!vanished(&error));
        }
    }
}
