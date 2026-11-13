//! Documented Python bridge: model-task bodies (`lumen.execute`, `lumen.memory.learn`) and their
//! scratch cleanup run in one supervised child process (`lumen.inbox.process` is native).
//! The child has no queue, clock or claim; it receives one operation per line and answers once.
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    process::Stdio,
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    process::{Child, Command},
    sync::{Mutex, mpsc, oneshot},
};

/// One answer line: a short status, never task text.
const ANSWER_LIMIT: usize = 4096;
const OPERATION_LIMIT: usize = 64 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Failure {
    /// The body ran and reported an unhandled error; the task row carries the user message.
    Failed,
    /// No answer: the child exited or could not start. The lease decides the task outcome.
    Lost,
}

type Pending = Arc<Mutex<HashMap<u64, oneshot::Sender<bool>>>>;

struct Request {
    operation: Value,
    reply: oneshot::Sender<bool>,
}

pub(crate) struct Executor {
    requests: Option<mpsc::Sender<Request>>,
    close: Mutex<Option<oneshot::Sender<()>>>,
    supervisor: Mutex<Option<tokio::task::JoinHandle<()>>>,
}

fn command() -> Command {
    let python = std::env::var_os("LUMEN_EXECUTOR_PYTHON").unwrap_or_else(|| "python".into());
    let mut command = Command::new(python);
    command
        .args(["-m", "server.task_execution"])
        .env("LUMEN_EXECUTOR_PARENT", std::process::id().to_string())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .kill_on_drop(true);
    command
}

impl Executor {
    /// `--once` steps never start model bodies; scratch cleanup then waits for the next clock.
    pub(crate) fn disabled() -> Self {
        Self {
            requests: None,
            close: Mutex::new(None),
            supervisor: Mutex::new(None),
        }
    }

    pub(crate) fn start() -> Self {
        let (requests, receiver) = mpsc::channel(64);
        let (close, closed) = oneshot::channel();
        Self {
            requests: Some(requests),
            close: Mutex::new(Some(close)),
            supervisor: Mutex::new(Some(tokio::spawn(supervise(receiver, closed)))),
        }
    }

    pub(crate) async fn call(&self, operation: Value) -> Result<(), Failure> {
        let Some(requests) = &self.requests else {
            return Err(Failure::Lost);
        };
        let (reply, answer) = oneshot::channel();
        requests
            .send(Request { operation, reply })
            .await
            .map_err(|_| Failure::Lost)?;
        match answer.await {
            Ok(true) => Ok(()),
            Ok(false) => Err(Failure::Failed),
            Err(_) => Err(Failure::Lost),
        }
    }

    /// After the queues drained: close stdin so the child finishes and exits, then reap it.
    pub(crate) async fn shutdown(&self) {
        if let Some(close) = self.close.lock().await.take() {
            let _ = close.send(());
        }
        if let Some(task) = self.supervisor.lock().await.take() {
            let _ = task.await;
        }
    }
}

async fn answers(stdout: tokio::process::ChildStdout, pending: Pending) {
    let mut lines = BufReader::new(stdout);
    let mut line = String::new();
    loop {
        line.clear();
        match lines.read_line(&mut line).await {
            Ok(0) | Err(_) => return,
            Ok(_) if line.len() > ANSWER_LIMIT => return,
            Ok(_) => {}
        }
        let Ok(answer) = serde_json::from_str::<Value>(&line) else {
            return;
        };
        let (Some(id), Some(ok)) = (answer["id"].as_u64(), answer["ok"].as_bool()) else {
            return;
        };
        if let Some(reply) = pending.lock().await.remove(&id) {
            let _ = reply.send(ok);
        }
    }
}

async fn spawn(pending: &Pending) -> Option<(Child, tokio::process::ChildStdin)> {
    let mut child = command().spawn().ok()?;
    let stdin = child.stdin.take()?;
    let stdout = child.stdout.take()?;
    tokio::spawn(answers(stdout, pending.clone()));
    Some((child, stdin))
}

async fn reap(mut child: Child, stdin: tokio::process::ChildStdin) {
    drop(stdin);
    if tokio::time::timeout(Duration::from_secs(5), child.wait())
        .await
        .is_err()
    {
        super::log("executor.stop_timeout", "child killed");
        let _ = child.kill().await;
    }
}

async fn supervise(mut requests: mpsc::Receiver<Request>, mut closed: oneshot::Receiver<()>) {
    let sequence = AtomicU64::new(1);
    let mut backoff = Duration::from_millis(500);
    loop {
        let pending: Pending = Arc::new(Mutex::new(HashMap::new()));
        let Some((mut child, mut stdin)) = spawn(&pending).await else {
            super::log("executor.start_failed", "retrying");
            // Fail waiting requests instead of holding claims while nothing can execute them.
            while let Ok(request) = requests.try_recv() {
                drop(request.reply);
            }
            tokio::select! {
                _ = tokio::time::sleep(backoff) => {}
                _ = &mut closed => return,
            }
            backoff = (backoff * 2).min(Duration::from_secs(30));
            continue;
        };
        let exited = loop {
            tokio::select! {
                request = requests.recv() => {
                    let Some(request) = request else {
                        return reap(child, stdin).await;
                    };
                    let id = sequence.fetch_add(1, Ordering::Relaxed);
                    let mut line = json!({"id": id, "operation": request.operation}).to_string();
                    if line.len() > OPERATION_LIMIT {
                        drop(request.reply);
                        continue;
                    }
                    line.push('\n');
                    pending.lock().await.insert(id, request.reply);
                    if stdin.write_all(line.as_bytes()).await.is_err() || stdin.flush().await.is_err() {
                        let _ = child.kill().await;
                        break child.wait().await;
                    }
                    backoff = Duration::from_millis(500);
                }
                status = child.wait() => break status,
                _ = &mut closed => return reap(child, stdin).await,
            }
        };
        // Dropping the senders reports every running body as lost.
        pending.lock().await.clear();
        super::log(
            "executor.exited",
            &exited.map(|s| s.to_string()).unwrap_or_default(),
        );
        tokio::select! {
            _ = tokio::time::sleep(backoff) => {}
            _ = &mut closed => return,
        }
        backoff = (backoff * 2).min(Duration::from_secs(30));
    }
}
