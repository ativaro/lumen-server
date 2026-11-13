//! OpenCode response reconciliation. Events improve latency; message state decides completion.
use crate::{
    api::ApiError,
    engine_process::{Engine, FAILED},
};
use axum::http::{Method, StatusCode};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    future::Future,
    time::Duration,
};
use tokio::time::Instant;

pub(crate) const TIMEOUT: ApiError = ApiError(
    StatusCode::GATEWAY_TIMEOUT,
    "Zeitlimit für die Modellantwort erreicht.",
);
pub(crate) trait Observer {
    async fn check(&self) -> Result<(), ApiError>;
    async fn text(&self, text: &str) -> Result<(), ApiError>;
    async fn messages(&self, _messages: &Value) -> Result<(), ApiError> {
        Ok(())
    }
    async fn phase(&self, _name: &str) -> Result<(), ApiError> {
        Ok(())
    }
    async fn session(&self, _id: &str) -> Result<(), ApiError> {
        Ok(())
    }
    async fn usage(&self, _session: &str, _usage: Option<Value>) -> Result<(), ApiError> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::{
        Router,
        body::{Body, Bytes},
        extract::State,
        response::Response,
        routing::{get, post},
    };
    use std::sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    };
    #[derive(Default)]
    struct Peer {
        done: AtomicBool,
        starts: AtomicUsize,
        streams: AtomicUsize,
    }
    #[derive(Default)]
    struct Watch {
        values: Mutex<Vec<String>>,
        checks: AtomicUsize,
        revoked: AtomicBool,
        stop_after_text: bool,
    }
    impl Observer for Watch {
        async fn check(&self) -> Result<(), ApiError> {
            self.checks.fetch_add(1, Ordering::SeqCst);
            if self.revoked.load(Ordering::SeqCst) {
                Err(ApiError(StatusCode::FORBIDDEN, "revoked"))
            } else {
                Ok(())
            }
        }
        async fn text(&self, text: &str) -> Result<(), ApiError> {
            self.values.lock().unwrap().push(text.into());
            if self.stop_after_text {
                self.revoked.store(true, Ordering::SeqCst);
            }
            Ok(())
        }
    }
    async fn prompt(State(peer): State<Arc<Peer>>) -> axum::Json<Value> {
        peer.starts.fetch_add(1, Ordering::SeqCst);
        axum::Json(json!({}))
    }
    async fn messages(State(peer): State<Arc<Peer>>) -> axum::Json<Value> {
        let done = peer.done.load(Ordering::SeqCst);
        axum::Json(if done {
            json!([{"info":{"id":"answer","sessionID":"s","role":"assistant","finish":"stop","time":{"completed":1}},"parts":[{"id":"a","sessionID":"s","messageID":"answer","type":"text","text":"Hallo 🌍"}]}])
        } else {
            json!([{"info":{"id":"answer","sessionID":"s","role":"assistant","finish":"tool-calls","time":{"completed":1}},"parts":[{"id":"a","sessionID":"s","messageID":"answer","type":"text","text":"Intermediate tool result"}]}])
        })
    }
    async fn status(State(peer): State<Arc<Peer>>) -> axum::Json<Value> {
        axum::Json(json!({"s":{"type":if peer.done.load(Ordering::SeqCst){"idle"}else{"busy"}}}))
    }
    async fn events(State(peer): State<Arc<Peer>>) -> Response {
        let stream = peer.streams.fetch_add(1, Ordering::SeqCst);
        let (send, recv) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(8);
        tokio::spawn(async move {
            let values = if stream == 0 {
                vec![
                    json!({"type":"message.updated","properties":{"info":{"id":"answer","sessionID":"s","role":"assistant"}}}),
                    json!({"type":"message.part.updated","properties":{"part":{"id":"secret","messageID":"answer","sessionID":"s","type":"reasoning","text":"PRIVATE_REASONING"}}}),
                    json!({"type":"message.part.updated","properties":{"part":{"id":"a","messageID":"answer","sessionID":"other","type":"text","text":"FOREIGN"}}}),
                    json!({"type":"message.part.updated","properties":{"part":{"id":"a","messageID":"answer","sessionID":"s","type":"text","text":"Hallo"}}}),
                ]
            } else {
                vec![
                    json!({"type":"message.part.delta","id":"delta-once","data":{"sessionID":"s","messageID":"answer","partID":"a","field":"text","delta":" 🌍"}});
                    2
                ]
            };
            for value in values {
                tokio::time::sleep(Duration::from_millis(50)).await;
                let wire = format!("data: {value}\r\n\r\n");
                // Split inside UTF-8 as a real network packet may do.
                for bytes in wire.as_bytes().chunks(7) {
                    if send.send(Ok(Bytes::copy_from_slice(bytes))).await.is_err() {
                        return;
                    }
                }
            }
            if stream > 0 {
                peer.done.store(true, Ordering::SeqCst);
            }
        });
        Response::builder()
            .header("content-type", "text/event-stream")
            .body(Body::from_stream(
                tokio_stream::wrappers::ReceiverStream::new(recv),
            ))
            .unwrap()
    }
    async fn peer() -> (Engine, Arc<Peer>, tokio::task::JoinHandle<()>) {
        let state = Arc::new(Peer::default());
        let router = Router::new()
            .route("/event", get(events))
            .route("/session/s/prompt_async", post(prompt))
            .route("/session/s/message", get(messages))
            .route("/session/status", get(status))
            .with_state(state.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            axum::serve(listener, router).await.unwrap();
        });
        (
            Engine::test_client(format!("http://{address}")),
            state,
            server,
        )
    }
    #[tokio::test]
    async fn stream_reconnect_keeps_one_prompt_and_final_text() {
        let (engine, peer, server) = peer().await;
        let watch = Watch::default();
        let value = response(
            &engine,
            "/session/s",
            json!({}),
            Instant::now() + Duration::from_secs(4),
            true,
            &watch,
        )
        .await
        .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
        assert_eq!(value["parts"][0]["text"], "Hallo 🌍");
        assert_eq!(peer.starts.load(Ordering::SeqCst), 1);
        assert!(peer.streams.load(Ordering::SeqCst) >= 2);
        let values = watch.values.lock().unwrap();
        assert!(values.iter().any(|v| v == "Hallo"));
        assert!(values.iter().any(|v| v == "Hallo 🌍"));
        assert!(values.iter().all(|v| !v.contains("PRIVATE_REASONING")
            && !v.contains("FOREIGN")
            && !v.contains("🌍 🌍")));
        server.abort();
    }
    #[tokio::test]
    async fn revoked_stream_cannot_emit_a_later_result() {
        let (engine, peer, server) = peer().await;
        let watch = Watch {
            stop_after_text: true,
            ..Watch::default()
        };
        let error = response(
            &engine,
            "/session/s",
            json!({}),
            Instant::now() + Duration::from_secs(4),
            true,
            &watch,
        )
        .await
        .unwrap_err();
        assert_eq!(error.0, StatusCode::FORBIDDEN);
        assert_eq!(peer.starts.load(Ordering::SeqCst), 1);
        assert_eq!(watch.values.lock().unwrap().len(), 1);
        assert_ne!(watch.values.lock().unwrap()[0], "Hallo 🌍");
        server.abort();
    }
    #[tokio::test]
    async fn deadline_stops_a_live_stream() {
        let (engine, peer, server) = peer().await;
        let watch = Watch::default();
        let start = Instant::now();
        let error = response(
            &engine,
            "/session/s",
            json!({}),
            start + Duration::from_millis(120),
            true,
            &watch,
        )
        .await
        .unwrap_err();
        assert_eq!(error.0, StatusCode::GATEWAY_TIMEOUT);
        assert!(start.elapsed() < Duration::from_millis(750));
        assert_eq!(peer.starts.load(Ordering::SeqCst), 1);
        server.abort();
    }
    #[test]
    fn provider_error_contains_no_upstream_secret() {
        let error =
            provider_error(&json!({"error":{"name":"APIError","data":{"message":"SECRET_TOKEN"}}}))
                .unwrap();
        assert!(!error.1.contains("SECRET_TOKEN"));
    }
}
async fn guarded<T>(
    observer: &impl Observer,
    deadline: Instant,
    future: impl Future<Output = Result<T, ApiError>>,
) -> Result<T, ApiError> {
    tokio::pin!(future);
    loop {
        if Instant::now() >= deadline {
            return Err(TIMEOUT);
        }
        observer.check().await?;
        tokio::select! {
            result=&mut future=>{observer.check().await?;return result;}
            _=tokio::time::sleep(Duration::from_millis(250))=>{}
            _=tokio::time::sleep_until(deadline)=>return Err(TIMEOUT),
        }
    }
}

