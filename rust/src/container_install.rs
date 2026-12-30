//! Private one-time preparation for the image-based container distribution (`deploy/container/lumen`).
//!
//! The launcher runs this once per action in a throwaway container with the install folder mounted at
//! `/install`, no network and only the chown capabilities. It writes `.lumen-install.json` (the committed
//! private metadata), the derived `.env` and the data folders. Files written by the former Python helper
//! stay valid: every derived line of `.env` must still be there byte for byte, the metadata is checked by its
//! key set. The operator may add own lines to `.env`.

use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::net::Ipv4Addr;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt, lchown};
use std::path::{Path, PathBuf};

use crate::server_key::{self, env_name};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::{Map, Value, json};

const FOLDERS: [(&str, u32); 8] = [
    ("app", 10001),
    ("app/code-projects", 10001),
    ("app/code-runtime", 10001),
    ("keys", 10001),
    ("db", 999),
    ("backups", 0),
    ("caddy-data", 0),
    ("caddy-config", 0),
];
const SECRETS: [&str; 3] = ["LUMEN_DB_PASSWORD", "LUMEN_SECRET_KEY", "LUMEN_SETUP_TOKEN"];
const KEYS: [&str; 10] = [
    "format", "origin", "bind", "name", "uid", "gid", "host_dir", "email", "network", "secrets",
];

/// Every message of this program, each in both languages: name, German, English. `{0}`, `{1}` stand for values.
/// The launcher passes the language it chose as `LUMEN_LANG` (`de` or `en`); anything else prints English. The
/// command-line syntax of `usage` below is not a message of this table: it is the program's interface and
/// English in both languages, and the launcher never provokes it.
macro_rules! messages {
    ($($name:ident: $de:literal, $en:literal;)*) => {
        #[derive(Clone, Copy, Debug)]
        enum Msg { $($name),* }
        #[cfg(test)]
        const ALL: &[Msg] = &[$(Msg::$name),*];
        impl Msg {
            /// (German, English)
            fn texts(self) -> (&'static str, &'static str) {
                match self { $(Msg::$name => ($de, $en)),* }
            }
        }
    };
}

messages! {
    InstallFile: "Installationsdatei muss privat und regulär sein.",
        "The installation file must be private and a regular file.";
    UnknownState: "Unbekannter Installationsstand.", "Unknown installation state.";
    InvalidState: "Ungültiger Installationsstand.", "Invalid installation state.";
    Moved: "Datenordner wurde verschoben. Eine geprüfte Wiederherstellung verwenden.",
        "The data folder was moved. Use a verified restore.";
    NoSse42: "Diesem Prozessor fehlt SSE4.2, das Lumen braucht (x86_64 mit SSE4.2). In einer virtuellen Maschine den Prozessortyp auf „host“ stellen, sonst einen neueren Rechner verwenden.",
        "The processor lacks SSE4.2, which Lumen needs (x86_64 with SSE4.2). In a virtual machine, set the processor type to \"host\"; otherwise use a newer computer.";
    KernelOld: "Der Linux-Kern dieses Rechners ({0}) ist zu alt für Lumens Abschirmung (Landlock ABI 6, ab Linux 6.12). Eine neuere Linux-Version verwenden, zum Beispiel Ubuntu Server 26.04 LTS.",
        "The Linux kernel of this computer ({0}) is too old for the isolation Lumen uses (Landlock ABI 6, from Linux 6.12). Use a newer Linux version, for example Ubuntu Server 26.04 LTS.";
    NoNetwork: "Kein freies internes Netz gefunden.", "No free internal network found.";
    WebAddress: "Die Webadresse muss so aussehen: https://lumen.example.org oder https://192.168.1.20, ohne etwas dahinter.",
        "The web address must look like this: https://lumen.example.org or https://192.168.1.20, with nothing after it.";
    WebPort: "Der Port in der Webadresse muss zwischen 1 und 65535 liegen.",
        "The port in the web address must be between 1 and 65535.";
    Email: "Die E-Mail-Adresse ist ungültig. Beispiel: --email name@example.org",
        "The email address is invalid. Example: --email name@example.org";
    Owner: "Ungültiger Besitzer.", "Invalid owner.";
    Bind: "--bind braucht eine IPv4-Adresse dieses Rechners, oder 0.0.0.0 für alle seine Adressen.",
        "--bind needs an IPv4 address of this computer, or 0.0.0.0 for all of its addresses.";
    HttpLocal: "Mit http:// geht es nur auf diesem Rechner selbst (http://localhost). Für andere Geräte https:// verwenden, zum Beispiel https://192.168.1.20.",
        "http:// works only on this computer itself (http://localhost). For other devices use https://, for example https://192.168.1.20.";
    EmailHttp: "Eine E-Mail-Adresse für das Zertifikat gehört nur zu https://. --email weglassen.",
        "An email address for the certificate belongs only with https://. Leave out --email.";
    Name: "Ungültiger Installationsname.", "Invalid installation name.";
    DataPath: "Einen absoluten lokalen Datenordner verwenden.", "Use an absolute local data folder.";
    DataFolder: "Datenordner muss ein echtes Verzeichnis sein.", "The data folder must be a real folder.";
    AlreadyPrepared: "Installation bereits vorbereitet. Bestehende Webadresse und bestehenden Datenordner verwenden.",
        "Installation already prepared. Use the existing web address and data folder.";
    NotEmpty: "Einen leeren Datenordner für die neue Installation wählen.",
        "Choose an empty data folder for the new installation.";
    PrivateAddress: "Für eine IP-Adresse aus dem eigenen Netz gibt es kein öffentliches Zertifikat. --email weglassen; dann stellt Lumen das Zertifikat selbst aus.",
        "There is no public certificate for an IP address from your own network. Leave out --email; Lumen then issues the certificate itself.";
    UnknownNetworks: "Unbekannte Installationsnetze. Bestehenden geprüften Launcher verwenden.",
        "Unknown installation networks. Use the existing verified launcher.";
    EnvFile: "Bestehende Konfiguration wurde geändert; keine Schlüssel überschrieben. .env muss eine eigene Datei mit Rechten 600 sein.",
        "The existing configuration was changed; no keys were overwritten. .env must be a file of its own with permissions 600.";
    EnvImage: "{0} gehört nicht in .env, die Images stehen in images.env. Die Zeile aus .env entfernen.",
        "{0} does not belong in .env; the images are set in images.env. Remove the line from .env.";
    EnvTwice: "{0} steht mehr als einmal in .env. Die selbst ergänzte Zeile entfernen.",
        "{0} appears more than once in .env. Remove the line you added yourself.";
    EnvChanged: "Bestehende Konfiguration wurde geändert ({0} in .env); keine Schlüssel überschrieben.",
        "The existing configuration was changed ({0} in .env); no keys were overwritten.";
    DataSubfolder: "Ungültiges Datenverzeichnis.", "Invalid data folder.";
    UpdaterFolder: "Ungültiger Ordner des Update-Dienstes.", "Invalid folder of the update service.";
    NoAnswer: "Unter {0} antwortet noch nichts. Prüfen: Ist das die Adresse dieses Servers? Lässt seine Firewall (Ubuntu: sudo ufw allow {1}/tcp) und die des Anbieters Port {1} durch? Danach denselben Befehl noch einmal.",
        "Nothing answers at {0} yet. Check: Is this the address of this server? Do its firewall (Ubuntu: sudo ufw allow {1}/tcp) and your provider's firewall let port {1} through? Then run the same command again.";
    Io: "Die Installation ließ sich nicht lesen oder schreiben. Freien Speicher (df -h) und den Datenordner prüfen, dann denselben Befehl noch einmal.",
        "The installation could not be read or written. Check the free storage (df -h) and the data folder, then run the same command again.";
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Language {
    German,
    English,
}

/// `LUMEN_LANG` is `de` or `en`, set by the launcher by the same rule as its own messages; missing or anything else is English.
fn language(variable: Option<&str>) -> Language {
    if variable == Some("de") {
        Language::German
    } else {
        Language::English
    }
}

fn render(language: Language, message: Msg, values: &[String]) -> String {
    let (german, english) = message.texts();
    let mut text = if language == Language::German {
        german
    } else {
        english
    }
    .to_owned();
    for (index, value) in values.iter().enumerate() {
        text = text.replace(&format!("{{{index}}}"), value);
    }
    text
}

/// A refusal with its message and values; I/O and JSON failures print one general sentence.
enum Failure {
    Say(Msg, Vec<String>),
    Io,
}

impl Failure {
    fn with(message: Msg, values: &[&str]) -> Self {
        Failure::Say(message, values.iter().map(|v| (*v).to_owned()).collect())
    }
}

impl From<std::io::Error> for Failure {
    fn from(_: std::io::Error) -> Self {
        Failure::Io
    }
}

fn refuse<T>(message: Msg) -> Result<T, Failure> {
    Err(Failure::with(message, &[]))
}

struct Prepare {
    origin: String,
    bind: String,
    name: String,
    uid: i64,
    gid: i64,
    host_dir: Option<String>,
    email: String,
}

fn own(path: &Path, uid: u32, gid: u32) -> Result<(), Failure> {
    // Unit tests run unprivileged, as the former tests did with `own` patched out; the launcher
    // test drives the debug build the same way. Release builds always set the owners.
    if cfg!(test)
        || (cfg!(debug_assertions) && std::env::var_os("LUMEN_TEST_INSTALL_OWNERS").is_some())
    {
        return Ok(());
    }
    Ok(lchown(path, Some(uid), Some(gid))?)
}

fn real_dir(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|info| info.is_dir())
}

