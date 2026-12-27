//! Shared service encryption; initialize a fresh store, never replace an existing key.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;
use std::{io::Read, os::unix::fs::MetadataExt, path::Path};

fn unavailable() -> ApiError {
    ApiError(
        StatusCode::LOCKED,
        "Dienstschlüssel fehlt oder wurde ersetzt. Bitte die vollständige Serversicherung wiederherstellen.",
    )
}

fn key(path: &Path) -> Result<fernet::Fernet, ApiError> {
    use rustix::fs::{Mode, OFlags, open};
    let fd = open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| unavailable())?;
    let file = std::fs::File::from(fd);
    let metadata = file.metadata().map_err(|_| unavailable())?;
    if !metadata.is_file() || metadata.mode() & 0o077 != 0 || metadata.len() != 44 {
        return Err(unavailable());
    }
    let mut key = String::new();
    file.take(45)
        .read_to_string(&mut key)
        .map_err(|_| unavailable())?;
    fernet::Fernet::new(&key).ok_or_else(unavailable)
}

fn initialize(path: &Path) -> Result<(), ApiError> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, open};
    use std::{io::Write, os::unix::fs::DirBuilderExt};
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(parent)
        .map_err(|_| unavailable())?;
    let fd = open(
        path.with_extension("lock"),
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::RUSR | Mode::WUSR,
    )
    .map_err(|_| unavailable())?;
    if !std::fs::File::from(fd.try_clone().map_err(|_| unavailable())?)
        .metadata()
        .map_err(|_| unavailable())?
        .is_file()
    {
        return Err(unavailable());
    }
    // A process another thread forks shares the lock until it execs; that hold is brief, a real one is not.
    let mut attempts = 0;
    while flock(&fd, FlockOperation::NonBlockingLockExclusive).is_err() {
        attempts += 1;
        if attempts == 50 {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Dienstschlüssel wird gerade eingerichtet. Bitte erneut versuchen.",
            ));
        }
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    match std::fs::symlink_metadata(path) {
        Ok(_) => {
            key(path)?;
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            let mut file = tempfile::NamedTempFile::new_in(parent).map_err(|_| unavailable())?;
            file.write_all(fernet::Fernet::generate_key().as_bytes())
                .map_err(|_| unavailable())?;
            file.as_file().sync_all().map_err(|_| unavailable())?;
            file.persist_noclobber(path).map_err(|_| unavailable())?;
            std::fs::File::open(parent)
                .and_then(|d| d.sync_all())
                .map_err(|_| unavailable())?;
        }
        Err(_) => return Err(unavailable()),
    }
    Ok(())
}

/// Whether any ciphertext of the service key is saved.
const SAVED: &str = "SELECT EXISTS(SELECT 1 FROM service_access WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM mail_accounts WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM calendar_accounts WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM inbox_oauth_flows WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM inbox_oauth_tokens WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM calendar_oauth_tokens WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM inbox_contact_sources WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM calendar_external_ranges WHERE config_cipher<>'') OR EXISTS(SELECT 1 FROM code_git_access) OR EXISTS(SELECT 1 FROM provider_apps WHERE config_cipher<>'')";

/// A new installation gets its service key before the first request; a missing key next to
/// saved ciphertext stays missing, because that is a recovery and never a new installation.
pub(crate) async fn prepare_at_start(connection: &mut sqlx::PgConnection) -> Result<(), String> {
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    let path = Path::new(&path);
    if std::fs::symlink_metadata(path).is_ok() {
        return Ok(());
    }
    let existing: bool = sqlx::query_scalar(SAVED)
        .fetch_one(connection)
        .await
        .map_err(|error| error.to_string())?;
    if existing {
        eprintln!(
            "lumen-backend warning: the service key is missing next to saved service data; restore the complete server backup"
        );
        return Ok(());
    }
    initialize(path).map_err(|error| error.1.to_owned())
}

