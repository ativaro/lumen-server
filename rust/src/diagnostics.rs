//! Deterministic diagnosis. This module does not initialize the app database or model engine.
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use reqwest::{Client, Url};
use serde::{Deserialize, Serialize};

pub(crate) mod app;

async fn read_file(path: &std::path::Path, limit: usize) -> Option<Vec<u8>> {
    use tokio::io::AsyncReadExt;
    tokio::time::timeout(Duration::from_secs(2), async {
        if !tokio::fs::metadata(path).await.ok()?.is_file() {
            return None;
        }
        let file = tokio::fs::File::open(path).await.ok()?;
        if !file.metadata().await.ok()?.is_file() {
            return None;
        }
        let mut bytes = Vec::new();
        file.take(limit as u64 + 1)
            .read_to_end(&mut bytes)
            .await
            .ok()?;
        (bytes.len() <= limit).then_some(bytes)
    })
    .await
    .ok()
    .flatten()
}
pub mod runtime;
pub mod server;

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Passed,
    Failed,
    Unavailable,
    Skipped,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Check {
    pub id: String,
    pub status: Status,
    pub code: String,
    pub source: String,
    pub checked_at: u64,
    pub elapsed_ms: u64,
}

impl Check {
    pub fn new(id: &str, status: Status, code: &str, source: &str) -> Self {
        Self {
            id: id.into(),
            status,
            code: code.into(),
            source: source.into(),
            checked_at: now(),
            elapsed_ms: 0,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Report {
    pub format: u8,
    pub checked_at: u64,
    pub checks: Vec<Check>,
}

impl Report {
    pub fn basic(api: Check) -> Self {
        Self {
            format: 1,
            checked_at: now(),
            checks: vec![
                Check::new(
                    "diagnostics",
                    Status::Passed,
                    "available",
                    "diagnostic_process",
                ),
                api,
                Check::new("runtime", Status::Unavailable, "not_configured", "runtime"),
                Check::new("database", Status::Unavailable, "not_checked", "database"),
                Check::new("storage", Status::Unavailable, "not_checked", "storage"),
                Check::new(
                    "model",
                    Status::Skipped,
                    "no_model_request",
                    "diagnostic_process",
                ),
            ],
        }
    }

    pub fn replace(&mut self, check: Check) {
        if let Some(old) = self.checks.iter_mut().find(|old| old.id == check.id) {
            *old = check;
        } else {
            self.checks.push(check);
        }
    }
}

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |duration| duration.as_secs())
}

/// Only operator configuration supplies this address; HTTP requests cannot override it.
pub fn server_origin(value: &str) -> Result<Url, &'static str> {
    let url = Url::parse(value).map_err(|_| "invalid_server_origin")?;
    if !matches!(url.scheme(), "https" | "http")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || !matches!(url.path(), "" | "/")
    {
        return Err("invalid_server_origin");
    }
    Ok(url)
}

pub fn client(timeout: Duration) -> Result<Client, reqwest::Error> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(timeout.min(Duration::from_secs(2)))
        .timeout(timeout)
        .build()
}

pub async fn api_probe(client: &Client, origin: &Url) -> Check {
    let began = Instant::now();
    let target = origin.join("/readyz").expect("validated origin");
    let (status, code) = match client.get(target).send().await {
        Ok(response) if response.status() == reqwest::StatusCode::NO_CONTENT => {
            (Status::Passed, "ready")
        }
        Ok(response) if response.status().is_redirection() => {
            (Status::Failed, "unexpected_redirect")
        }
        Ok(_) => (Status::Failed, "not_ready"),
        Err(error) if error.is_timeout() => (Status::Unavailable, "timeout"),
        Err(_) => (Status::Unavailable, "connection_failed"),
    };
    let mut result = Check::new("api", status, code, "http_readiness");
    result.elapsed_ms = began.elapsed().as_millis().min(u128::from(u64::MAX)) as u64;
    result
}

/// The public gateway does not expose /readyz; validate its bounded, anonymous status response.
pub async fn public_api_probe(client: &Client, origin: &Url) -> Check {
    let began = Instant::now();
    let response = client
        .get(origin.join("/api/status").expect("validated origin"))
        .send()
        .await;
    let (status, code) = match response {
        Ok(mut response) if response.status() == reqwest::StatusCode::OK => {
            let mut bytes = Vec::new();
            let mut valid = response
                .headers()
                .get("content-type")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| v.split(';').next() == Some("application/json"));
            while valid {
                match response.chunk().await {
                    Ok(Some(chunk)) if bytes.len() + chunk.len() <= 16_384 => {
                        bytes.extend_from_slice(&chunk)
                    }
                    Ok(None) => break,
                    _ => {
                        valid = false;
                    }
                }
            }
            let data = serde_json::from_slice::<serde_json::Value>(&bytes).ok();
            if valid
                && data
                    .as_ref()
                    .is_some_and(|v| v["service"] == "Lumen Server" && v["ready"].is_boolean())
            {
                (Status::Passed, "public_status_ready")
            } else {
                (Status::Failed, "invalid_status_response")
            }
        }
        Ok(response) if response.status().is_redirection() => {
            (Status::Failed, "unexpected_redirect")
        }
        Ok(_) => (Status::Failed, "not_ready"),
        Err(error) if error.is_timeout() => (Status::Unavailable, "timeout"),
        Err(_) => (Status::Unavailable, "connection_failed"),
    };
    let mut result = Check::new("api", status, code, "public_http_status");
    result.elapsed_ms = began.elapsed().as_millis().min(u128::from(u64::MAX)) as u64;
    result
}

