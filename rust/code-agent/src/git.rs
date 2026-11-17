//! Git actions in the project folder on the build machine, never on the API host.
use serde_json::{Value, json};
use std::{
    path::Path,
    process::{Command, Stdio},
};

pub(crate) type Result<T> = std::result::Result<T, String>;

/// The operations a failure message names.
const OPERATIONS: [&str; 11] = [
    "read-tree",
    "write-tree",
    "add",
    "diff",
    "commit-tree",
    "update-ref",
    "push",
    "fetch",
    "merge-base",
    "switch",
    "init",
];

/// `git <payload>`: the action's JSON on stdout; `{"error":…}` and status 1 when it was refused.
pub(crate) fn main(payload: &str) -> i32 {
    let outcome = serde_json::from_str::<Value>(payload)
        .map_err(|_| "Ungültige Git-Aktion.".to_owned())
        .and_then(|payload| run(&payload));
    let (result, code) = match outcome {
        Ok(result) => (result, 0),
        Err(error) => (json!({"error":error}), 1),
    };
    println!("{result}");
    code
}

/// One Git command without hooks, file-system monitor or `ext::` transport. Its trimmed output; an
/// `optional` command that fails reads as empty.
fn command(args: &[&str], optional: bool, index: Option<&Path>, raw: bool) -> Result<String> {
    let mut git = Command::new("git");
    git.args([
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "protocol.ext.allow=never",
    ])
    .args(args)
    .env("GIT_TERMINAL_PROMPT", "0")
    .stdin(Stdio::null());
    if let Some(index) = index {
        git.env("GIT_INDEX_FILE", index);
    }
    let output = git
        .output()
        .map_err(|_| "Git ist auf dem Buildrechner nicht verfügbar.".to_owned())?;
    if !output.status.success() {
        if optional {
            return Ok(String::new());
        }
        let operation = args
            .iter()
            .find(|arg| OPERATIONS.contains(arg))
            .unwrap_or(&"Vorgang");
        return Err(format!(
            "Git konnte {operation} nicht abschließen. Prüfe Branch und offene Änderungen."
        ));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    Ok(if raw { text.into() } else { text.trim().into() })
}

pub(crate) fn git(args: &[&str]) -> Result<String> {
    command(args, false, None, false)
}

fn optional(args: &[&str]) -> String {
    command(args, true, None, false).unwrap_or_default()
}

/// `base` with the fields of `extra`.
pub(crate) fn with(base: &Value, extra: Value) -> Value {
    let mut result = base.clone();
    for (name, field) in extra.as_object().into_iter().flatten() {
        result[name] = field.clone();
    }
    result
}

/// A URL split as Python's `urllib.parse.urlsplit` does, for the checks of Git addresses.
pub(crate) struct Url<'a> {
    pub(crate) scheme: String,
    netloc: &'a str,
    pub(crate) path: &'a str,
    pub(crate) query: &'a str,
    pub(crate) fragment: &'a str,
}

impl<'a> Url<'a> {
    pub(crate) fn split(url: &'a str) -> Self {
        let (scheme, rest) = match url.split_once(':') {
            Some((scheme, rest))
                if scheme.starts_with(|c: char| c.is_ascii_alphabetic())
                    && scheme
                        .chars()
                        .all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c)) =>
            {
                (scheme.to_ascii_lowercase(), rest)
            }
            _ => (String::new(), url),
        };
        let (netloc, rest) = match rest.strip_prefix("//") {
            Some(rest) => rest.split_at(rest.find(['/', '?', '#']).unwrap_or(rest.len())),
            None => ("", rest),
        };
        let (rest, fragment) = rest.split_once('#').unwrap_or((rest, ""));
        let (path, query) = rest.split_once('?').unwrap_or((rest, ""));
        Self {
            scheme,
            netloc,
            path,
            query,
            fragment,
        }
    }

    fn userinfo(&self) -> Option<&'a str> {
        self.netloc.rsplit_once('@').map(|(info, _)| info)
    }

    pub(crate) fn username(&self) -> &'a str {
        self.userinfo().map_or("", |info| {
            info.split_once(':').map_or(info, |(user, _)| user)
        })
    }

    pub(crate) fn password(&self) -> &'a str {
        self.userinfo()
            .and_then(|info| info.split_once(':'))
            .map_or("", |(_, password)| password)
    }

    fn host(&self) -> (&'a str, &'a str) {
        let info = self
            .netloc
            .rsplit_once('@')
            .map_or(self.netloc, |(_, host)| host);
        match info.split_once('[') {
            Some((_, bracketed)) => {
                let (host, port) = bracketed.split_once(']').unwrap_or((bracketed, ""));
                (host, port.split_once(':').map_or("", |(_, port)| port))
            }
            None => info.split_once(':').unwrap_or((info, "")),
        }
    }

    /// Lowercase; empty when there is none.
    pub(crate) fn hostname(&self) -> String {
        self.host().0.to_lowercase()
    }

    /// The port; 0 when there is none. Anything but a number up to 65535 is refused.
    pub(crate) fn port(&self) -> Result<u16> {
        match self.host().1 {
            "" => Ok(0),
            port if port.bytes().all(|b| b.is_ascii_digit()) => port
                .parse()
                .map_err(|_| "Ungültige Git-Adresse.".to_owned()),
            _ => Err("Ungültige Git-Adresse.".into()),
        }
    }
}