fn private_file(path: &Path) -> Result<Value, Failure> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() || info.mode() & 0o077 != 0 || info.len() > server_key::INSTALL_FILE_LIMIT {
        return refuse(Msg::InstallFile);
    }
    serde_json::from_slice(&fs::read(path)?).map_err(|_| Failure::Io)
}

fn hex64(value: &Value) -> bool {
    value.as_str().is_some_and(|text| {
        text.len() == 64
            && text
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

fn configuration(state: &Path) -> Result<Map<String, Value>, Failure> {
    if !real_dir(state) {
        return refuse(Msg::DataFolder);
    }
    let Value::Object(value) = private_file(&state.join(".lumen-install.json"))? else {
        return refuse(Msg::UnknownState);
    };
    if value.get("format") != Some(&json!(1))
        || value.len() != KEYS.len()
        || !KEYS.iter().all(|k| value.contains_key(*k))
    {
        return refuse(Msg::UnknownState);
    }
    let texts = ["origin", "bind", "name", "host_dir", "email", "network"];
    // Python's `type(...) is int` rejects booleans and floats; serde keeps those apart already.
    if texts.iter().any(|k| !value[*k].is_string())
        || ["uid", "gid"].iter().any(|k| !value[*k].is_i64())
    {
        return refuse(Msg::InvalidState);
    }
    let secrets_ok = value["secrets"].as_object().is_some_and(|s| {
        s.len() == SECRETS.len()
            && SECRETS.iter().all(|k| match *k {
                "LUMEN_SECRET_KEY" => s
                    .get(*k)
                    .and_then(Value::as_str)
                    .and_then(server_key::assignment)
                    .is_some(),
                _ => s.get(*k).is_some_and(hex64),
            })
    });
    if !secrets_ok {
        return refuse(Msg::InvalidState);
    }
    Ok(value)
}

fn read(state: &Path) -> Result<Map<String, Value>, Failure> {
    let mut value = configuration(state)?;
    value.remove("secrets");
    Ok(value)
}

fn setup_link(state: &Path) -> Result<String, Failure> {
    let value = configuration(state)?;
    Ok(format!(
        "{}/#setup={}",
        value["origin"].as_str().unwrap_or_default(),
        value["secrets"]["LUMEN_SETUP_TOKEN"]
            .as_str()
            .unwrap_or_default()
    ))
}

fn check(state: &Path, host_dir: Option<&str>) -> Result<Map<String, Value>, Failure> {
    let saved = read(state)?;
    let text = |k: &str| saved[k].as_str().unwrap_or_default().to_owned();
    if host_dir.is_none_or(|dir| dir.is_empty() || saved["host_dir"] != json!(dir)) {
        return refuse(Msg::Moved);
    }
    prepare(
        state,
        Prepare {
            origin: text("origin"),
            bind: text("bind"),
            name: text("name"),
            uid: saved["uid"].as_i64().unwrap_or(-1),
            gid: saved["gid"].as_i64().unwrap_or(-1),
            host_dir: Some(text("host_dir")),
            email: text("email"),
        },
    )
}

/// Landlock ABI 6 shipped with Linux 6.12.
// The launcher deploy/container/lumen applies the same rule and message before it builds or downloads;
// change both together.
// kernel release instead of the landlock_create_ruleset version call (the crate forbids unsafe
// code and has no Landlock binding). A kernel that disables Landlock still passes here; the sandboxed
// helpers then refuse to start with their own error.
fn landlock_abi6(release: &str) -> bool {
    let mut parts = release
        .split(|c: char| !c.is_ascii_digit())
        .filter(|p| !p.is_empty());
    let major: u32 = parts.next().and_then(|p| p.parse().ok()).unwrap_or(0);
    let minor: u32 = parts.next().and_then(|p| p.parse().ok()).unwrap_or(0);
    (major, minor) >= (6, 12)
}

fn preflight() -> Result<(), Failure> {
    let sse42 = fs::read_to_string("/proc/cpuinfo")?
        .split_whitespace()
        .any(|flag| flag == "sse4_2");
    if !(cfg!(all(target_os = "linux", target_arch = "x86_64")) && sse42) {
        return refuse(Msg::NoSse42);
    }
    let release = rustix::system::uname()
        .release()
        .to_string_lossy()
        .into_owned();
    if !landlock_abi6(&release) {
        return Err(Failure::with(Msg::KernelOld, &[&release]));
    }
    Ok(())
}

/// One occupied block as (version, first address, last address) so IPv6 entries never collide with IPv4.
fn network(text: &str) -> Option<(u8, u128, u128)> {
    let (address, prefix) = text.split_once('/').unwrap_or((text, ""));
    let (version, bits, value) = match address.parse::<std::net::IpAddr>().ok()? {
        std::net::IpAddr::V4(v4) => (4, 32, u128::from(u32::from(v4))),
        std::net::IpAddr::V6(v6) => (6, 128, u128::from(v6)),
    };
    let prefix: u32 = if prefix.is_empty() {
        bits
    } else {
        prefix.parse().ok()?
    };
    if prefix > bits {
        return None;
    }
    let size = if prefix == 0 {
        u128::MAX >> (128 - bits)
    } else {
        (1u128 << (bits - prefix)) - 1
    };
    let first = value & !size;
    Some((version, first, first | size))
}

fn random(bytes: &mut [u8]) -> Result<(), Failure> {
    SystemRandom::new().fill(bytes).map_err(|_| Failure::Io)
}

fn proxy_network() -> Result<String, Failure> {
    let mut occupied = Vec::new();
    for line in std::env::var("LUMEN_USED_NETWORKS")
        .unwrap_or_default()
        .lines()
    {
        if !line.trim().is_empty() {
            // ipaddress.ip_network raises on garbage; the launcher only ever passes Docker's subnets.
            occupied.push(network(line.trim()).ok_or(Failure::Io)?);
        }
    }
    for line in std::env::var("LUMEN_HOST_ROUTES")
        .unwrap_or_default()
        .lines()
        .skip(1)
    {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 8 || fields[7] == "00000000" {
            continue;
        }
        let little =
            |hex: &str| u32::from_str_radix(hex, 16).map(|v| Ipv4Addr::from(v.to_le_bytes()));
        let (Ok(address), Ok(mask)) = (little(fields[1]), little(fields[7])) else {
            return Err(Failure::Io);
        };
        let prefix = u32::from(mask).count_ones();
        occupied.push(network(&format!("{address}/{prefix}")).ok_or(Failure::Io)?);
    }
    for _ in 0..256 {
        let mut pick = [0u8; 2];
        random(&mut pick)?;
        let candidate = format!("172.{}.{}.0/27", 16 + (pick[0] & 15), pick[1]);
        let (version, first, last) = network(&candidate).ok_or(Failure::Io)?;
        if !occupied
            .iter()
            .any(|&(v, a, b)| v == version && a <= last && first <= b)
        {
            return Ok(candidate);
        }
    }
    refuse(Msg::NoNetwork)
}

fn email_ok(email: &str) -> bool {
    let Some((local, domain)) = email.split_once('@') else {
        return false;
    };
    let Some((host, tld)) = domain.rsplit_once('.') else {
        return false;
    };
    !local.is_empty()
        && local
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._%+-".contains(&b))
        && !host.is_empty()
        && host
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b))
        && tld.len() >= 2
        && tld.bytes().all(|b| b.is_ascii_alphabetic())
}

/// urlsplit-equivalent for the only accepted shape: `http(s)://host[:port][/]`.
/// Returns whether it is HTTPS, the host and the port.
fn web_origin(origin: &str) -> Result<(bool, String, u16), Failure> {
    let plain = || refuse(Msg::WebAddress);
    let (secure, rest) = match (
        origin.strip_prefix("https://"),
        origin.strip_prefix("http://"),
    ) {
        (Some(rest), _) => (true, rest),
        (None, Some(rest)) => (false, rest),
        _ => return plain(),
    };
    if origin.chars().any(char::is_whitespace) || rest.contains(['@', '?', '#']) {
        return plain();
    }
    let authority = rest.strip_suffix('/').unwrap_or(rest);
    if authority.contains('/') {
        return plain();
    }
    let (host, port) = match authority.rsplit_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (authority, None),
    };
    if host.is_empty()
        || !host
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b))
    {
        return plain();
    }
    let default = if secure { 443 } else { 80 };
    let port = match port {
        None => default,
        // urlsplit rejects a non-numeric or out-of-range port before Lumen's own range check.
        Some(port) => match port.parse::<u32>() {
            // `u.port or 443`: Python turns an explicit port 0 into the default.
            Ok(0) => default,
            Ok(value) if value <= 65535 => value as u16,
            _ => return refuse(Msg::WebPort),
        },
    };
    Ok((secure, host.to_ascii_lowercase(), port))
}

