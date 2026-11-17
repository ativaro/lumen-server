//! Pull requests at the push target's Git server. The requests run beside Git on the build machine,
//! whose credential helper keeps the secret there.
use crate::git::{Result, Url, git, with};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::{TcpStream, ToSocketAddrs},
    process::{Command, Stdio},
    sync::Arc,
    time::{Duration, Instant},
};

const MISSING: &str = "Auf dem Buildrechner fehlt ein Git-API-Zugang. Richte dort einen Credential Helper für diesen Git-Server ein; keine Tokens in Projektdateien speichern.";
const ANSWER: usize = 1024 * 1024;
const TIMEOUT: Duration = Duration::from_secs(25);

/// `(url, authorization, method, body)` -> the JSON answer.
type Request<'a> = dyn FnMut(&str, &str, &str, Option<&Value>) -> Result<Value> + 'a;

pub(crate) fn run(payload: &Value, before: &Value) -> Result<Value> {
    handle(payload, before, &git, &credentials, &mut request)
}

/// The HTTPS origin and `owner/name` of the push target.
fn destination(remote: &str) -> Result<(String, String)> {
    let address = if remote.contains("://") {
        remote.to_owned()
    } else {
        format!("ssh://{}", remote.replacen(':', "/", 1))
    };
    let url = Url::split(&address);
    let invalid = || {
        "Bitte ein HTTPS- oder SSH-Repository ohne eingebettete Zugangsdaten verwenden.".to_owned()
    };
    let https = url.scheme == "https";
    if !(https || url.scheme == "ssh")
        || url.hostname().is_empty()
        || !url.password().is_empty()
        || !url.query.is_empty()
        || !url.fragment.is_empty()
        || https && !url.username().is_empty()
    {
        return Err(invalid());
    }
    let path = url.path.trim_matches('/');
    let path = path.strip_suffix(".git").unwrap_or(path);
    let name = |part: &str| {
        !matches!(part, "" | "." | "..")
            && part
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || "_.-".contains(c))
    };
    if !path
        .split_once('/')
        .is_some_and(|(owner, repository)| name(owner) && name(repository))
    {
        return Err("Die Repository-Adresse muss Eigentümer und Repository enthalten.".into());
    }
    let host = url.hostname();
    let mut authority = if host.contains(':') {
        format!("[{host}]")
    } else {
        host
    };
    if https && url.port().map_err(|_| invalid())? != 0 {
        authority = format!("{authority}:{}", url.port()?);
    }
    Ok((format!("https://{authority}"), path.into()))
}

/// The Basic authorization from what `git credential fill` printed.
fn authorization(succeeded: bool, output: &str) -> Result<String> {
    let mut fields = std::collections::HashMap::new();
    for line in output.lines() {
        if let Some((name, value)) = line.split_once('=') {
            fields.insert(name, value);
        }
    }
    match (fields.get("username"), fields.get("password")) {
        (Some(user), Some(password)) if succeeded && !user.is_empty() && !password.is_empty() => {
            Ok(format!(
                "Basic {}",
                STANDARD.encode(format!("{user}:{password}"))
            ))
        }
        _ => Err(MISSING.into()),
    }
}

/// The build account's credential for this repository, within 20 seconds and without prompting.
fn credentials(origin: &str, repository: &str) -> Result<String> {
    let mut child = Command::new("git")
        .args(["credential", "fill"])
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_ASKPASS", "/bin/false")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| MISSING.to_owned())?;
    if let Some(mut input) = child.stdin.take() {
        let _ = input.write_all(format!("url={origin}/{repository}.git\n\n").as_bytes());
    }
    let mut output = child.stdout.take().ok_or(MISSING)?;
    let reader = std::thread::spawn(move || {
        let mut text = Vec::new();
        let _ = output.by_ref().take(65536).read_to_end(&mut text);
        text
    });
    let deadline = Instant::now() + Duration::from_secs(20);
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(20)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(MISSING.into());
            }
        }
    };
    let text = reader.join().unwrap_or_default();
    authorization(status.success(), &String::from_utf8_lossy(&text))
}