/// The address without embedded secrets, and whether it had any.
fn visible(origin: &str) -> Result<(String, bool)> {
    if !origin.contains("://") {
        return Ok((origin.into(), false));
    }
    let url = Url::split(origin);
    let hidden = !url.password().is_empty()
        || !url.query.is_empty()
        || !url.fragment.is_empty()
        || matches!(url.scheme.as_str(), "http" | "https") && !url.username().is_empty();
    if !hidden {
        return Ok((origin.into(), false));
    }
    let mut host = url.hostname();
    if host.contains(':') {
        host = format!("[{host}]");
    }
    if url.port()? != 0 {
        host = format!("{host}:{}", url.port()?);
    }
    Ok((format!("{}://{host}{}", url.scheme, url.path), true))
}

pub(crate) fn info() -> Result<Value> {
    let folder = Path::new(".git");
    if !folder.exists() {
        return Ok(json!({"available":false}));
    }
    if !folder.is_dir() || folder.is_symlink() {
        return Err("Die Git-Verknüpfung zeigt nicht auf diese Projektkopie. Klone das Repository in dieses Projekt.".into());
    }
    let (remote, hidden) = visible(&optional(&["config", "--get", "remote.origin.url"]))?;
    let addresses = optional(&["remote", "get-url", "--push", "--all", "origin"])
        .lines()
        .map(visible)
        .collect::<Result<Vec<_>>>()?;
    Ok(json!({
        "available":true,
        "remote":remote,
        "push_remote":if addresses.len() == 1 { addresses[0].0.as_str() } else { "" },
        "credentials_in_url":hidden || addresses.iter().any(|(_, hidden)| *hidden),
        "head":optional(&["rev-parse", "--verify", "HEAD"]),
        "branch":optional(&["symbolic-ref", "--quiet", "--short", "HEAD"]),
        "default_branch":optional(&["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]),
        "branches":git(&["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"])?
            .lines().collect::<Vec<_>>(),
        "dirty":!git(&["status", "--porcelain", "--untracked-files=normal"])?.is_empty(),
    }))
}

fn text<'a>(value: &'a Value, name: &str) -> &'a str {
    value[name].as_str().unwrap_or_default()
}

pub(crate) fn run(payload: &Value) -> Result<Value> {
    let field = |name: &str| payload.get(name).and_then(Value::as_str);
    match field("operation").unwrap_or_default() {
        "inspect" => info(),
        "pr_inspect" | "pr_create" => crate::pulls::run(payload, &info()?),
        operation @ ("review" | "commit") => commit(payload, operation == "review"),
        "remote" => {
            let before = info()?;
            let remote = field("remote").unwrap_or_default();
            if before["available"] != true || before["head"].as_str() != field("expected_head") {
                return Err("Der Git-Ausgangsstand wurde geändert. Bitte erneut prüfen.".into());
            }
            if remote.is_empty() || remote.starts_with('-') || remote.contains(char::is_whitespace)
            {
                return Err("Bitte eine gültige Git-Adresse angeben.".into());
            }
            if remote.contains("://") {
                let url = Url::split(remote);
                if !matches!(url.scheme.as_str(), "https" | "ssh")
                    || url.hostname().is_empty()
                    || !url.password().is_empty()
                    || !url.query.is_empty()
                    || !url.fragment.is_empty()
                    || url.scheme == "https" && !url.username().is_empty()
                {
                    return Err(
                        "Bitte eine HTTPS- oder SSH-Git-Adresse ohne eingebettetes Secret angeben."
                            .into(),
                    );
                }
            } else if !remote.contains(':') || remote.starts_with(['/', '.']) {
                return Err("Bitte eine HTTPS- oder SSH-Git-Adresse angeben.".into());
            }
            if optional(&["remote", "get-url", "origin"]).is_empty() {
                git(&["remote", "add", "origin", remote])?;
            } else {
                optional(&["config", "--unset-all", "remote.origin.pushurl"]);
                git(&["config", "--add", "remote.origin.pushurl", remote])?;
            }
            info()
        }
        operation @ ("prepare_push" | "push") => push(payload, operation == "push"),
        "branch" => branch(payload),
        _ => Err("Unbekannte Git-Aktion.".into()),
    }
}