/// The runtime can report availability, but missing observations never become successful probes.
pub fn container_state(name: &str, value: &serde_json::Value) -> Check {
    let Some(value) = value.as_object() else {
        return Check::new(name, Status::Unavailable, "state_unknown", "runtime");
    };
    let waiting = value.get("state").and_then(|s| s.get("waiting"));
    let terminated = value.get("state").and_then(|s| s.get("terminated"));
    let (status, code) = if terminated.is_some_and(|v| !v.is_null()) {
        (Status::Failed, "terminated")
    } else if waiting.is_some_and(|v| !v.is_null()) {
        (Status::Failed, "waiting")
    } else if value.get("ready") == Some(&serde_json::Value::Bool(true)) {
        (Status::Passed, "runtime_ready")
    } else if value
        .get("state")
        .is_some_and(|s| s.get("running").is_some())
    {
        (Status::Unavailable, "running_not_ready")
    } else {
        (Status::Unavailable, "state_unknown")
    };
    Check::new(name, status, code, "runtime")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn credential_files_are_bounded_and_never_read_devices() {
        let file = tempfile::NamedTempFile::new().unwrap();
        std::fs::write(file.path(), b"0123456789").unwrap();
        assert!(read_file(file.path(), 9).await.is_none());
        assert_eq!(read_file(file.path(), 10).await.unwrap(), b"0123456789");
        assert!(
            read_file(std::path::Path::new("/dev/zero"), 10)
                .await
                .is_none()
        );
    }
    use serde_json::json;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    #[test]
    fn origin_is_not_an_authenticated_url_or_an_arbitrary_route() {
        for value in [
            "file:///etc/passwd",
            "https://secret:password@lumen.example",
            "https://lumen.example/admin",
            "https://lumen.example/?token=secret",
            "https://lumen.example/#token",
        ] {
            assert!(server_origin(value).is_err(), "{value}");
        }
        assert!(server_origin("https://lumen.example").is_ok());
        assert!(server_origin("http://127.0.0.1:18080").is_ok());
    }

    #[test]
    fn no_model_or_runtime_is_not_a_passing_service() {
        let report = Report::basic(Check::new(
            "api",
            Status::Unavailable,
            "timeout",
            "http_readiness",
        ));
        assert_eq!(report.checks[0].status, Status::Passed);
        assert_eq!(report.checks[1].status, Status::Unavailable);
        assert_eq!(report.checks[2].status, Status::Unavailable);
        assert_eq!(report.checks.last().unwrap().status, Status::Skipped);
    }

    #[test]
    fn runtime_state_is_not_equivalent_to_running() {
        assert_eq!(
            container_state("api", &json!(null)).status,
            Status::Unavailable
        );
        assert_eq!(
            container_state("api", &json!({"state":{"running":{}}})).code,
            "running_not_ready"
        );
        assert_eq!(
            container_state(
                "api",
                &json!({"ready":true,"state":{"terminated":{"exitCode":1}}})
            )
            .status,
            Status::Failed
        );
        assert_eq!(
            container_state("api", &json!({"ready":true,"state":{"running":{}}})).code,
            "runtime_ready"
        );
    }

    async fn answer(status: &'static str) -> Url {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = [0; 2048];
            // One read is enough: the stand-in answers the first request whatever it says.
            let _ = stream.read(&mut request).await.unwrap();
            stream
                .write_all(
                    format!("HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                        .as_bytes(),
                )
                .await
                .unwrap();
        });
        server_origin(&format!("http://127.0.0.1:{port}")).unwrap()
    }

    #[tokio::test]
    async fn readiness_does_not_need_a_database_or_a_model_in_this_process() {
        let http = client(Duration::from_secs(2)).unwrap();
        assert_eq!(
            api_probe(&http, &answer("204 No Content").await)
                .await
                .status,
            Status::Passed
        );
        assert_eq!(
            api_probe(&http, &answer("503 Service Unavailable").await)
                .await
                .status,
            Status::Failed
        );
        assert_eq!(
            api_probe(&http, &answer("302 Found").await).await.code,
            "unexpected_redirect"
        );
        let absent = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = server_origin(&format!(
            "http://127.0.0.1:{}",
            absent.local_addr().unwrap().port()
        ))
        .unwrap();
        drop(absent);
        assert_eq!(api_probe(&http, &origin).await.status, Status::Unavailable);
    }
}
