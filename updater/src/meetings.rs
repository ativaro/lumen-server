//! The meeting service of the installation: `lumen-meet` in compose.yaml (LiveKit), in the profile `meet`. Only the
//! update service starts it, outside every switch of a version, so that a taken port, a missing image or a service
//! that does not answer never stops an update or Lumen itself. It takes free ports and keeps them, follows the address
//! of Lumen and notes in `updater-api/meetings.json` what runs; only with that note does Lumen offer meetings.

use crate::{
    model::replace,
    runtime::{Runtime, root_metadata},
};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    fs,
    net::{IpAddr, Ipv4Addr},
    time::Duration,
};
use tokio::time::Instant;

const SERVICE: &str = "lumen-meet";
const NOTE: &str = "updater-api/meetings.json";
/// Written by the API when it starts; the service reads the same file.
const KEY: &str = "keys/meetings/key";
/// After a start that failed: the next one is not tried every minute.
const RETRY: Duration = Duration::from_secs(900);
/// The longest the download of its image may take.
const PULL: Duration = Duration::from_secs(600);

/// What the service was last brought in line with, so that a quiet minute costs one `docker ps`.
#[derive(Default)]
pub struct Meetings {
    applied: Option<(String, bool)>,
    failed: Option<Instant>,
}

/// The ports to try, TCP and UDP: what ran before, then LiveKit's usual two and the pairs ten apart.
fn candidates(before: Option<(u16, u16)>) -> Vec<(u16, u16)> {
    let mut ports: Vec<(u16, u16)> = before.into_iter().collect();
    for pair in (0..10).map(|step| (7881 + 10 * step, 7882 + 10 * step)) {
        if Some(pair) != before {
            ports.push(pair);
        }
    }
    ports
}

/// The IPv4 address under which the devices reach Lumen: the number in its web address, or what its name stands for.
/// Of several the one in use stays; without an answer for the name too.
async fn address(origin: &str, last: Option<Ipv4Addr>) -> Option<Ipv4Addr> {
    let authority = origin.split_once("://")?.1.trim_end_matches('/');
    let host = authority
        .rsplit_once(':')
        .map_or(authority, |(host, _)| host);
    if let Ok(number) = host.parse() {
        return Some(number);
    }
    if host == "localhost" {
        return Some(Ipv4Addr::LOCALHOST);
    }
    let found = tokio::net::lookup_host((host, 0)).await;
    let mut found: Vec<Ipv4Addr> = found
        .into_iter()
        .flatten()
        .filter_map(|at| match at.ip() {
            IpAddr::V4(v4) => Some(v4),
            _ => None,
        })
        .collect();
    found.sort();
    last.filter(|last| found.is_empty() || found.contains(last))
        .or(found.first().copied())
}

impl Runtime {
    /// Brings the meeting service in line with the installed version, the operator's settings and Lumen's address.
    /// Called once a minute while no other operation of this service runs.
    pub async fn meetings(&self) -> Result<()> {
        // A version without the service, as after going back to an older one: no note, no meetings.
        let Some(settings) = self.meeting_settings() else {
            return self.forget_meetings();
        };
        let waiting = self
            .meetings
            .lock()
            .unwrap()
            .failed
            .is_some_and(|at| at.elapsed() < RETRY);
        if waiting || self.state.lock().unwrap().recovery.is_some() {
            return Ok(());
        }
        let metadata = root_metadata(&self.root)?;
        let note: Value = fs::read(self.root.join(NOTE))
            .ok()
            .and_then(|data| serde_json::from_slice(&data).ok())
            .unwrap_or_default();
        let last = note["address"].as_str().and_then(|at| at.parse().ok());
        let address = address(metadata["origin"].as_str().unwrap_or_default(), last).await;
        let mut wanted = format!("{address:?}\n{settings}");
        for file in [".env", "compose.override.yaml", "images.env"] {
            wanted += &fs::read_to_string(self.root.join(file)).unwrap_or_default();
        }
        let project = format!(
            "label=com.docker.compose.project={}",
            metadata["name"]
                .as_str()
                .context("Installationsname fehlt.")?
        );
        let service = format!("label=com.docker.compose.service={SERVICE}");
        let running = !self
            .docker(&[
                "ps",
                "-q",
                "--filter",
                &project,
                "--filter",
                &service,
                "--filter",
                "status=running",
            ])
            .await?
            .trim()
            .is_empty();
        if self.meetings.lock().unwrap().applied == Some((wanted.clone(), running)) {
            return Ok(());
        }
        let outcome = self.apply_meetings(address, &note).await;
        let mut meetings = self.meetings.lock().unwrap();
        match outcome {
            // `None`: Lumen is not up yet, look again in a minute.
            Ok(on) => {
                meetings.applied = on.map(|on| (wanted, on));
                meetings.failed = None;
                Ok(())
            }
            Err(error) => {
                meetings.failed = Some(Instant::now());
                Err(error)
            }
        }
    }

