//! Operator-managed SSH targets. Private keys exist only encrypted or in anonymous RAM files.
//! Controller-only: project processes never receive SSH credentials.
use super::{Failure, Outcome};
use base64::{
    Engine,
    engine::general_purpose::{STANDARD, URL_SAFE},
};
use ring::{
    rand::{SecureRandom, SystemRandom},
    signature::{Ed25519KeyPair, KeyPair},
};
use rustix::{
    fd::OwnedFd,
    fs::{
        FileType, MemfdFlags, Mode, OFlags, SealFlags, fchmod, fcntl_add_seals, fstat,
        memfd_create, open,
    },
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    io::{Read, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        Mutex,
        atomic::{AtomicU8, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};
use uuid::Uuid;

const FIELDS: [&str; 12] = [
    "id",
    "title",
    "owner",
    "hostname",
    "port",
    "user",
    "root",
    "host_key",
    "fingerprint",
    "public_key",
    "enabled",
    "revision",
];
/// Build tools a target may report for the projects it builds.
const TOOLS: [&str; 9] = [
    "python3", "git", "node", "npm", "pnpm", "cargo", "go", "java", "dotnet",
];
const CHECKS: [&str; 6] = [
    "system",
    "shell",
    "directory",
    "owner",
    "private",
    "writable",
];
/// One line per passed check, `free=<KiB>` and `tool=<name>`. Arguments: build folder, then the tools.
/// `system` is what the agent needs: Linux on one of its architectures and `sha256sum` to check it.
const PROBE: &str = r#"set -f; r=$1; shift
for n; do command -v "$n" >/dev/null 2>&1 && echo "tool=$n"; done
case $(uname -s)/$(uname -m) in Linux/x86_64|Linux/aarch64) command -v sha256sum >/dev/null 2>&1 && echo system;; esac
[ -f /bin/sh ] && echo shell
if [ -d "$r" ] && [ ! -L "$r" ]; then
echo directory
[ -w "$r" ] && echo writable
df -Pk "$r" | awk 'NR==2{print "free=" $4}'
set -- $(ls -ldn "$r")
[ "$3" = "$(id -u)" ] && [ "$3" != 0 ] && echo owner
case $1 in d???--[-S]--[-T]*) echo private;; esac
fi
"#;

pub(super) fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

fn matches(
    text: &str,
    first: impl Fn(char) -> bool,
    rest: impl Fn(char) -> bool,
    most: usize,
) -> bool {
    let mut chars = text.chars();
    chars.next().is_some_and(first) && text.chars().count() <= most + 1 && chars.all(rest)
}

/// A name such as `build-host`: a lowercase letter, then up to 39 lowercase letters, digits or dashes.
fn short_name(text: &str) -> bool {
    matches(
        text,
        |c| c.is_ascii_lowercase(),
        |c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-',
        39,
    )
}

/// A program a target may start: `{"title":…,"command":[…]}`.
pub(crate) fn validate_program(command: &Value) -> Outcome<()> {
    let valid = command.as_object().is_some_and(|fields| fields.len() == 2)
        && command["title"]
            .as_str()
            .is_some_and(|title| (1..=100).contains(&title.chars().count()))
        && command["command"].as_array().is_some_and(|args| {
            (1..=32).contains(&args.len())
                && args.iter().all(|arg| {
                    arg.as_str().is_some_and(|arg| {
                        !arg.is_empty() && !arg.contains('\0') && arg.chars().count() <= 4096
                    })
                })
        });
    if valid {
        Ok(())
    } else {
        Err(value("Invalid SSH MCP command"))
    }
}

/// The options every controller SSH call uses, ending with the target's host alias.
pub(crate) fn arguments(target: &Value) -> Vec<String> {
    [
        "-T",
        "-F",
        target["config"].as_str().unwrap_or_default(),
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oForwardAgent=no",
        "-oClearAllForwardings=yes",
        "-oPermitLocalCommand=no",
        "-oConnectTimeout=15",
        "-oServerAliveInterval=10",
        "-oServerAliveCountMax=3",
        "--",
        target["host"].as_str().unwrap_or_default(),
    ]
    .map(str::to_owned)
    .to_vec()
}

/// Where an SSH connection goes: a host name or address without URL, the port and the account.
pub(crate) fn address(target: &Value) -> Outcome<()> {
    let text = |name: &str| target[name].as_str();
    if !text("hostname").is_some_and(|host| {
        matches(
            host,
            |c| c.is_ascii_alphanumeric(),
            |c| c.is_ascii_alphanumeric() || matches!(c, '.' | ':' | '-'),
            252,
        )
    }) {
        return Err(value(
            "Bitte einen Hostnamen oder eine IP-Adresse ohne URL angeben.",
        ));
    }
    if !text("user").is_some_and(|user| {
        matches(
            user,
            |c| c.is_ascii_lowercase() || c == '_',
            |c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '_' | '.' | '-'),
            63,
        )
    }) {
        return Err(value("Ungültiger SSH-Benutzer."));
    }
    if !target["port"]
        .as_u64()
        .is_some_and(|port| (1..=65535).contains(&port))
    {
        return Err(value("Ungültiger SSH-Port."));
    }
    Ok(())
}