#[derive(Default)]
struct Text {
    assistant: HashSet<String>,
    parts: HashMap<String, (String, String)>,
    order: Vec<String>,
    latest: Option<String>,
    seen: HashSet<String>,
}
impl Text {
    fn info(&mut self, info: &Value, session: &str) {
        if info["sessionID"] == session
            && info["role"] == "assistant"
            && let Some(id) = info["id"].as_str()
        {
            self.assistant.insert(id.to_owned());
            self.latest = Some(id.to_owned());
        }
    }
    fn part(&mut self, part: &Value, session: &str) -> Result<(), ApiError> {
        if part["sessionID"] != session || part["type"] != "text" {
            return Ok(());
        }
        let (Some(id), Some(message), Some(text)) = (
            part["id"].as_str(),
            part["messageID"].as_str(),
            part["text"].as_str(),
        ) else {
            return Err(FAILED);
        };
        if !self.assistant.contains(message) {
            return Ok(());
        }
        if !self.parts.contains_key(id) {
            self.order.push(id.to_owned());
        }
        self.parts.insert(id.into(), (message.into(), text.into()));
        self.limit()
    }
    fn limit(&self) -> Result<(), ApiError> {
        if self.assistant.len() > 10000
            || self.parts.len() > 10000
            || self.seen.len() > 20000
            || self.parts.values().map(|(_, t)| t.len()).sum::<usize>() > 2 * 1024 * 1024
        {
            return Err(FAILED);
        }
        Ok(())
    }
    fn event(&mut self, value: &Value, session: &str) -> Result<(), ApiError> {
        let event = value.get("payload").unwrap_or(value);
        if let Some(id) = event["id"].as_str()
            && !self.seen.insert(id.into())
        {
            return Ok(());
        }
        let data = event
            .get("properties")
            .or_else(|| event.get("data"))
            .unwrap_or(&Value::Null);
        match event["type"].as_str() {
            Some("message.updated") => self.info(&data["info"], session),
            Some("message.part.updated") => self.part(&data["part"], session)?,
            Some("message.part.delta")
                if data["sessionID"] == session && data["field"] == "text" =>
            {
                if let (Some(id), Some(message), Some(delta)) = (
                    data["partID"].as_str(),
                    data["messageID"].as_str(),
                    data["delta"].as_str(),
                ) && self.assistant.contains(message)
                    && let Some((saved, text)) = self.parts.get_mut(id)
                    && saved == message
                {
                    text.push_str(delta);
                }
            }
            _ => {}
        }
        self.limit()
    }
    fn text(&self) -> String {
        self.order
            .iter()
            .filter_map(|id| self.parts.get(id))
            .filter(|(message, _)| self.latest.as_ref() == Some(message))
            .map(|(_, t)| t.as_str())
            .collect::<Vec<_>>()
            .join("\n")
    }
}
fn provider_error(info: &Value) -> Option<ApiError> {
    let error = info.get("error")?;
    if error.is_null() || error == &json!({}) || error == &json!(false) {
        return None;
    }
    Some(ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Modellanbieter hat die Anfrage abgelehnt. Bitte Anbindung und Kontingent prüfen.",
    ))
}

