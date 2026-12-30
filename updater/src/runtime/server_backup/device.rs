//! The only device-specific boundary: rclone's named remote, configured for
//! this process alone. No config file, agent, shell or password argument.
use super::*;
use lumen_ssh_host_key::{fingerprint, host_key};

pub(super) const NAME: &str =
    "Der Server findet diesen Namen nicht. Prüfe ihn oder gib die IP-Adresse ein.";
pub(super) const OFFLINE: &str =
    "Das Gerät antwortet nicht. Schalte es ein und prüfe Netzwerk und Port.";
pub(super) const LOGIN: &str = "Prüfe Benutzername und Passwort am Gerät.";
pub(super) const MISSING: &str =
    "Freigabe oder Ordner nicht gefunden. Prüfe den Namen oder wähle einen vorhandenen Ordner.";
pub(super) const FULL: &str =
    "Auf dem Gerät fehlt Platz. Schaffe Platz oder füge ein anderes Ziel hinzu.";
pub(super) const KEY: &str =
    "Der Geräteschlüssel hat sich geändert. Prüfe ihn am Gerät, bevor du den Zugang änderst.";
pub(super) const HANDSHAKE: &str =
    "Der Geräteschlüssel lässt sich nicht lesen. Prüfe die SFTP-Adresse und den Port.";
pub(super) const WEAK: &str = "Lumen nimmt den Schlüssel dieses Geräts nicht an. Nötig sind Curve25519 und ein Geräteschlüssel Ed25519, ECDSA oder RSA ab 3072 Bit.";
pub(super) const RIGHTS: &str = "Prüfe den Benutzernamen und ob er den Ordner auflisten und dort Dateien schreiben, lesen und löschen darf.";
pub(super) const OLD: &str =
    "Das Gerät bietet nur das alte SMB 1 an. Schalte dort SMB 2 oder neuer ein.";
pub(super) const FAILED: &str = "Verbindung fehlgeschlagen";

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum Kind {
    Sftp,
    Smb,
}
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Device {
    kind: Kind,
    pub(super) address: String,
    pub(super) port: u16,
    pub(super) prefix: String,
    pub(super) access: String,
    pub(super) secret: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub(super) host_key: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub(super) fingerprint: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    share: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    domain: String,
}
pub(super) fn address(host: &str, port: u16) -> Result<()> {
    ensure!(
        port > 0
            && !host.is_empty()
            && (host.parse::<std::net::IpAddr>().is_ok()
                || host
                    .chars()
                    .all(|c| c.is_alphanumeric() || ".-_".contains(c))),
        NAME
    );
    Ok(())
}
pub(super) fn program() -> String {
    #[cfg(test)]
    if let Ok(path) = std::env::var("LUMEN_TEST_RCLONE") {
        return path;
    }
    "/usr/local/bin/rclone".into()
}
fn reason(line: &str) -> Option<&'static str> {
    let text = line.to_ascii_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| text.contains(w));
    if has(&[
        "host key mismatch",
        "no common algorithm for host key",
        "no matching host key",
    ]) {
        Some(KEY)
    } else if has(&[
        "unable to authenticate",
        "authentication failed",
        // The SMB client's own words, also for an account that is off, locked or needs a new password.
        "attempted logon is invalid",
        "account is currently disabled",
        "account has been automatically locked",
        "password has expired",
        "password must be changed",
    ]) {
        Some(LOGIN)
    } else if has(&[
        "no space left",
        "quota exceeded",
        "disk was full",
        "insufficient quota",
    ]) {
        Some(FULL)
    } else if has(&["no such host", "server misbehaving", "name resolution"]) {
        Some(NAME)
    } else if has(&[
        "connection refused",
        "i/o timeout",
        "no route to host",
        "connection reset",
        "network is unreachable",
        "connection lost",
    ]) {
        Some(OFFLINE)
    } else if has(&[
        "directory not found",
        "no such file or directory",
        "share name cannot be found",
    ]) {
        Some(MISSING)
    } else if has(&["permission denied", "access denied", "write-protected"]) {
        Some(RIGHTS)
    } else if has(&["couldn't connect smb: response error: the request is not supported"]) {
        Some(OLD)
    } else {
        None
    }
}
pub(super) fn error(line: &str) -> Option<&'static str> {
    line.strip_prefix("rclone: ").and_then(reason)
}