pub(crate) async fn prepare(tx: &mut crate::access::RequestTransaction) -> Result<(), ApiError> {
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    let path = Path::new(&path);
    match std::fs::symlink_metadata(path) {
        Ok(_) => {
            key(path)?;
            return Ok(());
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => return Err(unavailable()),
    }
    // A missing key with any saved ciphertext means recovery, never a new installation.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let existing: bool = sqlx::query_scalar(SAVED).fetch_one(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if existing {
        return Err(unavailable());
    }
    initialize(path)
}

fn decode(path: &Path, token: &str) -> Result<Value, ApiError> {
    if token.len() > 1024 * 1024 {
        return Err(unavailable());
    }
    let raw = key(path)?.decrypt(token).map_err(|_| unavailable())?;
    serde_json::from_slice(&raw).map_err(|_| unavailable())
}

fn location() -> std::ffi::OsString {
    std::env::var_os("LUMEN_SERVICE_KEY_FILE").unwrap_or_else(|| ".runtime/service-keys/key".into())
}

pub(crate) fn decrypt(token: &str) -> Result<Value, ApiError> {
    decode(Path::new(&location()), token)
}

pub(crate) fn encrypt(value: &Value) -> Result<String, ApiError> {
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    Ok(key(Path::new(&path))?.encrypt(value.to_string().as_bytes()))
}

pub(crate) fn ticket(token: &str, ttl: u64) -> Result<Value, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger interner Auftrag.");
    if token.len() > 24000 {
        return Err(denied());
    }
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    let raw = key(Path::new(&path))?
        .decrypt_with_ttl(token, ttl)
        .map_err(|_| denied())?;
    crate::mcp_frames::json(&raw).map_err(|_| denied())
}

/// A saved access whose stored data the service key does not open. The page of the connections shows the sentence.
pub(crate) const UNREADABLE: &str = "Lässt sich nicht lesen. Neu verbinden oder entfernen.";
/// A saved access whose stored data belongs to another entry, person or address.
pub(crate) const MISASSIGNED: &str = "Die Zuordnung dieses Dienstzugangs ist ungültig.";

/// Whether an error of `config` is about this one access alone, not about the server's key: whoever goes through all
/// of the person's accesses leaves it out and goes on.
pub(crate) fn broken(error: &ApiError) -> bool {
    matches!(error.1, UNREADABLE | MISASSIGNED)
}

pub(crate) fn config(row: &Value) -> Result<Value, ApiError> {
    let value = match decrypt(row["config_cipher"].as_str().ok_or_else(unavailable)?) {
        Ok(value) => value,
        // Without a usable key file nothing can be read: that stays a matter of the server backup.
        Err(error) if key(Path::new(&location())).is_err() => return Err(error),
        Err(_) => return Err(ApiError(StatusCode::LOCKED, UNREADABLE)),
    };
    if ["id", "user_id", "data_owner", "revision", "origin"]
        .iter()
        .any(|key| value[key] != row[key])
    {
        return Err(ApiError(StatusCode::CONFLICT, MISASSIGNED));
    }
    Ok(value)
}

/// Whether a saved access is a connection whose tools are the service's own (MCP): to an address, or
/// to a program on the person's computer.
pub(crate) fn mcp(cfg: &Value) -> bool {
    cfg["kind"] == "remote_mcp" || cfg["kind"] == crate::mcp_desktop::KIND
}

pub(crate) async fn endpoint(value: &str, origin: &str, plaintext: bool) -> Result<(), ApiError> {
    target(value, origin, plaintext).await.map(|_| ())
}

pub(crate) const SIGN_IN_UNAPPROVED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die Adresse der Anmeldung ist nicht freigegeben.",
);

/// Every address an access sends anything to is still approved: the service's, and the one of its sign-in.
pub(crate) async fn approved_access(
    tx: &mut crate::access::RequestTransaction,
    cfg: &Value,
) -> Result<(), ApiError> {
    approved(tx, cfg["origin"].as_str().ok_or_else(crate::api::invalid)?).await?;
    let Some(url) = cfg["token_url"].as_str().filter(|url| !url.is_empty()) else {
        return Ok(());
    };
    approved(tx, &crate::mcp_oauth_protocol::origin(url)?)
        .await
        .map_err(|error| {
            if error.0 == StatusCode::FORBIDDEN {
                SIGN_IN_UNAPPROVED
            } else {
                error
            }
        })
}