fn commit(payload: &Value, review: bool) -> Result<Value> {
    let field = |name: &str| payload.get(name).and_then(Value::as_str);
    let before = info()?;
    let (head, branch) = (text(&before, "head"), text(&before, "branch"));
    if before["available"] != true || branch.is_empty() {
        return Err("Bitte zuerst einen Arbeitsbranch anlegen.".into());
    }
    let failed = |_| "Der Git-Index konnte nicht vorbereitet werden.".to_owned();
    let temporary = tempfile::Builder::new()
        .prefix("lumen-index-")
        .tempdir_in(".git")
        .map_err(failed)?;
    let index = temporary
        .path()
        .canonicalize()
        .map_err(failed)?
        .join("index");
    let indexed = |args: &[&str], raw| command(args, false, Some(&index), raw);
    indexed(
        &["read-tree", if head.is_empty() { "--empty" } else { head }],
        false,
    )?;
    indexed(&["add", "--all"], false)?;
    let tree = indexed(&["write-tree"], false)?;
    let author = |name: &str, fallback: &str| {
        let configured = optional(&["config", name]);
        if configured.is_empty() {
            fallback.into()
        } else {
            configured
        }
    };
    if review {
        let diff = indexed(
            &[
                "diff",
                "--cached",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
            ],
            true,
        )?;
        return Ok(with(
            &before,
            json!({"tree":tree,"diff":diff.chars().take(65536).collect::<String>(),
                "diff_truncated":diff.chars().count() > 65536,
                "author_name":author("user.name", "Lumen"),
                "author_email":author("user.email", "code@lumen.invalid")}),
        ));
    }
    let message = field("message").unwrap_or_default();
    if message.trim().is_empty() || message.chars().count() > 4000 || message.contains('\0') {
        return Err("Bitte eine gültige Commit-Nachricht angeben.".into());
    }
    if Some(tree.as_str()) != field("tree") || Some(branch) != field("branch") {
        return Err(
            "Die geprüften Dateien oder der Arbeitsbranch wurden geändert. Bitte erneut prüfen."
                .into(),
        );
    }
    let done = json!({"committed":true,"already_committed":true});
    if Some(head) != field("expected_head") {
        // A repeated request for the commit it already made.
        if git(&["show", "-s", "--format=%P", head])? == field("expected_head").unwrap_or_default()
            && git(&["show", "-s", "--format=%B", head])? == message.trim()
            && git(&["rev-parse", "HEAD^{tree}"])? == tree
        {
            git(&["read-tree", head])?;
            return Ok(with(&before, done));
        }
        return Err("Der Repository-Commit wurde geändert. Bitte erneut prüfen.".into());
    }
    if !head.is_empty() && git(&["rev-parse", "HEAD^{tree}"])? == tree {
        return Ok(with(&before, done));
    }
    let (name, email) = (
        format!("user.name={}", author("user.name", "Lumen")),
        format!("user.email={}", author("user.email", "code@lumen.invalid")),
    );
    let mut args = vec!["-c", &name, "-c", &email, "commit-tree", &tree];
    if !head.is_empty() {
        args.extend(["-p", head]);
    }
    args.extend(["-m", message]);
    let commit = git(&args)?;
    let none = "0".repeat(commit.len());
    git(&[
        "update-ref",
        &format!("refs/heads/{branch}"),
        &commit,
        if head.is_empty() { &none } else { head },
    ])?;
    git(&["read-tree", &commit])?;
    drop(temporary);
    Ok(with(
        &info()?,
        json!({"committed":true,"already_committed":false}),
    ))
}