fn field<'a>(blob: &mut &'a [u8]) -> Option<&'a [u8]> {
    let size = u32::from_be_bytes(blob.get(..4)?.try_into().ok()?) as usize;
    let value = blob.get(4..4 + size)?;
    *blob = &blob[4 + size..];
    Some(value)
}

/// The canonical `type base64` form of an independently checked host key.
pub(crate) fn host_key(text: &str) -> Option<String> {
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
pub(crate) fn fingerprint(host_key: &str) -> String {
    let blob = STANDARD
        .decode(host_key.split(' ').nth(1).unwrap_or_default())
        .unwrap_or_default();
    format!(
        "SHA256:{}",
        STANDARD.encode(Sha256::digest(blob)).trim_end_matches('=')
    )
}

fn string(output: &mut Vec<u8>, value: &[u8]) {
    output.extend((value.len() as u32).to_be_bytes());
    output.extend(value);
}

/// A new Ed25519 key: its OpenSSH public key text and its unencrypted OpenSSH private key file.
pub(super) fn keypair(random: &SystemRandom) -> Outcome<(String, String)> {
    let unavailable = |_| value("Der interne Schlüsselschutz ist nicht verfügbar.");
    let document = Ed25519KeyPair::generate_pkcs8(random).map_err(unavailable)?;
    let pair = Ed25519KeyPair::from_pkcs8(document.as_ref())
        .map_err(|_| unavailable(ring::error::Unspecified))?;
    // PKCS#8 v2 of ring: the seed follows the 16-byte prefix.
    let (seed, public) = (&document.as_ref()[16..48], pair.public_key().as_ref());
    let mut blob = Vec::new();
    string(&mut blob, b"ssh-ed25519");
    string(&mut blob, public);
    let mut check = [0u8; 4];
    random.fill(&mut check).map_err(unavailable)?;
    let mut private = Vec::new();
    private.extend(check);
    private.extend(check);
    string(&mut private, b"ssh-ed25519");
    string(&mut private, public);
    string(&mut private, &[seed, public].concat());
    string(&mut private, b"");
    for pad in 1..=8u8 {
        if private.len() % 8 == 0 {
            break;
        }
        private.push(pad);
    }
    let mut file = b"openssh-key-v1\0".to_vec();
    string(&mut file, b"none");
    string(&mut file, b"none");
    string(&mut file, b"");
    file.extend(1u32.to_be_bytes());
    string(&mut file, &blob);
    string(&mut file, &private);
    let lines = STANDARD
        .encode(file)
        .as_bytes()
        .chunks(70)
        .map(|line| String::from_utf8_lossy(line).into_owned())
        .collect::<Vec<_>>()
        .join("\n");
    Ok((
        format!("ssh-ed25519 {}", STANDARD.encode(blob)),
        format!(
            "-----BEGIN OPENSSH PRIVATE KEY-----\n{lines}\n-----END OPENSSH PRIVATE KEY-----\n"
        ),
    ))
}

/// A sealed read-only file in RAM and the path another process of this user can open it by.
fn memory_file(data: &[u8]) -> Outcome<(OwnedFd, String)> {
    let descriptor = memfd_create(
        "lumen-code-ssh",
        MemfdFlags::CLOEXEC | MemfdFlags::ALLOW_SEALING,
    )?;
    let mut file = std::fs::File::from(descriptor);
    file.write_all(data)?;
    fchmod(&file, Mode::from_raw_mode(0o400))?;
    fcntl_add_seals(
        &file,
        SealFlags::WRITE | SealFlags::SHRINK | SealFlags::GROW | SealFlags::SEAL,
    )?;
    let descriptor = OwnedFd::from(file);
    let path = format!(
        "/proc/{}/fd/{}",
        std::process::id(),
        std::os::fd::AsRawFd::as_raw_fd(&descriptor)
    );
    Ok((descriptor, path))
}

/// The private runtime capability: the environment value or the token file.
pub(crate) fn runtime_token() -> String {
    if let Ok(token) = std::env::var("LUMEN_CODE_RUNTIME_TOKEN")
        && !token.is_empty()
    {
        return token;
    }
    let path = std::env::var_os("LUMEN_CODE_RUNTIME_TOKEN_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()))
                .join("code-runtime/token")
        });
    std::fs::read_to_string(path)
        .map(|token| token.trim().to_owned())
        .unwrap_or_default()
}

