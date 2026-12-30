//! The update service replaces itself. A release names its new image under `images.updater`. Once the app runs the new
//! version, the service starts the new image beside itself and lets go of its lock only after the new one says it is
//! ready. The new one removes the old container, takes its name and writes the two programs of the package at the
//! host, which it carries in its own image. No new trust: the same signed release already decides the whole
//! compose.yaml that this service runs with access to Docker.

use crate::{
    model::{Release, atomic, digest_of as digest, replace},
    runtime::{Runtime, minutes, root_metadata, within},
};
use anyhow::{Context, Result, bail, ensure};
use std::{
    fs,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::Path,
    sync::Mutex,
    time::Duration,
};

/// The role of the update service in a release.
const ROLE: &str = "updater";
/// The programs of the package at the host, as this version has them.
const SCRIPTS: [(&str, &str); 2] = [
    ("lumen", include_str!("../../deploy/container/lumen")),
    ("updates", include_str!("../../deploy/container/updates")),
];
const DOCKER_SOCKET: &str = "/var/run/docker.sock:/var/run/docker.sock";

const RENEWING: &str = "Das Update ist installiert. Der Update-Dienst wird erneuert.";
const RENEWED: &str = "Das Update ist installiert und Lumen ist bereit.";
const SERVICE_KEPT: &str = "Das Update ist installiert und Lumen ist bereit. Der Update-Dienst ließ sich nicht erneuern und läuft in der bisherigen Version weiter.";
const SCRIPTS_KEPT: &str = "Das Update ist installiert und Lumen ist bereit. Die Programme lumen und updates am Server ließen sich nicht erneuern.";

/// This service's own container, as Docker knows it.
#[derive(Clone)]
pub struct Itself {
    pub id: String,
    pub name: String,
    pub image: String,
    /// The package folder at the host whose programs this service keeps up to date.
    pub package: Option<String>,
}

/// How the update service runs. The one place: `./lumen updates start` and the renewal both ask the image that is going
/// to run (`spawn`), so a version brings what it needs itself.
fn run_arguments(root: &str, name: &str, image: &str, package: Option<&str>) -> Vec<String> {
    let data = format!("{root}:{root}");
    let socket = format!("{root}/updater-api:/run/lumen-updater");
    let mut arguments = vec![
        "run",
        "-d",
        "--name",
        name,
        "--restart",
        "unless-stopped",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "CHOWN",
        "--cap-add",
        "DAC_OVERRIDE",
        "--cap-add",
        "FOWNER",
        "--security-opt",
        "no-new-privileges",
        "--log-opt",
        "max-size=10m",
        "--log-opt",
        "max-file=3",
        "--tmpfs",
        "/tmp:mode=1777",
        "-v",
        DOCKER_SOCKET,
        "-v",
        &data,
        "-v",
        &socket,
        image,
        "serve",
        root,
    ];
    if let Some(package) = package {
        arguments.extend(["--package", package]);
    }
    arguments.into_iter().map(str::to_owned).collect()
}

/// Starts the update service of this image; prints the id of its container.
pub async fn spawn(root: &str, name: &str, image: &str, package: Option<&str>) -> Result<()> {
    let arguments = run_arguments(root, name, image, package);
    let mut command = tokio::process::Command::new("docker");
    command
        .args(&arguments)
        .env("DOCKER_HOST", "unix:///var/run/docker.sock")
        .kill_on_drop(true);
    let limit = Duration::from_secs(60) * minutes("docker", &["run"]);
    let status = within(limit, command.status()).await?;
    ensure!(
        status.success(),
        "Der Update-Dienst ließ sich nicht starten."
    );
    Ok(())
}

/// Writes this version's programs into the package folder and notes the image they belong to. Runs in a short-lived
/// container that sees nothing but that folder.
pub fn host_files(folder: &Path, image: &str) -> Result<()> {
    ensure!(
        SCRIPTS.iter().all(|(name, _)| folder.join(name).is_file()),
        "Dieser Ordner ist kein Lumen-Paket."
    );
    let image = format!("{image}\n");
    for (name, content) in SCRIPTS
        .into_iter()
        .chain([("updater.image", image.as_str())])
    {
        let target = folder.join(name);
        let mode = fs::metadata(&target).map_or(0o644, |m| m.permissions().mode() & 0o777);
        replace(&target, content.as_bytes(), mode)?;
    }
    Ok(())
}

/// Held by the one update service of the installation for as long as it runs; waits for it.
pub(crate) fn process_lock(root: &Path) -> Result<fs::File> {
    let file = process_file(root)?;
    file.lock()?;
    Ok(file)
}