fn name_ok(name: &str) -> bool {
    let bytes = name.as_bytes();
    (1..=63).contains(&bytes.len())
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"_-".contains(b))
}

fn write_private(path: &Path, content: &[u8], uid: u32, gid: u32) -> Result<(), Failure> {
    let mut file: File = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(content)?;
    file.sync_all()?;
    own(path, uid, gid)
}

fn prepare(state: &Path, p: Prepare) -> Result<Map<String, Value>, Failure> {
    if !p.email.is_empty() && !email_ok(&p.email) {
        return refuse(Msg::Email);
    }
    let (secure, host, port) = web_origin(&p.origin)?;
    let ip = host.parse::<Ipv4Addr>().ok();
    if p.uid.min(p.gid) < 0 || p.uid.max(p.gid) > 2147483647 {
        return refuse(Msg::Owner);
    }
    let (uid, gid) = (p.uid as u32, p.gid as u32);
    let Ok(address) = p.bind.parse::<Ipv4Addr>() else {
        return refuse(Msg::Bind);
    };
    // Plain HTTP only for a browser on the same machine; nothing else ever sees it unencrypted.
    if !secure && (!["localhost", "127.0.0.1"].contains(&host.as_str()) || !address.is_loopback()) {
        return refuse(Msg::HttpLocal);
    }
    if !secure && !p.email.is_empty() {
        return refuse(Msg::EmailHttp);
    }
    if !name_ok(&p.name) {
        return refuse(Msg::Name);
    }
    let root = match &p.host_dir {
        Some(dir) if !dir.is_empty() => dir.clone(),
        _ => std::path::absolute(state)?.to_string_lossy().into_owned(),
    };
    if !Path::new(&root).is_absolute() || root.chars().any(|c| "\n\r\0$,`\\\"".contains(c)) {
        return refuse(Msg::DataPath);
    }
    if !real_dir(state) {
        return refuse(Msg::DataFolder);
    }
    let origin = p.origin.trim_end_matches('/').to_owned();
    let expected = json!({
        "format": 1, "origin": origin, "bind": address.to_string(), "name": p.name,
        "uid": p.uid, "gid": p.gid, "host_dir": root, "email": p.email,
    });
    let marker = state.join(".lumen-install.json");
    let value = if fs::symlink_metadata(&marker).is_ok() {
        let value = configuration(state)?;
        let saved: Map<String, Value> = value
            .iter()
            .filter(|(k, _)| *k != "secrets" && *k != "network")
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        if Value::Object(saved) != expected {
            return refuse(Msg::AlreadyPrepared);
        }
        value
    } else {
        if fs::read_dir(state)?.next().is_some() {
            return refuse(Msg::NotEmpty);
        }
        // Caddy cannot obtain a public certificate for such an address and would serve nothing.
        if !p.email.is_empty()
            && ip.is_some_and(|ip| ip.is_private() || ip.is_loopback() || ip.is_link_local())
        {
            return refuse(Msg::PrivateAddress);
        }
        let mut secrets = Map::new();
        for key in SECRETS {
            let mut bytes = [0u8; 32];
            random(&mut bytes)?;
            secrets.insert(
                key.to_owned(),
                json!(bytes.iter().map(|b| format!("{b:02x}")).collect::<String>()),
            );
        }
        let Value::Object(mut value) = expected else {
            unreachable!()
        };
        value.insert("network".to_owned(), json!(proxy_network()?));
        value.insert("secrets".to_owned(), Value::Object(secrets));
        fs::set_permissions(state, fs::Permissions::from_mode(0o700))?;
        write_private(
            &marker,
            &serde_json::to_vec(&value).map_err(|_| Failure::Io)?,
            uid,
            gid,
        )?;
        value
    };
    fs::set_permissions(state, fs::Permissions::from_mode(0o700))?;
    // Committed private metadata precedes derived files so an interrupted preparation can resume.
    let text = |k: &str| value[k].as_str().unwrap_or_default().to_owned();
    let mut env: Vec<(&str, String)> = SECRETS
        .iter()
        .map(|k| {
            (
                *k,
                value["secrets"][*k].as_str().unwrap_or_default().to_owned(),
            )
        })
        .collect();
    let tls = if p.email.is_empty() {
        "internal".to_owned()
    } else {
        p.email.clone()
    };
    env.extend([
        ("LUMEN_ORIGIN", text("origin")),
        ("LUMEN_PORT", port.to_string()),
        ("LUMEN_BIND", text("bind")),
        ("LUMEN_TLS", tls),
        ("LUMEN_INSTALL_ROOT", root),
        ("COMPOSE_PROJECT_NAME", p.name.clone()),
        ("LUMEN_GUIDED_SETUP", "1".to_owned()),
    ]);
    if !secure {
        env.push(("LUMEN_COOKIE_SECURE", "false".to_owned()));
    }
    let block = text("network");
    let base = match block.split_once('/') {
        Some((address, "27")) => address
            .parse::<Ipv4Addr>()
            .ok()
            .filter(|a| u32::from(*a) & 31 == 0),
        _ => None,
    };
    let Some(base) = base.map(u32::from) else {
        return refuse(Msg::UnknownNetworks);
    };
    let at = |offset: u32| Ipv4Addr::from(base + offset);
    env.extend([
        ("LUMEN_PROXY_SUBNET", format!("{}/29", at(0))),
        ("LUMEN_PRIVATE_SUBNET", format!("{}/29", at(8))),
        ("LUMEN_OUTSIDE_SUBNET", format!("{}/29", at(16))),
        ("LUMEN_PROXY_WEB", at(2).to_string()),
        ("LUMEN_PROXY_API", at(3).to_string()),
    ]);
    // Python's json.dumps(v, ensure_ascii=False) quoting, which serde_json matches for these strings.
    let derived: Vec<(&str, String)> = env
        .iter()
        .map(|(k, v)| {
            let line = if *k == "LUMEN_SECRET_KEY" {
                server_key::assignment(v).ok_or_else(|| Failure::with(Msg::InvalidState, &[]))?
            } else {
                format!("{k}={}", Value::from(v.as_str()))
            };
            Ok((*k, line))
        })
        .collect::<Result<_, Failure>>()?;
    let path = state.join(".env");
    match fs::symlink_metadata(&path) {
        Ok(info) => {
            if !info.is_file() || info.mode() & 0o077 != 0 {
                return refuse(Msg::EnvFile);
            }
            check_env(&String::from_utf8_lossy(&fs::read(&path)?), &derived)?;
        }
        Err(_) => {
            let content: String = derived
                .iter()
                .map(|(_, line)| format!("{line}\n"))
                .collect();
            write_private(&path, content.as_bytes(), uid, gid)?
        }
    }
    for (folder, owner) in FOLDERS {
        let path = state.join(folder);
        if fs::symlink_metadata(&path).is_err() {
            fs::DirBuilder::new().mode(0o700).create(&path)?;
        }
        if !real_dir(&path) {
            return refuse(Msg::DataSubfolder);
        }
        own(&path, owner, owner)?;
    }
    // A browser sends no server name to an IP address, and Caddy behind Docker's port forwarding
    // then finds no certificate. The packaged Caddyfile imports this file.
    let sni = state.join("caddy-config/lumen-global.caddy");
    if secure && ip.is_some() && fs::symlink_metadata(&sni).is_err() {
        write_private(&sni, format!("default_sni {host}\n").as_bytes(), 0, 0)?;
    }
    // The update service's socket folder: root writes, the API (group 10001) only reads.
    let control = state.join("updater-api");
    if fs::symlink_metadata(&control).is_err() {
        fs::DirBuilder::new().mode(0o755).create(&control)?;
    }
    if !real_dir(&control) {
        return refuse(Msg::UpdaterFolder);
    }
    own(&control, 0, 10001)?;
    fs::set_permissions(&control, fs::Permissions::from_mode(0o755))?;
    own(state, uid, gid)?;
    read(state)
}

