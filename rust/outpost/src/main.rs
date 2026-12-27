//! `lumen-outpost`: a small Lumen program in another network. It connects to the Lumen server from
//! inside, over outbound HTTPS only and with its own key (no port is opened where it runs), takes
//! the jobs the server sends, checks each one (`lumen_outpost::admissible`: a changing line only with
//! the plan its yes names) and runs its line over SSH at the system, with its own SSH key. It keeps
//! nothing on disk but its own keys; a job and its output live only in memory. Revoked in the
//! Lumen app, it stops.
//!
//! usage: lumen-outpost <folder>
//! The folder (only for the account the program runs as) holds `outpost.json` and `token`, both as
//! the Lumen app shows them once; on its first start the program makes its SSH key `id_ed25519`
//! there. The public half is what the app shows to enter on the systems at this site.
use lumen_outpost::{Answer, Job, admissible};
use serde_json::{Value, json};
use std::{
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::{ExitCode, Stdio},
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
};

const VERSION: &str = env!("CARGO_PKG_VERSION");
/// What is kept of a line's output; a changing line keeps its beginning and its end.
const OUTPUT: usize = 12 * 1024;
const HEAD: usize = 4 * 1024;

fn fail(text: &str) -> ExitCode {
    eprintln!("lumen-outpost: {text}");
    ExitCode::from(2)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let Some(folder) = std::env::args_os().nth(1).map(PathBuf::from) else {
        return fail("usage: lumen-outpost <folder>");
    };
    // Only the account it runs as may read its keys.
    let private = |path: &Path| {
        std::fs::metadata(path).is_ok_and(|meta| meta.permissions().mode() & 0o077 == 0)
    };
    if !private(&folder) {
        return fail("the folder must exist and be readable by this account only (chmod 700)");
    }
    let config: Value = match std::fs::read(folder.join("outpost.json"))
        .ok()
        .and_then(|raw| serde_json::from_slice(&raw).ok())
    {
        Some(config) => config,
        None => return fail("outpost.json is missing or not JSON"),
    };
    let (Some(server), Some(id)) = (
        config["server"]
            .as_str()
            .filter(|server| server.starts_with("https://"))
            .map(|server| server.trim_end_matches('/').to_owned()),
        config["id"]
            .as_str()
            .filter(|id| id.len() == 36 && id.chars().all(|c| c.is_ascii_hexdigit() || c == '-'))
            .map(str::to_owned),
    ) else {
        return fail("outpost.json needs \"server\" (https://…) and \"id\"");
    };
    let token = match std::fs::read_to_string(folder.join("token")) {
        Ok(token) if private(&folder.join("token")) && token.trim().len() >= 32 => {
            token.trim().to_owned()
        }
        _ => return fail("token is missing, too short or readable by others"),
    };
    let key = folder.join("id_ed25519");
    if !key.exists() {
        let made = Command::new("ssh-keygen")
            .args(["-q", "-t", "ed25519", "-N", "", "-C", "lumen-outpost", "-f"])
            .arg(&key)
            .env_clear()
            .env("PATH", "/bin:/usr/bin")
            .stdin(Stdio::null())
            .status()
            .await;
        if !made.is_ok_and(|status| status.success()) {
            return fail("could not make the SSH key (ssh-keygen)");
        }
    }
    let public = match std::fs::read_to_string(key.with_extension("pub")) {
        Ok(public) => public.trim().to_owned(),
        Err(_) => return fail("id_ed25519.pub is missing"),
    };
    let _ = rustls::crypto::ring::default_provider().install_default();
    let Ok(client) = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(15))
        .https_only(true)
        .build()
    else {
        return fail("no HTTPS client");
    };
    eprintln!("lumen-outpost {VERSION}: connecting to {server} as {id}");
    let mut pause = 1;
    loop {
        let asked = client
            .post(format!("{server}/api/infrastructure-outposts/{id}/next"))
            .bearer_auth(&token)
            .json(&json!({"public_key":public,"version":VERSION}))
            .timeout(Duration::from_secs(60))
            .send()
            .await;
        let job = match asked {
            Ok(answer) if answer.status() == 204 => {
                pause = 1;
                continue;
            }
            Ok(answer) if answer.status() == 200 => answer.json::<Job>().await.ok(),
            Ok(answer) if [401, 403, 404, 410].contains(&answer.status().as_u16()) => {
                eprintln!(
                    "lumen-outpost: the server no longer takes this outpost (HTTP {}): revoked, or another key. Stopped.",
                    answer.status().as_u16()
                );
                return ExitCode::from(3);
            }
            Ok(answer) => {
                eprintln!(
                    "lumen-outpost: server answered HTTP {}",
                    answer.status().as_u16()
                );
                None
            }
            Err(_) => {
                eprintln!("lumen-outpost: server not reached");
                None
            }
        };
        let Some(job) = job else {
            tokio::time::sleep(Duration::from_secs(pause)).await;
            pause = (pause * 2).min(60);
            continue;
        };
        pause = 1;
        let answer = run(&key, &job).await;
        let told = client
            .post(format!("{server}/api/infrastructure-outposts/{id}/done"))
            .bearer_auth(&token)
            .json(&answer)
            .timeout(Duration::from_secs(30))
            .send()
            .await;
        if !told.is_ok_and(|told| told.status().is_success()) {
            eprintln!("lumen-outpost: the answer to job {} did not arrive", job.id);
        }
    }
}

