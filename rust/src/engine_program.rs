//! The engine's program, OpenCode. An image built with it has it at `LUMEN_OPENCODE_BIN`. The public images are built
//! without it: it holds a part that is not free, so Lumen does not pass it on. There the API fetches it from its
//! authors into Lumen's data folder, `<code-runtime>/engine/<version>/opencode`. Only the API writes there (and the
//! update service, for the version it is about to install); the worker and the Code runtime only read. A file at that
//! place is whole: it is written beside it, checked, synced and renamed.
use crate::{
    api::ApiError,
    memory_encoder::sha256,
    memory_install::{self, Broke},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, Read, Write},
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    sync::{LazyLock, Mutex},
    time::Duration,
};

/// The file of a release as its authors name it: the one downloaded, and the one a person may lay into the folder.
const ARCHIVE: &str = "opencode-linux-x64-baseline.tar.gz";

/// The kinds of a task whose run is a run of the engine; speech and photos have programs of their own. A PDF is laid
/// out by one, and its text is translated by the engine.
pub(crate) const KINDS: [&str; 3] = ["assistant", "text_transform", "compose_pdf"];

/// Said where a person waits and nothing can be queued for her. The page says how far it is (`status`).
pub(crate) const WAITING: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "OpenCode ist noch nicht heruntergeladen. Lumen versucht es weiter; bitte später noch einmal versuchen.",
);

/// What `deploy/engine/upstream.json` fixes about the program, and where it comes from.
#[derive(Deserialize)]
struct Pin {
    version: String,
    release: Release,
    #[serde(default)]
    url: Option<String>,
}
#[derive(Deserialize)]
struct Release {
    archive_bytes: u64,
    archive_sha256: String,
    binary_bytes: u64,
    binary_sha256: String,
}

static PIN: LazyLock<Pin> = LazyLock::new(pin);

fn pin() -> Pin {
    // A test build fetches nothing from the Internet: only what a test names, from a server of its own.
    #[cfg(debug_assertions)]
    if let Ok(named) = std::env::var("LUMEN_TEST_OPENCODE") {
        return serde_json::from_str(&named).expect("LUMEN_TEST_OPENCODE");
    }
    let mut pin: Pin = serde_json::from_str(include_str!("../../deploy/engine/upstream.json"))
        .expect("deploy/engine/upstream.json");
    if !cfg!(debug_assertions) {
        pin.url = Some(format!(
            "https://github.com/anomalyco/opencode/releases/download/v{}/{ARCHIVE}",
            pin.version
        ));
    }
    pin
}

/// Beside the key of the Code runtime: the one folder of the data that its container sees, read only.
fn engines() -> PathBuf {
    let folder = match std::env::var_os("LUMEN_CODE_RUNTIME_TOKEN_FILE") {
        Some(file) => Path::new(&file)
            .parent()
            .unwrap_or(Path::new("."))
            .to_owned(),
        None => {
            PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()))
                .join("code-runtime")
        }
    };
    std::path::absolute(folder.join("engine")).unwrap_or_default()
}

fn fetched() -> PathBuf {
    engines().join(&PIN.version).join("opencode")
}

/// The program that came with this installation: the image's, or one on the PATH of a server run from its source.
fn carried() -> Option<PathBuf> {
    match std::env::var_os("LUMEN_OPENCODE_BIN").map(PathBuf::from) {
        Some(named) => named.is_file().then_some(named),
        None => std::env::var_os("PATH").and_then(|path| {
            std::env::split_paths(&path)
                .map(|folder| folder.join("opencode"))
                .find(|program| program.is_file())
        }),
    }
}

/// The program to start; `None` while it is still being fetched.
pub(crate) fn binary() -> Option<PathBuf> {
    carried().or_else(|| Some(fetched()).filter(|program| program.is_file()))
}

/// The Code runtime's: the image's at its fixed place, else the fetched one; nothing that happens to be on a PATH.
pub(crate) fn in_runtime() -> Option<PathBuf> {
    let image = std::env::var_os("LUMEN_OPENCODE_BIN")
        .map_or_else(|| PathBuf::from("/usr/local/bin/opencode"), PathBuf::from);
    [image, fetched()]
        .into_iter()
        .find(|program| program.is_file())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Cause {
    /// No way out of the server.
    Network,
    /// GitHub does not give the file.
    Github,
    /// It gave another one than the pinned one: said like `Github`, and left alone for an hour.
    Wrong,
    Space,
    /// Lumen cannot write its folder, or no program starts from it.
    Folder,
    /// The archive laid into the folder is another one.
    File,
}
impl Cause {
    fn name(self) -> &'static str {
        match self {
            Self::Network => "network",
            Self::Github | Self::Wrong => "github",
            Self::Space => "space",
            Self::Folder => "folder",
            Self::File => "file",
        }
    }
}