/// The operator may add own lines to `.env`. Every derived line stays there unchanged and is set only once, and
/// no line sets an image: Compose would take the later value, and the images belong to `images.env`.
// line by line; a line inside an own multi-line quoted value that looks like one of these is refused too.
fn check_env(text: &str, derived: &[(&str, String)]) -> Result<(), Failure> {
    if let Some(name) = text
        .lines()
        .map(env_name)
        .find(|name| name.starts_with("LUMEN_") && name.ends_with("_IMAGE"))
    {
        return Err(Failure::with(Msg::EnvImage, &[name]));
    }
    for (key, line) in derived {
        let set: Vec<&str> = text.lines().filter(|l| env_name(l) == *key).collect();
        if set.len() > 1 {
            return Err(Failure::with(Msg::EnvTwice, &[key]));
        }
        if set != [line.as_str()] {
            return Err(Failure::with(Msg::EnvChanged, &[key]));
        }
    }
    Ok(())
}

/// After the start: the actual web page answers through Caddy. Runs in the web container's network
/// namespace with its data mounted read-only, so the local CA (internal TLS) is trusted when present.
fn probe(origin: &str) -> Result<(), Failure> {
    let (_, _, port) = web_origin(origin)?;
    let mut builder = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(5))
        .user_agent("Lumen-Installer");
    if let Ok(pem) = fs::read("/data/caddy/pki/authorities/local/root.crt") {
        builder = builder
            .add_root_certificate(reqwest::Certificate::from_pem(&pem).map_err(|_| Failure::Io)?);
    }
    let client = builder.build().map_err(|_| Failure::Io)?;
    let page = format!("{}/", origin.trim_end_matches('/'));
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    for attempt in 0..15 {
        let answered = runtime.block_on(async {
            let response = client.get(&page).send().await.ok()?;
            if response.status() != reqwest::StatusCode::OK {
                return None;
            }
            let body = response.bytes().await.ok()?;
            let head = &body[..body.len().min(65536)];
            head.windows(15)
                .any(|w| w == b"<div id=\"root\">")
                .then_some(())
        });
        if answered.is_some() {
            return Ok(());
        }
        if attempt < 14 {
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
    }
    Err(Failure::with(Msg::NoAnswer, &[origin, &port.to_string()]))
}