pub(crate) fn process_file(root: &Path) -> Result<fs::File> {
    let file = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .mode(0o600)
        .open(root.join("updater/process.lock"))?;
    Ok(file)
}

/// Everything `serve` does before it answers anyone: say that it is ready, wait for the lock and, holding it, be the
/// only update service of the installation under its one name. After a power cut the old and the new one both start;
/// whoever gets the lock is the service.
pub async fn take_over(root: &Path, package: Option<String>) -> Result<Runtime> {
    let before = Runtime::open(root.to_path_buf())?;
    let me = before.own_container(package).await?;
    before.verify_installation().await?;
    let name = before.service()?;
    let successor = format!("{name}-next");
    if me.name == successor {
        // The old one still runs: prove that this one can do its work before taking over.
        before.compose(&["config", "--quiet"]).await?;
        before.command("restic", &["version"]).await?;
        atomic(&before.home.join("ready"), me.id.as_bytes())?;
    }
    let lock = process_lock(root)?;
    // Read again: the one before may have written until now.
    let mut runtime = Runtime::open(root.to_path_buf())?;
    runtime.programs = before.programs;
    for other in [&name, &successor] {
        if *other != me.name {
            // Usually there is none.
            let _ = runtime.docker(&["rm", "-f", other]).await;
        }
    }
    if me.name != name {
        runtime.docker(&["rename", &me.id, &name]).await?;
    }
    runtime.process = Mutex::new(Some(lock));
    runtime.itself = Some(Itself { name, ..me });
    Ok(runtime)
}

impl Runtime {
    async fn own_container(&self, package: Option<String>) -> Result<Itself> {
        // Docker names a container's host after its id.
        let host = fs::read_to_string("/etc/hostname")?;
        let format = "{{.Id}} {{.Name}} {{.Config.Image}}";
        let found = self
            .docker(&["inspect", "--format", format, host.trim()])
            .await
            .context("Der Update-Dienst findet seinen eigenen Container nicht.")?;
        match found.split_whitespace().collect::<Vec<_>>()[..] {
            [id, name, image] => Ok(Itself {
                id: id.into(),
                name: name.trim_start_matches('/').into(),
                image: image.into(),
                package,
            }),
            _ => bail!("Der Update-Dienst findet seinen eigenen Container nicht."),
        }
    }

    fn service(&self) -> Result<String> {
        let metadata = root_metadata(&self.root)?;
        Ok(format!("{}-updater", metadata["name"].as_str().unwrap()))
    }

    /// The image a release brings for the update service, if it is not the one that runs.
    pub fn renewal_for(&self, release: &Release) -> Option<String> {
        let own = digest(&self.itself.as_ref()?.image);
        release
            .images
            .get(ROLE)
            .filter(|image| digest(image) != own)
            .cloned()
    }

    /// Carries out the renewal that is still open, if there is one. The app already runs the new version: what happens
    /// here only decides which update service runs, and it ends with a clear message either way.
    pub async fn renew(&self) -> Result<()> {
        let Some(image) = self.state.lock().unwrap().renewal.clone() else {
            return Ok(());
        };
        if self.cluster.is_some() {
            return self.cluster_renew(image).await;
        }
        let Some(me) = self.itself.clone() else {
            return Ok(());
        };
        if digest(&image) == digest(&me.image) {
            return match self.write_host_files(&me).await {
                Ok(()) => self.end_renewal(RENEWED),
                Err(error) => {
                    self.diagnose("renewal_error", &error)?;
                    self.end_renewal(SCRIPTS_KEPT)
                }
            };
        }
        self.phase("renewing", RENEWING)?;
        let successor = format!("{}-next", self.service()?);
        let released = match self.start_successor(&me, &image, &successor).await {
            Ok(()) => {
                // It is ready: let go of the lock. It removes this container, so this process ends in this wait.
                drop(self.process.lock().unwrap().take());
                tokio::time::sleep(self.tick * 120).await;
                self.diagnose(
                    "renewal_error",
                    &anyhow::anyhow!("Der neue Update-Dienst hat nicht übernommen."),
                )?;
                true
            }
            Err(error) => {
                self.diagnose("renewal_error", &error)?;
                false
            }
        };
        let _ = self.docker(&["rm", "-f", &successor]).await;
        if released {
            *self.process.lock().unwrap() = Some(process_lock(&self.root)?);
        }
        self.end_renewal(SERVICE_KEPT)?;
        if released {
            // The new one may have taken the socket: start afresh, as Docker's restart rule does.
            self.restart.notify_one();
        }
        Ok(())
    }