/// How far the API's fetch is, and why the last attempt failed.
static PROGRESS: Mutex<(u64, Option<Cause>)> = Mutex::new((0, None));

fn progress(percent: u64, cause: Option<Cause>) {
    if let Ok(mut now) = PROGRESS.lock() {
        *now = (percent, cause);
    }
}

/// For the pages of a server that is still fetching; `None` once the program is there.
pub(crate) fn status() -> Option<Value> {
    if binary().is_some() {
        return None;
    }
    let (percent, cause) = *PROGRESS.lock().ok()?;
    Some(match cause {
        // With the version a file laid there by hand has to have: the sentence names it.
        Some(cause) => json!({"cause": cause.name(), "version": PIN.version}),
        None => json!({"percent": percent}),
    })
}

fn disk(error: io::Error) -> Cause {
    match error.kind() {
        io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded => Cause::Space,
        _ => Cause::Folder,
    }
}

/// Whether the file is exactly the pinned one; read beside the runtime's threads.
async fn whole(path: &Path, bytes: u64, digest: &str) -> bool {
    let (path, digest) = (path.to_owned(), digest.to_owned());
    tokio::task::spawn_blocking(move || {
        fs::metadata(&path).is_ok_and(|found| found.is_file() && found.len() == bytes)
            && sha256(&path).is_ok_and(|found| found == digest)
    })
    .await
    .unwrap_or(false)
}

/// Exactly the one file `opencode`, of the pinned size and digest, as `deploy/engine/build-engine.py` takes it.
fn extract(archive: &Path, target: &Path, bytes: u64, digest: &str) -> Result<(), Cause> {
    let mut bundle = tar::Archive::new(flate2::read::GzDecoder::new(
        fs::File::open(archive).map_err(disk)?,
    ));
    let mut entries = bundle.entries().map_err(|_| Cause::Wrong)?;
    let mut entry = entries.next().and_then(Result::ok).ok_or(Cause::Wrong)?;
    if entry.path_bytes().as_ref() != b"opencode"
        || !entry.header().entry_type().is_file()
        || entry.size() != bytes
    {
        return Err(Cause::Wrong);
    }
    let folder = target.parent().ok_or(Cause::Folder)?;
    let mut file = tempfile::Builder::new()
        .prefix(".download-")
        .tempfile_in(folder)
        .map_err(disk)?;
    let (mut hash, mut block) = (Sha256::new(), vec![0; 1 << 20]);
    loop {
        let size = entry.read(&mut block).map_err(|_| Cause::Wrong)?;
        if size == 0 {
            break;
        }
        hash.update(&block[..size]);
        file.write_all(&block[..size]).map_err(disk)?;
    }
    let found: String = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
    if found != digest || entries.next().is_some() {
        return Err(Cause::Wrong);
    }
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o755))
        .and_then(|()| file.as_file().sync_all())
        .map_err(disk)?;
    // Closed before it gets its name: the system starts no file that somebody still has open for writing.
    file.into_temp_path()
        .persist(target)
        .map_err(|error| disk(error.error))?;
    fs::File::open(folder)
        .and_then(|folder| folder.sync_all())
        .map_err(disk)
}

async fn unpack(archive: &Path, target: &Path, release: &Release) -> Result<(), Cause> {
    let (archive, target) = (archive.to_owned(), target.to_owned());
    let (bytes, digest) = (release.binary_bytes, release.binary_sha256.clone());
    tokio::task::spawn_blocking(move || extract(&archive, &target, bytes, &digest))
        .await
        .unwrap_or(Err(Cause::Folder))
}

/// Redirects are followed as GitHub gives them, to its file servers, but never away from https. A test names a local
/// server of its own, which may send to itself.
fn client(home: &reqwest::Url) -> Result<reqwest::Client, Broke> {
    let origin = home.origin();
    memory_install::client(
        reqwest::redirect::Policy::custom(move |attempt| {
            if attempt.previous().len() > 5 {
                attempt.error("too many redirects")
            } else if attempt.url().scheme() != "https" && attempt.url().origin() != origin {
                attempt.error("a redirect away from https")
            } else {
                attempt.follow()
            }
        }),
        home.scheme() == "https",
    )
}

