//! OpenCode's shell delegates only to the explicitly configured external target.
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::io::Write;

struct Job {
    client: reqwest::Client,
    base: String,
    token: String,
}

impl Job {
    async fn request(
        &self,
        method: reqwest::Method,
        path: &str,
        body: Option<&Value>,
    ) -> Result<Value, String> {
        let mut request = self
            .client
            .request(method, format!("{}{path}", self.base))
            .bearer_auth(&self.token);
        if let Some(body) = body {
            request = request
                .header("content-type", "application/json")
                .body(body.to_string());
        }
        let response = request.send().await.map_err(|error| error.to_string())?;
        if !response.status().is_success() {
            return Err(format!("workload answered {}", response.status()));
        }
        let text = response.text().await.map_err(|error| error.to_string())?;
        serde_json::from_str(&text).map_err(|error| error.to_string())
    }

    async fn follow(&self, path: &str) -> Result<i32, String> {
        let mut offset = 0;
        loop {
            let value = self
                .request(
                    reqwest::Method::GET,
                    &format!("{path}?offset={offset}"),
                    None,
                )
                .await?;
            offset = value["offset"].as_u64().ok_or("invalid job status")?;
            let output = STANDARD
                .decode(value["output"].as_str().unwrap_or_default())
                .map_err(|error| error.to_string())?;
            let mut stdout = std::io::stdout().lock();
            if value["skipped"].as_u64().is_some_and(|skipped| skipped > 0) {
                let _ =
                    stdout.write_all(b"[Older process output rotated by the storage budget.]\n");
            }
            let _ = stdout.write_all(&output);
            let _ = stdout.flush();
            drop(stdout);
            if let Some(code) = value["exit_code"]
                .as_i64()
                .filter(|_| value["more"] == false)
            {
                return Ok(code as i32);
            }
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        }
    }
}

/// `lumen-code-shell -c <command>`: run the command as a job of the project's broker and relay its output.
pub async fn run(args: &[String]) -> i32 {
    use tokio::signal::unix::{SignalKind, signal};
    let [flag, command] = args else {
        eprintln!("Expected shell command");
        return 1;
    };
    if flag != "-c" {
        eprintln!("Expected shell command");
        return 1;
    }
    let Some(base) = std::env::var("LUMEN_CODE_WORKLOAD_URL")
        .ok()
        .filter(|url| !url.is_empty())
    else {
        eprintln!(
            "Diese Shell gibt es nur beim Bauen auf einem SSH-Ziel. Sonst startet lumen_computer_run die Befehle."
        );
        return 126;
    };
    let setting = |name: &str, default: &str| {
        serde_json::from_str::<Value>(&std::env::var(name).unwrap_or_else(|_| default.into()))
            .unwrap_or(Value::Null)
    };
    let job = Job {
        client: reqwest::Client::builder()
            .no_proxy()
            .build()
            .unwrap_or_default(),
        base,
        token: std::env::var("LUMEN_CODE_WORKLOAD_TOKEN").unwrap_or_default(),
    };
    let directory = std::env::current_dir()
        .map(|path| path.display().to_string())
        .unwrap_or_default();
    let started = job
        .request(
            reqwest::Method::POST,
            "/jobs",
            Some(&json!({"command":command,"directory":directory,"ports":setting("LUMEN_CODE_PORTS", "null"),
                "connect":setting("LUMEN_CODE_CONNECT_PORTS", "[]")})),
        )
        .await;
    let path = match started.as_ref().ok().and_then(|value| value["id"].as_str()) {
        Some(identity) => format!("/jobs/{identity}"),
        None => {
            eprintln!("{}", started.err().unwrap_or_else(|| "invalid job".into()));
            return 1;
        }
    };
    let (Ok(mut terminate), Ok(mut interrupt)) = (
        signal(SignalKind::terminate()),
        signal(SignalKind::interrupt()),
    ) else {
        return 1;
    };
    let code = tokio::select! {
        result = job.follow(&path) => result.unwrap_or_else(|error| { eprintln!("{error}"); 1 }),
        _ = terminate.recv() => 130,
        _ = interrupt.recv() => 130,
    };
    let _ = job.request(reqwest::Method::DELETE, &path, None).await;
    code
}
