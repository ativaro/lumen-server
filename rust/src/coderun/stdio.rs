//! MCP subprocesses live only on the explicitly selected SSH target.
use super::{
    Failure, Outcome,
    targets::{Registry, arguments},
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Command, Stdio},
    sync::{Arc, Mutex, mpsc},
    time::{Duration, Instant},
};

const METHODS: [&str; 7] = [
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
];
const VERSIONS: [&str; 3] = ["2025-06-18", "2025-03-26", "2024-11-05"];

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

/// One owned MCP process speaking JSON-RPC lines; callers supply its authorization and lifetime.
pub(crate) struct Client {
    child: Child,
    input: ChildStdin,
    replies: mpsc::Receiver<Value>,
    next: u64,
}

impl Client {
    /// Start `ssh … <command>` and complete the MCP handshake within thirty seconds.
    pub(crate) fn connect(args: &[String]) -> Outcome<Self> {
        let mut child = Command::new("ssh")
            .args(args)
            .env_clear()
            .envs([
                ("PATH", "/usr/bin:/bin"),
                ("HOME", "/nonexistent"),
                ("LANG", "C.UTF-8"),
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let (Some(input), Some(output)) = (child.stdin.take(), child.stdout.take()) else {
            return Err(value("MCP process has no pipes"));
        };
        let (lines, replies) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines().map_while(Result::ok) {
                if let Ok(message) = serde_json::from_str::<Value>(&line)
                    && lines.send(message).is_err()
                {
                    break;
                }
            }
        });
        let mut client = Self {
            child,
            input,
            replies,
            next: 0,
        };
        let hello = client.request(
            "initialize",
            json!({"protocolVersion":VERSIONS[0],"capabilities":{},"clientInfo":{"name":"lumen","version":"1"}}),
            Duration::from_secs(30),
        )?;
        if !hello["protocolVersion"]
            .as_str()
            .is_some_and(|version| VERSIONS.contains(&version))
        {
            return Err(value("Unsupported MCP protocol version"));
        }
        client.write(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}))?;
        Ok(client)
    }

    fn write(&mut self, message: &Value) -> Outcome<()> {
        self.input
            .write_all(format!("{message}\n").as_bytes())
            .and_then(|()| self.input.flush())
            .map_err(|_| value("MCP process ended"))
    }

    fn request(&mut self, method: &str, params: Value, limit: Duration) -> Outcome<Value> {
        let id = self.next;
        self.next += 1;
        self.write(&json!({"jsonrpc":"2.0","id":id,"method":method,"params":params}))?;
        let deadline = Instant::now() + limit;
        loop {
            let message = self
                .replies
                .recv_timeout(deadline.saturating_duration_since(Instant::now()))
                .map_err(|error| match error {
                    mpsc::RecvTimeoutError::Timeout => value("MCP request timed out"),
                    mpsc::RecvTimeoutError::Disconnected => value("MCP process ended"),
                })?;
            if message.get("method").is_some() {
                // The server asks or notifies; only a liveness check is answered.
                if let Some(request) = message.get("id").filter(|id| !id.is_null()) {
                    let reply = if message["method"] == "ping" {
                        json!({"jsonrpc":"2.0","id":request,"result":{}})
                    } else {
                        json!({"jsonrpc":"2.0","id":request,"error":{"code":-32601,"message":"Method not found"}})
                    };
                    self.write(&reply)?;
                }
                continue;
            }
            if message["id"] != id {
                continue;
            }
            if message.get("error").is_some_and(|error| !error.is_null()) {
                return Err(value("MCP request failed"));
            }
            return Ok(message["result"].clone());
        }
    }

    /// One of the allowed MCP requests; the result stays within the response budget.
    pub(crate) fn send(&mut self, method: &str, params: &Value) -> Outcome<Value> {
        check(method, params)?;
        let result = self.request(method, params.clone(), Duration::from_secs(60))?;
        if super::python(&result).len() > 4 * 1024 * 1024 {
            return Err(value("MCP result exceeds the response budget"));
        }
        Ok(result)
    }
}