async fn download(
    pin: &Pin,
    folder: &Path,
    target: &Path,
    heard: impl FnMut(u64),
) -> Result<(), Cause> {
    let url = pin.url.as_deref().ok_or(Cause::Network)?;
    let release = &pin.release;
    // The archive and the program lie there side by side for a moment.
    let free = rustix::fs::statvfs(folder).map_err(|error| disk(error.into()))?;
    if free.f_bavail.saturating_mul(free.f_frsize)
        < release.archive_bytes.saturating_add(release.binary_bytes)
    {
        return Err(Cause::Space);
    }
    let cause = |broke| match broke {
        Broke::Line => Cause::Network,
        Broke::Answer => Cause::Github,
        Broke::Wrong => Cause::Wrong,
        Broke::Disk(error) => disk(error),
    };
    let home = reqwest::Url::parse(url).map_err(|_| Cause::Network)?;
    let archive = memory_install::download(
        &client(&home).map_err(cause)?,
        url,
        release.archive_bytes,
        &release.archive_sha256,
        folder,
        heard,
    )
    .await
    .map_err(cause)?;
    unpack(archive.path(), target, release).await
}

/// Half written files of a process that was stopped; one that is being written changes all the time.
fn leftovers(folder: &Path) {
    for entry in fs::read_dir(folder).into_iter().flatten().flatten() {
        let old = entry
            .metadata()
            .and_then(|found| found.modified())
            .is_ok_and(|at| at.elapsed().is_ok_and(|age| age > Duration::from_secs(600)));
        if old
            && entry
                .file_name()
                .to_string_lossy()
                .starts_with(".download-")
        {
            let _ = fs::remove_file(entry.path());
        }
    }
}

/// The pinned program in `engines`, checked: what is there already, else from the archive laid there by hand (a
/// server without Internet), else from its authors.
async fn ensure(engines: &Path, pin: &Pin, heard: impl FnMut(u64)) -> Result<(), Cause> {
    let folder = engines.join(&pin.version);
    fs::create_dir_all(&folder).map_err(disk)?;
    // On a volume mounted `noexec` the file would lie there whole and never start.
    let volume = rustix::fs::statvfs(&folder).map_err(|error| disk(error.into()))?;
    if volume
        .f_flag
        .contains(rustix::fs::StatVfsMountFlags::NOEXEC)
    {
        return Err(Cause::Folder);
    }
    leftovers(&folder);
    let target = folder.join("opencode");
    let release = &pin.release;
    if target.is_file() {
        if whole(&target, release.binary_bytes, &release.binary_sha256).await {
            // One laid there by hand may belong to somebody else: rights are only set where they are missing.
            return match fs::metadata(&target) {
                Ok(found) if found.permissions().mode() & 0o111 == 0o111 => Ok(()),
                _ => fs::set_permissions(&target, fs::Permissions::from_mode(0o755)).map_err(disk),
            };
        }
        // What is not the pinned program is never started.
        fs::remove_file(&target).map_err(disk)?;
    }
    let laid = engines.join(ARCHIVE);
    let given = laid.is_file();
    if given && whole(&laid, release.archive_bytes, &release.archive_sha256).await {
        return unpack(&laid, &target, release).await;
    }
    // Another file than the pinned one stays another one for a while, and it is long: whoever asks, the API again and
    // again or the update service every minute, it is not downloaded again for an hour.
    let wrong = folder.join(".wrong");
    let lately = wrong
        .metadata()
        .and_then(|found| found.modified())
        .is_ok_and(|at| {
            at.elapsed()
                .is_ok_and(|age| age < Duration::from_secs(3600))
        });
    let got = if lately {
        Err(Cause::Wrong)
    } else {
        let got = download(pin, &folder, &target, heard).await;
        if got == Err(Cause::Wrong) {
            let _ = fs::write(&wrong, &pin.version);
        }
        got
    };
    got.map_err(|cause| match cause {
        // Then the file she laid there is what she can do something about.
        Cause::Network | Cause::Github | Cause::Wrong if given => Cause::File,
        cause => cause,
    })
}