// Only for a check in the administrator's browser. Never put diagnostics into
// a status file, a night result or an API error retained by the server.
#[derive(Debug)]
pub(super) struct Diagnostic(pub String);
impl std::fmt::Display for Diagnostic {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(FAILED)
    }
}
impl std::error::Error for Diagnostic {}

impl Device {
    pub(super) fn extension(&self) -> &'static str {
        match self.kind {
            Kind::Sftp => "sftp",
            Kind::Smb => "smb",
        }
    }
    pub(super) fn remote(&self) -> Result<String> {
        address(&self.address, self.port)?;
        ensure!(
            !self.access.trim().is_empty()
                && !self.access.chars().any(char::is_control)
                && !self.secret.is_empty()
                && !self.secret.contains(['\r', '\n', '\0']),
            LOGIN
        );
        ensure!(
            !self.prefix.chars().any(char::is_control)
                && !self.prefix.contains('\\')
                && !self.prefix.split('/').any(|s| matches!(s, "." | "..")),
            MISSING
        );
        match self.kind {
            Kind::Smb => {
                ensure!(self.host_key.is_empty() && self.fingerprint.is_empty(), BAD);
                ensure!(
                    !self.share.trim().is_empty()
                        && !self.share.chars().any(char::is_control)
                        && !self.share.contains(['/', '\\'])
                        && !matches!(self.share.as_str(), "." | "..")
                        && !self.prefix.starts_with('/'),
                    MISSING
                );
                ensure!(!self.domain.chars().any(char::is_control), LOGIN);
                let mut remote = format!("lumen:{}", self.share);
                if !self.prefix.is_empty() {
                    remote.push('/');
                    remote.push_str(&self.prefix);
                }
                Ok(remote)
            }
            Kind::Sftp => {
                ensure!(self.share.is_empty() && self.domain.is_empty(), BAD);
                ensure!(
                    host_key(&self.host_key).as_ref() == Some(&self.host_key)
                        && fingerprint(&self.host_key) == self.fingerprint,
                    HANDSHAKE
                );
                Ok(format!("lumen:{}", self.prefix))
            }
        }
    }
    pub(super) fn below(&self, leaf: &str) -> String {
        if self.prefix.is_empty() {
            leaf.into()
        } else {
            format!("{}/{leaf}", self.prefix.trim_end_matches('/'))
        }
    }
    pub(super) fn password(&self) -> Result<String> {
        let mut child = std::process::Command::new(program())
            .env_clear()
            .args(["obscure", "-"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .context(FAILED)?;
        let written = child
            .stdin
            .take()
            .context(FAILED)?
            .write_all(self.secret.as_bytes());
        let output = child.wait_with_output().context(FAILED)?;
        ensure!(written.is_ok() && output.status.success(), FAILED);
        let pass = String::from_utf8(output.stdout).ok().context(FAILED)?;
        ensure!(!pass.trim().is_empty(), FAILED);
        Ok(pass.trim().into())
    }
    pub(super) fn environment(&self, cmd: &mut Command, password: &str) {
        // rclone puts the port straight behind it.
        let host = if self.address.contains(':') {
            format!("[{}]", self.address)
        } else {
            self.address.clone()
        };
        cmd.env("RCLONE_CONFIG", "/proc/self/lumen-absent.conf")
            .env("RCLONE_CONFIG_LUMEN_TYPE", self.extension())
            .env("RCLONE_CONFIG_LUMEN_HOST", host)
            .env("RCLONE_CONFIG_LUMEN_PORT", self.port.to_string())
            .env("RCLONE_CONFIG_LUMEN_USER", &self.access)
            .env("RCLONE_CONFIG_LUMEN_PASS", password);
        if matches!(self.kind, Kind::Smb) {
            if !self.domain.is_empty() {
                cmd.env("RCLONE_CONFIG_LUMEN_DOMAIN", &self.domain);
            }
            // rclone would try each sign-in ten times, and after that many wrong passwords a NAS shuts out
            // the sender. restic itself repeats what a broken connection interrupted.
            cmd.env("RCLONE_LOW_LEVEL_RETRIES", "1");
            return;
        }
        let kind = self
            .host_key
            .split_ascii_whitespace()
            .next()
            .unwrap_or_default();
        cmd.env("RCLONE_CONFIG_LUMEN_HOST_KEYS", &self.host_key)
            .env(
                "RCLONE_CONFIG_LUMEN_HOST_KEY_ALGORITHMS",
                if kind == "ssh-rsa" {
                    "rsa-sha2-512 rsa-sha2-256"
                } else {
                    kind
                },
            )
            .env("RCLONE_CONFIG_LUMEN_SHELL_TYPE", "none");
    }

    fn diagnostic(&self, log: &str, pass: &str) -> String {
        let mut detail = log
            .lines()
            .filter(|line| !line.contains("Config file "))
            .collect::<Vec<_>>()
            .join("\n");
        for value in [pass, &self.secret, &self.access] {
            let quoted = serde_json::to_string(value).unwrap_or_default();
            if let Some(escaped) = quoted.get(1..quoted.len().saturating_sub(1))
                && !escaped.is_empty()
            {
                detail = detail.replace(escaped, "…");
            }
            detail = detail.replace(value, "…");
        }
        detail
    }

    pub(super) async fn check(&self, rt: &Runtime) -> Result<Option<u64>> {
        let folder = self.remote()?;
        let pass = self.password()?;
        let name = format!(".lumen-{}", nonce()?);
        let path = format!(
            "{}{name}",
            if folder == "lumen:" {
                folder.clone()
            } else {
                format!("{}/", folder.trim_end_matches('/'))
            }
        );
        let call = async |args: &[&str], input: Option<&str>| -> Result<Vec<u8>> {
            let mut cmd = Command::new(program());
            rt.backup_environment(&mut cmd);
            self.environment(&mut cmd, &pass);
            let mut child = cmd
                .args(args)
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .stdin(if input.is_some() {
                    Stdio::piped()
                } else {
                    Stdio::null()
                })
                .spawn()
                .context(FAILED)?;
            if let Some(data) = input {
                child
                    .stdin
                    .take()
                    .context(FAILED)?
                    .write_all(data.as_bytes())
                    .await
                    .context(FAILED)?;
            }
            let out = child.wait_with_output().await.context(FAILED)?;
            if !out.status.success() {
                let log = String::from_utf8_lossy(&out.stderr);
                if let Some(cause) = reason(&log) {
                    bail!(cause)
                }
                let detail = self.diagnostic(&log, &pass);
                return Err(Diagnostic(detail).into());
            }
            Ok(out.stdout)
        };
        let list = ["lsf", &folder, "--include", &name, "--files-only"];
        ensure!(call(&list, None).await?.is_empty(), RIGHTS);
        let free = call(&["about", "--json", &folder], None)
            .await
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok()?["free"].as_u64());
        ensure!(free != Some(0), FULL);
        let data = nonce()?;
        call(&["rcat", &path], Some(&data)).await?;
        let verified = async {
            ensure!(
                call(&list, None).await? == format!("{name}\n").as_bytes(),
                RIGHTS
            );
            ensure!(
                call(&["cat", &path], None).await? == data.as_bytes(),
                RIGHTS
            );
            Ok::<_, anyhow::Error>(())
        }
        .await;
        call(&["deletefile", &path], None).await?;
        verified?;
        ensure!(call(&list, None).await?.is_empty(), RIGHTS);
        Ok(free)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering::SeqCst};

    #[test]
    fn diagnostics_hide_both_password_forms_and_never_treat_source_names_as_errors() {
        let target = Device {
            kind: Kind::Sftp,
            address: "store".into(),
            port: 22,
            prefix: "".into(),
            access: "account".into(),
            secret: "a\"word".into(),
            host_key: "".into(),
            fingerprint: "".into(),
            share: String::new(),
            domain: String::new(),
        };
        let detail = target.diagnostic(
            "NOTICE: Config file missing\nUnexpected reply for account a\"word a\\\"word encoded",
            "encoded",
        );
        assert_eq!(detail, "Unexpected reply for … … … …");
        assert!(error("failed to read /app/rclone: permission denied").is_none());
        assert_eq!(error("rclone: unable to authenticate"), Some(LOGIN));
        assert_eq!(error("rclone: no space left on device"), Some(FULL));
        assert_eq!(error("rclone: connection refused"), Some(OFFLINE));
    }

    /// What rclone 1.76.1 says to a real SMB server (Samba 4.23) in each of these cases.
    #[test]
    fn a_share_that_refuses_is_told_in_plain_words() {
        for (said, told) in [
            (
                "couldn't connect SMB: response error: The attempted logon is invalid. This is either due to a bad username or authentication information.",
                LOGIN,
            ),
            (
                "couldn't connect SMB: response error: The referenced account is currently disabled and may not be logged on to.",
                LOGIN,
            ),
            (
                "couldn't initialize SMB: response error: {Network Name Not Found} The specified share name cannot be found on the remote server.",
                MISSING,
            ),
            ("error in ListJSON: directory not found", MISSING),
            ("couldn't initialize SMB: permission denied", RIGHTS),
            ("failed to open: open x: permission denied", RIGHTS),
            (
                "Update ReadFrom failed: write x: response error: An operation failed because the disk was full.",
                FULL,
            ),
            (
                "couldn't connect SMB: response error: The request is not supported.",
                OLD,
            ),
            (
                "couldn't connect SMB: dial tcp 192.0.2.1:445: connect: no route to host",
                OFFLINE,
            ),
            (
                "couldn't connect SMB: dial tcp: lookup nas.invalid on 127.0.0.53:53: no such host",
                NAME,
            ),
        ] {
            assert_eq!(error(&format!("rclone: {said}")), Some(told), "{said}");
        }
    }

    #[test]
    fn smb_addresses_the_share_and_never_passes_credentials_as_arguments() {
        let data = json!({"kind":"smb","address":"store.test","port":445,"access":"fixture","secret":" private ","share":"Team","domain":"LAB","prefix":"A B"});
        let mut target: Device = serde_json::from_value(data).unwrap();
        assert_eq!(target.remote().unwrap(), "lumen:Team/A B");
        let mut cmd = Command::new("restic");
        target.environment(&mut cmd, "encoded");
        let env = cmd.as_std().get_envs().collect::<BTreeMap<_, _>>();
        for (k, v) in [
            ("TYPE", "smb"),
            ("HOST", "store.test"),
            ("DOMAIN", "LAB"),
            ("PORT", "445"),
            ("PASS", "encoded"),
        ] {
            assert_eq!(
                env[std::ffi::OsStr::new(&format!("RCLONE_CONFIG_LUMEN_{k}"))],
                Some(v.as_ref())
            );
        }
        assert!(!env.keys().any(|k| k.to_string_lossy().contains("HOST_KEY")));
        assert_eq!(cmd.as_std().get_args().count(), 0);
        target.prefix = String::new();
        assert_eq!(target.remote().unwrap(), "lumen:Team");
        for share in ["", "..", "/tmp", "share/other", "a\\b"] {
            target.share = share.into();
            assert!(target.remote().is_err());
        }
    }

    /// A line to the device that is slow enough to be interrupted, and can be taken away for a while.
    async fn line(to: std::net::SocketAddr, cut: Arc<AtomicBool>) -> u16 {
        use tokio::io::AsyncReadExt;
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            loop {
                let (near, _) = listener.accept().await.unwrap();
                if cut.load(SeqCst) {
                    continue;
                }
                let far = tokio::net::TcpStream::connect(to).await.unwrap();
                let ((mut ask, mut answer), (mut reply, mut request)) =
                    (near.into_split(), far.into_split());
                let (up, down) = (cut.clone(), cut.clone());
                tokio::spawn(async move {
                    let mut part = [0; 4096];
                    while let Ok(n @ 1..) = ask.read(&mut part).await
                        && !up.load(SeqCst)
                        && request.write_all(&part[..n]).await.is_ok()
                    {
                        // About 400 kB a second towards the device.
                        tokio::time::sleep(Duration::from_millis(10)).await;
                    }
                });
                tokio::spawn(async move {
                    let mut part = [0; 32768];
                    while let Ok(n @ 1..) = reply.read(&mut part).await
                        && !down.load(SeqCst)
                        && answer.write_all(&part[..n]).await.is_ok()
                    {
                        tokio::time::sleep(Duration::from_millis(10)).await;
                    }
                });
            }
        });
        port
    }

    // LUMEN_TEST_SFTPSERVER is the test server program; it serves a folder of this test.
    #[tokio::test]
    async fn an_interrupted_upload_leaves_a_storage_that_still_saves_and_restores() {
        let Ok(server) = std::env::var("LUMEN_TEST_SFTPSERVER") else {
            return;
        };
        let (mut rt, _) = schedule::tests::fixture("interrupted-upload");
        fs::remove_file(rt.root.join("restic")).unwrap();
        std::os::unix::fs::symlink(
            std::env::var("LUMEN_TEST_RESTIC").unwrap(),
            rt.root.join("restic"),
        )
        .unwrap();
        Arc::get_mut(&mut rt).unwrap().minute = Duration::from_secs(60);
        let _ = super::super::tests::installed(Arc::get_mut(&mut rt).unwrap(), 1);
        let (store, files) = (rt.root.join("store"), rt.root.join("files"));
        fs::create_dir(&store).unwrap();
        fs::create_dir(&files).unwrap();
        let free = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let direct = free.local_addr().unwrap();
        drop(free);
        let _server = Command::new(server)
            .env_clear()
            .env("HOME", &rt.root)
            .args(["serve", "sftp"])
            .arg(&store)
            .args(["--addr", &direct.to_string()])
            .args(["--user", "fixture", "--pass", "synthetic access"])
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        while tokio::net::TcpStream::connect(direct).await.is_err() {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        let cut = Arc::new(AtomicBool::new(false));
        let port = line(direct, cut.clone()).await;
        let pin = rt
            .browser_backup(json!({"action":"host_key","address":"127.0.0.1","port":port}))
            .await;
        let device = json!({"kind":"sftp","address":"127.0.0.1","port":port,"prefix":"/","access":"fixture",
            "secret":"synthetic access","host_key":pin["data"]["host_key"],"fingerprint":pin["data"]["fingerprint"]});
        let sheet = rt
            .init_backup(serde_json::from_value(device).unwrap())
            .await
            .unwrap();
        let Target::Device(d) = &sheet.target else {
            unreachable!()
        };
        let index = store.join(d.prefix.trim_start_matches('/')).join("index");
        // Many small files: an index that takes the line a few seconds.
        let many = |round: &str| {
            for n in 0..20_000 {
                fs::write(files.join(n.to_string()), format!("{round} {n}")).unwrap();
            }
        };
        let uploading = || fs::read_dir(&index).is_ok_and(|mut d| d.next().is_some());

        // "Cancel the backup" while the index is under way: restic gets SIGTERM, as from the service.
        many("first");
        {
            let repo = ResticRepo::open(&rt, &sheet).await.unwrap();
            let args = ["backup", files.to_str().unwrap()];
            let mut job = std::pin::pin!(repo.restic(&args));
            while !uploading() {
                tokio::select! {
                    done = &mut job => panic!("the backup ended before its index was seen: {done:?}"),
                    () = tokio::time::sleep(Duration::from_millis(5)) => {}
                }
            }
        }
        rt.drain_processes().await.unwrap();

        // The next night saves, and what it saved comes back.
        let repo = ResticRepo::open(&rt, &sheet).await.unwrap();
        repo.restic(&["backup", files.to_str().unwrap()])
            .await
            .unwrap();
        let back = rt.root.join("back");
        repo.restic(&["restore", "latest", "--target", back.to_str().unwrap()])
            .await
            .unwrap();
        let copy = back.join(files.strip_prefix("/").unwrap()).join("19999");
        assert_eq!(fs::read_to_string(copy).unwrap(), "first 19999");

        // A line that is gone for three seconds, while it saves and while it brings back: restic repeats it.
        let outage = async |started: &dyn Fn() -> bool| {
            while !started() {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
            cut.store(true, SeqCst);
            tokio::time::sleep(Duration::from_secs(3)).await;
            cut.store(false, SeqCst);
        };
        let mut noise = vec![0; 16 << 20];
        SystemRandom::new().fill(&mut noise[..4 << 20]).unwrap();
        fs::write(files.join("large"), &noise).unwrap();
        many("second");
        let before = fs::read_dir(&index).unwrap().count();
        let indexing = || fs::read_dir(&index).unwrap().count() > before;
        let args = ["backup", files.to_str().unwrap()];
        let (saved, ()) = tokio::join!(repo.restic(&args), outage(&indexing));
        saved.unwrap();
        let again = rt.root.join("again");
        let writing = || again.exists();
        let args = ["restore", "latest", "--target", again.to_str().unwrap()];
        let (read, ()) = tokio::join!(repo.restic(&args), outage(&writing));
        read.unwrap();
        let copy = again.join(files.strip_prefix("/").unwrap()).join("large");
        assert!(fs::read(copy).unwrap() == noise);

        // The weekly probe reads a part of the data: what it says on the way is no failure, a line lost on the way neither.
        // The cancelled backup left its lock; the night takes it away first.
        repo.restic(&["unlock"]).await.unwrap();
        let args = ["check", "--read-data-subset", "1/1"];
        repo.restic(&args).await.unwrap();
        let locks = store.join(d.prefix.trim_start_matches('/')).join("locks");
        let checking = || fs::read_dir(&locks).is_ok_and(|mut d| d.next().is_some());
        let (checked, ()) = tokio::join!(repo.restic(&args), outage(&checking));
        checked.unwrap();
        fs::remove_dir_all(&rt.root).unwrap();
    }

    // Opt in only for an isolated test share. The random test repository remains there.
    #[tokio::test]
    async fn smb_device_round_trip() {
        let Ok(address) = std::env::var("LUMEN_TEST_SMB") else {
            eprintln!("LUMEN_TEST_SMB is not set: the SMB server scenario did not run");
            return;
        };
        let read = |key: &str| std::env::var(format!("LUMEN_TEST_SMB_{key}")).unwrap_or_default();
        let device = json!({"kind":"smb","address":address,
            "port":read("PORT").parse::<u16>().unwrap_or(445),"share":read("SHARE"),"domain":read("DOMAIN"),
            "prefix":read("FOLDER"),"access":read("USER"),"secret":read("PASSWORD")});
        let (mut rt, _) = schedule::tests::fixture("smb-server");
        fs::remove_file(rt.root.join("restic")).unwrap();
        std::os::unix::fs::symlink(
            std::env::var("LUMEN_TEST_RESTIC").unwrap(),
            rt.root.join("restic"),
        )
        .unwrap();
        let _ = super::super::tests::installed(Arc::get_mut(&mut rt).unwrap(), 1);
        let result = rt
            .browser_backup(json!({"action":"check","target":device}))
            .await;
        assert_eq!(result["data"]["checked"], true);
        for (field, wrong, told) in [
            ("secret", "wrong", LOGIN),
            ("share", "no such share", MISSING),
            ("prefix", "no such folder", MISSING),
        ] {
            let mut target = device.clone();
            target[field] = json!(wrong);
            let result = rt
                .browser_backup(json!({"action":"check","target":target}))
                .await;
            assert_eq!(result["error"], told);
        }
        let sheet = rt
            .init_backup(serde_json::from_value(device).unwrap())
            .await
            .unwrap();
        let mut exported = sheet.export().unwrap();
        assert!(exported["target"].get("secret").is_none());
        let repo = ResticRepo::open(&rt, &sheet).await.unwrap();
        let file = rt.root.join("sample");
        fs::write(&file, b"round trip").unwrap();
        repo.restic(&["backup", file.to_str().unwrap()])
            .await
            .unwrap();
        repo.restic(&["check", "--read-data-subset", "1/1"])
            .await
            .unwrap();
        exported["target"]["secret"] = json!(read("PASSWORD"));
        let recovered: Sheet = serde_json::from_value(exported).unwrap();
        let repo = ResticRepo::open(&rt, &recovered).await.unwrap();
        assert_eq!(
            repo.restic(&["dump", "latest", file.to_str().unwrap()])
                .await
                .unwrap(),
            "round trip"
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
}
