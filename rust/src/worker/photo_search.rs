//! One isolated text encoder per installation. The queue belongs to the worker,
//! so paging from short-lived tool processes also shares the last 64 answers.
use super::encoder;
use crate::photo_vector::{self, Reply, SOCKET, Unavailable, Unavailable::*};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{collections::VecDeque, path::Path, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::UnixStream,
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::{mpsc, oneshot, watch},
    time::timeout,
};

const IDLE: Duration = Duration::from_secs(600);
const STEP: Duration = Duration::from_secs(180);

fn command(dir: &Path, models: &Path) -> Result<Command, Unavailable> {
    if !["tokenizer.json", "token_table.bin", "text_model_n8b32.onnx"]
        .iter()
        .all(|name| models.join(name).is_file())
    {
        return Err(ModelMissing);
    }
    let launcher = std::env::current_exe().map_err(|_| Failed)?;
    let ai = std::env::var("LUMEN_PHOTO_AI_BIN")
        .unwrap_or_else(|_| "/usr/local/bin/lumen-photo-ai".into());
    let runtime = std::env::var("LUMEN_ONNX_RUNTIME")
        .unwrap_or_else(|_| "/opt/onnxruntime/libonnxruntime.so.1.30.0".into());
    Ok(crate::photo_codec::model_command(
        launcher.to_str().ok_or(Failed)?,
        dir.to_str().ok_or(Failed)?,
        "text",
        [&ai, models.to_str().ok_or(Failed)?, &runtime],
        [1 << 20, 3600],
    ))
}

struct Process {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    _scratch: tempfile::TempDir,
}

impl Process {
    async fn start(
        make: impl FnOnce(&Path) -> Result<Command, Unavailable>,
    ) -> Result<Self, Unavailable> {
        let failed = |error| {
            eprintln!("lumen-backend photo search: could not start encoder: {error}");
            Failed
        };
        let dir = tempfile::tempdir().map_err(failed)?;
        let mut child = make(dir.path())?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .kill_on_drop(true)
            .spawn()
            .map_err(failed)?;
        let mut process = Self {
            input: child.stdin.take().ok_or(Failed)?,
            output: BufReader::new(child.stdout.take().ok_or(Failed)?),
            child,
            _scratch: dir,
        };
        if !matches!(process.line().await, Ok(line) if line == b"ready\n") {
            eprintln!(
                "lumen-backend photo search: encoder did not report ready ({:?})",
                process.child.try_wait()
            );
            return Err(Failed);
        }
        Ok(process)
    }

    async fn line(&mut self) -> Result<Vec<u8>, Unavailable> {
        let mut line = Vec::new();
        (&mut self.output)
            .take(1 << 20)
            .read_until(b'\n', &mut line)
            .await
            .map_err(|_| Failed)?;
        if !line.ends_with(b"\n") {
            return Err(Failed);
        }
        Ok(line)
    }

    async fn embed(&mut self, text: &str) -> Reply {
        let id = uuid::Uuid::new_v4();
        self.input
            .write_all(format!("{id} {}\n", json!(text)).as_bytes())
            .await
            .map_err(|_| Failed)?;
        let line = self.line().await?;
        let raw = line
            .strip_prefix(format!("{id} ").as_bytes())
            .ok_or(Failed)?;
        let mut result: Value = serde_json::from_slice(raw).map_err(|_| Failed)?;
        photo_vector::vector(result["vector"].take())
    }
}

struct Call {
    text: Option<String>,
    reply: oneshot::Sender<Reply>,
}