/// The version this server ran before stays for the way back; older ones go, also one that was only ever fetched for
/// an update that never came. `used` notes the one it ran last. A newer one was fetched for an update to come.
fn tidy(engines: &Path, version: &str) {
    let number = |name: &str| {
        name.split('.')
            .map(|part| part.parse::<u64>().ok())
            .collect::<Option<Vec<_>>>()
    };
    let note = engines.join("used");
    let before = fs::read_to_string(&note).unwrap_or_default();
    if before == version {
        return;
    }
    // Without a note nothing goes: which one ran before is not known.
    if let (Some(own), Some(_), Ok(found)) =
        (number(version), number(&before), fs::read_dir(engines))
    {
        for entry in found.flatten() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if name != before && number(&name).is_some_and(|of| of < own) {
                let _ = fs::remove_dir_all(entry.path());
            }
        }
    }
    let _ = fs::write(note, version);
}

/// The API's part, for as long as it runs: fetch what is missing and keep trying.
pub async fn keep() {
    if carried().is_some() {
        return;
    }
    let (mut ready, mut pause) = (false, 15);
    loop {
        // Checked once after the start; after that only a file that went away is fetched again.
        if !ready || !fetched().is_file() {
            let total = PIN.release.archive_bytes.max(1);
            // A new attempt keeps saying why the last one failed until it gets something.
            let heard = |got: u64| progress(got * 100 / total, None);
            match ensure(&engines(), &PIN, heard).await {
                Ok(()) => {
                    (ready, pause) = (true, 15);
                    progress(0, None);
                    tidy(&engines(), &PIN.version);
                    eprintln!("lumen.engine.program: OpenCode {} is ready", PIN.version);
                }
                Err(cause) => {
                    progress(0, Some(cause));
                    eprintln!(
                        "lumen.engine.program: not fetched ({}), again in {pause} s",
                        cause.name()
                    );
                    tokio::time::sleep(Duration::from_secs(pause)).await;
                    pause = (pause * 2).min(300);
                    continue;
                }
            }
        }
        tokio::time::sleep(Duration::from_secs(15)).await;
    }
}