/// One job: checked, then its line over SSH to exactly the host key the server holds for the system.
async fn run(key: &Path, job: &Job) -> Answer {
    let mut answer = Answer {
        id: job.id.clone(),
        ..Answer::default()
    };
    if let Err(why) = admissible(job) {
        answer.failure = Some("refused".into());
        answer.detail = why.into();
        return answer;
    }
    if job.kind == "scan" {
        return scan(job, answer).await;
    }
    // The pinned host key is public; it is written for this one connection and removed after.
    let hosts = key.with_file_name(format!("known_hosts.{}", job.id));
    if std::fs::write(&hosts, format!("lumen-system {}\n", job.host_key)).is_err() {
        answer.failure = Some("unreachable".into());
        answer.detail = "known_hosts could not be written".into();
        return answer;
    }
    let input = lumen_outpost::input(job).to_owned();
    let child = Command::new("ssh")
        .arg("-T")
        .arg("-i")
        .arg(key)
        .arg(format!("-oUserKnownHostsFile={}", hosts.display()))
        .args([
            "-F",
            "/dev/null",
            "-oGlobalKnownHostsFile=/dev/null",
            "-oHostKeyAlias=lumen-system",
            "-oIdentitiesOnly=yes",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oForwardAgent=no",
            "-oClearAllForwardings=yes",
            "-oPermitLocalCommand=no",
            "-oConnectTimeout=15",
            "-oServerAliveInterval=10",
            "-oServerAliveCountMax=3",
            "-p",
            &job.port.to_string(),
            "-l",
            &job.user,
            "--",
            &job.host,
            &job.line,
        ])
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
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn();
    let mut child = match child {
        Ok(child) => child,
        Err(_) => {
            let _ = std::fs::remove_file(&hosts);
            answer.failure = Some("unreachable".into());
            answer.detail = "ssh could not be started".into();
            return answer;
        }
    };
    answer.sent = true;
    if let Some(mut stdin) = child.stdin.take() {
        // A command that ends without reading all of it breaks the pipe: its exit status says how it ended.
        tokio::spawn(async move { stdin.write_all(input.as_bytes()).await });
    }
    let (out, err) = (child.stdout.take(), child.stderr.take());
    // Both streams at once, each bounded, so that neither can stall the other.
    // Past 4 MiB the rest is read and dropped: a changing line is never stopped for its output.
    let read = |stream: Option<Box<dyn tokio::io::AsyncRead + Unpin + Send>>| async move {
        let mut kept = Vec::new();
        if let Some(stream) = stream {
            let mut stream = stream.take(4 << 20);
            let _ = stream.read_to_end(&mut kept).await;
            let _ = tokio::io::copy(&mut stream.into_inner(), &mut tokio::io::sink()).await;
        }
        kept
    };
    let gather = async {
        let (stdout, stderr) = tokio::join!(
            read(out.map(|s| Box::new(s) as Box<dyn tokio::io::AsyncRead + Unpin + Send>)),
            read(err.map(|s| Box::new(s) as Box<dyn tokio::io::AsyncRead + Unpin + Send>))
        );
        (stdout, stderr, child.wait().await)
    };
    let ended = tokio::time::timeout(Duration::from_secs(job.seconds), gather).await;
    let _ = std::fs::remove_file(&hosts);
    let Ok((stdout, stderr, status)) = ended else {
        answer.failure = Some("slow".into());
        answer.detail = "Der Befehl hat das Zeitlimit überschritten und wurde abgebrochen.".into();
        return answer;
    };
    let said = String::from_utf8_lossy(&stderr).into_owned();
    let code = status.ok().and_then(|status| status.code());
    if code == Some(255) {
        // SSH itself ended: the host key, the key, or the network.
        answer.sent = false;
        answer.failure = Some(
            if said.contains("Host key verification failed")
                || said.contains("REMOTE HOST IDENTIFICATION HAS CHANGED")
            {
                "host_key"
            } else if said.contains("Permission denied") {
                "denied"
            } else {
                "unreachable"
            }
            .into(),
        );
        return answer;
    }
    let mut output = stdout;
    output.extend(stderr);
    if output.len() > OUTPUT {
        answer.truncated = true;
        if job.whole {
            output.drain(HEAD..output.len() - (OUTPUT - HEAD));
        } else {
            output.truncate(OUTPUT);
        }
    }
    answer.output = String::from_utf8_lossy(&output).into_owned();
    answer.exit_code = code.map(i64::from);
    answer
}

/// The host keys a system shows, for the person to compare before it is entered.
async fn scan(job: &Job, mut answer: Answer) -> Answer {
    let shown = Command::new("ssh-keyscan")
        .args([
            "-T",
            "10",
            "-p",
            &job.port.to_string(),
            "-t",
            "ed25519,ecdsa,rsa",
            "--",
            &job.host,
        ])
        .env_clear()
        .env("PATH", "/bin:/usr/bin")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .output();
    match tokio::time::timeout(Duration::from_secs(20), shown).await {
        Ok(Ok(shown)) if !shown.stdout.is_empty() => {
            answer.sent = true;
            answer.exit_code = shown.status.code().map(i64::from);
            answer.output = String::from_utf8_lossy(&shown.stdout)
                .chars()
                .take(OUTPUT)
                .collect();
        }
        _ => {
            answer.failure = Some("unreachable".into());
            answer.detail = "Das System hat keinen SSH-Host-Schlüssel gezeigt.".into();
        }
    }
    answer
}