    /// Starts the new service beside this one and waits until it says that it is ready.
    async fn start_successor(&self, me: &Itself, image: &str, successor: &str) -> Result<()> {
        let ready = self.home.join("ready");
        let _ = fs::remove_file(&ready);
        let _ = self.docker(&["rm", "-f", successor]).await;
        let root = self.root.to_str().unwrap();
        let mut spawn = vec![
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "DAC_OVERRIDE",
            "--security-opt",
            "no-new-privileges",
            "-v",
            DOCKER_SOCKET,
            image,
            "spawn",
            root,
            successor,
            image,
        ];
        if let Some(package) = &me.package {
            spawn.extend(["--package", package]);
        }
        let id = self.docker(&spawn).await?;
        for _ in 0..90 {
            if fs::read_to_string(&ready).is_ok_and(|said| said == id.trim()) {
                return Ok(());
            }
            let format = "{{.State.Status}} {{.RestartCount}}";
            let state = self
                .docker(&["inspect", "--format", format, successor])
                .await?;
            ensure!(
                state.trim() == "running 0",
                "Der neue Update-Dienst ist nicht gestartet."
            );
            tokio::time::sleep(self.tick).await;
        }
        bail!("Der neue Update-Dienst wurde nicht rechtzeitig bereit.")
    }

    async fn write_host_files(&self, me: &Itself) -> Result<()> {
        let Some(package) = &me.package else {
            return Ok(());
        };
        // `--mount`, unlike `-v`, never creates a folder that is not there.
        let mount = format!("type=bind,source={package},target=/package");
        self.docker(&[
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "CHOWN",
            "--cap-add",
            "DAC_OVERRIDE",
            "--cap-add",
            "FOWNER",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            &mount,
            &me.image,
            "host-files",
            "/package",
            &me.image,
        ])
        .await?;
        Ok(())
    }

