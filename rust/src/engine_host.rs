//! The worker's private pipe owns the OpenCode child through startup, cancellation and exit.
use crate::{
    api::ApiError,
    engine_process::{Engine, FAILED, Runtime},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{BufRead, Read, Write};
use tokio::signal::unix::{SignalKind, signal};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    parent: i32,
    user: uuid::Uuid,
    config: Value,
    runtime: Runtime,
}

fn emit(value: Value) -> Result<(), std::io::Error> {
    let mut output = std::io::stdout().lock();
    serde_json::to_writer(&mut output, &value)?;
    output.write_all(b"\n")?;
    output.flush()
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut input = std::io::BufReader::new(std::io::stdin());
    let mut raw = vec![];
    input
        .by_ref()
        .take(2 * 1024 * 1024 + 1)
        .read_until(b'\n', &mut raw)?;
    let start = (|| {
        let start: Start = serde_json::from_slice(&raw).map_err(|_| FAILED)?;
        if raw.len() > 2 * 1024 * 1024
            || !raw.ends_with(b"\n")
            || !start.config.is_object()
            || rustix::process::getppid().map(|v| v.as_raw_nonzero().get()) != Some(start.parent)
        {
            return Err(FAILED);
        }
        Ok(start)
    })();
    let start = match start {
        Ok(start) => start,
        Err(error) => {
            emit(json!({"error":{"status":error.0.as_u16(),"detail":error.1}}))?;
            return Ok(());
        }
    };
    let mut stop = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut engine = match Engine::spawn_runtime(start.user, &start.config, &start.runtime) {
        Ok(engine) => engine,
        Err(error) => {
            emit(json!({"error":{"status":error.0.as_u16(),"detail":error.1}}))?;
            return Ok(());
        }
    };
    let ready = tokio::select! {
        value=engine.ready()=>value,
        _=stop.recv()=>Err(FAILED),
        _=interrupt.recv()=>Err(FAILED),
    };
    if let Err(ApiError(status, detail)) = ready {
        engine.close().await;
        emit(json!({"error":{"status":status.as_u16(),"detail":detail}}))?;
        return Ok(());
    }
    let (url, password) = engine.connection();
    if emit(json!({"ready":{"url":url,"password":password}})).is_err() {
        engine.close().await;
        return Ok(());
    }
    let (closed, closed_rx) = tokio::sync::oneshot::channel();
    std::thread::spawn(move || {
        let _ = input.read(&mut [0]);
        let _ = closed.send(());
    });
    tokio::pin!(closed_rx);
    loop {
        tokio::select! {
            _=stop.recv()=>break,
            _=interrupt.recv()=>break,
            _=&mut closed_rx=>break,
            _=tokio::time::sleep(std::time::Duration::from_millis(250))=>{
                if !engine.alive()||rustix::process::getppid().map(|v|v.as_raw_nonzero().get())!=Some(start.parent){break;}
            }
        }
    }
    engine.close().await;
    Ok(())
}