impl Drop for Client {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Whether a request is one of the allowed methods with the parameters that method needs.
pub(crate) fn check(method: &str, params: &Value) -> Outcome<()> {
    let text = |name: &str| params[name].is_string();
    let valid = METHODS.contains(&method)
        && params.is_object()
        && match method {
            "tools/call" => {
                text("name")
                    && params
                        .get("arguments")
                        .is_none_or(|a| a.is_object() || a.is_null())
            }
            "resources/read" => text("uri"),
            "prompts/get" => text("name"),
            _ => true,
        };
    if valid {
        Ok(())
    } else {
        Err(value("Invalid MCP request"))
    }
}

/// The MCP programs a project selected on its target: `{"fingerprint":…,"names":[…]}`, target, programs.
pub(crate) fn configuration(
    registry: &Registry,
    project: &Path,
) -> Outcome<(Value, Option<Value>, Map<String, Value>)> {
    let selected = registry.selected(project)?;
    let (identity, target) = match &selected {
        Some((identity, target)) => (identity.as_str(), Some(target)),
        None => ("", None),
    };
    let chosen = match target {
        Some(_) => {
            serde_json::from_slice::<Value>(&std::fs::read(project.join(".execution.json"))?)
                .ok()
                .and_then(|saved| saved.get("mcp").cloned())
                .unwrap_or_else(|| json!([]))
        }
        None => json!([]),
    };
    let available = target
        .and_then(|target| target["mcp"].as_object())
        .cloned()
        .unwrap_or_default();
    let names = chosen
        .as_array()
        .map(|names| names.iter().filter_map(Value::as_str).collect::<Vec<_>>())
        .unwrap_or_default();
    let unique = names.iter().collect::<std::collections::HashSet<_>>();
    if unique.len() != names.len()
        || chosen.as_array().is_none_or(|all| all.len() != names.len())
        || names.iter().any(|name| !available.contains_key(*name))
    {
        return Err(value("Selected MCP command is no longer available"));
    }
    let settings = names
        .iter()
        .map(|name| ((*name).to_owned(), available[*name].clone()))
        .collect::<Map<_, _>>();
    let fingerprint = Sha256::digest(super::python(&json!([identity, target, settings])))
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    Ok((
        json!({"fingerprint":fingerprint,"names":names}),
        target.cloned(),
        settings,
    ))
}

struct Session {
    client: Mutex<Client>,
    project: PathBuf,
    fingerprint: String,
    touched: Mutex<Instant>,
}

/// (project, task binding, program name) -> the MCP process of that task.
type Key = (PathBuf, String, String);

pub(crate) struct Sessions {
    registry: Arc<Registry>,
    items: Mutex<HashMap<Key, Arc<Session>>>,
    watching: Mutex<bool>,
}

impl Sessions {
    pub(crate) fn new(registry: Arc<Registry>) -> Arc<Self> {
        Arc::new(Self {
            registry,
            items: Mutex::default(),
            watching: Mutex::new(false),
        })
    }

    /// The target and programs, if the project still has the expected configuration in build mode.
    pub(crate) fn current(
        &self,
        project: &Path,
        fingerprint: &str,
    ) -> Outcome<(Value, Map<String, Value>)> {
        let (config, target, commands) = configuration(&self.registry, project)?;
        let building =
            std::fs::read_to_string(project.join(".mode")).is_ok_and(|mode| mode == "build");
        match target {
            Some(target) if config["fingerprint"] == fingerprint && building => {
                Ok((target, commands))
            }
            _ => Err(value(
                "MCP execution target changed or is not in build mode",
            )),
        }
    }

