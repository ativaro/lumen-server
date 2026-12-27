//! SSH accesses of the Infrastructure app. They live in the registry of the build machines: the
//! key is made here, stored encrypted and used only from a sealed RAM file; nothing but the public
//! key leaves. The host key the system showed when the access was made is the only one accepted
//! afterwards. A call runs one command, bounded in time and output. Never a project's target.
use super::{
    Outcome,
    targets::{Registry, address, arguments, fingerprint, host_key, keypair, value},
};
use ring::rand::SystemRandom;
use serde_json::{Value, json};
use std::{
    io::{Read, Write},
    process::{Command, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};
use uuid::Uuid;

const KIND: &str = "infra-";
/// The longest a call may ask for; the caller sets the limit of each call below it.
const SECONDS: u64 = 900;
const OUTPUT: usize = 12 * 1024;
/// What is kept of a command that is never cut off for its output: its beginning and its end.
const HEAD: usize = 4 * 1024;
const DENIED: &str = "Dieser SSH-Zugang gehört nicht zu deinem Konto.";

/// The strongest host key the system offers right now, in canonical form.
fn scan(host: &str, port: u64) -> Outcome<String> {
    let output = Command::new("ssh-keyscan")
        .args(["-T", "5", "-p", &port.to_string(), "-t"])
        .args(["ed25519,ecdsa,rsa", "--", host])
        .env_clear()
        .env("PATH", "/bin:/usr/bin")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()?;
    let mut keys = String::from_utf8_lossy(&output.stdout)
        .lines()
        .filter_map(|line| {
            let mut words = line.split_ascii_whitespace().skip(1);
            host_key(&format!("{} {}", words.next()?, words.next()?))
        })
        .collect::<Vec<_>>();
    keys.sort_by_key(|key| match key.split(' ').next() {
        Some("ssh-ed25519") => 0,
        Some("ssh-rsa") => 2,
        _ => 1,
    });
    keys.into_iter().next().ok_or_else(|| {
        value(
            "Das System hat keinen brauchbaren SSH-Host-Schlüssel gezeigt. Prüfe Adresse und Port.",
        )
    })
}

/// An IP address as the API passes it after its own resolution and check.
fn checked(address: &Value) -> Outcome<String> {
    address
        .as_str()
        .and_then(|address| address.parse::<std::net::IpAddr>().ok())
        .map(|address| address.to_string())
        .ok_or_else(|| value("Ungültige Zieladresse."))
}

fn public(stored: &Value) -> Value {
    json!({"id":stored["id"],"hostname":stored["hostname"],"port":stored["port"],"user":stored["user"],
        "fingerprint":stored["fingerprint"],"public_key":stored["public_key"]})
}

impl Registry {
    fn accesses(&self) -> Outcome<Vec<Value>> {
        std::fs::read_dir(self.directory()?)?
            .flatten()
            .filter_map(|entry| {
                let name = entry.file_name().into_string().ok()?;
                let identity = name.strip_suffix(".json")?;
                identity
                    .starts_with(KIND)
                    .then(|| self.entry(KIND, identity))
            })
            .collect()
    }

    fn access(&self, owner: &str, identity: &str) -> Outcome<Value> {
        let stored = self.entry(KIND, identity)?;
        if stored["owner"] != owner {
            return Err(value(DENIED));
        }
        Ok(stored)
    }

    /// A new access for `owner`: the host key the system shows now and a fresh key, or the key of
    /// the owner's access `like` (one key for a group of systems). The owner's accesses that are
    /// not in `keep` (never entered as a system) are removed first.
    pub(crate) fn access_create(&self, request: &Value) -> Outcome<Value> {
        let complete = request.as_object().is_some_and(|fields| {
            fields.len() == 7
                && [
                    "owner", "hostname", "port", "user", "keep", "address", "like",
                ]
                .iter()
                .all(|name| fields.contains_key(*name))
        });
        let owner = request["owner"]
            .as_str()
            .and_then(|owner| Uuid::parse_str(owner).ok())
            .filter(|_| complete)
            .ok_or_else(|| value("Ungültiger SSH-Zugang."))?
            .to_string();
        let keep = request["keep"]
            .as_array()
            .ok_or_else(|| value("Ungültiger SSH-Zugang."))?;
        address(request)?;
        let all = self.accesses()?;
        for stored in &all {
            if stored["owner"] == owner && !keep.contains(&stored["id"]) {
                self.access_remove(&owner, stored["id"].as_str().unwrap_or_default())?;
            }
        }
        if all.len() >= 200 {
            return Err(value("Maximal 200 SSH-Zugänge."));
        }
        // The caller resolved and checked the address; the key is read from exactly that one.
        let host = scan(
            &checked(&request["address"])?,
            request["port"].as_u64().unwrap_or_default(),
        )?;
        let identity = format!("{KIND}{}", &Uuid::new_v4().simple().to_string()[..24]);
        let (public_key, secret) = match &request["like"] {
            Value::Null => {
                let (public_key, private) = keypair(&SystemRandom::new())?;
                (
                    json!(format!("{public_key} lumen-{identity}")),
                    json!(self.cipher()?.encrypt(private.as_bytes())),
                )
            }
            // The same key as another access of this owner; it stays inside the registry.
            like => {
                let shared = self.access(&owner, like.as_str().unwrap_or_default())?;
                (shared["public_key"].clone(), shared["secret"].clone())
            }
        };
        let stored = json!({"id":identity,"owner":owner,"hostname":request["hostname"],"port":request["port"],
            "user":request["user"],"fingerprint":fingerprint(&host),"host_key":host,
            "public_key":public_key,"secret":secret});
        self.save(&stored)?;
        Ok(public(&stored))
    }

    /// What an access is, for its owner: where it goes, the pinned fingerprint, the public key.
    pub(crate) fn access_read(&self, owner: &str, identity: &str) -> Outcome<Value> {
        self.access(owner, identity).map(|stored| public(&stored))
    }

    pub(crate) fn access_remove(&self, owner: &str, identity: &str) -> Outcome<()> {
        self.access(owner, identity)?;
        std::fs::remove_file(self.directory()?.join(format!("{identity}.json")))?;
        self.forget(identity);
        Ok(())
    }

    /// Run one command line on the system. It is the remote account's shell that reads the line;
    /// nothing is interpreted here. A changed host key, a refused key or a slow system ends the
    /// call with `failure`. A reading command is cut off once its output passes the bound. A
    /// changing one (`whole`) is never ended for its output: stopping it halfway would be worse
    /// than a long answer, so only its beginning and its end are kept. With `input` the command reads
    /// that text on its input, byte for byte.
    pub(crate) fn access_run(
        &self,
        owner: &str,
        identity: &str,
        request: &Value,
    ) -> Outcome<Value> {
        let stored = self.access(owner, identity)?;
        let address = checked(&request["address"])?;
        let command = request["command"].as_str().unwrap_or_default();
        let whole = request["whole"] == true;
        let input = request["input"].as_str().unwrap_or_default().to_owned();
        let seconds = request["seconds"]
            .as_u64()
            .filter(|seconds| (1..=SECONDS).contains(seconds))
            .ok_or_else(|| value("Ungültiges Zeitlimit."))?;
        // Nothing that SSH itself could read as one of its options.
        if command.is_empty()
            || command.starts_with('-')
            || command.len() > 1000
            || command.chars().any(char::is_control)
        {
            return Err(value("Ungültiger Befehl."));
        }
        let (reader, writer) = std::io::pipe()?;
        // The connection goes to the address the caller just resolved and checked; the pinned
        // host key stays bound to the access by its alias.
        let mut child = Command::new("ssh")
            .arg(format!("-oHostName={address}"))
            .args(arguments(&self.target(&stored)?))
            .arg(command)
            .env_clear()
            .envs([
                ("PATH", "/bin:/usr/bin"),
                ("HOME", "/nonexistent"),
                ("LC_ALL", "C"),
            ])
            .stdin(if input.is_empty() {
                Stdio::null()
            } else {
                Stdio::piped()
            })
            .stdout(writer.try_clone()?)
            .stderr(writer)
            .spawn()?;
        if let Some(mut stdin) = child.stdin.take() {
            // A command that ends without reading all of it breaks the pipe: its exit status says how it ended.
            std::thread::spawn(move || stdin.write_all(input.as_bytes()));
        }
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
        let deadline = Instant::now() + Duration::from_secs(seconds);
        let (mut output, mut truncated, mut slow) = (Vec::new(), false, false);
        while !(truncated && !whole) && !slow {
            match received.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
                Ok(part) => {
                    output.extend(part);
                    if output.len() > OUTPUT {
                        truncated = true;
                        if whole {
                            // Keep the beginning and the newest end; the middle is dropped.
                            output.drain(HEAD..output.len() - (OUTPUT - HEAD));
                        }
                    }
                }
                Err(mpsc::RecvTimeoutError::Timeout) => slow = true,
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        }
        // The pipe closed: the command ended. Anything else is cut off here.
        let status = if truncated && !whole || slow {
            None
        } else {
            loop {
                match child.try_wait()? {
                    Some(status) => break status.code(),
                    None if Instant::now() > deadline => {
                        slow = true;
                        break None;
                    }
                    None => std::thread::sleep(Duration::from_millis(20)),
                }
            }
        };
        if !matches!(child.try_wait(), Ok(Some(_))) {
            let _ = child.kill();
            let _ = child.wait();
        }
        output.truncate(OUTPUT);
        let text: String = String::from_utf8_lossy(&output)
            .chars()
            .filter(|c| !c.is_control() || matches!(c, '\n' | '\t'))
            .collect();
        if slow {
            return Ok(json!({"failure":"slow","output":text,"truncated":truncated}));
        }
        if status == Some(255) {
            // SSH itself failed: nothing ran. The reason is a word; the caller owns the texts.
            let failure = if text.contains("Host key verification failed")
                || text.contains("REMOTE HOST IDENTIFICATION HAS CHANGED")
            {
                "host_key"
            } else if text.contains("Permission denied") {
                "denied"
            } else {
                "unreachable"
            };
            return Ok(json!({"failure":failure,"output":""}));
        }
        Ok(json!({"exit_code":status,"output":text,"truncated":truncated}))
    }
}
