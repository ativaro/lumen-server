//! Fixed, read-only cluster observations. No logs, exec, secrets API or caller-selected targets.
use super::{Check, Status, container_state, server_origin};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use zeroize::Zeroizing;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Kubernetes {
    pub origin: String,
    pub namespace: String,
    pub app_pod: String,
    pub database_pod: String,
    pub containers: Vec<String>,
    pub token_file: PathBuf,
    pub ca_file: PathBuf,
}

impl Kubernetes {
    pub fn validate(&self) -> Result<(), &'static str> {
        let url = server_origin(&self.origin)?;
        let name = |value: &str| {
            !value.is_empty()
                && value.len() <= 253
                && value
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-.".contains(&b))
                && value.as_bytes()[0].is_ascii_alphanumeric()
                && value.as_bytes()[value.len() - 1].is_ascii_alphanumeric()
        };
        if url.scheme() != "https"
            || !name(&self.namespace)
            || !name(&self.app_pod)
            || !name(&self.database_pod)
            || self.containers.is_empty()
            || self.containers.len() > 16
            || self.containers.iter().any(|value| !name(value))
            || !self.token_file.is_absolute()
            || !self.ca_file.is_absolute()
        {
            return Err("invalid_runtime_configuration");
        }
        Ok(())
    }

    async fn pod(&self, pod: &str) -> Result<Value, &'static str> {
        self.validate()?;
        let request = async {
            let key = Zeroizing::new(
                super::read_file(&self.token_file, 16384)
                    .await
                    .ok_or("observer_unreachable")?,
            );
            let ca = super::read_file(&self.ca_file, 65536)
                .await
                .ok_or("observer_unreachable")?;
            let key = std::str::from_utf8(&key)
                .map_err(|_| "observer_unreachable")?
                .trim();
            if key.is_empty() || key.bytes().any(|b| b.is_ascii_whitespace()) {
                return Err("observer_unreachable");
            }
            let certificate =
                reqwest::Certificate::from_pem(&ca).map_err(|_| "observer_unreachable")?;
            let http = reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .add_root_certificate(certificate)
                .connect_timeout(Duration::from_secs(1))
                .timeout(Duration::from_secs(3))
                .build()
                .map_err(|_| "observer_unreachable")?;
            let url = server_origin(&self.origin)?
                .join(&format!("/api/v1/namespaces/{}/pods/{pod}", self.namespace))
                .map_err(|_| "observer_unreachable")?;
            let mut response = http
                .get(url)
                .bearer_auth(key)
                .send()
                .await
                .map_err(|_| "observer_unreachable")?;
            if matches!(response.status().as_u16(), 401 | 403) {
                return Err("permission_denied");
            }
            if response.status().as_u16() != 200 {
                return Err("observer_unreachable");
            }
            let mut bytes = Vec::new();
            while let Some(chunk) = response.chunk().await.map_err(|_| "observer_unreachable")? {
                if bytes.len() + chunk.len() > 262144 {
                    return Err("invalid_response");
                }
                bytes.extend_from_slice(&chunk);
            }
            let value: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_response")?;
            if value["metadata"]["name"] != pod
                || value["metadata"]["namespace"] != self.namespace
                || value["kind"] != "Pod"
            {
                return Err("invalid_response");
            }
            Ok(value)
        };
        tokio::time::timeout(Duration::from_secs(4), request)
            .await
            .map_err(|_| "timeout")?
    }

    pub async fn checks(&self) -> Vec<Check> {
        let start = Instant::now();
        let (app, database) = tokio::join!(self.pod(&self.app_pod), self.pod(&self.database_pod));
        let mut checks = vec![];
        match app {
            Ok(pod) => {
                for name in &self.containers {
                    let state = pod["status"]["containerStatuses"]
                        .as_array()
                        .and_then(|rows| rows.iter().find(|row| row["name"] == *name))
                        .unwrap_or(&Value::Null);
                    let id = if name == "worker" { "worker" } else { name };
                    // Keep the HTTP/API check distinct from the container's readiness signal.
                    checks.push(container_state(&format!("container_{id}"), state));
                }
                let status = if checks.iter().any(|row| row.status == Status::Failed) {
                    Status::Failed
                } else if checks.iter().all(|row| row.status == Status::Passed) {
                    Status::Passed
                } else {
                    Status::Unavailable
                };
                checks.push(Check::new(
                    "runtime",
                    status,
                    match status {
                        Status::Passed => "runtime_ready",
                        Status::Failed => "not_ready",
                        _ => "state_unknown",
                    },
                    "kubernetes_readiness",
                ));
            }
            Err(code) => checks.push(Check::new(
                "runtime",
                Status::Unavailable,
                code,
                "kubernetes_api",
            )),
        }
        match database {
            Ok(pod) => {
                let state = pod["status"]["containerStatuses"]
                    .as_array()
                    .and_then(|rows| rows.iter().find(|row| row["name"] == "postgres"))
                    .unwrap_or(&Value::Null);
                checks.push(container_state("database_runtime", state));
            }
            Err(code) => checks.push(Check::new(
                "database_runtime",
                Status::Unavailable,
                code,
                "kubernetes_api",
            )),
        }
        for check in &mut checks {
            check.elapsed_ms = start.elapsed().as_millis() as u64;
        }
        checks
    }
}

