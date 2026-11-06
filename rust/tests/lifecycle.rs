use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

struct Running(Child);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn start(mode: &str) -> (Running, String) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap().to_string();
    drop(listener);
    let mut process = Running(
        Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
            .arg(mode)
            .env("LUMEN_RUST_LISTEN", &address)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap(),
    );
    let deadline = Instant::now() + Duration::from_secs(5);
    while TcpStream::connect(&address).is_err() {
        assert!(
            process.0.try_wait().unwrap().is_none(),
            "process exited before readiness"
        );
        assert!(Instant::now() < deadline, "readiness timeout");
        thread::sleep(Duration::from_millis(10));
    }
    (process, address)
}

fn request(address: &str, path: &str) -> String {
    let mut stream = TcpStream::connect(address).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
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
fn worker_is_ready_and_signals_release_the_listener() {
    for mode in ["worker"] {
        for signal in ["-TERM", "-INT"] {
            let (mut process, address) = start(mode);
            assert!(request(&address, "/readyz").starts_with("HTTP/1.1 204"));
            assert!(request(&address, "/api/drive/browse").starts_with("HTTP/1.1 404"));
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
    let (mut process, address) = start("worker");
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
