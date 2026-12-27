use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    process::{Child, Command, Stdio},
    sync::{Mutex, PoisonError},
    thread,
    time::{Duration, Instant},
};

/// One test at a time. A program that another test is just starting holds this test's closed listener open until it
/// runs: a connection then reaches that listener and is reset, although the API has not even started.
static ALONE: Mutex<()> = Mutex::new(());

struct Running(Child);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// The API with a test database: `LUMEN_TEST_DATABASE_URL` names an empty PostgreSQL database the API may
/// migrate. Without it the tests that need a running API are skipped (the worker serves no HTTP).
fn database() -> Option<String> {
    let url = std::env::var("LUMEN_TEST_DATABASE_URL").ok();
    if url.is_none() {
        eprintln!("LUMEN_TEST_DATABASE_URL is not set: skipped");
    }
    url
}

fn start(database: &str) -> (Running, String) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap().to_string();
    drop(listener);
    let data = tempfile::tempdir().unwrap();
    let mut process = Running(
        Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
            .arg("api")
            .env("LUMEN_RUST_LISTEN", &address)
            .env("LUMEN_DATABASE_URL", database)
            .env("LUMEN_ORIGIN", "http://localhost")
            // The API refuses to start without its configuration key.
            .env(
                "LUMEN_SECRET_KEY",
                "synthetic-lifecycle-secret-key-of-32-characters",
            )
            .env("LUMEN_DATA", data.keep())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap(),
    );
    let deadline = Instant::now() + Duration::from_secs(30);
    // The API binds before it migrates the database. Only a served request
    // proves that it can handle traffic and observe shutdown signals.
    let stream = loop {
        if let Ok(stream) = TcpStream::connect(&address) {
            break stream;
        }
        assert!(
            process.0.try_wait().unwrap().is_none(),
            "process exited before readiness"
        );
        assert!(Instant::now() < deadline, "readiness timeout");
        thread::sleep(Duration::from_millis(10));
    };
    let ready = get(
        stream,
        "/readyz",
        deadline.saturating_duration_since(Instant::now()),
    );
    assert!(ready.starts_with("HTTP/1.1 204"), "API not ready");
    assert!(Instant::now() < deadline, "readiness timeout");
    (process, address)
}

fn request(address: &str, path: &str) -> String {
    get(
        TcpStream::connect(address).unwrap(),
        path,
        Duration::from_secs(2),
    )
}

fn get(mut stream: TcpStream, path: &str, timeout: Duration) -> String {
    stream.set_read_timeout(Some(timeout)).unwrap();
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut response = String::new();
    stream.read_to_string(&mut response).unwrap();
    response
}

#[test]
fn api_is_ready_and_signals_release_the_listener() {
    let _alone = ALONE.lock().unwrap_or_else(PoisonError::into_inner);
    let Some(database) = database() else { return };
    {
        for signal in ["-TERM", "-INT"] {
            let (mut process, address) = start(&database);
            assert!(request(&address, "/readyz").starts_with("HTTP/1.1 204"));
            assert!(request(&address, "/api/me").starts_with("HTTP/1.1 401"));
            assert!(
                Command::new("kill")
                    .args([signal, &process.0.id().to_string()])
                    .status()
                    .unwrap()
                    .success()
            );
            let deadline = Instant::now() + Duration::from_secs(3);
            loop {
                if let Some(exit) = process.0.try_wait().unwrap() {
                    assert!(exit.success());
                    break;
                }
                assert!(Instant::now() < deadline, "shutdown timeout");
                thread::sleep(Duration::from_millis(10));
            }
            assert!(
                TcpListener::bind(address).is_ok(),
                "listener survived process exit"
            );
        }
    }
}

#[test]
fn invalid_mode_or_listen_address_fails_without_starting() {
    let _alone = ALONE.lock().unwrap_or_else(PoisonError::into_inner);
    for (mode, address) in [("other", "127.0.0.1:8090"), ("api", "invalid")] {
        let output = Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
            .arg(mode)
            .env("LUMEN_RUST_LISTEN", address)
            .output()
            .unwrap();
        assert!(!output.status.success());
    }
    let output = Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
        .arg("api")
        .env_remove("LUMEN_DATABASE_URL")
        .env_remove("LUMEN_ORIGIN")
        .env("LUMEN_RUST_LISTEN", "127.0.0.1:0")
        .output()
        .unwrap();
    assert!(!output.status.success());
}

#[test]
fn incomplete_http_request_cannot_keep_the_process_alive() {
    let _alone = ALONE.lock().unwrap_or_else(PoisonError::into_inner);
    let Some(database) = database() else { return };
    let (mut process, address) = start(&database);
    let mut slow = TcpStream::connect(&address).unwrap();
    slow.write_all(b"GET /readyz HTTP/1.1\r\nHost:").unwrap();
    thread::sleep(Duration::from_millis(30));
    assert!(
        Command::new("kill")
            .args(["-TERM", &process.0.id().to_string()])
            .status()
            .unwrap()
            .success()
    );
    let deadline = Instant::now() + Duration::from_secs(12);
    while process.0.try_wait().unwrap().is_none() {
        assert!(
            Instant::now() < deadline,
            "incomplete request prevented bounded shutdown"
        );
        thread::sleep(Duration::from_millis(20));
    }
    drop(slow);
    assert!(TcpListener::bind(address).is_ok());
}