/// An optional, separately permissioned SQL connection runs only a constant SELECT.
pub async fn database(url: &str) -> Check {
    use sqlx::ConnectOptions;
    let start = Instant::now();
    let query = async {
        let options = url
            .parse::<sqlx::postgres::PgConnectOptions>()
            .map_err(|_| ())?
            .disable_statement_logging()
            .application_name("lumen-diagnostics");
        let mut connection = options.connect().await.map_err(|_| ())?;
        let result: Result<i32, _> = sqlx::query_scalar("SELECT 1::integer")
            .fetch_one(&mut connection)
            .await;
        use sqlx::Connection;
        let _ = connection.close().await;
        result.map(|value| value == 1).map_err(|_| ())
    };
    let passed = tokio::time::timeout(Duration::from_secs(3), query)
        .await
        .is_ok_and(|result| result == Ok(true));
    let mut check = Check::new(
        "database",
        if passed {
            Status::Passed
        } else {
            Status::Unavailable
        },
        if passed {
            "database_ready"
        } else {
            "database_unreachable"
        },
        "independent_sql_read",
    );
    check.elapsed_ms = start.elapsed().as_millis() as u64;
    check
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn runtime_configuration_cannot_be_a_path_or_insecure_control_plane() {
        let mut config = Kubernetes {
            origin: "https://kubernetes.default.svc".into(),
            namespace: "lumen-test".into(),
            app_pod: "lumen-app-0".into(),
            database_pod: "lumen-db-0".into(),
            containers: vec!["api".into(), "worker".into()],
            token_file: "/run/service/token".into(),
            ca_file: "/run/service/ca.crt".into(),
        };
        assert!(config.validate().is_ok());
        config.app_pod = "../secrets".into();
        assert!(config.validate().is_err());
        config.app_pod = "lumen-app-0".into();
        config.origin = "http://kubernetes.default.svc".into();
        assert!(config.validate().is_err());
    }
    #[tokio::test]
    async fn missing_observer_and_database_are_never_success() {
        let config = Kubernetes {
            origin: "https://kubernetes.default.svc".into(),
            namespace: "lumen-test".into(),
            app_pod: "lumen-app-0".into(),
            database_pod: "lumen-db-0".into(),
            containers: vec!["api".into()],
            token_file: "/nonexistent/lumen/token".into(),
            ca_file: "/nonexistent/lumen/ca.crt".into(),
        };
        assert!(
            config
                .checks()
                .await
                .iter()
                .all(|check| check.status == Status::Unavailable)
        );
        assert_eq!(
            database("postgres://127.0.0.1:1/unavailable").await.status,
            Status::Unavailable
        );
        // Initialize the same TLS provider as an independent server.
        assert!(super::super::client(Duration::from_millis(100)).is_ok());
    }
}