pub(crate) async fn approved(
    tx: &mut crate::access::RequestTransaction,
    origin: &str,
) -> Result<(), ApiError> {
    let configured =
        crate::service_origins::managed(crate::service_origins::Purpose::Service).contains(origin);
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let listed: Option<String> = sqlx::query_scalar(
        "SELECT origin FROM service_origins WHERE origin=$1 AND purpose='service' FOR SHARE",
    )
    .bind(origin)
    .fetch_optional(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if !configured && listed.is_none() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Dienstziel ist nicht mehr freigegeben.",
        ));
    }
    Ok(())
}

/// The approved-target name of an SSH destination, `ssh://host:port`: SSH targets stand in the
/// same list as the HTTPS service targets. `None` unless it is exactly a host name or address
/// (IPv6 in brackets) and a port.
pub(crate) fn ssh_target(origin: &str) -> Option<(&str, u16)> {
    let (host, port) = origin.strip_prefix("ssh://")?.rsplit_once(':')?;
    let port = port.parse::<u16>().ok().filter(|port| *port > 0)?;
    let bare = match host.strip_prefix('[') {
        Some(rest) => rest.strip_suffix(']').filter(|inner| inner.contains(':'))?,
        None => host,
    };
    let named = !bare.is_empty()
        && bare.len() <= 253
        && bare.starts_with(|c: char| c.is_ascii_alphanumeric())
        && bare
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '.' | ':' | '-'))
        && bare.contains(':') == host.starts_with('[');
    (named && origin == ssh_origin(bare, port)).then_some((bare, port))
}

/// How an SSH destination is written in the list of approved targets.
pub(crate) fn ssh_origin(host: &str, port: u16) -> String {
    if host.contains(':') {
        format!("ssh://[{host}]:{port}")
    } else {
        format!("ssh://{host}:{port}")
    }
}

/// A network the administration lets the Infrastructure app search, `scan://a.b.c.d/length`: an
/// IPv4 network of at most 256 addresses, written with its network address, in which every
/// address is one a service target may have. It stands in the same list as the service targets.
pub(crate) fn scan_range(origin: &str) -> Option<Vec<std::net::Ipv4Addr>> {
    let (network, length) = origin.strip_prefix("scan://")?.split_once('/')?;
    let length = length
        .parse::<u32>()
        .ok()
        .filter(|n| (24..=32).contains(n))?;
    let first = u32::from(network.parse::<std::net::Ipv4Addr>().ok()?);
    let size = 1u32 << (32 - length);
    if first % size != 0 || origin != format!("scan://{network}/{length}") {
        return None;
    }
    let all: Vec<_> = (first..=first + (size - 1))
        .map(std::net::Ipv4Addr::from)
        .collect();
    all.iter()
        .all(|address| permitted_ip((*address).into()))
        // A network's own address and its broadcast address are no devices.
        .then(|| match all.len() {
            1 | 2 => all,
            n => all[1..n - 1].to_vec(),
        })
}

pub(crate) async fn allowed(
    tx: &mut crate::access::RequestTransaction,
) -> Result<std::collections::HashSet<String>, ApiError> {
    Ok(
        crate::service_origins::values(tx, crate::service_origins::Purpose::Service)
            .await?
            .into_iter()
            .collect(),
    )
}

pub(crate) async fn target(
    value: &str,
    origin: &str,
    plaintext: bool,
) -> Result<(reqwest::Url, Vec<std::net::SocketAddr>), ApiError> {
    let url = url(value, origin, plaintext)?;
    let host = url
        .host_str()
        .ok_or_else(crate::api::invalid)?
        .trim_matches(['[', ']']);
    let port = url
        .port_or_known_default()
        .ok_or_else(crate::api::invalid)?;
    let addresses = addresses(host, port).await?;
    Ok((url, addresses))
}

