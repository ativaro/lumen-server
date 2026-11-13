//! Resident memory encoder: a separately started Python/ONNX program (`server/memory_service.py`)
//! in the processing budget, outside the API cgroup. The worker only keeps it running; Rust
//! callers reach it over `memory-search/model.sock` (`memory_model`). No inference runs here.
use std::{path::PathBuf, process::Stdio, time::Duration};
use tokio::{process::Command, sync::watch};

fn data() -> PathBuf {
    std::env::var_os("LUMEN_DATA")
        .unwrap_or_else(|| ".runtime/data".into())
        .into()
}

fn program() -> Option<(PathBuf, PathBuf, PathBuf)> {
    let data = std::fs::canonicalize(data()).ok()?;
    let home = crate::memory_model::location(&data);
    let ready = ["env/bin/python", "model/model.onnx", "model/tokenizer.json"]
        .iter()
        .all(|p| home.join(p).is_file());
    if !ready {
        return None;
    }
    let home = std::fs::canonicalize(home).ok()?;
    let service = std::fs::canonicalize(
        std::env::var_os("LUMEN_MEMORY_SERVICE")
            .unwrap_or_else(|| "server/memory_service.py".into()),
    )
    .ok()?;
    Some((home, data, service))
}

pub(crate) async fn supervise(mut stopped: watch::Receiver<bool>) {
    let mut child: Option<tokio::process::Child> = None;
    while !*stopped.borrow() {
        let exited = child
            .as_mut()
            .is_none_or(|c| c.try_wait().ok().flatten().is_some());
        if exited
            && let Some((home, data, service)) = program()
            && !crate::memory_model::loaded(&data).await
        {
            let mut command = Command::new(home.join("env/bin/python"));
            command
                .arg(&service)
                .arg(&home)
                .arg(&data)
                .env_clear()
                .envs(
                    ["PATH", "LANG", "TMPDIR"]
                        .iter()
                        .filter_map(|k| std::env::var_os(k).map(|v| (k.to_string(), v))),
                )
                .env("PYTHONDONTWRITEBYTECODE", "1")
                .env("TOKENIZERS_PARALLELISM", "false")
                .env("OPENBLAS_NUM_THREADS", "1")
                .stdin(Stdio::null())
                .process_group(0)
                .kill_on_drop(true);
            child = command.spawn().ok();
        }
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(1)) => {}
            _ = stopped.wait_for(|stop| *stop) => break,
        }
    }
    if let Some(mut child) = child {
        if let Some(pid) = child
            .id()
            .and_then(|id| rustix::process::Pid::from_raw(id as i32))
        {
            let _ = rustix::process::kill_process(pid, rustix::process::Signal::TERM);
        }
        if tokio::time::timeout(Duration::from_secs(5), child.wait())
            .await
            .is_err()
        {
            let _ = child.kill().await;
        }
    }
}