    /// The installed compose.yaml, if it has the meeting service.
    fn meeting_settings(&self) -> Option<String> {
        let settings = fs::read_to_string(self.root.join("compose.yaml")).ok()?;
        settings
            .contains(&format!("\n  {SERVICE}:\n"))
            .then_some(settings)
    }

    /// A recovery moves the key folder away and a running service would keep the old one mounted. It goes before
    /// anything moves; the next quiet minute starts a new one with the key that then counts.
    pub(crate) async fn stop_meeting_service(&self) -> Result<()> {
        if self.meeting_settings().is_some() {
            self.meet(&["rm", "--stop", "--force", SERVICE]).await?;
        }
        Ok(())
    }

    fn forget_meetings(&self) -> Result<()> {
        match fs::remove_file(self.root.join(NOTE)) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.into()),
            _ => Ok(()),
        }
    }

    async fn meet(&self, args: &[&str]) -> Result<String> {
        self.compose(&[&["--profile", "meet"], args].concat()).await
    }

    /// Whether the service runs afterwards; `None` if Lumen is not up, so nothing was decided.
    async fn apply_meetings(
        &self,
        address: Option<Ipv4Addr>,
        note: &Value,
    ) -> Result<Option<bool>> {
        let config: Value =
            serde_json::from_str(&self.meet(&["config", "--format", "json"]).await?)?;
        // The operator's own meeting server: theirs counts, ours goes.
        let own = ["URL", "API", "KEY", "SECRET"].iter().any(|name| {
            config["services"]["api"]["environment"][format!("LUMEN_LIVEKIT_{name}")]
                .as_str()
                .is_some_and(|value| !value.is_empty())
        });
        if own {
            self.forget_meetings()?;
            self.meet(&["rm", "--stop", "--force", SERVICE]).await?;
            return Ok(Some(false));
        }
        if self
            .compose(&["ps", "--status", "running", "-q", "api"])
            .await?
            .trim()
            .is_empty()
            || !self.root.join(KEY).is_file()
        {
            return Ok(None);
        }
        let Some(address) = address else {
            self.forget_meetings()?;
            bail!("Die Adresse von Lumen ließ sich für die Besprechungen nicht auflösen.");
        };
        // Published on this machine only (behind a proxy of the operator's own) under an address for others: devices
        // could never reach the two ports, so there are no meetings.
        let local = |port: &Value| {
            let ip = port["host_ip"]
                .as_str()
                .and_then(|ip| ip.parse::<IpAddr>().ok());
            ip.is_some_and(|ip| ip.is_loopback())
        };
        let ports = config["services"][SERVICE]["ports"].as_array();
        if !address.is_loopback() && ports.is_some_and(|ports| ports.iter().all(local)) {
            self.forget_meetings()?;
            self.meet(&["rm", "--stop", "--force", SERVICE]).await?;
            return Ok(Some(false));
        }
        // Outside the host lock: a slow download must not keep `./lumen` waiting. A hanging one must not keep this
        // service busy, so it ends after a while (the command is stopped with it).
        // It comes from the registry of the other images, by the digest in compose.yaml.
        let registry = ("LUMEN_MEET_REGISTRY", self.config.registry.as_str());
        let set = [registry];
        let pull = ["--profile", "meet", "pull", "--policy", "missing", SERVICE];
        let pull = self.compose_with(&set, &pull);
        tokio::time::timeout(PULL, pull)
            .await
            .context("Der Download des Besprechungsdienstes dauert zu lange.")??;
        let _host = self.host_lock()?;
        ensure!(
            !self.root.join("updater-api/maintenance").exists(),
            "Ein Update ist offen; die Besprechungen warten."
        );
        let port = |name: &str| {
            note[name]
                .as_u64()
                .and_then(|port| u16::try_from(port).ok())
        };
        let address = address.to_string();
        for (tcp, udp) in candidates(port("tcp").zip(port("udp"))) {
            let (first, second) = (tcp.to_string(), udp.to_string());
            let set = [
                registry,
                ("LUMEN_MEET_TCP", first.as_str()),
                ("LUMEN_MEET_UDP", second.as_str()),
                ("LUMEN_MEET_ADDRESS", address.as_str()),
            ];
            let up = [
                "--profile",
                "meet",
                "up",
                "-d",
                "--no-deps",
                "--pull",
                "never",
                SERVICE,
            ];
            // A port that another program holds fails here; the next pair is tried.
            if self.compose_with(&set, &up).await.is_err() {
                continue;
            }
            if !self.meeting_service_answers().await {
                self.forget_meetings()?;
                self.meet(&["rm", "--stop", "--force", SERVICE]).await?;
                bail!("Der Besprechungsdienst antwortet nicht.");
            }
            let note = json!({"tcp": tcp, "udp": udp, "address": address});
            replace(&self.root.join(NOTE), &serde_json::to_vec(&note)?, 0o644)?;
            return Ok(Some(true));
        }
        self.forget_meetings()?;
        bail!(
            "Für den Besprechungsdienst ist kein freier Port zu finden, oder er lässt sich nicht starten."
        )
    }

    async fn meeting_service_answers(&self) -> bool {
        for _ in 0..10 {
            tokio::time::sleep(self.tick).await;
            let answer = self.compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "probe",
                "http://lumen-meet:7880/",
                "--status",
                "200",
            ]);
            if answer.await.is_ok() {
                return true;
            }
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::Config;
    use std::os::unix::fs::PermissionsExt;

    /// An installation with this version's compose.yaml, and a `docker` that answers from files beside it.
    fn installation(name: &str) -> Runtime {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-meetings-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for folder in ["updater", "updater-api", "keys/meetings", "bin"] {
            fs::create_dir_all(root.join(folder)).unwrap();
        }
        let write = |file: &str, content: &str| fs::write(root.join(file), content).unwrap();
        write("updater-api/operation.lock", "");
        write("keys/meetings/key", "lumen: synthetic\n");
        write(".lumen-install.json", &json!({"format":1,"host_dir":root,"name":"synthetic","origin":"https://192.0.2.7:8443"}).to_string());
        write(
            "compose.yaml",
            include_str!("../../deploy/container/compose.yaml"),
        );
        write(
            "config.json",
            &json!({"services":{"api":{"environment":{"LUMEN_LIVEKIT_URL":""}}}}).to_string(),
        );
        let config = Config {
            channel: "https://example.test/release.json".into(),
            registry: "example.test/lumen".into(),
            username: None,
            token: None,
            public_key: String::new(),
        };
        write(
            "updater/config.json",
            &serde_json::to_string(&config).unwrap(),
        );
        let docker = r#"#!/bin/sh
echo "$LUMEN_MEET_REGISTRY $LUMEN_MEET_TCP $LUMEN_MEET_UDP $LUMEN_MEET_ADDRESS $*" >> ROOT/calls
case "$*" in
 *" config --format json") cat ROOT/config.json;;
 "ps -q"*) [ ! -e ROOT/running ] || echo abc;;
 *" ps --status running -q api") [ -e ROOT/api-down ] || echo def;;
 *" pull "*) [ ! -e ROOT/no-image ];;
 *" up -d "*) [ "$LUMEN_MEET_TCP" != "$(cat ROOT/taken 2>/dev/null)" ] && touch ROOT/running;;
 *" exec "*) [ ! -e ROOT/dead ];;
 *" rm --stop --force "*) rm -f ROOT/running;;