/// `lumen-backend engine-fetch`: the update service has the next version's program fetched before it switches. Prints
/// nothing once it is there, else why not, as one word.
pub async fn fetch() {
    if carried().is_none()
        && let Err(cause) = ensure(&engines(), &PIN, |_| {}).await
    {
        println!("{}", cause.name());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader},
        net::TcpListener,
        sync::Arc,
    };

    /// A local server that answers the n-th request with `answer(n)`: the bytes of the whole response.
    fn serve(answer: impl Fn(usize) -> Vec<u8> + Send + 'static) -> (String, Arc<Mutex<usize>>) {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let asked = Arc::new(Mutex::new(0));
        let count = asked.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                let mut lines = BufReader::new(stream.try_clone().unwrap()).lines();
                while lines
                    .next()
                    .is_some_and(|line| !line.unwrap_or_default().is_empty())
                {}
                let number = {
                    let mut count = count.lock().unwrap();
                    *count += 1;
                    *count - 1
                };
                let _ = stream.write_all(&answer(number));
            }
        });
        (address, asked)
    }

    fn ok(body: &[u8]) -> Vec<u8> {
        let mut answer = format!(
            "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        )
        .into_bytes();
        answer.extend(body);
        answer
    }

    fn moved(to: &str) -> Vec<u8> {
        format!(
            "HTTP/1.1 302 Found\r\nLocation: {to}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )
        .into_bytes()
    }

    const PROGRAM: &[u8] = b"#!/bin/sh\necho stand-in\n";

    fn packed(members: &[(&str, &[u8])]) -> Vec<u8> {
        let mut bundle = tar::Builder::new(flate2::write::GzEncoder::new(
            Vec::new(),
            flate2::Compression::default(),
        ));
        for (name, data) in members {
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o755);
            bundle.append_data(&mut header, name, *data).unwrap();
        }
        bundle.into_inner().unwrap().finish().unwrap()
    }

    fn digest(data: &[u8]) -> String {
        Sha256::digest(data)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect()
    }

    fn pinned(archive: &[u8], url: Option<String>) -> Pin {
        Pin {
            version: "1.2.3".into(),
            release: Release {
                archive_bytes: archive.len() as u64,
                archive_sha256: digest(archive),
                binary_bytes: PROGRAM.len() as u64,
                binary_sha256: digest(PROGRAM),
            },
            url,
        }
    }

    fn names(folder: &Path) -> Vec<String> {
        let mut names: Vec<_> = fs::read_dir(folder)
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    fn program(engines: &Path) -> Option<Vec<u8>> {
        fs::read(engines.join("1.2.3/opencode")).ok()
    }

    async fn run(engines: &Path, pin: &Pin) -> Result<(), Cause> {
        ensure(engines, pin, |_| {}).await
    }

    #[tokio::test]
    async fn fetches_the_pinned_program_and_only_once() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let served = archive.clone();
        let (address, asked) = serve(move |_| ok(&served));
        let pin = pinned(&archive, Some(format!("{address}/a")));
        let root = tempfile::tempdir().unwrap();
        let mut heard = Vec::new();
        ensure(root.path(), &pin, |got| heard.push(got))
            .await
            .unwrap();
        assert_eq!(program(root.path()).unwrap(), PROGRAM);
        assert_eq!(heard.last(), Some(&(archive.len() as u64)));
        let folder = root.path().join("1.2.3");
        assert_eq!(names(&folder), ["opencode"]);
        let mode = fs::metadata(folder.join("opencode"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o755);
        run(root.path(), &pin).await.unwrap();
        assert_eq!(*asked.lock().unwrap(), 1);
    }

    #[tokio::test]
    async fn more_bytes_or_other_bytes_than_pinned_are_no_program() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let mut longer = archive.clone();
        longer.extend([0; 100]);
        let mut other = archive.clone();
        *other.last_mut().unwrap() ^= 1;
        for served in [longer, other] {
            let (address, _) = serve(move |_| ok(&served));
            let pin = pinned(&archive, Some(format!("{address}/a")));
            let root = tempfile::tempdir().unwrap();
            assert_eq!(run(root.path(), &pin).await, Err(Cause::Wrong));
            assert_eq!(names(&root.path().join("1.2.3")), [".wrong"]);
        }
    }

    #[tokio::test]
    async fn a_download_that_broke_off_is_right_the_next_time() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let served = archive.clone();
        let (address, _) = serve(move |number| {
            let mut answer = ok(&served);
            if number == 0 {
                answer.truncate(answer.len() - served.len() / 2);
            }
            answer
        });
        let pin = pinned(&archive, Some(format!("{address}/a")));
        let root = tempfile::tempdir().unwrap();
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Network));
        assert_eq!(names(&root.path().join("1.2.3")), [""; 0]);
        run(root.path(), &pin).await.unwrap();
        assert_eq!(program(root.path()).unwrap(), PROGRAM);
    }

    #[tokio::test]
    async fn an_archive_with_anything_else_is_refused() {
        for members in [
            vec![("opencode", PROGRAM), ("extra", &b"x"[..])],
            vec![("extra", &b"x"[..]), ("opencode", PROGRAM)],
            vec![("bin/opencode", PROGRAM)],
            vec![("opencode", &b"another program of others"[..])],
        ] {
            let archive = packed(&members);
            let served = archive.clone();
            let (address, _) = serve(move |_| ok(&served));
            let pin = pinned(&archive, Some(format!("{address}/a")));
            let root = tempfile::tempdir().unwrap();
            assert_eq!(run(root.path(), &pin).await, Err(Cause::Wrong));
            assert_eq!(names(&root.path().join("1.2.3")), [".wrong"]);
        }
    }

    #[tokio::test]
    async fn a_redirect_is_followed_but_not_away_from_https() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let served = archive.clone();
        let (address, _) = serve(move |number| match number {
            0 => moved("/there"),
            _ => ok(&served),
        });
        let pin = pinned(&archive, Some(format!("{address}/a")));
        let root = tempfile::tempdir().unwrap();
        run(root.path(), &pin).await.unwrap();

        let served = archive.clone();
        let (elsewhere, asked) = serve(move |_| ok(&served));
        let (address, _) = serve(move |_| moved(&format!("{elsewhere}/a")));
        let pin = pinned(&archive, Some(format!("{address}/a")));
        let root = tempfile::tempdir().unwrap();
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Github));
        assert_eq!(*asked.lock().unwrap(), 0);
        assert!(program(root.path()).is_none());
    }

    #[tokio::test]
    async fn no_answer_no_file_and_no_room_say_why() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let root = tempfile::tempdir().unwrap();
        let nobody = TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap();
        let _ = rustls::crypto::ring::default_provider().install_default();
        let mut pin = pinned(&archive, Some(format!("http://{nobody}/a")));
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Network));
        let (address, _) = serve(|_| {
            b"HTTP/1.1 503 Busy\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".to_vec()
        });
        pin.url = Some(format!("{address}/a"));
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Github));
        // A page of a proxy in place of the file is an answer too.
        let (address, _) = serve(|_| ok(b"blocked"));
        pin.url = Some(format!("{address}/a"));
        assert_eq!(run(root.path(), &pin).await.unwrap_err().name(), "github");
        pin.release.binary_bytes = u64::MAX / 2;
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Space));
    }

    #[tokio::test]
    async fn an_archive_laid_into_the_folder_is_checked_and_used() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let pin = pinned(&archive, None);
        let root = tempfile::tempdir().unwrap();
        fs::write(root.path().join(ARCHIVE), b"another file").unwrap();
        assert_eq!(run(root.path(), &pin).await, Err(Cause::File));
        assert!(program(root.path()).is_none());
        fs::write(root.path().join(ARCHIVE), &archive).unwrap();
        run(root.path(), &pin).await.unwrap();
        assert_eq!(program(root.path()).unwrap(), PROGRAM);
        // A program at its place that is not the pinned one never stays there.
        fs::remove_file(root.path().join(ARCHIVE)).unwrap();
        fs::write(root.path().join("1.2.3/opencode"), b"something else").unwrap();
        assert_eq!(run(root.path(), &pin).await, Err(Cause::Network));
        assert!(program(root.path()).is_none());
        // An archive left from an earlier version holds nothing up: the pinned one is fetched.
        let served = archive.clone();
        let (address, _) = serve(move |_| ok(&served));
        fs::write(
            root.path().join(ARCHIVE),
            b"the archive of an earlier version",
        )
        .unwrap();
        run(root.path(), &pinned(&archive, Some(format!("{address}/a"))))
            .await
            .unwrap();
        assert_eq!(program(root.path()).unwrap(), PROGRAM);
    }

    #[tokio::test]
    async fn another_file_than_the_pinned_one_is_not_asked_for_again_for_an_hour() {
        let archive = packed(&[("opencode", PROGRAM)]);
        let mut other = archive.clone();
        *other.last_mut().unwrap() ^= 1;
        let (address, asked) = serve(move |_| ok(&other));
        let pin = pinned(&archive, Some(format!("{address}/a")));
        let root = tempfile::tempdir().unwrap();
        // The API tries again and again, the update service every minute: the whole archive each time.
        for _ in 0..3 {
            assert_eq!(run(root.path(), &pin).await.unwrap_err().name(), "github");
        }
        assert_eq!(*asked.lock().unwrap(), 1);
        fs::File::options()
            .write(true)
            .open(root.path().join("1.2.3/.wrong"))
            .unwrap()
            .set_modified(std::time::SystemTime::now() - Duration::from_secs(3601))
            .unwrap();
        assert!(run(root.path(), &pin).await.is_err());
        assert_eq!(*asked.lock().unwrap(), 2);
        // The right one laid there by hand is taken at once.
        fs::write(root.path().join(ARCHIVE), &archive).unwrap();
        run(root.path(), &pin).await.unwrap();
        assert_eq!(program(root.path()).unwrap(), PROGRAM);
    }

    #[test]
    fn the_version_used_before_stays_also_beside_one_that_was_only_fetched() {
        let root = tempfile::tempdir().unwrap();
        let fetched = |versions: &[&str]| {
            for version in versions {
                fs::create_dir(root.path().join(version)).unwrap();
            }
        };
        fetched(&["2.4.6", "kept"]);
        tidy(root.path(), "2.4.6");
        // 2.6.7 comes for an update that is never installed; 2.6.8 is, and the server starts twice.
        fetched(&["2.6.7", "2.6.8"]);
        tidy(root.path(), "2.6.8");
        tidy(root.path(), "2.6.8");
        assert_eq!(names(root.path()), ["2.4.6", "2.6.8", "kept", "used"]);
        // The next one: the way back goes to 2.6.8 now, and a newer one for an update to come stays.
        fetched(&["2.6.10", "3.0.0"]);
        tidy(root.path(), "2.6.10");
        assert_eq!(
            names(root.path()),
            ["2.6.10", "2.6.8", "3.0.0", "kept", "used"]
        );
    }

    #[test]
    fn the_build_pins_what_upstream_json_pins() {
        let pin = pin();
        assert!(!pin.version.is_empty() && pin.release.binary_sha256.len() == 64);
        // Only a release build knows the address: a test build never asks GitHub.
        assert!(std::env::var_os("LUMEN_TEST_OPENCODE").is_some() || pin.url.is_none());
    }
}
