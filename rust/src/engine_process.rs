//! Private OpenCode metadata/probe processes. The shared OS launcher enforces Landlock/seccomp.
use crate::api::ApiError;
use axum::http::{Method, StatusCode};
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::{
    process::{Child, Command},
    sync::{OwnedSemaphorePermit, Semaphore},
    time::Instant,
};

static SLOTS: LazyLock<Arc<Semaphore>> = LazyLock::new(|| Arc::new(Semaphore::new(4)));
pub(crate) const FAILED: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Modelle nicht verfügbar. Engine und Anbindung in Einstellungen prüfen.",
);

fn private_dir(path: &Path) -> Result<(), ApiError> {
    use std::os::unix::fs::DirBuilderExt;
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(path)
        .map_err(|_| FAILED)?;
    if std::fs::symlink_metadata(path)
        .map_err(|_| FAILED)?
        .file_type()
        .is_symlink()
    {
        return Err(FAILED);
    }
    Ok(())
}

fn sdk(directory: &Path) -> Result<(), ApiError> {
    let source = PathBuf::from(
        std::env::var_os("LUMEN_ENGINE_SDK")
            .unwrap_or_else(|| "/usr/local/lib/lumen-engine-sdk".into()),
    );
    let read = |path: &Path| -> Result<Value, ApiError> {
        serde_json::from_slice(&std::fs::read(path).map_err(|_| FAILED)?).map_err(|_| FAILED)
    };
    let package = read(&source.join("package.json"))?;
    let lock = read(&source.join("package-lock.json"))?;
    let installed = read(&source.join("node_modules/@opencode-ai/plugin/package.json"))?;
    if package["dependencies"]["@opencode-ai/plugin"] != "1.18.34"
        || lock["packages"][""]["dependencies"]["@opencode-ai/plugin"] != "1.18.34"
        || lock["packages"]["node_modules/@opencode-ai/plugin"]["version"] != "1.18.34"
        || installed["version"] != "1.18.34"
        || !source
            .join("node_modules/@opencode-ai/plugin/dist/index.js")
            .is_file()
    {
        return Err(FAILED);
    }
    private_dir(directory)?;
    for name in ["package.json", "package-lock.json"] {
        std::fs::copy(source.join(name), directory.join(name)).map_err(|_| FAILED)?;
    }
    std::os::unix::fs::symlink(source.join("node_modules"), directory.join("node_modules"))
        .map_err(|_| FAILED)?;
    Ok(())
}

fn config(cfg: &Value, root: &Path) -> Result<Value, ApiError> {
    let provider = cfg["provider"].as_str().unwrap_or("");
    let model = cfg["model"].as_str().unwrap_or("");
    let key = cfg["api_key"].as_str().unwrap_or("");
    let address = cfg["base_url"].as_str().unwrap_or("");
    let plugin = root.join("engine-plugins/lumen-continuity.mjs");
    private_dir(plugin.parent().ok_or(FAILED)?)?;
    std::fs::write(
        &plugin,
        include_str!("../../server/plugins/lumen-continuity.mjs"),
    )
    .map_err(|_| FAILED)?;
    let plugin_url = reqwest::Url::from_file_path(plugin).map_err(|_| FAILED)?;
    let mut out = json!({"permission":{"*":"deny"}, "plugin":[plugin_url.as_str()], "agent":{"lumen-tools":{"mode":"primary","description":"Lumen Server application decision worker","prompt":"You are Lumen Server's application assistant. Follow the supplied task protocol. Never fabricate results."}}});
    if !key.is_empty() && !provider.is_empty() {
        out["provider"] = json!({provider:{"options":{"apiKey":key}}});
    }
    if !address.is_empty() {
        let id = model.strip_prefix(&format!("{provider}/")).unwrap_or(model);
        let models = if id.is_empty() {
            json!({})
        } else {
            json!({id:{"name":id}})
        };
        out["provider"] = json!({provider:{"npm":"@ai-sdk/openai-compatible","name":provider,"options":{"baseURL":address,"apiKey":key},"models":models}});
    }
    if !model.is_empty() {
        out["model"] = json!(model);
    }
    Ok(out)
}