fn push(payload: &Value, push: bool) -> Result<Value> {
    let field = |name: &str| payload.get(name).and_then(Value::as_str);
    let before = info()?;
    let (head, branch) = (text(&before, "head"), text(&before, "branch"));
    if head.is_empty() || branch.is_empty() || before["dirty"] == true {
        return Err("Bitte Änderungen zuerst prüfen und committen.".into());
    }
    let addresses = git(&["remote", "get-url", "--push", "--all", "origin"])?;
    let addresses = addresses.lines().collect::<Vec<_>>();
    if addresses.len() != 1 || before["credentials_in_url"] == true {
        return Err(
            "Bitte genau ein Push-Ziel ohne eingebettete Zugangsdaten konfigurieren.".into(),
        );
    }
    let remote = addresses[0];
    let url = Url::split(remote);
    if remote.contains("://")
        && (!url.password().is_empty()
            || !url.query.is_empty()
            || !url.fragment.is_empty()
            || matches!(url.scheme.as_str(), "http" | "https") && !url.username().is_empty())
    {
        return Err("Bitte einen Git-Zugang ohne Zugangsdaten in der Adresse verwenden.".into());
    }
    let reference = format!("refs/heads/{branch}");
    let listing = git(&["ls-remote", "--heads", "--", remote, &reference])?;
    let remote_head = listing.split_whitespace().next().unwrap_or_default();
    if !push {
        return Ok(with(
            &before,
            json!({"push":{"remote":remote,"branch":branch,"head":head,"remote_head":remote_head}}),
        ));
    }
    if Some(head) != field("expected_head")
        || Some(branch) != field("branch")
        || Some(remote) != field("remote")
    {
        return Err("Commit, Branch oder Push-Ziel wurden geändert. Bitte erneut prüfen.".into());
    }
    if remote_head == head {
        return Ok(with(&before, json!({"pushed":true,"already_pushed":true})));
    }
    if Some(remote_head) != field("remote_head") {
        return Err("Der Remote-Branch wurde geändert. Bitte erneut prüfen.".into());
    }
    if !remote_head.is_empty() {
        git(&[
            "fetch",
            "--no-tags",
            "--recurse-submodules=no",
            "--",
            remote,
            &reference,
        ])?;
        if git(&["merge-base", "--is-ancestor", remote_head, head]).is_err() {
            return Err(
                "Der Remote-Branch enthält andere Änderungen. Löse den Konflikt vor dem Push."
                    .into(),
            );
        }
    }
    // Ancestry above forbids overwriting history; the lease also closes the read/push race.
    git(&[
        "-c",
        "remote.origin.mirror=false",
        "push",
        "--porcelain",
        "--no-follow-tags",
        "--recurse-submodules=no",
        &format!("--force-with-lease={reference}:{remote_head}"),
        "--",
        remote,
        &format!("{head}:{reference}"),
    ])?;
    Ok(with(
        &info()?,
        json!({"pushed":true,"already_pushed":false}),
    ))
}

fn branch(payload: &Value) -> Result<Value> {
    let field = |name: &str| payload.get(name).and_then(Value::as_str);
    let (Some(name), Some(expected)) = (field("branch"), field("expected_head")) else {
        return Err("Ungültige Git-Aktion.".into());
    };
    let base = field("base").unwrap_or_default();
    git(&["check-ref-format", "--branch", name])?;
    let before = info()?;
    let head = text(&before, "head");
    if head != expected {
        return Err("Der Git-Ausgangsstand wurde geändert. Bitte erneut prüfen.".into());
    }
    if before["available"] != true {
        git(&["init", &format!("--initial-branch={name}")])?;
    } else if text(&before, "branch") == name {
        return Ok(before);
    } else if head.is_empty() {
        if !base.is_empty() {
            return Err("Dieses Repository hat noch keinen Ausgangscommit.".into());
        }
        git(&["symbolic-ref", "HEAD", &format!("refs/heads/{name}")])?;
    } else {
        // switch never discards uncommitted work or overwrites an existing branch.
        if !base.is_empty() {
            git(&["check-ref-format", "--branch", base])?;
        }
        git(&[
            "switch",
            "--no-guess",
            "-c",
            name,
            if base.is_empty() { head } else { base },
        ])?;
    }
    info()
}