async fn run(
    mut queue: mpsc::UnboundedReceiver<Call>,
    start: impl Fn(&Path) -> Result<Command, Unavailable>,
    idle: Duration,
) {
    let mut process: Option<Process> = None;
    let mut failed_start = false;
    let mut cache: VecDeque<([u8; 32], Vec<f32>)> = VecDeque::new();
    loop {
        let call = match timeout(idle, queue.recv()).await {
            Ok(Some(call)) => call,
            Ok(None) => return,
            Err(_) => {
                if let Some(mut model) = process.take() {
                    let _ = model.child.kill().await;
                }
                continue;
            }
        };
        if call.reply.is_closed() {
            continue;
        }
        if failed_start {
            failed_start = call.reply.send(Err(Failed)).is_err();
            continue;
        }
        if process
            .as_mut()
            .is_some_and(|m| !matches!(m.child.try_wait(), Ok(None)))
        {
            process = None;
        }
        if process.is_none() {
            match timeout(STEP, Process::start(&start))
                .await
                .unwrap_or_else(|_| {
                    eprintln!("lumen-backend photo search: encoder startup timed out");
                    Err(Failed)
                }) {
                Ok(child) => process = Some(child),
                Err(error) => {
                    // A caller that timed out during startup only saw Starting.
                    failed_start = matches!(call.reply.send(Err(error)), Err(Err(Failed)));
                    continue;
                }
            }
        }
        // Loading and inference finish even if this caller's deadline passes.
        if call.reply.is_closed() {
            continue;
        }
        let Some(text) = call.text else {
            let _ = call.reply.send(Ok(Vec::new()));
            continue;
        };
        let key: [u8; 32] = Sha256::digest(text.as_bytes()).into();
        let reply = if let Some(i) = cache.iter().position(|(k, _)| *k == key) {
            Ok(cache.remove(i).unwrap().1)
        } else {
            let model = process.as_mut().unwrap();
            timeout(STEP, model.embed(&text))
                .await
                .unwrap_or(Err(Failed))
        };
        if let Ok(v) = &reply {
            cache.push_front((key, v.clone()));
            cache.truncate(64);
        } else if let Some(mut model) = process.take() {
            let _ = model.child.kill().await;
        }
        let _ = call.reply.send(reply);
    }
}

async fn answer(rx: oneshot::Receiver<Reply>, wait: Duration) -> Reply {
    timeout(wait, rx)
        .await
        .map_err(|_| Starting)?
        .unwrap_or(Err(Failed))
}

async fn client(mut socket: UnixStream, queue: mpsc::UnboundedSender<Call>) {
    if !socket
        .peer_cred()
        .is_ok_and(|peer| peer.uid() == rustix::process::getuid().as_raw())
    {
        return;
    }
    let Ok(Ok((request, wait))) =
        timeout(Duration::from_secs(3), encoder::read_request(&mut socket)).await
    else {
        return;
    };
    if wait.is_zero() {
        let _ = encoder::respond(&mut socket, &json!({"state": Starting})).await;
        return;
    }
    let text = match request["op"].as_str() {
        Some("warm") => None,
        Some("embed") => {
            let Some(text) = request["text"].as_str() else {
                return;
            };
            Some(text.to_owned())
        }
        _ => return,
    };
    let (reply, receive) = oneshot::channel();
    if queue.send(Call { text, reply }).is_err() {
        return;
    }
    let result = tokio::select! {
        _ = socket.read_u8() => return,
        reply = answer(receive,wait) => reply,
    };
    let response = match result {
        Ok(v) if v.is_empty() => json!({"state":"ready"}),
        Ok(v) => json!({"state":"ready","vector":v}),
        Err(error) => json!({"state":error}),
    };
    let _ = encoder::respond(&mut socket, &response).await;
}

async fn serve(socket: &encoder::Socket) {
    let (sender, receiver) = mpsc::unbounded_channel();
    let mut clients = tokio::task::JoinSet::new();
    let worker = run(
        receiver,
        |dir| command(dir, Path::new("/opt/photo-search-models")),
        IDLE,
    );
    tokio::pin!(worker);
    loop {
        tokio::select! {
            _ = &mut worker => return,
            _ = clients.join_next(), if !clients.is_empty() => {},
            accepted = socket.listener.accept() => {
                let Ok((socket,_)) = accepted else {return};
                clients.spawn(client(socket,sender.clone()));
            }
        }
    }
}

