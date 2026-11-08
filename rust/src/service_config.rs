//! Read the existing separate service key; never create or replace credentials.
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

fn decode(path: &Path, token: &str) -> Result<Value, ApiError> {
    if token.len() > 1024 * 1024 {
        return Err(unavailable());
    }
    let raw = key(path)?.decrypt(token).map_err(|_| unavailable())?;
    serde_json::from_slice(&raw).map_err(|_| unavailable())
}

pub(crate) fn decrypt(token: &str) -> Result<Value, ApiError> {
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    decode(Path::new(&path), token)
}

pub(crate) fn encrypt(value: &Value) -> Result<String, ApiError> {
    let path = std::env::var_os("LUMEN_SERVICE_KEY_FILE")
        .unwrap_or_else(|| ".runtime/service-keys/key".into());
    Ok(key(Path::new(&path))?.encrypt(value.to_string().as_bytes()))
}

pub(crate) fn config(row: &Value) -> Result<Value, ApiError> {
    let value = decrypt(row["config_cipher"].as_str().ok_or_else(unavailable)?)?;
    if ["id", "user_id", "data_owner", "revision", "origin"]
        .iter()
        .any(|key| value[key] != row[key])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Zuordnung dieses Dienstzugangs ist ungültig.",
        ));
    }
    Ok(value)
}

pub(crate) async fn endpoint(value: &str, origin: &str, plaintext: bool) -> Result<(), ApiError> {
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
    let host = url.host_str().ok_or_else(invalid)?.trim_matches(['[', ']']);
    let port = url
        .port_or_known_default()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    addresses(host, port).await?;
    Ok(())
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

    #[tokio::test]
    async fn endpoint_keeps_origin_and_transport_consent() {
        assert!(
            endpoint("HTTPS://192.168.120.30/mcp", "https://192.168.120.30", false)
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