    fn end_renewal(&self, message: &str) -> Result<()> {
        self.change(|s| {
            s.renewal = None;
            s.phase = "complete".into();
            s.message = message.into();
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::Config;
    use std::path::PathBuf;

    const OLD: &str = "example.test/lumen/server-updater@sha256:1111111111111111111111111111111111111111111111111111111111111111";
    const NEW: &str = "example.test/lumen/server-updater@sha256:2222222222222222222222222222222222222222222222222222222222222222";

    /// The old service of an installation with a stand-in `docker`, which writes down what it was asked.
    fn old_service(name: &str, docker: &str) -> (Runtime, PathBuf) {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-renewal-{name}-{}", std::process::id()));
        for folder in ["updater", "bin"] {
            fs::create_dir_all(root.join(folder)).unwrap();
        }
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::json!({"format":1,"host_dir":root,"name":"synthetic"}).to_string(),
        )
        .unwrap();
        let config = Config {
            channel: "https://example.test/release.json".into(),
            registry: "example.test/lumen".into(),
            username: None,
            token: None,
            public_key: String::new(),
        };
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&config).unwrap(),
        )
        .unwrap();
        let script = format!("#!/bin/sh\nprintf '%s\\n' \"$*\" >> ROOT/calls\n{docker}\n")
            .replace("ROOT", root.to_str().unwrap());
        fs::write(root.join("bin/docker"), script).unwrap();
        fs::set_permissions(root.join("bin/docker"), fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.tick = std::time::Duration::from_millis(2);
        runtime.itself = Some(Itself {
            id: "old".into(),
            name: "synthetic-updater".into(),
            image: OLD.into(),
            package: Some("/srv/lumen".into()),
        });
        runtime.process = Mutex::new(Some(process_lock(&root).unwrap()));
        runtime.change(|s| s.renewal = Some(NEW.into())).unwrap();
        (runtime, root)
    }

    fn lock_is_held(root: &Path) -> bool {
        fs::File::open(root.join("updater/process.lock"))
            .unwrap()
            .try_lock()
            .is_err()
    }

    fn ended(runtime: &Runtime, message: &str) {
        let state = runtime.state.lock().unwrap();
        assert!(state.renewal.is_none());
        assert_eq!(
            (state.phase.as_str(), state.message.as_str()),
            ("complete", message)
        );
    }

    #[tokio::test]
    async fn a_successor_that_does_not_start_leaves_the_old_service_in_charge() {
        let (runtime, root) = old_service(
            "dead",
            r#"case "$*" in *" spawn "*) echo new;; inspect*) echo "restarting 3";; esac"#,
        );
        runtime.renew().await.unwrap();
        ended(&runtime, SERVICE_KEPT);
        assert!(
            lock_is_held(&root),
            "the old service never let go of its lock"
        );
        let calls = fs::read_to_string(root.join("calls")).unwrap();
        let spawn = format!(
            "{NEW} spawn {} synthetic-updater-next {NEW} --package /srv/lumen\n",
            root.display()
        );
        assert!(calls.contains(&spawn), "{calls}");
        assert!(calls.trim_end().ends_with("rm -f synthetic-updater-next"));
        fs::remove_dir_all(root).unwrap();
    }

    /// Ready, so the lock is free for it. Here it never takes over (nothing removes the old one): the old service takes
    /// the lock back, removes it and starts afresh.
    #[tokio::test]
    async fn the_lock_goes_only_to_a_successor_that_is_ready() {
        let (runtime, root) = old_service(
            "ready",
            r#"case "$*" in *" spawn "*) printf new > ROOT/updater/ready; echo new;; esac"#,
        );
        let lock = fs::File::open(root.join("updater/process.lock")).unwrap();
        let successor = std::thread::spawn(move || lock.lock().is_ok());
        runtime.renew().await.unwrap();
        assert!(successor.join().unwrap(), "the successor got the lock");
        ended(&runtime, SERVICE_KEPT);
        assert!(lock_is_held(&root));
        tokio::time::timeout(
            std::time::Duration::from_secs(1),
            runtime.restart.notified(),
        )
        .await
        .expect("the old service starts afresh");
        fs::remove_dir_all(root).unwrap();
    }

    /// Inside an LXC a container's /proc/meminfo shows the whole host, so only Docker is asked.
    #[tokio::test]
    async fn compose_sizes_the_worker_by_what_docker_reports() {
        let (rt, root) = old_service(
            "worker-machine",
            r#"
case " $* " in
 *" info --format {{.MemTotal}} "*) cat ROOT/memory;;
 *" compose "*) echo "$LUMEN_WORKER_DEFAULT";;
esac"#,
        );
        fs::write(root.join("memory"), (200_u64 << 30).to_string()).unwrap();
        assert_eq!(rt.compose(&["config"]).await.unwrap(), "100g\n");
        // No answer for a moment: the next `up` must not shrink the worker.
        fs::remove_file(root.join("memory")).unwrap();
        assert_eq!(rt.compose(&["up"]).await.unwrap(), "100g\n");
        // What creates or compares no container, such as the look every few seconds, asks nothing.
        let asked = || {
            fs::read_to_string(root.join("calls"))
                .unwrap()
                .matches("info ")
                .count()
        };
        let before = asked();
        rt.compose(&["ps", "-q", "web"]).await.unwrap();
        assert_eq!(asked(), before);
        fs::remove_dir_all(&root).unwrap();
    }

    #[tokio::test]
    async fn the_new_service_writes_the_programs_at_the_host_and_says_if_it_cannot() {
        for (name, docker, message) in [
            ("scripts", "", RENEWED),
            ("no-scripts", "exit 1", SCRIPTS_KEPT),
        ] {
            let (mut runtime, root) = old_service(name, docker);
            runtime.itself.as_mut().unwrap().image = NEW.into();
            runtime.renew().await.unwrap();
            ended(&runtime, message);
            let calls = fs::read_to_string(root.join("calls")).unwrap();
            let write = format!(
                "--mount type=bind,source=/srv/lumen,target=/package {NEW} host-files /package {NEW}\n"
            );
            assert!(
                calls.contains(&write) && !calls.contains("docker.sock"),
                "{calls}"
            );
            fs::remove_dir_all(root).unwrap();
        }
    }

    #[test]
    fn host_files_replace_the_programs_of_a_package_and_nothing_else() {
        let folder = std::env::temp_dir().join(format!("lumen-host-files-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        // Not a package: nothing is created.
        assert!(host_files(&folder, NEW).is_err());
        assert_eq!(fs::read_dir(&folder).unwrap().count(), 0);
        for (name, mode) in [
            ("lumen", 0o755),
            ("updates", 0o755),
            ("updater.image", 0o644),
            ("release.pub", 0o644),
        ] {
            fs::write(folder.join(name), "before").unwrap();
            fs::set_permissions(folder.join(name), fs::Permissions::from_mode(mode)).unwrap();
        }
        host_files(&folder, NEW).unwrap();
        for (name, content) in SCRIPTS {
            assert_eq!(fs::read_to_string(folder.join(name)).unwrap(), content);
            assert_eq!(
                fs::metadata(folder.join(name))
                    .unwrap()
                    .permissions()
                    .mode()
                    & 0o777,
                0o755
            );
        }
        assert_eq!(
            fs::read_to_string(folder.join("updater.image")).unwrap(),
            format!("{NEW}\n")
        );
        assert_eq!(
            fs::read_to_string(folder.join("release.pub")).unwrap(),
            "before"
        );
        assert_eq!(fs::read_dir(&folder).unwrap().count(), 4);
        fs::remove_dir_all(folder).unwrap();
    }
}