type Handles = HashMap<(String, i64), (Vec<OwnedFd>, Value)>;

pub(crate) struct Registry {
    /// `LUMEN_CODE_ROOT`; empty when this process manages no targets.
    root: Option<PathBuf>,
    token: String,
    /// (target, revision) -> its RAM files and the settings that point at them.
    handles: Mutex<Handles>,
    checks: AtomicU8,
}

impl Registry {
    pub(crate) fn new(root: Option<&Path>, token: &str) -> Self {
        Self {
            root: root.map(Path::to_path_buf),
            token: token.into(),
            handles: Mutex::default(),
            checks: AtomicU8::new(0),
        }
    }

    pub(crate) fn from_environment() -> Self {
        Self::new(
            std::env::var_os("LUMEN_CODE_ROOT")
                .map(PathBuf::from)
                .as_deref(),
            &runtime_token(),
        )
    }

    pub(super) fn directory(&self) -> Outcome<PathBuf> {
        let unavailable = || value("Das geschützte SSH-Verzeichnis ist nicht verfügbar.");
        let code = self.root.as_ref().ok_or_else(unavailable)?;
        let root = code.join(".ssh-targets");
        // A command on Lumen's computer may have shut it (`projects::unlock`), or opened it so far that the
        // check below refuses it for everybody.
        super::projects::unlock(code, &root);
        if std::fs::symlink_metadata(&root)
            .is_ok_and(|info| info.is_dir() && info.mode() & 0o077 != 0)
        {
            let _ = std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700));
        }
        match std::fs::DirBuilder::new().mode(0o700).create(&root) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error.into()),
        }
        let info = std::fs::symlink_metadata(&root)?;
        if !info.is_dir()
            || info.uid() != rustix::process::getuid().as_raw()
            || info.mode() & 0o077 != 0
        {
            return Err(unavailable());
        }
        Ok(root)
    }

    pub(super) fn cipher(&self) -> Outcome<fernet::Fernet> {
        let unavailable = || value("Der interne Schlüsselschutz ist nicht verfügbar.");
        if self.token.len() < 32 {
            return Err(unavailable());
        }
        let key =
            Sha256::digest([b"lumen-code-ssh/v1\0".as_slice(), self.token.as_bytes()].concat());
        fernet::Fernet::new(&URL_SAFE.encode(key)).ok_or_else(unavailable)
    }

    pub(crate) fn read(&self, identity: &str) -> Outcome<Value> {
        self.entry("build-", identity)
    }

    /// One stored entry of the kind its name begins with: a build machine or a system access.
    pub(super) fn entry(&self, kind: &str, identity: &str) -> Outcome<Value> {
        let named = identity.strip_prefix(kind).is_some_and(|rest| {
            rest.len() == 24 && rest.bytes().all(|b| matches!(b, b'a'..=b'f' | b'0'..=b'9'))
        });
        if !named {
            return Err(value("Ungültige Buildrechner-Kennung."));
        }
        let file = self.directory()?.join(format!("{identity}.json"));
        if let Some(code) = &self.root {
            super::projects::unlock(code, &file);
        }
        let mut source = std::fs::File::from(open(
            file,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?);
        let info = fstat(&source)?;
        if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile || info.st_size > 65536 {
            return Err(value("Ungültige Zielkonfiguration."));
        }
        let mut text = String::new();
        source.read_to_string(&mut text)?;
        serde_json::from_str(&text).map_err(|_| value("Ungültige Zielkonfiguration."))
    }

    pub(super) fn save(&self, target: &Value) -> Outcome<()> {
        let directory = self.directory()?;
        let identity = target["id"].as_str().unwrap_or_default();
        let temporary = directory.join(format!("{identity}.{}", Uuid::new_v4().simple()));
        let written = (|| -> Outcome<()> {
            let mut output = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .custom_flags(OFlags::NOFOLLOW.bits() as i32)
                .mode(0o600)
                .open(&temporary)?;
            output.write_all(super::python(target).as_bytes())?;
            output.sync_all()?;
            Ok(std::fs::rename(
                &temporary,
                directory.join(format!("{identity}.json")),
            )?)
        })();
        let _ = std::fs::remove_file(temporary);
        written
    }

    fn stored(&self) -> Outcome<Vec<Value>> {
        let mut names = std::fs::read_dir(self.directory()?)?
            .flatten()
            .filter_map(|entry| {
                let name = entry.file_name().into_string().ok()?;
                (name.starts_with("build-") && name.ends_with(".json"))
                    .then(|| name.trim_end_matches(".json").to_owned())
            })
            .collect::<Vec<_>>();
        names.sort();
        names.iter().map(|name| self.read(name)).collect()
    }

    pub(crate) fn listing(&self) -> Outcome<Vec<Value>> {
        Ok(self.stored()?.iter().map(public).collect())
    }

    /// Register a build machine. It stays disabled until a check with its host key succeeded.
    pub(crate) fn create(&self, target: &Value) -> Outcome<Value> {
        let text = |name: &str| target[name].as_str();
        let complete = target.as_object().is_some_and(|fields| {
            fields.len() == 7
                && [
                    "title", "owner", "hostname", "port", "user", "root", "host_key",
                ]
                .iter()
                .all(|name| fields.contains_key(*name))
        });
        if !complete {
            return Err(value("Bitte alle Angaben zum Buildrechner ausfüllen."));
        }
        let owner = text("owner")
            .and_then(|owner| Uuid::parse_str(owner).ok())
            .ok_or_else(|| value("Ungültiger Besitzer."))?
            .to_string();
        let control = |text: &str| text.chars().any(|c| (c as u32) < 32);
        if !text("title")
            .is_some_and(|title| (1..=100).contains(&title.chars().count()) && !control(title))
        {
            return Err(value("Ungültiger Anzeigename."));
        }
        address(target)?;
        if !text("root").is_some_and(|root| {
            root.chars().count() <= 1024
                && root.starts_with('/')
                && !root.split('/').any(|part| part == "..")
                && !control(root)
        }) {
            return Err(value("Bitte einen absoluten privaten Buildordner angeben."));
        }
        let host = text("host_key")
            .and_then(|key| host_key(key.trim()))
            .ok_or_else(|| {
                value("Bitte einen gültigen, unabhängig geprüften SSH-Hostschlüssel angeben.")
            })?;
        let (public_key, private) = keypair(&SystemRandom::new())?;
        let identity = format!("build-{}", &Uuid::new_v4().simple().to_string()[..24]);
        let mut result = target.clone();
        for (name, field) in [
            ("id", json!(identity)),
            ("owner", json!(owner)),
            ("host_key", json!(host)),
            ("enabled", json!(false)),
            ("revision", json!(1)),
            ("fingerprint", json!(fingerprint(&host))),
            (
                "public_key",
                json!(format!("{public_key} lumen-{identity}")),
            ),
            ("secret", json!(self.cipher()?.encrypt(private.as_bytes()))),
        ] {
            result[name] = field;
        }
        let _guard = self.handles.lock().expect("ssh handles");
        if self.stored()?.len() >= 100 {
            return Err(value("Maximal 100 verwaltete Buildrechner."));
        }
        self.save(&result)?;
        Ok(public(&result))
    }

    /// The SSH settings of one stored target; its key and host key live in sealed RAM files.
    pub(super) fn target(&self, stored: &Value) -> Outcome<Value> {
        let key = (
            stored["id"].as_str().unwrap_or_default().to_owned(),
            stored["revision"].as_i64().unwrap_or_default(),
        );
        let mut handles = self.handles.lock().expect("ssh handles");
        if let Some((_, settings)) = handles.get(&key) {
            return Ok(settings.clone());
        }
        let text = |name: &str| stored[name].as_str().unwrap_or_default();
        let secret = self
            .cipher()?
            .decrypt(text("secret"))
            .map_err(|_| value("Der interne Schlüsselschutz ist nicht verfügbar."))?;
        let (private_fd, private) = memory_file(&secret)?;
        let (known_fd, known) =
            memory_file(format!("{} {}\n", text("id"), text("host_key")).as_bytes())?;
        let config = format!(
            "Host {id}\n HostName {host}\n Port {port}\n User {user}\n IdentityFile {private}\n IdentitiesOnly yes\n HostKeyAlias {id}\n UserKnownHostsFile {known}\n GlobalKnownHostsFile /dev/null\n UpdateHostKeys no\n",
            id = text("id"),
            host = text("hostname"),
            port = stored["port"],
            user = text("user"),
        );
        let (config_fd, path) = memory_file(config.as_bytes())?;
        let settings = json!({
            "title":stored["title"],
            "owners":[stored["owner"]],
            "host":stored["id"],
            "config":path,
            "root":stored["root"],
        });
        handles.insert(
            key,
            (vec![private_fd, known_fd, config_fd], settings.clone()),
        );
        Ok(settings)
    }

    pub(super) fn forget(&self, identity: &str) {
        self.handles
            .lock()
            .expect("ssh handles")
            .retain(|(id, _), _| id != identity);
    }

    /// Every target this owner may use: released managed targets and the operator's target file.
    pub(crate) fn targets(&self, owner: &str) -> Outcome<Map<String, Value>> {
        let mut result = Map::new();
        if self.root.is_some() {
            for stored in self.stored()? {
                if stored["enabled"] == true && stored["owner"] == owner {
                    result.insert(
                        stored["id"].as_str().unwrap_or_default().to_owned(),
                        self.target(&stored)?,
                    );
                }
            }
        }
        let Some(path) = std::env::var_os("LUMEN_CODE_SSH_TARGETS").filter(|path| !path.is_empty())
        else {
            return Ok(result);
        };
        let invalid = || value("Invalid SSH target configuration");
        let values: Map<String, Value> =
            serde_json::from_slice(&std::fs::read(path)?).map_err(|_| invalid())?;
        for (identity, target) in values {
            if !short_name(&identity) {
                return Err(value("Invalid SSH target name"));
            }
            let owners = target["owners"].as_array().ok_or_else(invalid)?;
            if !owners.iter().any(|value| value == owner) {
                continue;
            }
            if owners.len() != 1 {
                return Err(value("Use a separate SSH build account for each owner"));
            }
            let absolute = |name: &str| {
                target[name]
                    .as_str()
                    .is_some_and(|path| path.starts_with('/'))
            };
            if !target["host"].as_str().is_some_and(|host| {
                matches(
                    host,
                    |c| c.is_ascii_alphanumeric(),
                    |c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'),
                    99,
                )
            }) || !absolute("root")
                || !absolute("config")
                || !target["title"]
                    .as_str()
                    .is_some_and(|title| (1..=100).contains(&title.chars().count()))
            {
                return Err(invalid());
            }
            for (name, command) in target["mcp"].as_object().into_iter().flatten() {
                if !short_name(name) {
                    return Err(value("Invalid SSH MCP name"));
                }
                validate_program(command)?;
            }
            result.insert(identity, target);
        }
        Ok(result)
    }

    /// The execution target a project selected, if any.
    pub(crate) fn selected(&self, project: &Path) -> Outcome<Option<(String, Value)>> {
        // A shut folder above would read as "no target selected" (`projects::unlock`).
        if let Some(code) = &self.root {
            super::projects::unlock(code, project);
        }
        let path = project.join(".execution.json");
        let identity = if path.exists() {
            serde_json::from_slice::<Value>(&std::fs::read(path)?)
                .ok()
                .and_then(|saved| saved["target"].as_str().map(str::to_owned))
                .ok_or_else(|| value("Invalid execution settings"))?
        } else {
            String::new()
        };
        if matches!(identity.as_str(), "" | "local") {
            return Ok(None);
        }
        let owner = project
            .parent()
            .and_then(Path::file_name)
            .and_then(|name| name.to_str())
            .unwrap_or_default();
        match self.targets(owner)?.remove(&identity) {
            Some(target) => Ok(Some((identity, target))),
            None => Err(value("SSH target is no longer available for this account")),
        }
    }

    /// Readiness only: no project code, file writes or credential output.
    pub(crate) fn probe(&self, owner: &str, identity: &str) -> Outcome<Value> {
        let target = self
            .targets(owner)?
            .remove(identity)
            .ok_or_else(|| value("Dieses SSH-Ziel ist für dein Konto nicht freigegeben."))?;
        let result = probe_target(&target, identity)?;
        if self.targets(owner)?.get(identity) != Some(&target) {
            return Err(value(
                "Die Freigabe des SSH-Ziels wurde während der Prüfung geändert.",
            ));
        }
        Ok(result)
    }

    /// Check a managed target; `activate` releases it when the check found it ready.
    pub(crate) fn check(&self, identity: &str, revision: i64, activate: bool) -> Outcome<Value> {
        let mut stored = self.read(identity)?;
        if stored["revision"] != revision {
            return Err(value("Der Buildrechner wurde inzwischen geändert."));
        }
        if activate && stored["enabled"] == true {
            return Err(value("Der Buildrechner ist bereits freigegeben."));
        }
        let settings = self.target(&stored)?;
        if self
            .checks
            .try_update(Ordering::SeqCst, Ordering::SeqCst, |running| {
                (running < 2).then_some(running + 1)
            })
            .is_err()
        {
            return Err(value(
                "Es laufen bereits zwei SSH-Prüfungen. Bitte kurz warten.",
            ));
        }
        let report = probe_target(&settings, identity);
        self.checks.fetch_sub(1, Ordering::SeqCst);
        let report = report?;
        if self.read(identity)?["revision"] != revision {
            return Err(value(
                "Der Buildrechner wurde während der Prüfung geändert.",
            ));
        }
        if activate {
            if report["ready"] != true {
                return Err(value("Der Buildrechner ist noch nicht bereit."));
            }
            stored["enabled"] = json!(true);
            stored["revision"] = json!(revision + 1);
            self.save(&stored)?;
        }
        Ok(json!({"report":report,"target":public(&stored)}))
    }

    /// Remove a managed target and return its owner.
    pub(crate) fn remove(&self, identity: &str, revision: i64) -> Outcome<String> {
        let stored = self.read(identity)?;
        if stored["revision"] != revision {
            return Err(value("Der Buildrechner wurde inzwischen geändert."));
        }
        std::fs::remove_file(self.directory()?.join(format!("{identity}.json")))?;
        self.forget(identity);
        Ok(stored["owner"].as_str().unwrap_or_default().to_owned())
    }
}