const USAGE: &str = "usage: lumen-backend container-install {prepare,check,info,link,preflight,probe} [--directory DIR] \
[--field {name,origin}] [--host-dir DIR] [--email EMAIL] [--origin ORIGIN] [--bind BIND] [--name NAME] [--uid UID] [--gid GID]";

/// `lumen-backend container-install <action> [options]`; same actions, options and exit codes as before.
pub fn main(arguments: &[String]) -> i32 {
    let usage = |text: &str| {
        eprintln!("{USAGE}\nlumen-backend container-install: error: {text}");
        2
    };
    let mut options: std::collections::HashMap<&str, String> = std::collections::HashMap::new();
    let mut action = None;
    let mut items = arguments.iter();
    while let Some(item) = items.next() {
        if let Some(flag) = item.strip_prefix("--") {
            let (key, inline) = match flag.split_once('=') {
                Some((key, value)) => (key, Some(value.to_owned())),
                None => (flag, None),
            };
            if ![
                "directory",
                "field",
                "host-dir",
                "email",
                "origin",
                "bind",
                "name",
                "uid",
                "gid",
            ]
            .contains(&key)
            {
                return usage(&format!("unrecognized arguments: {item}"));
            }
            let Some(value) = inline.or_else(|| items.next().cloned()) else {
                return usage(&format!("argument --{key}: expected one argument"));
            };
            options.insert(key, value);
        } else if action.is_none() {
            action = Some(item.as_str());
        } else {
            return usage(&format!("unrecognized arguments: {item}"));
        }
    }
    let Some(action) =
        action.filter(|a| ["prepare", "check", "info", "link", "preflight", "probe"].contains(a))
    else {
        return usage("argument action: invalid choice");
    };
    if options
        .get("field")
        .is_some_and(|f| f != "name" && f != "origin")
    {
        return usage("argument --field: invalid choice");
    }
    let number = |key: &str| options.get(key).map_or(Ok(1000), |v| v.parse::<i64>());
    let (Ok(uid), Ok(gid)) = (number("uid"), number("gid")) else {
        return usage("argument --uid/--gid: invalid int value");
    };
    let get = |key: &str, default: &str| {
        options
            .get(key)
            .cloned()
            .unwrap_or_else(|| default.to_owned())
    };
    let directory = PathBuf::from(get("directory", "/install"));
    let result = match action {
        "preflight" => preflight().map(|()| None),
        "probe" => probe(&get("origin", "https://localhost:18443")).map(|()| None),
        "prepare" => prepare(
            &directory,
            Prepare {
                origin: get("origin", "https://localhost:18443"),
                bind: get("bind", "127.0.0.1"),
                name: get("name", "lumen-server"),
                uid,
                gid,
                host_dir: options.get("host-dir").cloned(),
                email: get("email", ""),
            },
        )
        .map(|value| Some(Value::Object(value).to_string())),
        "check" => check(&directory, options.get("host-dir").map(String::as_str)).map(|_| {
            let total = std::env::var("LUMEN_DOCKER_MEMORY")
                .ok()
                .and_then(|v| v.parse().ok());
            Some(crate::worker_memory::worker_memory(total))
        }),
        "link" => setup_link(&directory).map(Some),
        _ => read(&directory).map(|value| {
            Some(match options.get("field") {
                Some(field) => value[field.as_str()]
                    .as_str()
                    .unwrap_or_default()
                    .to_owned(),
                None => Value::Object(value).to_string(),
            })
        }),
    };
    match result {
        Ok(output) => {
            if let Some(output) = output {
                println!("{output}");
            }
            0
        }
        Err(failure) => {
            let (message, values) = match failure {
                Failure::Say(message, values) => (message, values),
                Failure::Io => (Msg::Io, Vec::new()),
            };
            let language = language(std::env::var("LUMEN_LANG").ok().as_deref());
            eprintln!("Lumen: {}", render(language, message, &values));
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn prepared(dir: &Path) -> Prepare {
        Prepare {
            origin: "https://lumen.example:8443/".into(),
            bind: "127.0.0.1".into(),
            name: "lumen-server".into(),
            uid: rustix::process::getuid().as_raw() as i64,
            gid: rustix::process::getgid().as_raw() as i64,
            host_dir: Some(dir.to_string_lossy().into_owned()),
            email: String::new(),
        }
    }

    fn placeholders(text: &str) -> Vec<String> {
        let mut found: Vec<String> = text
            .split('{')
            .skip(1)
            .map(|rest| rest.split('}').next().unwrap_or_default().to_owned())
            .collect();
        found.sort();
        found.dedup();
        found
    }

    #[test]
    fn every_message_is_in_both_languages_and_does_not_mix_them() {
        let german_marks = ['ä', 'ö', 'ü', 'ß', 'Ä', 'Ö', 'Ü', '„', '“'];
        let german_words = [
            " der ", " die ", " das ", " nicht ", " einen ", " noch ", " dann ",
        ];
        let english_words = [
            " the ", " and ", " is ", " are ", " with ", " then ", " this ",
        ];
        for &message in ALL {
            let (german, english) = message.texts();
            assert!(!german.is_empty() && !english.is_empty(), "{message:?}");
            assert_ne!(german, english, "{message:?} is not translated");
            assert_eq!(placeholders(german), placeholders(english), "{message:?}");
            assert!(
                !english.contains(german_marks),
                "{message:?} English has German letters"
            );
            assert!(
                german_words
                    .iter()
                    .all(|w| !format!(" {english} ").contains(w)),
                "{message:?} English has German words"
            );
            assert!(
                english_words
                    .iter()
                    .all(|w| !format!(" {german} ").contains(w)),
                "{message:?} German has English words"
            );
        }
        // Each value a message names is replaced in both languages, however often it stands there.
        let values = ["6.8.0-test".to_owned()];
        for text in
            [Language::German, Language::English].map(|l| render(l, Msg::KernelOld, &values))
        {
            assert!(
                text.contains("(6.8.0-test)") && !text.contains('{'),
                "{text}"
            );
        }
        let answer = ["https://a.example".to_owned(), "443".to_owned()];
        for text in [Language::German, Language::English].map(|l| render(l, Msg::NoAnswer, &answer))
        {
            assert!(
                text.contains("https://a.example") && !text.contains('{'),
                "{text}"
            );
            assert_eq!(text.matches("443").count(), 2, "{text}");
        }
    }

    #[test]
    fn the_language_comes_from_lumen_lang_and_defaults_to_english() {
        assert_eq!(language(Some("de")), Language::German);
        assert_eq!(language(Some("en")), Language::English);
        // Missing or invalid: English, like the launcher without a German system language.
        for other in [
            None,
            Some(""),
            Some("fr"),
            Some("DE"),
            Some("de_DE.UTF-8"),
            Some(" de"),
            Some("deutsch"),
        ] {
            assert_eq!(language(other), Language::English, "{other:?}");
        }
        let folder = tempfile::tempdir().unwrap();
        let mut wrong = prepared(folder.path());
        wrong.email = "no-address".into();
        let Err(Failure::Say(message, values)) = prepare(folder.path(), wrong) else {
            panic!("an invalid email address is refused");
        };
        assert!(render(Language::German, message, &values).contains("E-Mail-Adresse ist ungültig"));
        assert!(render(Language::English, message, &values).contains("email address is invalid"));
    }

    #[test]
    fn origin_and_names_follow_the_former_checks() {
        let port = |origin: &str| web_origin(origin).ok().map(|(_, _, port)| port);
        assert_eq!(port("https://a.example"), Some(443));
        assert_eq!(port("https://a.example:18443/"), Some(18443));
        assert_eq!(port("http://localhost"), Some(80));
        assert_eq!(port("http://Localhost:18080"), Some(18080));
        for bad in [
            "ftp://a",
            "https://u@a",
            "https://a/x",
            "https://a?x",
            "https://a#x",
            "https:// a",
            "https://",
        ] {
            assert!(web_origin(bad).is_err(), "{bad}");
        }
        assert!(name_ok("lumen-server") && !name_ok("-x") && !name_ok("Lumen") && !name_ok(""));
        assert!(
            email_ok("ops@example.org") && !email_ok("ops@example") && !email_ok("@example.org")
        );
        assert_eq!(network("10.0.0.0/8"), Some((4, 0x0a00_0000, 0x0aff_ffff)));
        assert_eq!(network("fd00::/8").map(|n| n.0), Some(6));
        assert!(
            landlock_abi6("6.12.0") && landlock_abi6("7.3.4-1-cachyos") && !landlock_abi6("6.11.9")
        );
    }

    #[test]
    fn recovery_changes_only_the_server_key_rule() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        prepare(root, prepared(root)).ok().unwrap();
        let mut v = configuration(root).ok().unwrap();
        let key = r#" A$B # \n "#.repeat(4);
        v["secrets"]["LUMEN_SECRET_KEY"] = json!(key);
        let marker = root.join(".lumen-install.json");
        fs::write(&marker, serde_json::to_vec(&v).unwrap()).unwrap();
        fs::remove_file(root.join(".env")).unwrap();
        let check_again = || check(root, Some(&root.to_string_lossy()));
        assert!(check_again().is_ok());
        assert!(
            fs::read_to_string(root.join(".env"))
                .unwrap()
                .contains("A$$B")
        );
        assert!(check_again().is_ok());
        v["secrets"]["LUMEN_DB_PASSWORD"] = json!(key);
        fs::write(marker, serde_json::to_vec(&v).unwrap()).unwrap();
        assert!(configuration(root).is_err());
    }

    #[test]
    fn prepare_is_resumable_and_refuses_a_changed_install() {
        let folder = tempfile::tempdir().unwrap();
        let dir = folder.path();
        let first = prepare(dir, prepared(dir)).ok().unwrap();
        assert_eq!(first["origin"], json!("https://lumen.example:8443"));
        assert!(!first.contains_key("secrets"));
        let env = fs::read_to_string(dir.join(".env")).unwrap();
        assert!(
            env.starts_with("LUMEN_DB_PASSWORD=\"")
                && env.contains("LUMEN_PORT=\"8443\"\n")
                && env.contains("LUMEN_TLS=\"internal\"\n")
        );
        assert_eq!(
            fs::metadata(dir.join(".env")).unwrap().mode() & 0o777,
            0o600
        );
        assert!(
            setup_link(dir)
                .ok()
                .unwrap()
                .starts_with("https://lumen.example:8443/#setup=")
        );
        // A second run with the same values resumes; a changed origin or a changed .env is refused.
        assert!(check(dir, Some(&dir.to_string_lossy())).is_ok());
        let mut moved = prepared(dir);
        moved.origin = "https://other.example".into();
        assert!(matches!(
            prepare(dir, moved),
            Err(Failure::Say(Msg::AlreadyPrepared, _))
        ));
        fs::write(dir.join(".env"), "changed").unwrap();
        assert!(matches!(
            check(dir, Some(&dir.to_string_lossy())),
            Err(Failure::Say(Msg::EnvChanged, _))
        ));
        assert!(matches!(
            check(dir, Some("/elsewhere")),
            Err(Failure::Say(Msg::Moved, _))
        ));
        assert_eq!(
            fs::metadata(dir.join("updater-api")).unwrap().mode() & 0o777,
            0o755
        );
    }

    #[test]
    fn own_lines_in_env_stay_and_derived_lines_stay_checked() {
        let folder = tempfile::tempdir().unwrap();
        let dir = folder.path();
        prepare(dir, prepared(dir)).ok().unwrap();
        let derived = fs::read_to_string(dir.join(".env")).unwrap();
        let checked = |text: String| {
            fs::write(dir.join(".env"), text).unwrap();
            check(dir, Some(&dir.to_string_lossy())).map(|_| ())
        };
        let own = "# operator\n\nLUMEN_JOB_CONCURRENCY=3\nLUMEN_STORAGE_ROOTS='{\"nas\":{\"title\":\"NAS\"}}'\nLUMEN_PORT\n";
        assert!(checked(format!("{derived}{own}")).is_ok());
        assert!(checked(format!("{own}{derived}")).is_ok());
        // The check must not rewrite what the operator added.
        assert_eq!(
            fs::read_to_string(dir.join(".env")).unwrap(),
            format!("{own}{derived}")
        );
        // A derived value set a second time wins in Compose, however the line is spelled.
        for again in [
            "LUMEN_PORT=\"1\"",
            "LUMEN_PORT=\"8443\"",
            "  export LUMEN_SECRET_KEY=x",
            "LUMEN_BIND : 0.0.0.0",
            "COMPOSE_PROJECT_NAME=other",
            "LUMEN_API_IMAGE=example.test/other:1",
            "export LUMEN_DB_IMAGE=example.test/other:1",
        ] {
            assert!(checked(format!("{derived}{again}\n")).is_err(), "{again}");
        }
        // Changed, removed or commented out stays a refusal.
        for broken in [
            derived.replace("LUMEN_PORT=\"8443\"", "LUMEN_PORT=\"9\""),
            derived.replace("LUMEN_PORT=\"8443\"\n", ""),
            derived.replace("LUMEN_PORT=", "#LUMEN_PORT="),
            format!("{}LUMEN_OWN=1\n", derived.trim_end()),
        ] {
            assert!(
                matches!(
                    checked(broken.clone()),
                    Err(Failure::Say(Msg::EnvChanged, _))
                ),
                "{broken}"
            );
        }
        fs::write(dir.join(".env"), &derived).unwrap();
        fs::set_permissions(dir.join(".env"), fs::Permissions::from_mode(0o644)).unwrap();
        assert!(check(dir, Some(&dir.to_string_lossy())).is_err());
    }

    #[test]
    fn plain_http_is_only_for_this_machine() {
        let folder = tempfile::tempdir().unwrap();
        let dir = folder.path();
        let mut local = prepared(dir);
        local.origin = "http://localhost:18080".into();
        let mut remote = prepared(dir);
        remote.origin = "http://lumen.example".into();
        assert!(matches!(
            prepare(dir, remote),
            Err(Failure::Say(Msg::HttpLocal, _))
        ));
        let mut wide = prepared(dir);
        wide.origin = local.origin.clone();
        wide.bind = "0.0.0.0".into();
        assert!(matches!(
            prepare(dir, wide),
            Err(Failure::Say(Msg::HttpLocal, _))
        ));
        let mut certificate = prepared(dir);
        certificate.origin = local.origin.clone();
        certificate.email = "ops@example.org".into();
        assert!(matches!(
            prepare(dir, certificate),
            Err(Failure::Say(Msg::EmailHttp, _))
        ));
        prepare(dir, local).ok().unwrap();
        let env = fs::read_to_string(dir.join(".env")).unwrap();
        assert!(
            env.contains("LUMEN_PORT=\"18080\"\n")
                && env.contains("LUMEN_COOKIE_SECURE=\"false\"\n")
        );
    }

    #[test]
    fn an_ip_address_as_web_address_names_it_to_caddy() {
        let sni = "caddy-config/lumen-global.caddy";
        let folder = tempfile::tempdir().unwrap();
        let dir = folder.path();
        let mut public = prepared(dir);
        public.origin = "https://192.168.1.20".into();
        public.email = "ops@example.org".into();
        assert!(matches!(
            prepare(dir, public),
            Err(Failure::Say(Msg::PrivateAddress, _))
        ));
        let mut address = prepared(dir);
        address.origin = "https://192.168.1.20:8443/".into();
        prepare(dir, address).ok().unwrap();
        assert_eq!(
            fs::read_to_string(dir.join(sni)).unwrap(),
            "default_sni 192.168.1.20\n"
        );
        // An installation prepared before this file existed gets it on the next action.
        fs::remove_file(dir.join(sni)).unwrap();
        check(dir, Some(&dir.to_string_lossy())).ok().unwrap();
        assert!(dir.join(sni).exists());
        let other = tempfile::tempdir().unwrap();
        prepare(other.path(), prepared(other.path())).ok().unwrap();
        assert!(!other.path().join(sni).exists());
    }

    #[test]
    fn a_python_written_install_stays_valid() {
        let folder = tempfile::tempdir().unwrap();
        let dir = folder.path();
        fs::set_permissions(dir, fs::Permissions::from_mode(0o700)).unwrap();
        let p = prepared(dir);
        let secret = "ab".repeat(32);
        // Bytes as json.dump wrote them (insertion order, ", " and ": " separators).
        let marker = format!(
            "{{\"format\": 1, \"origin\": \"https://lumen.example:8443\", \"bind\": \"127.0.0.1\", \"name\": \"lumen-server\", \"uid\": {}, \"gid\": {}, \"host_dir\": \"{}\", \"email\": \"\", \"network\": \"172.20.7.0/27\", \"secrets\": {{\"LUMEN_DB_PASSWORD\": \"{secret}\", \"LUMEN_SECRET_KEY\": \"{secret}\", \"LUMEN_SETUP_TOKEN\": \"{secret}\"}}}}",
            p.uid,
            p.gid,
            dir.display()
        );
        write_private(
            &dir.join(".lumen-install.json"),
            marker.as_bytes(),
            p.uid as u32,
            p.gid as u32,
        )
        .ok()
        .unwrap();
        let env = format!(
            "LUMEN_DB_PASSWORD=\"{secret}\"\nLUMEN_SECRET_KEY=\"{secret}\"\nLUMEN_SETUP_TOKEN=\"{secret}\"\nLUMEN_ORIGIN=\"https://lumen.example:8443\"\nLUMEN_PORT=\"8443\"\nLUMEN_BIND=\"127.0.0.1\"\nLUMEN_TLS=\"internal\"\nLUMEN_INSTALL_ROOT=\"{}\"\nCOMPOSE_PROJECT_NAME=\"lumen-server\"\nLUMEN_GUIDED_SETUP=\"1\"\nLUMEN_PROXY_SUBNET=\"172.20.7.0/29\"\nLUMEN_PRIVATE_SUBNET=\"172.20.7.8/29\"\nLUMEN_OUTSIDE_SUBNET=\"172.20.7.16/29\"\nLUMEN_PROXY_WEB=\"172.20.7.2\"\nLUMEN_PROXY_API=\"172.20.7.3\"\n",
            dir.display()
        );
        write_private(
            &dir.join(".env"),
            env.as_bytes(),
            p.uid as u32,
            p.gid as u32,
        )
        .ok()
        .unwrap();
        // The derived .env matches the one Python wrote byte for byte, so the check passes.
        assert!(check(dir, Some(&dir.to_string_lossy())).is_ok());
    }
}