/// `urllib.parse.urlencode` of query parameters.
fn query(parameters: &[(&str, String)]) -> String {
    let plus = |text: &str| {
        text.bytes()
            .map(|b| match b {
                b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                    (b as char).to_string()
                }
                b' ' => "+".into(),
                _ => format!("%{b:02X}"),
            })
            .collect::<String>()
    };
    parameters
        .iter()
        .map(|(name, value)| format!("{}={}", plus(name), plus(value)))
        .collect::<Vec<_>>()
        .join("&")
}

/// At most five pages of 100 rows.
fn pages(
    request: &mut Request,
    authorization: &str,
    url: &str,
    parameters: &[(&str, String)],
    github: bool,
) -> Result<Vec<Value>> {
    let mut rows = Vec::new();
    for page in 1..=5 {
        let mut parameters = parameters.to_vec();
        parameters.push(("page", page.to_string()));
        parameters.push((if github { "per_page" } else { "limit" }, "100".into()));
        let Value::Array(batch) = request(
            &format!("{url}?{}", query(&parameters)),
            authorization,
            "GET",
            None,
        )?
        else {
            return Err("Ungültige Pull-Request-Liste vom Git-Server.".into());
        };
        let count = batch.len();
        rows.extend(batch);
        if count < 100 {
            return Ok(rows);
        }
    }
    Err(
        "Zu viele Pull Requests oder Kommentare. Bitte die Auswahl am Git-Server eingrenzen."
            .into(),
    )
}