fn public(stored: &Value) -> Value {
    let mut result = Map::new();
    for name in FIELDS {
        result.insert(name.into(), stored[name].clone());
    }
    Value::Object(result)
}

/// Ask a target whether it can run builds; a slow or talkative target is cut off.
pub(crate) fn probe_target(target: &Value, identity: &str) -> Outcome<Value> {
    const SLOW: &str = "Die SSH-Prüfung hat zu lange gedauert. Prüfe die Verbindung.";
    const INVALID: &str = "Das SSH-Ziel hat keine gültige Prüfantwort gesendet.";
    let mut words = vec![
        "sh",
        "-c",
        PROBE,
        "lumen-probe",
        target["root"].as_str().unwrap_or_default(),
    ];
    words.extend(TOOLS);
    let command = super::join(&words);
    let (reader, writer) = std::io::pipe()?;
    let mut child = Command::new("ssh")
        .args(arguments(target))
        .arg(command)
        .env_clear()
        .envs([
            ("PATH", "/bin:/usr/bin"),
            ("HOME", "/nonexistent"),
            ("LC_ALL", "C"),
        ])
        .stdin(Stdio::null())
        .stdout(writer.try_clone()?)
        .stderr(writer)
        .spawn()?;
    let (parts, received) = mpsc::channel();
    std::thread::spawn(move || {
        let mut reader = reader;
        let mut buffer = [0u8; 4096];
        while let Ok(size @ 1..) = reader.read(&mut buffer) {
            if parts.send(buffer[..size].to_vec()).is_err() {
                break;
            }
        }
    });
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut output = Vec::new();
    let read = (|| -> Outcome<i32> {
        loop {
            match received.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
                Ok(part) => {
                    output.extend(part);
                    if output.len() > 16384 {
                        return Err(value(INVALID));
                    }
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
                Err(mpsc::RecvTimeoutError::Timeout) => return Err(value(SLOW)),
            }
        }
        loop {
            if let Some(status) = child.try_wait()? {
                return Ok(status.code().unwrap_or(1));
            }
            if Instant::now() > deadline {
                return Err(value(SLOW));
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    })();
    if !matches!(child.try_wait(), Ok(Some(_))) {
        let _ = child.kill();
        let _ = child.wait();
    }
    if read? != 0 {
        let message = String::from_utf8_lossy(&output);
        return Err(value(
            if message.contains("Host key verification failed")
                || message.contains("REMOTE HOST IDENTIFICATION HAS CHANGED")
            {
                "Der SSH-Hostschlüssel fehlt oder stimmt nicht überein. Lass ihn unabhängig prüfen."
            } else if message.contains("Permission denied") {
                "Der SSH-Zugang wurde abgelehnt. Prüfe das freigegebene Konto und seinen Schlüssel."
            } else {
                "Die Verbindung oder die Systemprüfung ist fehlgeschlagen. Prüfe das SSH-Ziel."
            },
        ));
    }
    report(identity, &output)
}

/// The readiness of a target from the lines its probe printed.
fn report(identity: &str, output: &[u8]) -> Outcome<Value> {
    const INVALID: &str = "Das SSH-Ziel hat keine gültige Prüfantwort gesendet.";
    let (mut checks, mut free, mut tools) = (Map::new(), 0u64, Vec::new());
    for name in CHECKS {
        checks.insert(name.into(), json!(false));
    }
    for line in std::str::from_utf8(output)
        .map_err(|_| value(INVALID))?
        .lines()
    {
        if let Some(size) = line.strip_prefix("free=") {
            free = size
                .parse::<u64>()
                .map_err(|_| value(INVALID))?
                .saturating_mul(1024);
        } else if let Some(tool) = line.strip_prefix("tool=")
            && TOOLS.contains(&tool)
        {
            tools.push(tool.to_owned());
        } else if CHECKS.contains(&line) {
            checks.insert(line.into(), json!(true));
        } else {
            return Err(value(INVALID));
        }
    }
    Ok(json!({
        "target":identity,
        "ready":checks.values().all(|value| value == true),
        "checks":checks,
        "free_bytes":free,
        "tools":tools,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn managed() -> (tempfile::TempDir, Registry, Value) {
        let root = tempfile::tempdir().expect("root");
        let registry = Registry::new(Some(root.path()), &"synthetic-runtime-key-".repeat(3));
        let (host, _) = keypair(&SystemRandom::new()).expect("host key");
        let target = json!({"title":"Testrechner","owner":Uuid::new_v4().to_string(),"hostname":"127.0.0.1",
            "port":22,"user":"builder","root":"/srv/builds","host_key":format!("{host} comment")});
        (root, registry, target)
    }

    fn message(result: Outcome<impl Sized>) -> String {
        match result {
            Err(Failure::Value(detail)) => detail,
            Err(other) => panic!("unexpected failure {other:?}"),
            Ok(_) => panic!("unexpected success"),
        }
    }

    #[test]
    fn a_mode_that_a_command_changed_is_given_back() {
        use std::os::unix::fs::PermissionsExt;
        let (root, registry, target) = managed();
        let created = registry.create(&target).expect("create");
        let project = root
            .path()
            .join(target["owner"].as_str().expect("owner"))
            .join("entry");
        std::fs::create_dir_all(&project).expect("project");
        let selection = json!({"target":created["id"]}).to_string();
        std::fs::write(project.join(".execution.json"), selection).expect("selection");
        let folder = root.path().join(".ssh-targets");
        // Shut, opened so far that the check would refuse it, one machine's file and the code root itself shut.
        let file = folder.join(format!("{}.json", created["id"].as_str().expect("id")));
        for (path, mode) in [
            (&file, 0o000),
            (&folder, 0o000),
            (&folder, 0o777),
            (&root.path().into(), 0o000),
        ] {
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode)).expect("mode");
            assert_eq!(registry.stored().expect("stored").len(), 1, "{mode:o}");
        }
        // A project's selection is still seen: a shut code root must not read as "no target".
        std::fs::set_permissions(root.path(), std::fs::Permissions::from_mode(0o000))
            .expect("mode");
        assert!(!matches!(registry.selected(&project), Ok(None)));
    }

    #[test]
    fn key_is_encrypted_and_an_unreleased_target_is_not_visible() {
        let (root, registry, target) = managed();
        let created = registry.create(&target).expect("create");
        let identity = created["id"].as_str().expect("id");
        let path = root.path().join(format!(".ssh-targets/{identity}.json"));
        let raw = std::fs::read_to_string(&path).expect("stored");
        assert!(created.get("secret").is_none() && !raw.contains("PRIVATE KEY"));
        assert!(
            created["fingerprint"]
                .as_str()
                .is_some_and(|f| f.starts_with("SHA256:") && !f.ends_with('='))
        );
        assert_eq!(
            created["host_key"]
                .as_str()
                .expect("key")
                .split(' ')
                .count(),
            2
        );
        assert!(
            registry
                .targets(target["owner"].as_str().expect("owner"))
                .expect("targets")
                .is_empty()
        );
        assert_eq!(
            registry.listing().expect("listing"),
            std::slice::from_ref(&created)
        );
        for path in [path.as_path(), path.parent().expect("folder")] {
            assert_eq!(std::fs::metadata(path).expect("info").mode() & 0o077, 0);
        }
        // Released, the target hands out sealed RAM files that OpenSSH can read; removal closes them.
        let mut stored = registry.read(identity).expect("read");
        stored["enabled"] = json!(true);
        registry.save(&stored).expect("save");
        let owner = target["owner"].as_str().expect("owner");
        let settings = registry.targets(owner).expect("targets")[identity].clone();
        assert!(
            registry
                .targets(&Uuid::new_v4().to_string())
                .expect("foreign")
                .is_empty()
        );
        let config =
            std::fs::read_to_string(settings["config"].as_str().expect("config")).expect("config");
        assert!(
            config.contains(&format!("HostKeyAlias {identity}"))
                && config.contains("IdentitiesOnly yes")
        );
        let key = config
            .split("IdentityFile ")
            .nth(1)
            .and_then(|rest| rest.lines().next())
            .expect("key path");
        let private = std::fs::read_to_string(key).expect("private key");
        assert!(private.contains("OPENSSH PRIVATE KEY"));
        assert!(std::fs::OpenOptions::new().write(true).open(key).is_err());
        let derived = Command::new("ssh-keygen")
            .args(["-y", "-f", key])
            .output()
            .expect("ssh-keygen");
        assert!(
            derived.status.success(),
            "{}",
            String::from_utf8_lossy(&derived.stderr)
        );
        assert!(
            created["public_key"]
                .as_str()
                .expect("public")
                .starts_with(String::from_utf8_lossy(&derived.stdout).trim())
        );
        assert_eq!(
            message(registry.remove(identity, 2)),
            "Der Buildrechner wurde inzwischen geändert."
        );
        let config = settings["config"].as_str().expect("config");
        let file = |path| std::fs::metadata(path).map(|it| (it.dev(), it.ino()));
        let before = file(config).expect("config");
        assert_eq!(registry.remove(identity, 1).expect("remove"), owner);
        // Closed: the descriptor's path is gone or, reused by another thread meanwhile, names another file. Looked at
        // only: to read it would take what another test's Git just wrote into its pipe.
        assert!(file(config).map_or(true, |after| after != before));
        assert!(matches!(registry.read(identity), Err(Failure::Missing)));
    }

    #[test]
    fn incomplete_or_weak_targets_are_refused() {
        let (_root, registry, target) = managed();
        for (name, changed) in [
            ("hostname", json!("https://host")),
            ("hostname", json!("host\nProxyCommand evil")),
            ("user", json!("Root")),
            ("user", json!("root\nHost *")),
            ("port", json!(0)),
            ("port", json!(true)),
            ("root", json!("relative")),
            ("root", json!("/srv/../etc")),
            ("title", json!("")),
            ("host_key", json!("ssh-ed25519 AAAA")),
            ("host_key", json!("ssh-dss AAAAB3NzaC1kc3M=")),
        ] {
            let mut value = target.clone();
            value[name] = changed;
            assert!(
                matches!(registry.create(&value), Err(Failure::Value(_))),
                "{name}"
            );
        }
        let mut extra = target.clone();
        extra["enabled"] = json!(true);
        assert_eq!(
            message(registry.create(&extra)),
            "Bitte alle Angaben zum Buildrechner ausfüllen."
        );
        assert!(validate_program(&json!({"title":"Echo","command":["echo","--once"]})).is_ok());
        assert!(validate_program(&json!({"title":"Echo","command":[]})).is_err());
        assert!(host_key("ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg=").is_some());
        assert_eq!(
            arguments(&json!({"config":"/c","host":"h"}))
                .last()
                .map(String::as_str),
            Some("h")
        );
    }

    #[test]
    fn the_probe_reports_each_check_of_the_build_folder() {
        let folder = tempfile::tempdir().expect("folder");
        let mode = |mode| {
            std::fs::set_permissions(
                folder.path(),
                std::os::unix::fs::PermissionsExt::from_mode(mode),
            )
            .expect("mode")
        };
        mode(0o700);
        let probe = |path: &Path| {
            let output = Command::new("sh")
                .args(["-c", PROBE, "lumen-probe"])
                .arg(path)
                .args(["git", "lumen-no-such-tool"])
                .output()
                .expect("sh");
            report("builder", &output.stdout)
        };
        let ready = probe(folder.path()).expect("probe");
        assert_eq!(ready["checks"]["directory"], true);
        assert_eq!(ready["checks"]["private"], true);
        assert_eq!(ready["checks"]["writable"], true);
        assert_eq!(ready["checks"]["shell"], true);
        // The agent is built for Linux on x86_64 and aarch64.
        assert_eq!(
            ready["checks"]["system"],
            cfg!(any(target_arch = "x86_64", target_arch = "aarch64"))
        );
        assert_eq!(
            ready["checks"]["owner"],
            rustix::process::getuid().as_raw() != 0
        );
        assert!(ready["free_bytes"].as_u64().is_some_and(|free| free > 0));
        assert_eq!(ready["tools"], json!(["git"]));
        std::fs::set_permissions(
            folder.path(),
            std::os::unix::fs::PermissionsExt::from_mode(0o750),
        )
        .expect("mode");
        let shared = probe(folder.path()).expect("shared");
        assert_eq!(
            (shared["ready"].clone(), shared["checks"]["private"].clone()),
            (json!(false), json!(false))
        );
        let missing = probe(&folder.path().join("missing")).expect("missing");
        assert_eq!(missing["checks"]["directory"], false);
        assert_eq!(missing["free_bytes"], 0);
        for invalid in [&b"system\nsurprise\n"[..], b"free=many\n", b"\xff\n"] {
            assert!(report("builder", invalid).is_err());
        }
        assert_eq!(report("builder", b"tool=git\ntool=other\n").ok(), None);
        // The login shell may be fish, which reads `\\` and `\'` inside single quotes.
        assert!(!PROBE.contains("\\\\") && !PROBE.contains("\\'"));
    }

    #[test]
    fn a_changed_or_failed_probe_never_grants_access() {
        let (_root, registry, target) = managed();
        let created = registry.create(&target).expect("create");
        let identity = created["id"].as_str().expect("id");
        // Nothing listens for this key on the loopback SSH port: the check fails and nothing is released.
        assert!(matches!(
            registry.check(identity, 1, true),
            Err(Failure::Value(_))
        ));
        assert_eq!(registry.read(identity).expect("read")["enabled"], false);
        assert_eq!(
            message(registry.check(identity, 2, false)),
            "Der Buildrechner wurde inzwischen geändert."
        );
        assert!(
            registry
                .selected(Path::new("/nonexistent/owner/project"))
                .expect("selected")
                .is_none()
        );
    }
}
