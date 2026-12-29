//! The same local client protocol on both installation types.
use super::*;
use tokio::process::Command as Process;

impl Peer<'_> {
    // Never pass provider output through the update diagnostic, even on a failed login.
    async fn client(&self, args: &[&str]) -> Result<Vec<u8>> {
        let mut process = if let Some(c) = &self.runtime.cluster {
            let mut cmd = Process::new("kubectl");
            cmd.args([
                "exec",
                &format!("--namespace={}", c.namespace),
                &self.network()?,
                "-c",
                "peer",
                "--",
            ]);
            cmd
        } else {
            let mut cmd = Process::new("docker");
            cmd.args(["exec", &self.network()?]);
            cmd
        };
        let output = tokio::time::timeout(
            self.runtime.minute,
            process
                .args(self.provider.cli)
                .args(args)
                .env_clear()
                .envs(std::env::vars().filter(|(name, _)| name.starts_with("KUBERNETES_SERVICE_")))
                .env("PATH", &self.runtime.programs)
                .env("DOCKER_HOST", "unix:///var/run/docker.sock")
                .env("HOME", &self.runtime.home)
                .current_dir(&self.runtime.root)
                .kill_on_drop(true)
                .output(),
        )
        .await??;
        ensure!(output.status.success(), "Anbieter ist nicht bereit.");
        Ok(output.stdout)
    }

    pub(super) async fn name(&self) -> Result<String> {
        let p = self.provider;
        let status: Value = serde_json::from_slice(&self.client(p.status).await?)?;
        if status["BackendState"] == "NeedsLogin"
            || matches!(
                status["daemonStatus"].as_str(),
                Some("NeedsLogin" | "LoginFailed" | "SessionExpired")
            )
        {
            return Err(Login.into());
        }
        ensure!(
            status
                .pointer(p.connected.0)
                .is_some_and(|v| v.as_str() == Some(p.connected.1) || v.as_bool() == Some(true)),
            "Nicht verbunden."
        );
        let name = status
            .pointer(p.dns)
            .and_then(Value::as_str)
            .context("Name fehlt.")?
            .trim_end_matches('.')
            .to_ascii_lowercase();
        ensure!(
            name.ends_with(p.suffix)
                && name.contains('.')
                && name.split('.').all(|part| !part.is_empty()
                    && !part.starts_with('-')
                    && !part.ends_with('-')
                    && part.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')),
            "Ungültiger Gerätename."
        );
        Ok(name)
    }

    pub(super) async fn authenticate(&self, s: &State, enrolling: bool) -> Result<String> {
        let p = self.provider;
        tokio::time::timeout(self.runtime.minute, async {
            while self.client(p.status).await.is_err() {
                tokio::time::sleep(self.runtime.tick).await;
            }
        })
        .await?;
        if enrolling {
            let mut login = p.login.to_vec();
            if let Some(flag) = p.management
                && !s.management.is_empty()
            {
                login.extend([flag, s.management.as_str()]);
            }
            if let Err(err) = self.client(&login).await {
                if self.name().await.is_err_and(|e| e.is::<Login>()) {
                    return Err(Login.into());
                }
                return Err(err);
            }
            self.discard()?;
            // A successful sign-in can precede DNS. A missing name is not a rejection.
            self.set(s.revision, |s| s.retained = true)?;
        }
        let name = tokio::time::timeout(self.runtime.minute, async {
            loop {
                match self.name().await {
                    Ok(name) => return Ok(name),
                    Err(e) if e.is::<Login>() => return Err(e),
                    Err(_) => tokio::time::sleep(self.runtime.tick).await,
                }
            }
        })
        .await??;
        if !p.publish.is_empty() {
            self.client(p.publish).await.map_err(|_| Serve)?;
        }
        Ok(name)
    }

    /// Brings this version's image to the machine without touching the pair that runs.
    pub(super) async fn fetch(&self) -> Result<()> {
        if self.runtime.cluster.is_some() {
            self.preload().await
        } else {
            self.docker_fetch().await
        }
    }
    pub(super) async fn connect(&self, s: &State, enrolling: bool) -> Result<String> {
        if self.runtime.cluster.is_some() {
            self.pod_connect(s, enrolling).await
        } else {
            self.docker_connect(s, enrolling).await
        }
    }
    pub(super) async fn stop(&self) -> Result<()> {
        if self.runtime.cluster.is_some() {
            self.pod_stop().await
        } else {
            self.docker_stop().await
        }
    }
    pub(super) async fn healthy(&self, s: &State, address: &str) -> Result<()> {
        if self.runtime.cluster.is_some() {
            self.pod_healthy(s, address).await
        } else {
            self.docker_healthy(s, address).await
        }
    }
}