/// The decisions of `pr_inspect` and `pr_create`, with Git, the credential helper and the requests passed in.
fn handle(
    payload: &Value,
    before: &Value,
    git: &dyn Fn(&[&str]) -> Result<String>,
    credentials: &dyn Fn(&str, &str) -> Result<String>,
    request: &mut Request,
) -> Result<Value> {
    let field = |name: &str| payload.get(name).and_then(Value::as_str);
    let provider = field("provider").unwrap_or("forgejo");
    if !matches!(provider, "forgejo" | "github") {
        return Err("Unbekannter Git-Anbieter.".into());
    }
    let github = provider == "github";
    let push_remote = before["push_remote"].as_str().unwrap_or_default();
    let (origin, repository) = destination(push_remote)?;
    let head = before["head"].as_str().unwrap_or_default();
    let branch = before["branch"].as_str().unwrap_or_default();
    if before["credentials_in_url"] == true || head.is_empty() || branch.is_empty() {
        return Err("Bitte Repository und Arbeitsbranch zuerst prüfen.".into());
    }
    let base = field("base").unwrap_or_default();
    let base = base.strip_prefix("origin/").unwrap_or(base);
    if base.is_empty() || base == branch {
        return Err("Bitte einen anderen Zielbranch für den Pull Request wählen.".into());
    }
    git(&["check-ref-format", "--branch", base])?;
    let authorization = credentials(&origin, &repository)?;
    let api = if github && origin == "https://github.com" {
        format!("https://api.github.com/repos/{repository}")
    } else {
        let version = if github { "v3" } else { "v1" };
        format!("{origin}/api/{version}/repos/{repository}")
    };
    let mut filter = vec![("state", "all".to_owned())];
    if github {
        let owner = repository.split('/').next().unwrap_or_default();
        filter.extend([("head", format!("{owner}:{branch}")), ("base", base.into())]);
    }
    let mut matches = pages(
        request,
        &authorization,
        &format!("{api}/pulls"),
        &filter,
        github,
    )?
    .into_iter()
    .filter(|row| {
        row["head"]["ref"] == branch
            && row["base"]["ref"] == base
            && row["head"]["repo"]["full_name"]
                .as_str()
                .is_some_and(|name| name.to_lowercase() == repository.to_lowercase())
    })
    .collect::<Vec<_>>();
    let key = |row: &Value| (row["state"] == "open", row["number"].as_i64().unwrap_or(0));
    matches.sort_by_key(|row| std::cmp::Reverse(key(row)));
    let mut existing = matches
        .into_iter()
        .find(|row| row["state"] == "open" || row["head"]["sha"] == head);
    let mut created = false;
    if existing.is_none() && field("operation") == Some("pr_create") {
        if Some(head) != field("expected_head") || before["dirty"] == true {
            return Err(
                "Der geprüfte Commit wurde geändert. Bitte zuerst committen und pushen.".into(),
            );
        }
        let listing = git(&[
            "ls-remote",
            "--heads",
            "--",
            push_remote,
            &format!("refs/heads/{branch}"),
        ])?;
        if listing.split_whitespace().next() != Some(head) {
            return Err("Der Arbeitsbranch ist noch nicht mit diesem Commit am Git-Server.".into());
        }
        let title = field("title").unwrap_or_default().trim();
        if title.is_empty() {
            return Err("Bitte einen Pull-Request-Titel angeben.".into());
        }
        let body = json!({"head":branch,"base":base,"title":title,"body":field("body").unwrap_or_default()});
        existing = Some(request(
            &format!("{api}/pulls"),
            &authorization,
            "POST",
            Some(&body),
        )?);
        created = true;
    }
    let Some(existing) = existing.filter(|row| row.as_object().is_some_and(|row| !row.is_empty()))
    else {
        return Ok(with(before, json!({"pull_request":null})));
    };
    let number = existing["number"].as_i64().filter(|number| *number >= 1);
    let url = existing["html_url"].as_str().unwrap_or_default();
    let link = format!(
        "{origin}/{repository}{}",
        if github { "/pull/" } else { "/pulls/" }
    );
    let Some(number) = number.filter(|_| url.starts_with(&link)) else {
        return Err("Ungültiger Pull-Request-Verweis vom Git-Server.".into());
    };
    let mut list = |path: String| {
        pages(
            request,
            &authorization,
            &format!("{api}{path}"),
            &[],
            github,
        )
    };
    let mut comments = list(format!("/issues/{number}/comments"))?;
    let reviews = list(format!("/pulls/{number}/reviews"))?;
    if github {
        comments.extend(list(format!("/pulls/{number}/comments"))?);
    } else {
        for review in &reviews {
            if let Some(id) = review["id"].as_i64() {
                comments.extend(list(format!("/pulls/{number}/reviews/{id}/comments"))?);
            }
        }
    }
    let feedback = comments
        .iter()
        .chain(&reviews)
        .map(|row| {
            let body = match &row["body"] {
                Value::String(text) => text.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            json!({
                "author":row.get("user").and_then(|user| user.get("login")).cloned().unwrap_or(json!("")),
                "body":body.chars().take(12000).collect::<String>(),
                "state":row.get("state").cloned().unwrap_or(json!("comment")),
                "path":row.get("path").cloned().unwrap_or(json!("")),
                "line":row.get("line").or_else(|| row.get("new_position")).cloned().unwrap_or(Value::Null),
            })
        })
        .collect::<Vec<_>>();
    Ok(with(
        before,
        json!({"pull_request":{
            "number":number,
            "url":url,
            "state":existing.get("state").cloned().unwrap_or(json!("")),
            "title":existing.get("title").cloned().unwrap_or(json!("")),
            "head":existing["head"].get("sha").cloned().unwrap_or(json!("")),
            "base":base,
            "created":created,
            "feedback":feedback,
        }}),
    ))
}

enum Fault {
    Unreachable,
    Status(u16),
    Large,
}

impl From<std::io::Error> for Fault {
    fn from(_: std::io::Error) -> Self {
        Self::Unreachable
    }
}

/// One JSON request to the Git server's API: no redirects, at most 1 MiB of answer, 25 seconds per step.
fn request(url: &str, authorization: &str, method: &str, body: Option<&Value>) -> Result<Value> {
    let answer = exchange(url, authorization, method, body).map_err(|fault| match fault {
        Fault::Status(status) => format!("Git-Server hat die Anfrage abgewiesen (HTTP {status}). Prüfe den API-Zugang und die Repository-Rechte."),
        Fault::Large => "Git-Server-Antwort ist zu groß.".into(),
        Fault::Unreachable if method == "GET" => "Git-Server nicht erreichbar.".into(),
        Fault::Unreachable => "Ausgang der PR-Erstellung unklar. Zuerst Pull Requests aktualisieren; nicht blind erneut erstellen.".into(),
    })?;
    if answer.is_empty() {
        return Ok(Value::Null);
    }
    serde_json::from_slice(&answer)
        .map_err(|_| "Git-Server lieferte keine gültige JSON-Antwort.".into())
}

/// HTTP/1.1 over TLS with the build machine's own certificate authorities.
fn exchange(
    url: &str,
    authorization: &str,
    method: &str,
    body: Option<&Value>,
) -> std::result::Result<Vec<u8>, Fault> {
    let rest = url.strip_prefix("https://").ok_or(Fault::Unreachable)?;
    let (authority, target) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
    let (host, port) = match authority.strip_prefix('[') {
        Some(bracketed) => bracketed
            .split_once(']')
            .map_or((bracketed, ""), |(host, port)| {
                (host, port.strip_prefix(':').unwrap_or_default())
            }),
        None => authority.split_once(':').unwrap_or((authority, "")),
    };
    let port = if port.is_empty() {
        Ok(443)
    } else {
        port.parse()
    };
    let stream = (host, port.map_err(|_| Fault::Unreachable)?)
        .to_socket_addrs()?
        .find_map(|address| TcpStream::connect_timeout(&address, TIMEOUT).ok())
        .ok_or(Fault::Unreachable)?;
    stream.set_read_timeout(Some(TIMEOUT))?;
    stream.set_write_timeout(Some(TIMEOUT))?;
    let mut roots = rustls::RootCertStore::empty();
    roots.add_parsable_certificates(rustls_native_certs::load_native_certs().certs);
    let config =
        rustls::ClientConfig::builder_with_provider(Arc::new(rustls_rustcrypto::provider()))
            .with_safe_default_protocol_versions()
            .map_err(|_| Fault::Unreachable)?
            .with_root_certificates(roots)
            .with_no_client_auth();
    let name =
        rustls::pki_types::ServerName::try_from(host.to_owned()).map_err(|_| Fault::Unreachable)?;
    let connection =
        rustls::ClientConnection::new(Arc::new(config), name).map_err(|_| Fault::Unreachable)?;
    let mut tls = rustls::StreamOwned::new(connection, stream);
    let body = body.map(Value::to_string).unwrap_or_default();
    let mut head = format!(
        "{method} {target} HTTP/1.1\r\nHost: {authority}\r\nUser-Agent: lumen-code-agent\r\nAccept: application/json\r\nContent-Type: application/json\r\nAuthorization: {authorization}\r\nConnection: close\r\n"
    );
    if host == "api.github.com" {
        head.push_str("X-GitHub-Api-Version: 2026-03-10\r\n");
    }
    if method != "GET" {
        head.push_str(&format!("Content-Length: {}\r\n", body.len()));
    }
    tls.write_all(format!("{head}\r\n{body}").as_bytes())?;
    tls.flush()?;
    let mut reader = BufReader::new(tls);
    let mut lines = Vec::new();
    loop {
        let mut line = Vec::new();
        (&mut reader).take(8192).read_until(b'\n', &mut line)?;
        if !line.ends_with(b"\n") || lines.len() > 100 {
            return Err(Fault::Unreachable);
        }
        let line = String::from_utf8_lossy(&line).trim_end().to_owned();
        if line.is_empty() {
            break;
        }
        lines.push(line);
    }
    let status = lines
        .first()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|status| status.parse::<u16>().ok())
        .ok_or(Fault::Unreachable)?;
    if !(200..300).contains(&status) {
        return Err(Fault::Status(status));
    }
    let header = |name: &str| {
        lines[1..].iter().find_map(|line| {
            let (key, value) = line.split_once(':')?;
            key.trim()
                .eq_ignore_ascii_case(name)
                .then(|| value.trim().to_ascii_lowercase())
        })
    };
    let mut answer = Vec::new();
    if header("transfer-encoding").is_some_and(|coding| coding.contains("chunked")) {
        loop {
            let mut line = Vec::new();
            (&mut reader).take(1024).read_until(b'\n', &mut line)?;
            let line = String::from_utf8_lossy(&line);
            let size = usize::from_str_radix(line.split(';').next().unwrap_or_default().trim(), 16)
                .map_err(|_| Fault::Unreachable)?;
            if size == 0 {
                break;
            }
            if answer.len() + size > ANSWER {
                return Err(Fault::Large);
            }
            let start = answer.len();
            answer.resize(start + size, 0);
            reader.read_exact(&mut answer[start..])?;
            reader.read_exact(&mut [0u8; 2])?;
        }
    } else if let Some(length) = header("content-length") {
        let length = length.parse::<usize>().map_err(|_| Fault::Unreachable)?;
        if length > ANSWER {
            return Err(Fault::Large);
        }
        answer.resize(length, 0);
        reader.read_exact(&mut answer)?;
    } else {
        // Delimited by the end of the connection; a missing TLS close is read as that end.
        match (&mut reader)
            .take(ANSWER as u64 + 1)
            .read_to_end(&mut answer)
        {
            Ok(_) => {}
            Err(error) if error.kind() == std::io::ErrorKind::UnexpectedEof => {}
            Err(error) => return Err(error.into()),
        }
        if answer.len() > ANSWER {
            return Err(Fault::Large);
        }
    }
    Ok(answer)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    const HEAD: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    fn before() -> Value {
        json!({"available":true,"push_remote":"ssh://git@git.example.invalid/team/app.git",
            "credentials_in_url":false,"head":HEAD,"branch":"lumen/fix","dirty":false})
    }

    fn payload() -> Value {
        json!({"operation":"pr_create","provider":"forgejo","base":"main","expected_head":HEAD,
            "title":"Fix input","body":"Review this change"})
    }

    fn listed(_: &[&str]) -> Result<String> {
        Ok(format!("{HEAD}\trefs/heads/lumen/fix"))
    }

    fn granted(_: &str, _: &str) -> Result<String> {
        Ok("private-auth".into())
    }

    /// A Git server with its pull requests and the calls it received.
    struct Server {
        rows: RefCell<Vec<Value>>,
        calls: RefCell<Vec<(String, String)>>,
    }

    impl Server {
        fn new() -> Self {
            Self {
                rows: RefCell::new(Vec::new()),
                calls: RefCell::new(Vec::new()),
            }
        }

        fn answer(
            &self,
            url: &str,
            authorization: &str,
            method: &str,
            body: Option<&Value>,
        ) -> Result<Value> {
            assert_eq!(authorization, "private-auth");
            self.calls.borrow_mut().push((url.into(), method.into()));
            if method == "POST" {
                let row = json!({"number":7,"html_url":"https://git.example.invalid/team/app/pulls/7",
                    "state":"open","title":body.expect("body")["title"],
                    "head":{"ref":"lumen/fix","sha":HEAD,"repo":{"full_name":"team/app"}},"base":{"ref":"main"}});
                self.rows.borrow_mut().push(row.clone());
                return Ok(row);
            }
            if url.contains("/comments") {
                return Ok(json!([{"user":{"login":"reviewer"},"body":"Check empty input"}]));
            }
            if url.contains("/reviews") {
                return Ok(
                    json!([{"user":{"login":"reviewer"},"body":"One correction","state":"REQUEST_CHANGES"}]),
                );
            }
            Ok(Value::Array(self.rows.borrow().clone()))
        }

        fn run(
            &self,
            payload: &Value,
            before: &Value,
            git: &dyn Fn(&[&str]) -> Result<String>,
        ) -> Result<Value> {
            handle(
                payload,
                before,
                git,
                &granted,
                &mut |url, authorization, method, body| {
                    self.answer(url, authorization, method, body)
                },
            )
        }

        fn posts(&self) -> usize {
            self.calls
                .borrow()
                .iter()
                .filter(|(_, method)| method == "POST")
                .count()
        }
    }

    #[test]
    fn create_repeat_and_followup_read_same_pull_request() {
        let server = Server::new();
        let result = server.run(&payload(), &before(), &listed).expect("create");
        assert_eq!(result["pull_request"]["created"], true);
        assert_eq!(result["pull_request"]["number"], 7);
        assert_eq!(
            result["pull_request"]["feedback"].as_array().map(Vec::len),
            Some(2)
        );
        assert!(!result.to_string().contains("private-auth"));
        let mut moved = before();
        moved["head"] = json!("b".repeat(40));
        let inspect = with(&payload(), json!({"operation":"pr_inspect"}));
        assert_eq!(
            server.run(&inspect, &moved, &listed).expect("inspect")["pull_request"]["number"],
            7
        );
        assert_eq!(
            server.run(&payload(), &moved, &listed).expect("again")["pull_request"]["created"],
            false
        );
        assert_eq!(server.posts(), 1);
        assert!(server.calls.borrow()[0].0.starts_with(
            "https://git.example.invalid/api/v1/repos/team/app/pulls?state=all&page=1&limit=100"
        ));
    }

    #[test]
    fn refuse_stale_unpushed_and_wrong_target() {
        let server = Server::new();
        let message = |result: Result<Value>| result.expect_err("refused");
        let stale = with(&payload(), json!({"expected_head":"b".repeat(40)}));
        assert!(message(server.run(&stale, &before(), &listed)).contains("Commit"));
        let other = |_: &[&str]| Ok(format!("{}\trefs/heads/lumen/fix", "b".repeat(40)));
        assert!(message(server.run(&payload(), &before(), &other)).contains("Git-Server"));
        let same = with(&payload(), json!({"base":"lumen/fix"}));
        assert!(message(server.run(&same, &before(), &listed)).contains("anderen Zielbranch"));
        assert_eq!(server.posts(), 0);
    }

    #[test]
    fn reject_foreign_head_repository_and_cross_origin_url() {
        let server = Server::new();
        server.run(&payload(), &before(), &listed).expect("create");
        server.rows.borrow_mut()[0]["html_url"] =
            json!("https://attacker.invalid/team/app/pulls/7");
        assert!(
            server
                .run(&payload(), &before(), &listed)
                .expect_err("foreign link")
                .contains("Verweis")
        );
        server.rows.borrow_mut()[0]["head"]["repo"]["full_name"] = json!("other/app");
        let inspect = with(&payload(), json!({"operation":"pr_inspect"}));
        assert_eq!(
            server.run(&inspect, &before(), &listed).expect("inspect")["pull_request"],
            Value::Null
        );
    }

    #[test]
    fn invalid_origins_never_reach_credentials() {
        for url in [
            "https://user:secret@host/team/repo.git",
            "http://host/team/repo.git",
            "https://host/team/repo.git?token=secret",
            "ext::sh",
            "https://host/../repo",
            "https://host:x/team/repo.git",
        ] {
            assert!(destination(url).is_err(), "{url}");
        }
        assert_eq!(
            destination("git@forge.example:team/repo.git").expect("scp"),
            ("https://forge.example".into(), "team/repo".into())
        );
        assert_eq!(
            destination("https://Forge.example:8443/team/repo.git").expect("port"),
            ("https://forge.example:8443".into(), "team/repo".into())
        );
    }

    #[test]
    fn unknown_or_large_lists_do_not_create_duplicate() {
        let mut posts = 0;
        let result = handle(
            &payload(),
            &before(),
            &listed,
            &granted,
            &mut |_, _, method, _| {
                posts += usize::from(method == "POST");
                Ok(Value::Array(vec![json!({}); 100]))
            },
        );
        assert!(result.expect_err("too many").contains("Zu viele"));
        assert_eq!(posts, 0);
    }

    #[test]
    fn credential_failures_never_expose_helper_output() {
        let error =
            authorization(false, "username=u\npassword=never-show-this\n").expect_err("failed");
        assert!(!error.contains("never-show-this"));
        assert!(authorization(true, "username=u\n").is_err());
        assert_eq!(
            authorization(true, "username=u\npassword=p\n").expect("granted"),
            "Basic dTpw"
        );
    }

    #[test]
    fn github_uses_api_host_and_singular_pull_link() {
        let mut state = before();
        state["push_remote"] = json!("https://github.com/team/app.git");
        let github = with(&payload(), json!({"provider":"github"}));
        let result = handle(&github, &state, &listed, &granted, &mut |url, _, method, body| {
            assert!(url.starts_with("https://api.github.com/repos/team/app/"), "{url}");
            if method == "POST" {
                return Ok(json!({"number":3,"html_url":"https://github.com/team/app/pull/3","state":"open",
                    "title":body.expect("body")["title"],"head":{"sha":HEAD}}));
            }
            assert!(!url.contains("/pulls?") || url.contains("&head=team%3Alumen%2Ffix&base=main&page=1&per_page=100"), "{url}");
            Ok(json!([]))
        })
        .expect("github");
        assert!(
            result["pull_request"]["url"]
                .as_str()
                .expect("url")
                .ends_with("/pull/3")
        );
    }
}