pub(crate) struct Engine {
    child: Option<Child>,
    root: Option<tempfile::TempDir>,
    slot: Option<OwnedSemaphorePermit>,
    url: String,
    password: String,
    client: reqwest::Client,
}

impl Engine {
    pub(crate) fn spawn(user: uuid::Uuid, cfg: &Value) -> Result<Self, ApiError> {
        let slot = SLOTS.clone().try_acquire_owned().map_err(|_| {
            ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Alle Engine-Plätze sind gerade belegt. Bitte gleich erneut versuchen.",
            )
        })?;
        let data = PathBuf::from(std::env::var_os("LUMEN_DATA").ok_or(FAILED)?);
        let base = data
            .join("engines")
            .join(user.to_string())
            .join("account/setup");
        private_dir(&base)?;
        let root = tempfile::Builder::new()
            .prefix("probe-")
            .tempdir_in(&base)
            .map_err(|_| FAILED)?;
        sdk(&root.path().join("config/opencode"))?;
        private_dir(&root.path().join("tmp"))?;
        let binary = std::env::var_os("LUMEN_OPENCODE_BIN")
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var_os("PATH").and_then(|p| {
                    std::env::split_paths(&p)
                        .map(|dir| dir.join("opencode"))
                        .find(|p| p.is_file())
                })
            })
            .ok_or(FAILED)?;
        if !binary.is_absolute() || !binary.is_file() {
            return Err(FAILED);
        }
        let listener = std::net::TcpListener::bind("127.0.0.1:0").map_err(|_| FAILED)?;
        let port = listener.local_addr().map_err(|_| FAILED)?.port();
        let password = format!(
            "{}{}",
            uuid::Uuid::new_v4().simple(),
            uuid::Uuid::new_v4().simple()
        );
        let encoded = serde_json::to_string(&config(cfg, root.path())?).map_err(|_| FAILED)?;
        let python = std::env::var_os("LUMEN_ENGINE_PYTHON")
            .unwrap_or_else(|| "/usr/local/bin/python".into());
        let launcher = std::env::var_os("LUMEN_ENGINE_SANDBOX")
            .unwrap_or_else(|| "/app/server/sandbox.py".into());
        let client = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(2))
            .build()
            .map_err(|_| FAILED)?;
        drop(listener);
        let child = Command::new(python)
            .arg(launcher)
            .arg(root.path())
            .arg(binary)
            .arg(port.to_string())
            .current_dir(root.path())
            .env_clear()
            .env(
                "PATH",
                std::env::var_os("PATH").unwrap_or_else(|| "/usr/local/bin:/usr/bin:/bin".into()),
            )
            .env("HOME", root.path())
            .env("TMPDIR", root.path().join("tmp"))
            .env("XDG_CONFIG_HOME", root.path().join("config"))
            .env("XDG_DATA_HOME", root.path().join("data"))
            .env("XDG_CACHE_HOME", root.path().join("cache"))
            .env("XDG_STATE_HOME", root.path().join("state"))
            .env("OPENCODE_CONFIG_CONTENT", encoded)
            .env("OPENCODE_SERVER_PASSWORD", &password)
            .env("OPENCODE_DISABLE_PROJECT_CONFIG", "true")
            .env("OPENCODE_DISABLE_AUTOUPDATE", "true")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(|_| FAILED)?;
        Ok(Self {
            child: Some(child),
            root: Some(root),
            slot: Some(slot),
            url: format!("http://127.0.0.1:{port}"),
            password,
            client,
        })
    }

    pub(crate) fn attached(url: &str, password: &str) -> Result<Self, ApiError> {
        let parsed = reqwest::Url::parse(url).map_err(|_| FAILED)?;
        if parsed.scheme() != "http"
            || parsed.host_str() != Some("127.0.0.1")
            || parsed.port().is_none()
            || !parsed.username().is_empty()
            || parsed.password().is_some()
            || parsed.query().is_some()
            || parsed.fragment().is_some()
            || parsed.path() != "/"
            || password.is_empty()
            || password.len() > 256
        {
            return Err(FAILED);
        }
        Ok(Self {
            child: None,
            root: None,
            slot: None,
            url: url.trim_end_matches('/').into(),
            password: password.into(),
            client: reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(2))
                .build()
                .map_err(|_| FAILED)?,
        })
    }

    #[cfg(test)]
    pub(crate) fn test_client(url: String) -> Self {
        let _ = rustls::crypto::ring::default_provider().install_default();
        Self {
            child: None,
            root: None,
            slot: None,
            url,
            password: "test-only".into(),
            client: reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .build()
                .unwrap(),
        }
    }

    pub(crate) async fn ready(&mut self) -> Result<(), ApiError> {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            if let Some(status) = self
                .child
                .as_mut()
                .ok_or(FAILED)?
                .try_wait()
                .map_err(|_| FAILED)?
            {
                return Err(if status.code() == Some(126) {
                    ApiError(
                        StatusCode::BAD_GATEWAY,
                        "Die Engine-Isolation benötigt Linux mit Landlock ABI 6 und libseccomp. Bitte die Server-Isolation prüfen.",
                    )
                } else {
                    FAILED
                });
            }
            if self
                .client
                .get(format!("{}/global/health", self.url))
                .basic_auth("opencode", Some(&self.password))
                .timeout(Duration::from_secs(1))
                .send()
                .await
                .is_ok_and(|r| r.status().is_success())
            {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(FAILED);
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    }

    pub(crate) async fn events(&self) -> Result<Option<reqwest::Response>, ApiError> {
        let response = self
            .client
            .get(format!("{}/event", self.url))
            .basic_auth("opencode", Some(&self.password))
            .timeout(Duration::from_secs(190))
            .send()
            .await
            .map_err(|_| FAILED)?;
        if response.status() == StatusCode::NOT_FOUND {
            return Ok(None);
        }
        if !response.status().is_success()
            || !response
                .headers()
                .get("content-type")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| v.split(';').next() == Some("text/event-stream"))
        {
            return Err(FAILED);
        }
        Ok(Some(response))
    }

    pub(crate) async fn request(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Value, ApiError> {
        let mut request = self
            .client
            .request(method.clone(), format!("{}{path}", self.url))
            .basic_auth("opencode", Some(&self.password))
            .timeout(Duration::from_secs(
                if method == Method::POST && path.ends_with("/message") {
                    190
                } else {
                    20
                },
            ));
        if let Some(body) = body {
            request = request
                .header("Content-Type", "application/json")
                .body(serde_json::to_vec(&body).map_err(|_| FAILED)?);
        }
        let mut response = request.send().await.map_err(|_| FAILED)?;
        if !response.status().is_success() {
            return Err(FAILED);
        }
        let mut data = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|_| FAILED)? {
            if data.len() + chunk.len() > 2 * 1024 * 1024 {
                return Err(FAILED);
            }
            data.extend_from_slice(&chunk);
        }
        if data.is_empty() {
            Ok(Value::Null)
        } else {
            serde_json::from_slice(&data).map_err(|_| FAILED)
        }
    }

    pub(crate) async fn close(mut self) {
        if let Some(mut child) = self.child.take() {
            reap(&mut child).await;
        }
    }
}

async fn reap(child: &mut Child) {
    if let Some(id) = child
        .id()
        .and_then(|id| i32::try_from(id).ok())
        .and_then(rustix::process::Pid::from_raw)
    {
        let _ = rustix::process::kill_process(id, rustix::process::Signal::TERM);
    }
    if !matches!(
        tokio::time::timeout(Duration::from_secs(5), child.wait()).await,
        Ok(Ok(_))
    ) {
        let _ = child.kill().await;
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let root = self.root.take();
            let slot = self.slot.take();
            // Keep the slot and private files until the process has actually exited.
            tokio::spawn(async move {
                reap(&mut child).await;
                drop(root);
                drop(slot);
            });
        }
    }
}
