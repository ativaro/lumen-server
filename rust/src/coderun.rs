//! Project runtime service. No database, account configuration or service keys are mounted.
#![allow(dead_code)] // code-runtime: until the HTTP service uses every part
pub(crate) mod access;
pub(crate) mod broker;
pub(crate) mod browsers;
pub(crate) mod evidence;
pub(crate) mod git;
pub(crate) mod projects;
pub(crate) mod repository;
pub(crate) mod service;
pub(crate) mod shell;
pub(crate) mod ssh;
pub(crate) mod stdio;
pub(crate) mod targets;
pub(crate) mod workload;
pub(crate) use lumen_code_agent::transfer;

/// What a project operation can end with; the HTTP boundary turns it into a status and a German text.
#[derive(Debug)]
pub(crate) enum Failure {
    Http(u16, String),
    /// A project file that does not exist (yet).
    Missing,
    /// A rejected value: a path, an archive entry, a budget.
    Value(String),
    Io(std::io::Error),
}
pub(crate) type Outcome<T> = Result<T, Failure>;

impl Failure {
    pub(crate) fn http(status: u16, detail: &str) -> Self {
        Self::Http(status, detail.into())
    }
    pub(crate) fn value(detail: &str) -> Self {
        Self::Value(detail.into())
    }
    /// Status and text as the runtime answers them.
    pub(crate) fn response(&self) -> (u16, &str) {
        match self {
            Self::Http(status, detail) => (*status, detail),
            Self::Missing => (404, "Projektdatei noch nicht vorhanden."),
            Self::Value(_) | Self::Io(_) => (500, "Der Projektvorgang wurde nicht abgeschlossen."),
        }
    }
}
impl From<std::io::Error> for Failure {
    fn from(error: std::io::Error) -> Self {
        if error.kind() == std::io::ErrorKind::NotFound {
            Self::Missing
        } else {
            Self::Io(error)
        }
    }
}
impl From<transfer::Failure> for Failure {
    fn from(error: transfer::Failure) -> Self {
        match error {
            transfer::Failure::Value(detail) => Self::Value(detail),
            transfer::Failure::Io(error) => error.into(),
        }
    }
}
impl From<rustix::io::Errno> for Failure {
    fn from(error: rustix::io::Errno) -> Self {
        std::io::Error::from(error).into()
    }
}

/// JSON text as Python's `json.dumps` writes it, so files stay readable and comparable on both sides.
pub(crate) fn python(value: &serde_json::Value) -> String {
    crate::file_upload::python_ascii(&crate::file_upload::python_json(value))
}

/// `lumen-backend code-git-exec …`: returns only if the program could not be started.
pub fn git_exec(args: &[String]) -> std::io::Error {
    git::exec(args)
}

/// Feed a stream into a running digest.
pub(crate) fn hash_from(
    source: &mut impl std::io::Read,
    hash: &mut sha2::Sha256,
) -> std::io::Result<()> {
    use sha2::Digest;
    let mut buffer = vec![0; 65536];
    loop {
        let size = source.read(&mut buffer)?;
        if size == 0 {
            return Ok(());
        }
        hash.update(&buffer[..size]);
    }
}

/// One word of a POSIX shell command line, quoted as Python's `shlex.quote` does.
pub(crate) fn quote(word: &str) -> String {
    let plain = |c: char| c.is_ascii_alphanumeric() || "@%+=:,./-_".contains(c);
    if !word.is_empty() && word.chars().all(plain) {
        word.to_owned()
    } else {
        format!("'{}'", word.replace('\'', "'\"'\"'"))
    }
}

/// A shell command line from its words.
pub(crate) fn join(words: &[&str]) -> String {
    words
        .iter()
        .map(|word| quote(word))
        .collect::<Vec<_>>()
        .join(" ")
}

/// `lumen-backend code-ssh-command <command>`: one project job on the selected SSH target.
pub async fn ssh_command(command: String) -> i32 {
    ssh::command(command).await
}

/// `lumen-code-shell -c <command>`: the shell of the sandboxed engine.
pub async fn shell(args: &[String]) -> i32 {
    shell::run(args).await
}

/// `lumen-backend code-runtime`: the project runtime service.
pub async fn serve() -> Result<(), Box<dyn std::error::Error>> {
    service::serve().await
}

/// `lumen-backend code-runtime --health`: the container probe asks the running service with its own token.
pub async fn health() -> Result<(), Box<dyn std::error::Error>> {
    service::health().await
}