esac
"#;
        let program = root.join("bin/docker");
        fs::write(&program, docker.replace("ROOT", root.to_str().unwrap())).unwrap();
        fs::set_permissions(&program, fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.tick = Duration::from_millis(1);
        runtime
    }

    fn read(runtime: &Runtime, file: &str) -> String {
        fs::read_to_string(runtime.root.join(file)).unwrap_or_default()
    }

    fn note(runtime: &Runtime) -> Value {
        serde_json::from_str(&read(runtime, NOTE)).unwrap_or_default()
    }

    #[tokio::test]
    async fn the_service_starts_on_free_ports_keeps_them_and_a_quiet_minute_only_looks() {
        let runtime = installation("start");
        fs::write(runtime.root.join("taken"), "7881").unwrap();
        runtime.meetings().await.unwrap();
        assert_eq!(
            note(&runtime),
            json!({"tcp":7891,"udp":7892,"address":"192.0.2.7"})
        );
        let calls = read(&runtime, "calls");
        assert!(calls.contains("7891 7892 192.0.2.7 compose "), "{calls}");
        // Loaded and started from the registry of the installation, never from another one.
        for call in [" pull ", " up -d "] {
            assert!(
                calls
                    .lines()
                    .filter(|line| line.contains(call))
                    .all(|line| line.starts_with("example.test/lumen ")),
                "{calls}"
            );
        }
        assert!(calls.contains(" --profile meet up -d --no-deps --pull never lumen-meet"));
        assert_eq!(
            fs::metadata(runtime.root.join(NOTE))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o644
        );
        fs::write(runtime.root.join("calls"), "").unwrap();
        runtime.meetings().await.unwrap();
        assert_eq!(
            read(&runtime, "calls").lines().count(),
            1,
            "{}",
            read(&runtime, "calls")
        );
        // After a change of the version the ports in use are tried first, though 7881 is free again.
        fs::remove_file(runtime.root.join("taken")).unwrap();
        fs::write(runtime.root.join(".env"), "A=1\n").unwrap();
        runtime.meetings().await.unwrap();
        assert_eq!(note(&runtime)["tcp"], 7891);
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn an_own_server_an_older_version_and_a_stopped_lumen_leave_the_bundled_service_off() {
        let runtime = installation("off");
        fs::write(runtime.root.join("api-down"), "").unwrap();
        runtime.meetings().await.unwrap();
        assert!(!read(&runtime, "calls").contains(" up "));
        fs::remove_file(runtime.root.join("api-down")).unwrap();
        runtime.meetings().await.unwrap();
        assert_eq!(note(&runtime)["tcp"], 7881);
        // The operator's own values: theirs count, the bundled service and its note go.
        fs::write(
            runtime.root.join("config.json"),
            json!({"services":{"api":{"environment":{"LUMEN_LIVEKIT_URL":"wss://meet.example"}}}})
                .to_string(),
        )
        .unwrap();
        fs::write(
            runtime.root.join(".env"),
            "LUMEN_LIVEKIT_URL=wss://meet.example\n",
        )
        .unwrap();
        fs::write(runtime.root.join("calls"), "").unwrap();
        runtime.meetings().await.unwrap();
        assert!(!runtime.root.join(NOTE).exists() && !runtime.root.join("running").exists());
        assert!(!read(&runtime, "calls").contains(" up "));
        // Back on the version before: no note, and nothing is asked of Docker.
        fs::write(runtime.root.join(NOTE), "{}").unwrap();
        fs::write(runtime.root.join("compose.yaml"), "services:\n  api:\n").unwrap();
        fs::write(runtime.root.join("calls"), "").unwrap();
        runtime.meetings().await.unwrap();
        assert!(!runtime.root.join(NOTE).exists() && read(&runtime, "calls").is_empty());
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    /// Behind a proxy of the operator's own, Lumen is published on this machine only: ports there reach no device.
    #[tokio::test]
    async fn ports_that_only_this_machine_sees_under_a_public_address_start_nothing() {
        let runtime = installation("local");
        let bound = |ip: &str| {
            let port = json!({"host_ip": ip, "target": 7881});
            json!({"services":{"api":{},"lumen-meet":{"ports":[port.clone(), port]}}}).to_string()
        };
        fs::write(runtime.root.join("config.json"), bound("127.0.0.1")).unwrap();
        runtime.meetings().await.unwrap();
        assert!(!runtime.root.join(NOTE).exists() && !read(&runtime, "calls").contains(" up "));
        // Published for others, as with an override of the operator's: meetings come.
        fs::write(runtime.root.join("config.json"), bound("0.0.0.0")).unwrap();
        fs::write(runtime.root.join("compose.override.yaml"), "services:\n").unwrap();
        runtime.meetings().await.unwrap();
        assert_eq!(note(&runtime)["tcp"], 7881);
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_missing_image_or_a_dead_service_means_no_meetings_and_no_attempt_every_minute() {
        for broken in ["no-image", "dead"] {
            let runtime = installation(broken);
            fs::write(runtime.root.join(broken), "").unwrap();
            assert!(runtime.meetings().await.is_err(), "{broken}");
            assert!(!runtime.root.join(NOTE).exists() && !runtime.root.join("running").exists());
            fs::write(runtime.root.join("calls"), "").unwrap();
            runtime.meetings().await.unwrap();
            assert!(read(&runtime, "calls").is_empty());
            fs::remove_dir_all(&runtime.root).unwrap();
        }
    }

    #[tokio::test]
    async fn the_address_is_the_number_or_the_one_the_name_stands_for() {
        let used = Ipv4Addr::new(192, 0, 2, 9);
        assert_eq!(
            address("https://192.0.2.7:8443", None).await,
            Some(Ipv4Addr::new(192, 0, 2, 7))
        );
        assert_eq!(
            address("http://localhost:18080/", None).await,
            Some(Ipv4Addr::LOCALHOST)
        );
        // A name nobody can resolve: the address in use stays, without one there is none.
        assert_eq!(
            address("https://lumen.invalid", Some(used)).await,
            Some(used)
        );
        assert_eq!(address("https://lumen.invalid", None).await, None);
    }
}