    pub(crate) fn call(
        self: &Arc<Self>,
        project: &Path,
        binding: &str,
        name: &str,
        fingerprint: &str,
        method: &str,
        params: &Value,
    ) -> Outcome<Value> {
        let binding = uuid::Uuid::parse_str(binding)
            .map_err(|_| value("Invalid MCP binding"))?
            .to_string();
        check(method, params)?;
        let key = (project.to_path_buf(), binding, name.to_owned());
        let session = {
            let mut items = self.items.lock().expect("mcp sessions");
            let mut watching = self.watching.lock().expect("mcp watch");
            if !*watching {
                *watching = true;
                let sessions = self.clone();
                std::thread::spawn(move || sessions.watch());
            }
            let (target, commands) = self.current(project, fingerprint)?;
            let command = commands
                .get(name)
                .ok_or_else(|| value("MCP command not granted"))?;
            let session = match items.get(&key) {
                Some(session) => session.clone(),
                None => {
                    if items.len() >= 64 {
                        return Err(value("MCP connection capacity reached"));
                    }
                    let words = command["command"]
                        .as_array()
                        .map(|words| words.iter().filter_map(Value::as_str).collect::<Vec<_>>())
                        .unwrap_or_default();
                    let mut args = arguments(&target);
                    args.push(super::join(&words));
                    let session = Arc::new(Session {
                        client: Mutex::new(Client::connect(&args)?),
                        project: project.to_path_buf(),
                        fingerprint: fingerprint.to_owned(),
                        touched: Mutex::new(Instant::now()),
                    });
                    items.insert(key, session.clone());
                    session
                }
            };
            *session.touched.lock().expect("mcp lease") = Instant::now();
            session
        };
        let mut client = session.client.lock().expect("mcp client");
        self.current(project, fingerprint)?;
        let result = client.send(method, params)?;
        self.current(project, fingerprint)?;
        Ok(result)
    }

    /// Keep the processes of one task alive while the task still holds its configuration.
    pub(crate) fn keepalive(
        &self,
        project: &Path,
        binding: &str,
        fingerprint: &str,
    ) -> Outcome<()> {
        self.current(project, fingerprint)?;
        for (key, session) in self.items.lock().expect("mcp sessions").iter() {
            if key.0 == project && key.1 == binding {
                *session.touched.lock().expect("mcp lease") = Instant::now();
            }
        }
        Ok(())
    }

    /// End the MCP processes of a project, or of one task of it.
    pub(crate) fn close(&self, project: &Path, binding: Option<&str>) {
        self.items
            .lock()
            .expect("mcp sessions")
            .retain(|key, _| !(key.0 == project && binding.is_none_or(|binding| key.1 == binding)));
    }

    fn watch(&self) {
        loop {
            std::thread::sleep(Duration::from_secs(1));
            let items = self
                .items
                .lock()
                .expect("mcp sessions")
                .iter()
                .map(|(key, session)| (key.clone(), session.clone()))
                .collect::<Vec<_>>();
            for (key, session) in items {
                let leased = session.touched.lock().expect("mcp lease").elapsed()
                    <= Duration::from_secs(120);
                if !leased
                    || self
                        .current(&session.project, &session.fingerprint)
                        .is_err()
                {
                    self.close(&key.0, Some(&key.1));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_listed_requests_with_their_parameters_are_sent() {
        assert!(check("tools/list", &json!({})).is_ok());
        assert!(check("tools/call", &json!({"name":"build","arguments":{"x":1}})).is_ok());
        assert!(check("resources/read", &json!({"uri":"file:///x"})).is_ok());
        for (method, params) in [
            ("tools/call", json!({})),
            ("tools/call", json!({"name":"x","arguments":[1]})),
            ("resources/read", json!({})),
            ("prompts/get", json!({"name":7})),
            ("sampling/createMessage", json!({})),
            ("tools/list", json!([])),
        ] {
            assert!(check(method, &params).is_err(), "{method} {params}");
        }
    }

    #[test]
    fn a_project_without_a_target_has_no_programs() {
        let root = tempfile::tempdir().expect("root");
        let project = root.path().join("owner/project");
        std::fs::create_dir_all(&project).expect("project");
        let registry = Registry::new(None, "");
        let (config, target, programs) = configuration(&registry, &project).expect("configuration");
        assert!(target.is_none() && programs.is_empty());
        assert_eq!(config["names"], json!([]));
        // Python hashes `json.dumps(["", None, {}], sort_keys=True)` for the same project.
        assert_eq!(
            config["fingerprint"],
            Sha256::digest(b"[\"\", null, {}]")
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect::<String>()
        );
        let sessions = Sessions::new(Arc::new(registry));
        assert!(
            sessions
                .current(&project, config["fingerprint"].as_str().expect("digest"))
                .is_err()
        );
    }
}