pub(crate) fn url(value: &str, origin: &str, plaintext: bool) -> Result<reqwest::Url, ApiError> {
    let invalid = || {
        ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte einen erlaubten Remote-MCP-Endpunkt angeben.",
        )
    };
    let url = reqwest::Url::parse(value).map_err(|_| invalid())?;
    let raw_origin = value.find("://").map(|n| {
        let end = value[n + 3..]
            .find(['/', '?', '#'])
            .map_or(value.len(), |v| n + 3 + v);
        format!("{}://{}", url.scheme(), &value[n + 3..end])
    });
    if value.len() > 4096
        || value.bytes().any(|b| !(33..=126).contains(&b))
        || value.contains('\\')
        || value.contains('#')
        || raw_origin.as_deref() != Some(origin)
        || raw_origin.as_deref().is_some_and(|s| s.contains('@'))
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || !(url.scheme() == "https" || plaintext && url.scheme() == "http")
    {
        return Err(invalid());
    }
    if url.port_or_known_default().is_none_or(|v| v == 0) {
        return Err(invalid());
    }
    Ok(url)
}

pub(crate) async fn addresses(
    host: &str,
    port: u16,
) -> Result<Vec<std::net::SocketAddr>, ApiError> {
    let invalid = || {
        ApiError(
            StatusCode::BAD_REQUEST,
            "Das Dienstziel ist nicht erreichbar oder nicht erlaubt.",
        )
    };
    crate::held::network();
    let addresses = tokio::time::timeout(
        std::time::Duration::from_secs(5),
        tokio::net::lookup_host((host, port)),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?
    .take(33)
    .collect::<Vec<_>>();
    if addresses.is_empty()
        || addresses.len() > 32
        || addresses.iter().any(|address| !permitted_ip(address.ip()))
    {
        return Err(invalid());
    }
    Ok(addresses)
}

fn permitted_ip(ip: std::net::IpAddr) -> bool {
    if ip.is_loopback() || ip.is_unspecified() || ip.is_multicast() {
        return false;
    }
    match ip {
        std::net::IpAddr::V4(ip) => !ip.is_link_local() && ip.octets()[0] < 240,
        std::net::IpAddr::V6(ip) => {
            !ip.is_unicast_link_local()
                && ((0x2000..=0x3fff).contains(&ip.segments()[0])
                    || (0xfc00..=0xfdff).contains(&ip.segments()[0])
                    || (0xfec0..=0xfeff).contains(&ip.segments()[0]))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    #[test]
    fn fresh_key_is_private_and_existing_keys_are_never_replaced() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("new/key");
        assert!(initialize(&path).is_ok());
        let original = std::fs::read(&path).unwrap();
        assert_eq!(
            std::fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert_eq!(
            std::fs::metadata(path.parent().unwrap())
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o700
        );
        assert!(initialize(&path).is_ok());
        assert_eq!(std::fs::read(&path).unwrap(), original);
        std::fs::write(&path, "invalid existing key").unwrap();
        assert!(initialize(&path).is_err());
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            "invalid existing key"
        );
        let link = temp.path().join("link");
        std::os::unix::fs::symlink(&path, &link).unwrap();
        assert!(initialize(&link).is_err());
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            "invalid existing key"
        );
    }
    #[test]
    fn key_is_read_only_private_regular_and_exact() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("key");
        let key = fernet::Fernet::generate_key();
        let token = fernet::Fernet::new(&key)
            .unwrap()
            .encrypt(br#"{"kind":"test"}"#);
        std::fs::write(&path, &key).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        assert!(decode(&path, &token).is_ok_and(|value| value["kind"] == "test"));
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert!(decode(&path, &token).is_err());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let link = temp.path().join("link");
        std::os::unix::fs::symlink(&path, &link).unwrap();
        assert!(decode(&link, &token).is_err());
        std::fs::write(&path, fernet::Fernet::generate_key()).unwrap();
        assert!(decode(&path, &token).is_err());
        assert!(decode(&temp.path().join("missing"), &token).is_err());
    }
    #[test]
    fn service_addresses_keep_existing_network_boundary() {
        for value in [
            "127.0.0.1",
            "169.254.1.1",
            "224.0.0.1",
            "240.0.0.1",
            "0.0.0.0",
            "::1",
            "::ffff:127.0.0.1",
            "fe80::1",
            "ff02::1",
            "100::1",
        ] {
            assert!(!permitted_ip(value.parse().unwrap()), "{value}");
        }
        for value in [
            "192.168.111.85",
            "10.1.2.3",
            "8.8.8.8",
            "2001:4860:4860::8888",
            "fd00::1",
        ] {
            assert!(permitted_ip(value.parse().unwrap()), "{value}");
        }
    }

    #[test]
    fn a_scan_range_is_a_small_network_of_permitted_addresses() {
        let devices = |origin| scan_range(origin).map(|all| all.len());
        assert_eq!(devices("scan://192.168.110.0/24"), Some(254));
        assert_eq!(devices("scan://10.1.2.64/26"), Some(62));
        assert_eq!(devices("scan://192.168.110.20/32"), Some(1));
        assert_eq!(devices("scan://192.168.110.20/31"), Some(2));
        assert_eq!(
            scan_range("scan://192.168.110.8/30"),
            Some(vec![
                "192.168.110.9".parse().unwrap(),
                "192.168.110.10".parse().unwrap()
            ])
        );
        for wrong in [
            "scan://192.168.0.0/16",
            "scan://192.168.110.1/24",
            "scan://127.0.0.0/24",
            "scan://169.254.1.0/24",
            "scan://0.0.0.0/24",
            "scan://224.0.0.0/24",
            "scan://192.168.110.00/24",
            "scan://192.168.110.0/024",
            "scan://192.168.110.0/33",
            "scan://192.168.110.0",
            "scan://fd00::/120",
            "192.168.110.0/24",
        ] {
            assert_eq!(scan_range(wrong), None, "{wrong}");
        }
    }

    #[test]
    fn ssh_targets_are_a_host_and_a_port_and_nothing_else() {
        assert_eq!(
            ssh_target("ssh://speicher-04.intern.example:22"),
            Some(("speicher-04.intern.example", 22))
        );
        assert_eq!(
            ssh_target("ssh://192.168.120.30:2222"),
            Some(("192.168.120.30", 2222))
        );
        assert_eq!(ssh_target("ssh://[fd00::1]:22"), Some(("fd00::1", 22)));
        assert_eq!(ssh_origin("fd00::1", 22), "ssh://[fd00::1]:22");
        for wrong in [
            "ssh://host",
            "ssh://host:0",
            "ssh://host:022",
            "ssh://host:70000",
            "ssh://user@host:22",
            "ssh://host:22/path",
            "ssh://Host:22",
            "ssh://-oProxyCommand=x:22",
            "ssh://fd00::1:22",
            "ssh://[host]:22",
            "ssh://:22",
            "ssh://a b:22",
            "https://host:22",
            "ssh://host:22 ",
        ] {
            assert_eq!(ssh_target(wrong), None, "{wrong}");
        }
    }

    #[tokio::test]
    async fn endpoint_keeps_origin_and_transport_consent() {
        assert!(
            endpoint(
                "HTTPS://192.168.120.30/mcp",
                "https://192.168.120.30",
                false
            )
            .await
            .is_ok()
        );
        for (url, origin) in [
            ("http://192.168.120.30/mcp", "http://192.168.120.30"),
            ("https://192.168.120.30/mcp", "https://192.168.120.31"),
            ("https://127.0.0.1/mcp", "https://127.0.0.1"),
            ("https://@192.168.120.30/mcp", "https://@192.168.120.30"),
            (
                "https://192.168.120.30/mcp#fragment",
                "https://192.168.120.30",
            ),
        ] {
            assert!(endpoint(url, origin, false).await.is_err(), "{url}");
        }
    }
}