pub(super) async fn supervise(mut stopped: watch::Receiver<bool>) {
    let service = async {
        loop {
            match encoder::bind(&crate::memory_model::data(), SOCKET) {
                Ok(Some(socket)) => serve(&socket).await,
                Ok(None) => {}
                Err(error) => eprintln!("lumen-backend photo search: {error}"),
            }
            tokio::time::sleep(Duration::from_secs(30)).await;
        }
    };
    tokio::select! {
        _ = service => {},
        _ = stopped.wait_for(|stop| *stop) => {},
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    const WAIT: Duration = Duration::from_secs(5);

    fn vector(index: usize) -> Vec<f32> {
        let mut v = vec![0.; 768];
        v[index] = 1.;
        v
    }

    struct Test {
        data: tempfile::TempDir,
        sender: mpsc::UnboundedSender<Call>,
    }

    impl Test {
        fn new(setup: &str, idle: Duration) -> Self {
            let data = tempfile::tempdir().unwrap();
            let root = data.path().to_owned();
            let script = format!(
                r#"
                echo $$ >> starts
                {setup}
                echo ready
                while read -r id text; do
                    echo "$text" >> queries
                    case "$text" in
                        '"crash"') exit 1 ;;
                        '"a"') v='{}';;
                        *) v='{}';;
                    esac
                    printf '%s {{"vector":%s}}\n' "$id" "$v"
                    if [ "$text" = '"quit"' ]; then exit 1; fi
                done
            "#,
                json!(vector(0)),
                json!(vector(1))
            );
            let (sender, receiver) = mpsc::unbounded_channel();
            tokio::spawn(run(
                receiver,
                move |_| {
                    let mut command = Command::new("sh");
                    command.current_dir(&root).arg("-c").arg(&script);
                    Ok(command)
                },
                idle,
            ));
            Self { data, sender }
        }

        fn send(&self, text: &str) -> oneshot::Receiver<Reply> {
            let (reply, receive) = oneshot::channel();
            self.sender
                .send(Call {
                    text: Some(text.into()),
                    reply,
                })
                .unwrap();
            receive
        }

        async fn ask(&self, text: &str) -> Reply {
            answer(self.send(text), WAIT).await
        }

        fn starts(&self) -> String {
            fs::read_to_string(self.data.path().join("starts")).unwrap_or_default()
        }
    }

    #[tokio::test]
    async fn socket_warms_once_and_expired_searches_do_not_run() {
        let test = Test::new("", WAIT);
        let socket = encoder::bind(test.data.path(), SOCKET).unwrap().unwrap();
        assert!(encoder::bind(test.data.path(), SOCKET).unwrap().is_none());
        let call = async |request, wait| {
            let exchange = crate::memory_model::exchange(test.data.path(), SOCKET, request, wait);
            let accept = async {
                let (stream, _) = socket.listener.accept().await.unwrap();
                client(stream, test.sender.clone()).await;
            };
            tokio::join!(exchange, accept).0.unwrap()
        };
        let warm = call(json!({"op":"warm"}), WAIT).await;
        assert_eq!(warm["state"], "ready");
        assert_eq!(test.starts().lines().count(), 1);
        assert!(!test.data.path().join("queries").exists());
        let expired = call(json!({"op":"embed","text":"crash"}), Duration::ZERO).await;
        assert_eq!(expired["state"], "starting");
        let query = call(json!({"op":"embed","text":"a"}), WAIT).await;
        assert_eq!(query["vector"], json!(vector(0)));
        assert_eq!(test.starts().lines().count(), 1);
    }

    #[tokio::test]
    async fn concurrent_queries_have_their_own_answers_and_paging_reuses_them() {
        let test = Test::new("", WAIT);
        let (a, b) = tokio::join!(test.ask("a"), test.ask("b"));
        assert_eq!(a, Ok(vector(0)));
        assert_eq!(b, Ok(vector(1)));
        assert_eq!(test.ask("a").await, a);
        assert_eq!(test.starts().lines().count(), 1);
        assert_eq!(
            fs::read_to_string(test.data.path().join("queries"))
                .unwrap()
                .lines()
                .count(),
            2
        );
    }

    #[tokio::test]
    async fn crash_during_query_restarts_on_the_next_request() {
        let test = Test::new("", WAIT);
        assert_eq!(test.ask("crash").await, Err(Failed));
        assert_eq!(test.ask("b").await, Ok(vector(1)));
        assert_eq!(test.starts().lines().count(), 2);
    }

    #[tokio::test]
    async fn failed_start_restarts_on_the_next_request() {
        let test = Test::new("if [ ! -f retry ]; then touch retry; exit 1; fi", WAIT);
        assert_eq!(test.ask("a").await, Err(Failed));
        assert_eq!(test.ask("a").await, Ok(vector(0)));
        assert_eq!(test.starts().lines().count(), 2);
    }

    #[tokio::test]
    async fn a_dead_idle_child_is_replaced_even_on_warm() {
        for warm in [false, true] {
            let test = Test::new("", WAIT);
            assert_eq!(test.ask("quit").await, Ok(vector(1)));
            let stat = format!("/proc/{}/stat", test.starts().trim());
            timeout(WAIT, async {
                while fs::read_to_string(&stat).is_ok_and(|s| !s.contains(") Z ")) {
                    tokio::task::yield_now().await;
                }
            })
            .await
            .unwrap();
            if warm {
                let (reply, receive) = oneshot::channel();
                test.sender.send(Call { text: None, reply }).unwrap();
                assert_eq!(receive.await.unwrap(), Ok(vec![]));
                assert_eq!(test.starts().lines().count(), 2);
            }
            assert_eq!(test.ask("a").await, Ok(vector(0)));
            assert_eq!(test.starts().lines().count(), 2);
        }
    }

    #[tokio::test]
    async fn late_start_failure_is_delivered_once_before_retry() {
        let test = Test::new(
            "if [ ! -f retry ]; then touch retry; sleep 0.2; echo bad-model >&2; exit 1; fi",
            WAIT,
        );
        let first = test.send("a");
        timeout(WAIT, async {
            while test.starts().is_empty() {
                tokio::task::yield_now().await;
            }
        })
        .await
        .unwrap();
        assert_eq!(answer(first, Duration::from_millis(5)).await, Err(Starting));
        assert_eq!(test.ask("a").await, Err(Failed));
        assert_eq!(test.starts().lines().count(), 1);
        assert_eq!(test.ask("a").await, Ok(vector(0)));
        assert_eq!(test.starts().lines().count(), 2);
    }

    #[tokio::test]
    async fn slow_start_outlives_the_wait_and_closed_clients_leave_the_queue() {
        let test = Test::new("sleep 0.2", WAIT);
        let first = test.send("a");
        tokio::time::timeout(WAIT, async {
            while test.starts().is_empty() {
                tokio::task::yield_now().await;
            }
        })
        .await
        .unwrap();
        drop(test.send("crash"));
        assert_eq!(
            answer(first, Duration::from_millis(10)).await,
            Err(Starting)
        );
        assert_eq!(test.ask("b").await, Ok(vector(1)));
        assert_eq!(test.starts().lines().count(), 1);
        assert_eq!(
            fs::read_to_string(test.data.path().join("queries"))
                .unwrap()
                .trim(),
            "\"b\""
        );
    }

    #[tokio::test]
    async fn idle_child_is_reaped_and_the_next_query_starts_a_new_one() {
        let test = Test::new("", Duration::from_millis(50));
        assert_eq!(test.ask("a").await, Ok(vector(0)));
        let process = Path::new("/proc").join(test.starts().trim());
        tokio::time::timeout(WAIT, async {
            while process.exists() {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(test.ask("b").await, Ok(vector(1)));
        assert_eq!(test.starts().lines().count(), 2);
    }

    #[test]
    fn missing_model_never_launches() {
        let dir = tempfile::tempdir().unwrap();
        assert!(matches!(command(dir.path(), dir.path()), Err(ModelMissing)));
    }
}