fn provider_message(info: &Value) -> Value {
    let name = match info["error"]["name"].as_str() {
        Some("ProviderAuthError") => "ProviderAuthError",
        Some("APIError") => "APIError",
        Some("UnknownError") => "UnknownError",
        Some("MessageAbortedError") => "MessageAbortedError",
        Some("ContextOverflowError") => "ContextOverflowError",
        Some("StructuredOutputError") => "StructuredOutputError",
        _ => "ProviderError",
    };
    let mut data = json!({});
    if let Some(status) = info["error"]["data"]["statusCode"]
        .as_u64()
        .filter(|v| *v <= 999)
    {
        data["statusCode"] = json!(status);
    }
    json!({"info":{"role":"assistant","error":{"name":name,"data":data}},"parts":[]})
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Invocation {
    parent: i32,
    url: String,
    password: String,
    setup: crate::engine_session::Setup,
    payload: Value,
    milliseconds: u64,
}
struct Pipe {
    parent: i32,
    previous: std::sync::Mutex<Option<Value>>,
}
fn emit(value: Value) -> Result<(), ApiError> {
    use std::io::Write;
    let mut bytes = serde_json::to_vec(&value).map_err(|_| FAILED)?;
    if bytes.len() > 2 * 1024 * 1024 {
        return Err(FAILED);
    }
    bytes.push(b'\n');
    let mut output = std::io::stdout().lock();
    output
        .write_all(&bytes)
        .and_then(|_| output.flush())
        .map_err(|_| FAILED)
}
impl Observer for Pipe {
    async fn check(&self) -> Result<(), ApiError> {
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(self.parent) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der aufrufende Auftrag ist beendet.",
            ));
        }
        Ok(())
    }
    async fn text(&self, text: &str) -> Result<(), ApiError> {
        emit(json!({"text":text}))
    }
    async fn messages(&self, messages: &Value) -> Result<(), ApiError> {
        let mut previous = self.previous.lock().map_err(|_| FAILED)?;
        if previous.as_ref() != Some(messages) {
            emit(json!({"messages":messages}))?;
            *previous = Some(messages.clone());
        }
        Ok(())
    }
    async fn phase(&self, name: &str) -> Result<(), ApiError> {
        emit(json!({"phase":name}))
    }
    async fn session(&self, id: &str) -> Result<(), ApiError> {
        emit(json!({"session":id}))?;
        // The worker rechecks current domain consent after setup and before any prompt.
        let (send, receive) = tokio::sync::oneshot::channel();
        std::thread::spawn(move || {
            use std::io::{BufRead, Read};
            let mut answer = vec![];
            let ready = std::io::stdin()
                .lock()
                .take(10)
                .read_until(b'\n', &mut answer)
                .is_ok()
                && answer == b"continue\n";
            let _ = send.send(ready);
        });
        if receive.await.unwrap_or(false) {
            self.check().await
        } else {
            Err(FAILED)
        }
    }
    async fn usage(&self, session: &str, usage: Option<Value>) -> Result<(), ApiError> {
        emit(json!({"usage":{"session":session,"tokens":usage}}))
    }
}
/// A fixed local worker operation; credentials are supplied only through its private stdin.
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::{BufRead, Read};
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = vec![];
    std::io::stdin()
        .lock()
        .take(2 * 1024 * 1024 + 1)
        .read_until(b'\n', &mut raw)?;
    let result = async {
        let input: Invocation = serde_json::from_slice(&raw).map_err(|_| FAILED)?;
        if raw.len() > 2 * 1024 * 1024
            || input.milliseconds == 0
            || input.milliseconds > 180000
            || !input.payload.is_object()
        {
            return Err(FAILED);
        }
        let observer = Pipe {
            parent: input.parent,
            previous: std::sync::Mutex::new(None),
        };
        observer.check().await?;
        let engine = Engine::attached(&input.url, &input.password)?;
        let deadline = Instant::now() + Duration::from_millis(input.milliseconds);
        let mut stop = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
            .map_err(|_| FAILED)?;
        let mut interrupt =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())
                .map_err(|_| FAILED)?;
        let stopped = async {
            tokio::select! { _ = stop.recv() => {}, _ = interrupt.recv() => {} }
            ApiError(StatusCode::CONFLICT, "Die Modellanfrage wurde beendet.")
        };
        exchange(
            &engine,
            &input.setup,
            input.payload,
            deadline,
            &observer,
            stopped,
        )
        .await
    }
    .await;

    let output = match result {
        Ok(message) => json!({"result":message}),
        Err(e) => json!({"error":{"status":e.0.as_u16(),"detail":e.1}}),
    };
    emit(output).map_err(|_| "Native response output failed".into())
}

/// One model exchange: session setup, consent recheck, response and bounded cleanup.
pub(crate) async fn exchange(
    engine: &Engine,
    setup: &crate::engine_session::Setup,
    mut payload: Value,
    deadline: Instant,
    observer: &impl Observer,
    cancelled: impl Future<Output = ApiError>,
) -> Result<Value, ApiError> {
    let mut created = None;
    let mut submitted = false;
    let result = {
        let work = async {
            let session =
                crate::engine_session::create(engine, setup, &mut payload, deadline, observer)
                    .await?;
            created = Some(session.clone());
            observer.session(&session).await?;
            observer.phase("session_ready").await?;
            submitted = true;
            observer.phase("model_submitted").await?;
            let path = format!(
                "/session/{}",
                percent_encoding::utf8_percent_encode(&session, percent_encoding::NON_ALPHANUMERIC)
            );
            response(engine, &path, payload, deadline, setup.native, observer).await
        };
        tokio::select! {
            result = tokio::time::timeout_at(deadline, work) => result.unwrap_or(Err(TIMEOUT)),
            error = cancelled => Err(error),
        }
    };
    if let Some(session) = created {
        crate::engine_session::finish(engine, &session, setup, submitted, observer).await;
    }
    result
}

pub(crate) async fn response(
    engine: &Engine,
    path: &str,
    payload: Value,
    deadline: Instant,
    streaming: bool,
    observer: &impl Observer,
) -> Result<Value, ApiError> {
    let session =
        percent_encoding::percent_decode_str(path.strip_prefix("/session/").ok_or(FAILED)?)
            .decode_utf8()
            .map_err(|_| FAILED)?;
    let structured = payload.get("format").is_some();
    let mut stream = if streaming {
        guarded(observer, deadline, engine.events()).await?
    } else {
        None
    };
    let mut parser = crate::mcp_frames::Events::default();
    let mut state = Text::default();
    let mut previous = String::new();
    let mut last_text = Instant::now() - Duration::from_millis(75);
    let mut next_poll = Instant::now();
    let mut reconnect = Instant::now() + Duration::from_secs(1);
    if structured {
        let value = guarded(
            observer,
            deadline,
            engine.request(Method::POST, &format!("{path}/message"), Some(payload)),
        )
        .await?;
        if provider_error(&value["info"]).is_some() {
            return Ok(provider_message(&value["info"]));
        }
        if !value["info"]["structured"].is_object()
            || value["info"]["role"] != "assistant"
            || !value["info"]["time"]["completed"]
                .as_f64()
                .is_some_and(|v| v > 0.)
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Das Modell hat kein gültiges strukturiertes Ergebnis geliefert.",
            ));
        }
        if streaming {
            loop {
                let status = guarded(
                    observer,
                    deadline,
                    engine.request(Method::GET, "/session/status", None),
                )
                .await?;
                if status[session.as_ref()]["type"].as_str().unwrap_or("idle") == "idle" {
                    break;
                }
                guarded(observer, deadline, async {
                    tokio::time::sleep(Duration::from_millis(100)).await;
                    Ok(())
                })
                .await?;
            }
        }
        observer.messages(&json!([value.clone()])).await?;
        return Ok(value);
    }
    guarded(
        observer,
        deadline,
        engine.request(Method::POST, &format!("{path}/prompt_async"), Some(payload)),
    )
    .await?;
    loop {
        observer.check().await?;
        if Instant::now() >= deadline {
            return Err(TIMEOUT);
        }
        let text = state.text();
        if !text.is_empty() && text != previous && last_text.elapsed() >= Duration::from_millis(75)
        {
            observer.check().await?;
            observer.text(&text).await?;
            previous = text;
            last_text = Instant::now();
        }
        if Instant::now() >= next_poll {
            let value = guarded(
                observer,
                deadline,
                engine.request(Method::GET, &format!("{path}/message"), None),
            )
            .await?;
            let messages = value.as_array().ok_or(FAILED)?;
            observer.messages(&value).await?;
            for message in messages.iter().filter(|m| m["info"]["role"] == "assistant") {
                state.info(&message["info"], &session);
                if let Some(parts) = message["parts"].as_array() {
                    for part in parts {
                        state.part(part, &session)?;
                    }
                }
            }
            if let Some(message) = messages
                .iter()
                .rev()
                .find(|m| m["info"]["role"] == "assistant")
            {
                if provider_error(&message["info"]).is_some() {
                    return Ok(provider_message(&message["info"]));
                }
                let text = message["parts"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|p| p["type"] == "text")
                    .filter_map(|p| p["text"].as_str())
                    .collect::<Vec<_>>()
                    .join("\n");
                if !text.is_empty() && text != previous {
                    observer.text(&text).await?;
                    previous = text.clone();
                    last_text = Instant::now();
                }
                if message["info"]["time"]["completed"]
                    .as_f64()
                    .is_some_and(|v| v > 0.)
                    && !text.trim().is_empty()
                {
                    let finish_known = !streaming
                        || !matches!(
                            message["info"]["finish"].as_str(),
                            None | Some("tool-calls" | "unknown")
                        );
                    let idle = if streaming && finish_known {
                        let status = guarded(
                            observer,
                            deadline,
                            engine.request(Method::GET, "/session/status", None),
                        )
                        .await?;
                        status[session.as_ref()]["type"].as_str().unwrap_or("idle") == "idle"
                    } else {
                        !streaming
                    };
                    if finish_known && idle {
                        return Ok(message.clone());
                    }
                }
            }
            next_poll = Instant::now() + Duration::from_secs(1);
        }
        if streaming && stream.is_none() && Instant::now() >= reconnect {
            stream = guarded(observer, deadline, engine.events()).await?;
            parser = crate::mcp_frames::Events::default();
            reconnect = Instant::now() + Duration::from_secs(1);
        }
        tokio::select! {
            chunk=async {match &mut stream {Some(s)=>s.chunk().await.map_err(|_|FAILED),None=>std::future::pending().await}}=>{
                match chunk {
                    Ok(Some(bytes))=>{
                        for frame in parser.push(&bytes,false).map_err(|_|FAILED)? {
                            if let Some(value)=crate::mcp_frames::event(frame,&[],|s|Ok(s.to_owned())).map_err(|_|FAILED)?.1 {state.event(&value,&session)?;}
                        }

                    }
                    _=>{stream=None;next_poll=Instant::now();reconnect=Instant::now()+Duration::from_millis(500);}
                }
            }
            _=tokio::time::sleep(Duration::from_millis(100))=>{}
        }
    }
}
