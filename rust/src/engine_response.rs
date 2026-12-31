//! One model exchange of a server run: session setup, consent recheck, the reply loop shared with
//! the desktop (`lumen_engine::response`) and bounded cleanup.
use crate::{api::ApiError, engine_process::Engine};
use serde_json::Value;
use tokio::time::Instant;

pub(crate) use lumen_engine::{Observer, response};

pub(crate) const TIMEOUT: ApiError = ApiError(lumen_engine::TIMEOUT.0, lumen_engine::TIMEOUT.1);

/// One model exchange: session setup, consent recheck, response and bounded cleanup. An engine that
/// ends the request without a reply makes the observer's error (`Observer::abandoned`).
pub(crate) async fn exchange(
    engine: &Engine,
    setup: &crate::engine_session::Setup,
    mut payload: Value,
    deadline: impl Into<Option<Instant>>,
    observer: &impl Observer<Error = ApiError>,
    amendments: Option<&tokio::sync::Mutex<crate::taskexec_said::Delivery>>,
) -> Result<Value, ApiError> {
    let deadline = deadline.into();
    let mut created = None;
    let mut submitted = false;
    let result = {
        let work = async {
            let session =
                crate::engine_session::create(engine, setup, &mut payload, deadline, observer)
                    .await?;
            created = Some(session.clone());
            observer.session(&session).await?;
            if let Some(delivery) = amendments {
                delivery.lock().await.bind(&session, &payload);
            }
            observer.phase("session_ready").await?;
            submitted = true;
            observer.phase("model_submitted").await?;
            response(engine, &session, payload, deadline, setup.native, observer).await
        };
        // Without a deadline only the observer ends the exchange (`taskexec_engine::LIMITS`).
        match deadline {
            Some(deadline) => tokio::time::timeout_at(deadline, work)
                .await
                .unwrap_or(Err(TIMEOUT)),
            None => work.await,
        }
    };
    if let Some(session) = created {
        crate::engine_session::finish(engine, &session, setup, submitted, observer).await;
    }
    result
}

/// The exchange against a local deterministic engine: what the retired `engine-response` worker
/// checked through its pipe, now in process.
#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine_session::Setup;
    use crate::taskexec_engine::{Failure, Limits, Progress, STALLED, STEPS, TOKENS};
    use crate::taskexec_said::{Delivery, Kept, Said};
    use axum::{
        Router,
        body::{Body, Bytes},
        extract::State,
        http::{HeaderMap, Method, StatusCode, Uri},
        response::Response,
    };
    use serde_json::json;
    use std::{
        sync::{
            Arc, Mutex,
            atomic::{AtomicBool, AtomicUsize, Ordering},
        },
        time::Duration,
    };

    struct Peer {
        started: AtomicBool,
        finished: AtomicBool,
        blocked: bool,
        /// The engine accepts the prompt and gives up on it, saying why (`true`) or not at all.
        gives_up: Option<bool>,
        /// The engine reports an error, gets over it and has its reply there a few seconds after it went idle.
        recovers: bool,
        /// The engine compacted the continuing session and answered under a message of its own.
        compacts: bool,
        /// A session that takes further messages while it works (`Listens`).
        listens: Option<Listens>,
        /// A run of this many tool steps: every message poll shows one more, then the answer.
        steps: usize,
        /// The event stream stays open, as the engine's does. The reply is there right after the first
        /// poll, and the stream reports the session idle.
        lingers: bool,
        /// When such an engine finished.
        ended: Mutex<Option<Instant>>,
        polls: AtomicUsize,
        prompts: AtomicUsize,
        streams: AtomicUsize,
        aborts: AtomicUsize,
        deletes: AtomicUsize,
        session: &'static str,
        creates: Mutex<Vec<Value>>,
        payload: Mutex<Value>,
        mcp: Value,
        /// How often the tool connection still answers "pending" before `mcp` applies.
        negotiating: AtomicUsize,
        skills: Option<Value>,
        usage: Value,
    }
    impl Default for Peer {
        fn default() -> Self {
            Self {
                started: AtomicBool::new(false),
                finished: AtomicBool::new(false),
                blocked: false,
                gives_up: None,
                recovers: false,
                compacts: false,
                listens: None,
                steps: 0,
                lingers: false,
                ended: Mutex::default(),
                polls: AtomicUsize::new(0),
                prompts: AtomicUsize::new(0),
                streams: AtomicUsize::new(0),
                aborts: AtomicUsize::new(0),
                deletes: AtomicUsize::new(0),
                session: "turn_1",
                creates: Mutex::default(),
                payload: Mutex::default(),
                mcp: json!({"lumen":{"status":"connected"}}),
                negotiating: AtomicUsize::new(0),
                skills: None,
                usage: json!({"data":{"id":"turn_1","title":"Private title","tokens":{"input":6,"output":1,"reasoning":0,"cache":{"read":0,"write":0}}}}),
            }
        }
    }

    /// As the engine keeps a session: every message poll answers the newest user message that has no
    /// reply yet. A message it already holds is not stored a second time.
    #[derive(Default)]
    struct Listens {
        rows: Mutex<Vec<Value>>,
        /// The id of every prompt as it arrived.
        sent: Mutex<Vec<String>>,
        /// The engine had just left its loop: a further message waits until it is sent again.
        deaf: bool,
        missing_receipt: bool,
        rejected: bool,
    }
    impl Listens {
        fn asked(&self, payload: &Value) {
            let id = payload["messageID"]
                .as_str()
                .unwrap_or("msg_000000000001aaaaaaaaaaaaaa")
                .to_owned();
            self.sent.lock().unwrap().push(id.clone());
            let mut rows = self.rows.lock().unwrap();
            if rows.iter().all(|row| row["info"]["id"] != id.as_str()) {
                let at = rows.len() + 1;
                rows.push(json!({"info":{"id":id,"role":"user","sessionID":"turn_1",
                    "time":{"created":at}},"parts":payload["parts"]}));
            }
        }
        fn polled(&self) -> Value {
            let mut rows = self.rows.lock().unwrap();
            let users: Vec<&Value> = rows
                .iter()
                .filter(|r| r["info"]["role"] == "user")
                .collect();
            if let Some(newest) = users.last() {
                let id = newest["info"]["id"].as_str().unwrap().to_owned();
                let answered = rows
                    .iter()
                    .any(|row| row["info"]["parentID"] == id.as_str());
                let times = self
                    .sent
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|s| **s == id)
                    .count();
                if !answered && !(self.deaf && users.len() > 1 && times < 2) {
                    let task = newest["parts"].as_array().unwrap().last().unwrap();
                    let text = format!("Answer to {}", task["text"].as_str().unwrap());
                    let at = rows.len() + 1;
                    let reply = format!("msg_00000000000{at}bbbbbbbbbbbbbb");
                    rows.push(json!({"info":{"id":reply,"sessionID":"turn_1","role":"assistant","parentID":id,
                        "time":{"created":at,"completed":at},"finish":"stop"},
                        "parts":[{"id":format!("{reply}-p"),"messageID":reply,"sessionID":"turn_1","type":"text","text":text}]}));
                }
            }
            json!(*rows)
        }
    }

    fn reply(value: Value) -> Response {
        Response::builder()
            .header("content-type", "application/json")
            .body(Body::from(value.to_string()))
            .unwrap()
    }

    #[test]
    fn listening_peer_answers_the_task_after_source_context() {
        let peer = Listens::default();
        peer.asked(&json!({"parts":[
            {"type":"text","text":"{\"lumen_context\":\"Source material\"}"},
            {"type":"text","text":"Sort."}
        ]}));
        let rows = peer.polled();
        assert_eq!(
            rows.as_array().unwrap().last().unwrap()["parts"][0]["text"],
            "Answer to Sort."
        );
    }

    async fn handle(
        State(state): State<Arc<Peer>>,
        method: Method,
        uri: Uri,
        headers: HeaderMap,
        body: Bytes,
    ) -> Response {
        assert_eq!(
            headers.get("authorization").and_then(|v| v.to_str().ok()),
            Some("Basic b3BlbmNvZGU6dGVzdC1vbmx5")
        );
        let path = percent_encoding::percent_decode_str(uri.path())
            .decode_utf8()
            .unwrap()
            .into_owned();
        let payload: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
        match (method.as_str(), path.as_str()) {
            ("POST", "/session") => {
                state.creates.lock().unwrap().push(payload);
                reply(json!({"id": state.session}))
            }
            ("POST", p) if p.ends_with("/abort") => {
                state.aborts.fetch_add(1, Ordering::SeqCst);
                reply(json!(true))
            }
            ("POST", "/session/turn_1/prompt_async") => {
                state.prompts.fetch_add(1, Ordering::SeqCst);
                state.started.store(true, Ordering::SeqCst);
                if let Some(listens) = &state.listens {
                    if listens.rejected {
                        return Response::builder().status(403).body(Body::empty()).unwrap();
                    }
                    listens.asked(&payload);
                    if listens.missing_receipt {
                        return Response::builder()
                            .status(200)
                            .body(Body::from("{"))
                            .unwrap();
                    }
                }
                *state.payload.lock().unwrap() = payload;
                reply(json!({}))
            }
            ("DELETE", "/session/turn_1") => {
                assert_eq!(uri.path(), "/session/turn_1");
                state.deletes.fetch_add(1, Ordering::SeqCst);
                reply(json!(true))
            }
            ("GET", "/event") => {
                state.streams.fetch_add(1, Ordering::SeqCst);
                let (send, receive) =
                    tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(8);
                let state = state.clone();
                tokio::spawn(async move {
                    if let Some(says) = state.gives_up {
                        let frame = json!({"type":"session.error","properties":{"sessionID":"turn_1","error":{"name":"UnknownError","data":{"message":"Model not found: openai/none.\n    at <anonymous> (chunk.js:1:1)"}}}});
                        if says {
                            let _ = send
                                .send(Ok(Bytes::from(format!("data: {frame}\n\n"))))
                                .await;
                        }
                        send.closed().await;
                        return;
                    }
                    if state.lingers {
                        while !state.finished.load(Ordering::SeqCst) {
                            tokio::time::sleep(Duration::from_millis(5)).await;
                        }
                        let frame = json!({"type":"session.status","properties":{"sessionID":"turn_1","status":{"type":"idle"}}});
                        let _ = send
                            .send(Ok(Bytes::from(format!("data: {frame}\n\n"))))
                            .await;
                        send.closed().await;
                        return;
                    }
                    if state.compacts || state.listens.is_some() {
                        send.closed().await;
                        return;
                    }
                    if state.recovers {
                        let frame = json!({"type":"session.error","properties":{"sessionID":"turn_1","error":{"name":"ContextOverflowError","data":{"message":"Context is full."}}}});
                        let _ = send
                            .send(Ok(Bytes::from(format!("data: {frame}\n\n"))))
                            .await;
                        send.closed().await;
                        return;
                    }
                    for frame in [
                        json!({"type":"message.updated","properties":{"info":{"id":"a","sessionID":"turn_1","role":"assistant"}}}),
                        json!({"type":"message.part.updated","properties":{"part":{"id":"p","messageID":"a","sessionID":"turn_1","type":"text","text":"Live text"}}}),
                    ] {
                        if send
                            .send(Ok(Bytes::from(format!("data: {frame}\n\n"))))
                            .await
                            .is_err()
                        {
                            return;
                        }
                        tokio::time::sleep(Duration::from_millis(60)).await;
                    }
                    state.finished.store(!state.blocked, Ordering::SeqCst);
                });
                Response::builder()
                    .header("content-type", "text/event-stream")
                    .body(Body::from_stream(
                        tokio_stream::wrappers::ReceiverStream::new(receive),
                    ))
                    .unwrap()
            }
            ("GET", "/session/turn_1/message") if state.compacts => {
                let row = |id: &str, role: &str, at: u32, parent: &str, text: &str| {
                    json!({"info":{"id":id,"sessionID":"turn_1","role":role,"parentID":parent,"summary":id == "msg_summary",
                        "time":{"created":at,"completed":at},"finish":if text.is_empty() {"tool-calls"} else {"stop"}},
                    "parts":[{"id":format!("{id}-p"),"messageID":id,"sessionID":"turn_1","type":"text","text":text}]})
                };
                reply(json!([
                    row("msg_asked", "user", 1, "", "Go on"),
                    row("msg_step", "assistant", 2, "msg_asked", ""),
                    row("msg_full", "user", 3, "", ""),
                    row(
                        "msg_summary",
                        "assistant",
                        4,
                        "msg_full",
                        "Summary of the work"
                    ),
                    row("msg_on", "user", 5, "", "Continue"),
                    row("msg_done", "assistant", 6, "msg_on", "Verified final"),
                ]))
            }
            ("GET", "/session/turn_1/message") if state.listens.is_some() => {
                reply(state.listens.as_ref().unwrap().polled())
            }
            ("GET", "/session/turn_1/message") if state.steps > 0 => {
                let done = state.polls.fetch_add(1, Ordering::SeqCst);
                let mut rows: Vec<Value> = (0..done.min(state.steps)).map(|i| json!(
                    {"info":{"id":format!("step{i}"),"sessionID":"turn_1","role":"assistant","time":{"completed":1},"finish":"tool-calls",
                        "tokens":{"input":900,"output":100,"reasoning":0,"cache":{"read":0,"write":0}}},
                    "parts":[{"type":"step-start"},{"id":format!("tool{i}"),"type":"tool","tool":"lumen_wait","state":{"status":"completed"}}]})).collect();
                if done >= state.steps {
                    state.finished.store(true, Ordering::SeqCst);
                    rows.push(json!({"info":{"id":"a","sessionID":"turn_1","role":"assistant","time":{"completed":1},"finish":"stop"},
                        "parts":[{"id":"p","messageID":"a","sessionID":"turn_1","type":"text","text":"Verified final"}]}));
                }
                reply(json!(rows))
            }
            ("GET", "/session/turn_1/message") => reply(
                if state.finished.load(Ordering::SeqCst)
                    || state.recovers && state.polls.fetch_add(1, Ordering::SeqCst) >= 5
                {
                    json!([{"info":{"id":"a","sessionID":"turn_1","role":"assistant","time":{"completed":1},"finish":"stop"},
                    "parts":[{"id":"p","messageID":"a","sessionID":"turn_1","type":"text","text":"Verified final"}]}])
                } else {
                    json!([])
                },
            ),
            ("GET", "/session/status")
                if state.gives_up.is_some()
                    || state.recovers
                    || state.compacts
                    || state.listens.is_some() =>
            {
                reply(json!({}))
            }
            ("GET", "/session/status") => {
                let kind = if state.finished.load(Ordering::SeqCst) {
                    "idle"
                } else {
                    "busy"
                };
                if state.lingers && !state.finished.swap(true, Ordering::SeqCst) {
                    *state.ended.lock().unwrap() = Some(Instant::now());
                }
                reply(json!({"turn_1":{"type":kind}}))
            }
            ("GET", "/mcp") => reply(
                if state
                    .negotiating
                    .try_update(Ordering::SeqCst, Ordering::SeqCst, |left| {
                        left.checked_sub(1)
                    })
                    .is_ok()
                {
                    json!({"lumen":{"status":"pending"}})
                } else {
                    state.mcp.clone()
                },
            ),
            ("GET", "/skill") => reply(state.skills.clone().unwrap_or_else(|| {
                let names: Value =
                    serde_json::from_str(include_str!("../../server/native_skills.json")).unwrap();
                json!(
                    names["normal"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|name| json!({"name": name}))
                        .collect::<Vec<_>>()
                )
            })),
            ("GET", "/api/session/turn_1") => reply(state.usage.clone()),
            _ => Response::builder()
                .status(StatusCode::NOT_FOUND)
                .body(Body::empty())
                .unwrap(),
        }
    }

    async fn peer(state: Peer) -> (Engine, Arc<Peer>, tokio::task::JoinHandle<()>) {
        let state = Arc::new(state);
        let router = Router::new().fallback(handle).with_state(state.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            axum::serve(listener, router).await.unwrap();
        });
        (
            Engine::test_client(&format!("http://{address}")),
            state,
            server,
        )
    }

    fn ended(text: &'static str) -> ApiError {
        ApiError(StatusCode::CONFLICT, text)
    }

    /// A worker under the rule with shortened values, and a run without a deadline.
    async fn limited(
        peer_state: Peer,
        native: bool,
        limits: Limits,
    ) -> (Result<Value, ApiError>, Arc<Peer>, Duration) {
        let (engine, state, server) = peer(peer_state).await;
        let worker = Worker {
            progress: Some(Mutex::new(Progress::new(limits))),
            ..Worker::default()
        };
        let started = Instant::now();
        let result = exchange(&engine, &setup(native), json!({}), None, &worker, None).await;
        server.abort();
        (result, state, started.elapsed())
    }
    const WIDE: Limits = Limits {
        stall: Duration::from_millis(2500),
        steps: 500,
        tokens: 5_000_000,
        writes: 500,
    };

    /// A question waits for this connection, so the engine is asked in short steps.
    #[tokio::test]
    async fn a_connection_still_negotiating_is_asked_again_at_once() {
        let (engine, state, server) = peer(Peer {
            negotiating: AtomicUsize::new(60),
            ..Peer::default()
        })
        .await;
        let started = Instant::now();
        crate::engine_session::create(
            &engine,
            &setup(true),
            &mut json!({}),
            None,
            &Worker::default(),
        )
        .await
        .unwrap_or_else(|e| panic!("{}", e.1));
        server.abort();
        assert_eq!(state.negotiating.load(Ordering::SeqCst), 0);
        assert!(
            started.elapsed() < Duration::from_millis(1000),
            "{:?}",
            started.elapsed()
        );
    }

    #[tokio::test]
    async fn a_run_that_keeps_moving_outlives_the_standstill_time() {
        // Eight tool steps, each within a second: longer than the standstill time, and no
        // deadline at all.
        let (result, _, lasted) = limited(
            Peer {
                steps: 8,
                blocked: true,
                ..Peer::default()
            },
            true,
            WIDE,
        )
        .await;
        let value = result.unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
        assert_eq!(value["parts"][0]["text"], "Verified final");
        assert!(lasted > WIDE.stall, "{lasted:?}");
    }

    #[tokio::test]
    async fn a_run_that_stands_still_ends_with_its_own_message() {
        // Text first, then nothing: neither model output nor a tool step.
        for native in [true, false] {
            let stall = Duration::from_millis(1200);
            let (result, state, lasted) = limited(
                Peer {
                    blocked: true,
                    ..Peer::default()
                },
                native,
                Limits { stall, ..WIDE },
            )
            .await;
            assert_eq!(result.unwrap_err().1, STALLED);
            assert!(
                lasted >= stall && lasted < Duration::from_secs(10),
                "{lasted:?}"
            );
            assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
            assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
        }
    }

    #[tokio::test]
    async fn a_run_ends_at_its_step_and_token_limits_with_their_own_messages() {
        let (result, state, _) = limited(
            Peer {
                steps: 50,
                blocked: true,
                ..Peer::default()
            },
            true,
            Limits { steps: 3, ..WIDE },
        )
        .await;
        assert_eq!(result.unwrap_err().1, STEPS);
        assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
        // Every step of the peer reports 1000 tokens.
        let (result, state, _) = limited(
            Peer {
                steps: 50,
                blocked: true,
                ..Peer::default()
            },
            true,
            Limits {
                tokens: 2500,
                ..WIDE
            },
        )
        .await;
        assert_eq!(result.unwrap_err().1, TOKENS);
        assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
    }

    /// The worker's side of one exchange: its live check, and what it was told.
    #[derive(Default)]
    struct Worker {
        texts: Mutex<Vec<String>>,
        traces: AtomicUsize,
        phases: Mutex<Vec<String>>,
        sessions: Mutex<Vec<String>>,
        usage: Mutex<Vec<(String, Option<Value>)>>,
        /// Revoked as soon as the engine saw the prompt.
        revoke: Option<Arc<Peer>>,
        /// The rule of every run (`taskexec_engine::LIMITS`), fed as a task's run feeds it.
        progress: Option<Mutex<Progress>>,
        /// What the engine said when it gave up on the prompt.
        told: Mutex<Option<Option<String>>>,
    }
    impl Observer for Worker {
        type Error = ApiError;
        async fn check(&self) -> Result<(), ApiError> {
            match &self.revoke {
                Some(peer) if peer.started.load(Ordering::SeqCst) => {
                    Err(ApiError(StatusCode::FORBIDDEN, "Permission revoked"))
                }
                _ => match &self.progress {
                    Some(progress) => progress.lock().unwrap().check().map_err(ended),
                    None => Ok(()),
                },
            }
        }
        async fn text(&self, text: &str) -> Result<(), ApiError> {
            self.texts.lock().unwrap().push(text.into());
            if let Some(progress) = &self.progress {
                progress.lock().unwrap().moved();
            }
            Ok(())
        }
        async fn messages(&self, messages: &Value) -> Result<(), ApiError> {
            self.traces.fetch_add(1, Ordering::SeqCst);
            if let Some(progress) = &self.progress {
                progress.lock().unwrap().messages(messages).map_err(ended)?;
            }
            Ok(())
        }
        async fn phase(&self, name: &str) -> Result<(), ApiError> {
            self.phases.lock().unwrap().push(name.into());
            Ok(())
        }
        async fn session(&self, id: &str) -> Result<(), ApiError> {
            self.sessions.lock().unwrap().push(id.into());
            Ok(())
        }
        async fn usage(&self, session: &str, usage: Option<Value>) -> Result<(), ApiError> {
            self.usage.lock().unwrap().push((session.into(), usage));
            Ok(())
        }
        fn abandoned(&self, said: Option<&str>) -> ApiError {
            *self.told.lock().unwrap() = Some(said.map(str::to_owned));
            ended("gave up")
        }
    }

    fn setup(native: bool) -> Setup {
        Setup {
            title: "Lumen".into(),
            native,

            ephemeral: false,
            remote: vec![],
            resume: None,
        }
    }

    async fn run(
        engine: &Engine,
        setup: &Setup,
        payload: Value,
        seconds: f64,
        worker: &Worker,
    ) -> Result<Value, ApiError> {
        exchange(
            engine,
            setup,
            payload,
            Instant::now() + Duration::from_secs_f64(seconds),
            worker,
            None,
        )
        .await
    }

    #[tokio::test]
    async fn an_engine_that_gives_up_ends_the_run_with_what_it_said() {
        // As the engine does with a model it does not know: the prompt is accepted, the reason is only an event, the
        // session is idle again and no reply ever comes. Without a reason the idle session alone ends the run.
        for says in [true, false] {
            let (engine, state, server) = peer(Peer {
                gives_up: Some(says),
                ..Peer::default()
            })
            .await;
            let (worker, setup) = (Worker::default(), setup(true));
            let run = exchange(&engine, &setup, json!({}), None, &worker, None);
            let result = tokio::time::timeout(Duration::from_secs(25), run).await;
            assert_eq!(result.expect("the run ends").unwrap_err().1, "gave up");
            let told = worker
                .told
                .lock()
                .unwrap()
                .take()
                .expect("the caller is told");
            assert_eq!(
                told.as_deref(),
                says.then_some("Model not found: openai/none.")
            );
            assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
            assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
            server.abort();
        }
    }

    /// V2 tells on its event stream when an execution ended: the reply is read then, not at the next regular poll,
    /// which is 200 ms away. The least of five exchanges, so that a busy machine does not count.
    #[tokio::test]
    async fn a_reply_of_a_v2_engine_is_read_when_it_says_it_is_done() {
        #[derive(Default)]
        struct Engine {
            polls: AtomicUsize,
            done: Mutex<Option<tokio::time::Instant>>,
            read: Mutex<Option<Duration>>,
            events: Mutex<Option<tokio::sync::mpsc::Sender<Result<Bytes, std::io::Error>>>>,
        }
        async fn answer(State(state): State<Arc<Engine>>, uri: Uri, body: Bytes) -> Response {
            let sent: Value = serde_json::from_slice(&body).unwrap_or_default();
            let data = match uri.path() {
                "/api/event" => {
                    let (send, receive) = tokio::sync::mpsc::channel(4);
                    *state.events.lock().unwrap() = Some(send);
                    return Response::builder()
                        .header("content-type", "text/event-stream")
                        .body(Body::from_stream(
                            tokio_stream::wrappers::ReceiverStream::new(receive),
                        ))
                        .unwrap();
                }
                "/api/session/s" => json!({"model":{"providerID":"p","id":"m"},"agent":"a"}),
                "/api/session/s/prompt" => json!({"id":sent["id"],"sessionID":"s"}),
                "/api/session/active" => json!({}),
                "/api/session/s/message" => {
                    let mut rows =
                        vec![json!({"type":"user","id":"msg_1","text":"ask","time":{"created":1}})];
                    let done = *state.done.lock().unwrap();
                    if let Some(at) = done {
                        state.read.lock().unwrap().get_or_insert(at.elapsed());
                        rows.push(json!({"type":"assistant","id":"a","finish":"stop","time":{"created":2},
                            "model":{"providerID":"p","id":"m"},"content":[{"type":"text","text":"answer"}]}));
                        rows.push(json!({"type":"idle","id":"e","outcome":"succeeded","time":{"created":3}}));
                    } else if state.polls.fetch_add(1, Ordering::SeqCst) == 1 {
                        // After the second poll the engine finishes and says so.
                        let state = state.clone();
                        tokio::spawn(async move {
                            tokio::time::sleep(Duration::from_millis(5)).await;
                            *state.done.lock().unwrap() = Some(tokio::time::Instant::now());
                            let send = state.events.lock().unwrap().clone();
                            if let Some(send) = send {
                                let said = "data: {\"type\":\"session.execution.succeeded\"}\n\n";
                                let _ = send.send(Ok(said.into())).await;
                            }
                        });
                    }
                    rows.reverse();
                    json!(rows)
                }
                _ => json!({}),
            };
            reply(json!({"data":data}))
        }
        let _ = rustls::crypto::ring::default_provider().install_default();
        let mut least = Duration::MAX;
        for _ in 0..5 {
            let state = Arc::new(Engine::default());
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let url = format!("http://{}", listener.local_addr().unwrap());
            let router = Router::new()
                .fallback(axum::routing::any(answer))
                .with_state(state.clone());
            let server = tokio::spawn(async move { axum::serve(listener, router).await });
            let engine = lumen_engine::Client::attached(&url, "test-only")
                .unwrap()
                .into_v2();
            let payload = json!({"messageID":"msg_1","model":{"providerID":"p","modelID":"m"},"agent":"a",
                "system":"s","parts":[{"type":"text","text":"ask"}]});
            let answered = response(&engine, "s", payload, None, false, &Worker::default()).await;
            let Ok(answered) = answered else {
                panic!("the reply counts")
            };
            assert_eq!(answered["parts"][0]["text"], "answer");
            least = least.min(state.read.lock().unwrap().unwrap());
            server.abort();
        }
        assert!(least < Duration::from_millis(100), "{least:?}");
    }

    #[tokio::test]
    async fn an_error_the_engine_got_over_does_not_cut_the_time_its_reply_has() {
        let (engine, _, server) = peer(Peer {
            recovers: true,
            ..Peer::default()
        })
        .await;
        let (worker, setup) = (Worker::default(), setup(true));
        let result = run(&engine, &setup, json!({}), 25., &worker).await;
        let Ok(reply) = result else {
            panic!("the reply counts")
        };
        assert_eq!(reply["parts"][0]["text"], "Verified final");
        server.abort();
    }

    #[tokio::test]
    async fn a_run_that_had_waited_gets_its_answer_after_the_engine_compacted() {
        // A run that continues names its prompt. After compacting, the engine goes on under
        // messages of its own, and the reply no longer hangs on that prompt.
        let (engine, _, server) = peer(Peer {
            compacts: true,
            ..Peer::default()
        })
        .await;
        let (worker, setup) = (Worker::default(), setup(true));
        let payload = json!({"messageID":"msg_asked"});
        let reply = run(&engine, &setup, payload, 25., &worker)
            .await
            .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
        assert_eq!(reply["parts"][0]["text"], "Verified final");
        // The summary is the engine's own note, never the person's answer.
        assert_eq!(*worker.texts.lock().unwrap(), ["Verified final"]);
        server.abort();
    }

    /// The entries of the test below, kept in memory.
    struct Entries(Mutex<Vec<Said>>);
    impl Kept for Entries {
        async fn load(&self) -> Result<Vec<Said>, Failure> {
            Ok(self.0.lock().unwrap().clone())
        }
        async fn store(&self, said: &[Said]) -> Result<(), Failure> {
            *self.0.lock().unwrap() = said.to_vec();
            Ok(())
        }
    }
    /// A run someone writes into, with the delivery as a task's run uses it (`taskexec_said`).
    struct Listening<'a> {
        engine: &'a Engine,
        delivery: tokio::sync::Mutex<Delivery>,
        entries: Entries,
    }
    impl Observer for Listening<'_> {
        type Error = ApiError;
        async fn check(&self) -> Result<(), ApiError> {
            Ok(())
        }
        async fn text(&self, _text: &str) -> Result<(), ApiError> {
            Ok(())
        }
        async fn messages(&self, messages: &Value) -> Result<(), ApiError> {
            let rows = messages.as_array().unwrap();
            let mut delivery = self.delivery.lock().await;
            let looked = delivery
                .look(&self.entries, self.engine, "turn_1", rows)
                .await;
            looked.map_err(|_| ended("delivery"))
        }
        async fn waiting(&self) -> Result<bool, ApiError> {
            self.delivery
                .lock()
                .await
                .hold(self.engine, "turn_1")
                .await
                .map_err(|_| ended("delivery"))
        }
    }

    #[tokio::test]
    async fn a_lost_receipt_only_reads_back_and_an_unconfirmed_amendment_stops() {
        let asked = "msg_000000000001aaaaaaaaaaaaaa";
        for rejected in [true, false] {
            let listens = Listens {
                missing_receipt: true,
                rejected,
                ..Listens::default()
            };
            let (engine, peer, server) = peer(Peer {
                listens: Some(listens),
                ..Peer::default()
            })
            .await;
            let mut delivery = Delivery::default();
            let entries = Entries(Mutex::new(vec![Said {
                key: "k".into(),
                text: "Change the destination".into(),
                at: "t".into(),
                message: None,
                read: false,
            }]));
            let prompt = json!({"agent":"lumen-native","model":{"providerID":"p","modelID":"m"},
                              "system":"only for this session","messageID":asked});
            let rows = [json!({"info":{"role":"user","sessionID":"turn_1","id":asked}})];
            delivery.bind("wrong", &prompt);
            assert!(
                delivery
                    .look(&entries, &engine, "turn_1", &rows)
                    .await
                    .is_err()
            );
            assert_eq!(peer.prompts.load(Ordering::SeqCst), 0);
            delivery.bind("turn_1", &prompt);
            let result = delivery.look(&entries, &engine, "turn_1", &rows).await;
            if rejected {
                assert!(matches!(result, Err(Failure::Shown(_))));
            } else {
                result.unwrap();
                assert!(!entries.0.lock().unwrap()[0].read);
                let mut later = rows.to_vec();
                later
                    .extend_from_slice(peer.listens.as_ref().unwrap().polled().as_array().unwrap());
                delivery
                    .look(&entries, &engine, "turn_1", &later)
                    .await
                    .unwrap();
                assert!(entries.0.lock().unwrap()[0].read);
            }
            assert_eq!(peer.prompts.load(Ordering::SeqCst), 1);
            server.abort();
        }
    }

    #[tokio::test]
    async fn what_the_person_writes_while_a_run_works_is_answered_in_the_same_run() {
        let continued = Some("msg_000000000005aaaaaaaaaaaaaa");
        // A new session; one that continues after a wait; and a message that arrives just as the
        // engine left its loop.
        for (turn, deaf) in [(None, false), (continued, false), (None, true)] {
            let listens = Listens {
                deaf,
                ..Listens::default()
            };
            if turn.is_some() {
                *listens.rows.lock().unwrap() = vec![
                    json!({"info":{"id":"msg_000000000001aaaaaaaaaaaaaa","role":"user","time":{"created":0}},"parts":[]}),
                    json!({"info":{"id":"msg_000000000002aaaaaaaaaaaaaa","role":"assistant","parentID":"msg_000000000001aaaaaaaaaaaaaa",
                        "time":{"created":0,"completed":0},"finish":"stop"},"parts":[]}),
                ];
            }
            let (engine, state, server) = peer(Peer {
                listens: Some(listens),
                ..Peer::default()
            })
            .await;
            let mut payload = json!({"agent":"lumen-native","model":{"providerID":"p","modelID":"m"},
                "parts":[{"type":"text","text":"{\"lumen_context\":\"Source material\"}"},
                    {"type":"text","text":"Sort."}]});
            let delivery = Delivery::default();
            payload["system"] = json!("Test session instruction");
            payload["messageID"] = json!(turn.unwrap_or("msg_000000000001aaaaaaaaaaaaaa"));
            let entry = Said {
                key: "k".into(),
                text: "The other folder.".into(),
                at: "2026-12-08T10:00:00+00:00".into(),
                message: None,
                read: false,
            };
            let listening = Listening {
                engine: &engine,
                delivery: tokio::sync::Mutex::new(delivery),
                entries: Entries(Mutex::new(vec![entry])),
            };
            let end = Instant::now() + Duration::from_secs(25);
            let reply = exchange(
                &engine,
                &setup(true),
                payload,
                end,
                &listening,
                Some(&listening.delivery),
            )
            .await
            .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
            assert_eq!(
                reply["parts"][0]["text"], "Answer to The other folder.",
                "{turn:?} {deaf}"
            );
            let said = listening.entries.0.lock().unwrap()[0].clone();
            assert!(said.read, "{said:?}");
            let message = said.message.unwrap();
            let listens = state.listens.as_ref().unwrap();
            let sent = listens.sent.lock().unwrap();
            let times = sent.iter().filter(|id| **id == message).count();
            assert_eq!(times, if deaf { 2 } else { 1 }, "{sent:?}");
            let rows = listens.rows.lock().unwrap();
            assert_eq!(
                rows.iter()
                    .filter(|r| r["info"]["id"] == message.as_str())
                    .count(),
                1
            );
            server.abort();
        }
    }

    #[tokio::test]
    async fn each_exchange_receives_only_its_own_system_instructions() {
        let (engine, state, server) = peer(Peer {
            mcp: json!({"lumen":{"status":"connected"},"m_123456789012":{"status":"failed"}}),
            ..Peer::default()
        })
        .await;
        let unavailable = Setup {
            remote: vec!["m_123456789012".into()],
            ..setup(true)
        };
        // Also the note on a connection that is not there, then a shorter text with nothing left over.
        for (setup, expected) in [
            (
                unavailable,
                "Be Lumen.\nUnavailable remote MCP connections:",
            ),
            (setup(true), "Be Lumen."),
        ] {
            let payload = json!({"system":"Be Lumen.","parts":[]});
            run(&engine, &setup, payload, 25., &Worker::default())
                .await
                .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
            let written = state.payload.lock().unwrap()["system"]
                .as_str()
                .unwrap()
                .to_owned();
            assert!(written.starts_with(expected), "{written}");
            assert_eq!(
                written.contains("Unavailable"),
                expected.contains("Unavailable")
            );
        }
        server.abort();
    }

    /// The model of the test below and Lumen's tool listener, on the one local port the engine's cage
    /// opens. Answers in order; the second step is a tool call that reports a context far beyond full,
    /// and a request without tools is the engine compacting.
    /// The engine's request for a summary of the session: it names the tools too, so only its text tells.
    fn summarizes(request: &Value) -> bool {
        request["messages"]
            .to_string()
            .contains("summarize the conversation above")
    }

    /// A summary as the engine's template wants it; anything else fails the compaction.
    const SUMMARY: &str = "## Objective\n- Go on.\n## Requirements\n- (none)\n## Decisions\n- (none)\n## Work State\n### Completed\n- (none)\n### Active\n- (none)\n### Blocked\n- (none)\n## Next Move\n1. (none)\n## Relevant Files\n(none)\n## Important Context\n- (none)\n";

    async fn model(
        State(asked): State<Arc<Mutex<Vec<Value>>>>,
        axum::Json(request): axum::Json<Value>,
    ) -> Response {
        let tooled = request["tools"].is_array() && !summarizes(&request);
        let step = {
            let mut asked = asked.lock().unwrap();
            asked.push(request);
            let steps = asked.iter().filter(|r| r["tools"].is_array());
            steps.filter(|r| !summarizes(r)).count()
        };
        let text = |text: &str| (json!({"role":"assistant","content":text}), "stop", 100);
        let (delta, finish, used) = match (tooled, step) {
            (false, _) => text(SUMMARY),
            (true, 1) => text("First answer."),
            (true, 2) => (
                json!({"role":"assistant","content":"Before the tool.","tool_calls":[{"index":0,"id":"call_1",
                    "type":"function","function":{"name":"lumen_work","arguments":"{}"}}]}),
                "tool_calls",
                10_000_000,
            ),
            _ => text("Done after compacting."),
        };
        let chunk = |delta: Value, finish: Value, usage: Value| {
            format!(
                "data: {}\n\n",
                json!({"id":"c","object":"chat.completion.chunk","created":1,"model":"deepseek-flash",
                    "choices":[{"index":0,"delta":delta,"finish_reason":finish}],"usage":usage})
            )
        };
        let body = chunk(delta, Value::Null, Value::Null)
            + &chunk(
                json!({}),
                json!(finish),
                json!({"prompt_tokens":used,"completion_tokens":5,"total_tokens":used + 5}),
            )
            + "data: [DONE]\n\n";
        Response::builder()
            .header("content-type", "text/event-stream")
            .body(Body::from(body))
            .unwrap()
    }

    async fn tool(axum::Json(call): axum::Json<Value>) -> Response {
        let Some(id) = call.get("id") else {
            return Response::builder()
                .status(StatusCode::ACCEPTED)
                .body(Body::empty())
                .unwrap();
        };
        let result = match call["method"].as_str() {
            Some("initialize") => {
                json!({"protocolVersion":call["params"]["protocolVersion"],"capabilities":{"tools":{}},
                    "serverInfo":{"name":"lumen","version":"1"}})
            }
            Some("tools/list") => {
                json!({"tools":[{"name":"work","description":"Do the next step.",
                    "inputSchema":{"type":"object","properties":{}}}]})
            }
            Some("tools/call") => json!({"content":[{"type":"text","text":"Done."}]}),
            _ => {
                return reply(
                    json!({"jsonrpc":"2.0","id":id,"error":{"code":-32601,"message":"none"}}),
                );
            }
        };
        reply(json!({"jsonrpc":"2.0","id":id,"result":result}))
    }

    /// Against the real engine: it compacts on its own in a session that continues after a wait.
    /// Run with `LUMEN_DATA` (an empty folder), `LUMEN_OPENCODE_BIN` (the pinned binary),
    /// `LUMEN_ENGINE_SANDBOX` (the built `lumen-backend`) and `LUMEN_ENGINE_SKILLS`
    /// (`server/skills`): `cargo test a_real_engine -- --ignored`.
    #[tokio::test]
    #[ignore = "needs the pinned OpenCode binary and its packages"]
    async fn a_real_engine_keeps_the_system_text_and_finishes_after_compacting() {
        use crate::engine_process::{Native, Runtime};
        use axum::routing::post;
        let _ = rustls::crypto::ring::default_provider().install_default();
        let asked: Arc<Mutex<Vec<Value>>> = Arc::default();
        let router = Router::new()
            .route("/v1/chat/completions", post(model))
            .route("/mcp", post(tool))
            .with_state(asked.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        // A model of the engine's own list: only with a known context size does it compact on its own.
        let cfg = json!({"provider":"deepseek","model":"deepseek/deepseek-flash","api_key":"synthetic",
            "base_url":format!("http://{address}/v1")});
        let runtime = Runtime {
            native: Some(Native {
                url: format!("http://{address}/mcp"),
                token: "synthetic".into(),
                port: address.port(),
                remote_mcp: serde_json::Map::new(),
                remote_ports: vec![],
                relay_package: None,

                task: Some(uuid::Uuid::new_v4()),
            }),
            vision: false,
        };
        let user = uuid::Uuid::new_v4();
        let mut session: Option<String> = None;
        // The engine keeps its sessions in memory, so the run carries its session to the next engine.
        let mut saved = None;
        // The first exchange, then the run goes on after its wait, with a new engine in its folder.
        for expected in ["First answer.", "Done after compacting."] {
            let mut engine = Engine::spawn_runtime(user, &cfg, &runtime)
                .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
            engine
                .ready()
                .await
                .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
            let mut payload = json!({"agent":"lumen-native",
                "model":{"providerID":"deepseek","modelID":"deepseek-flash"},
                "system":"Marker LUMEN-SYSTEM-TEXT.","parts":[{"type":"text","text":"Go on."}]});
            if let (Some(session), Some(saved)) = (&session, &saved) {
                engine.import_session(session, saved).await.unwrap();
                let rows = engine
                    .messages(session, None)
                    .await
                    .unwrap()
                    .json()
                    .unwrap();
                payload["messageID"] =
                    json!(crate::taskexec_resume::message_id(rows.as_array().unwrap()));
            }
            let worker = Worker::default();
            let setup = Setup {
                resume: session.clone(),
                ..setup(true)
            };
            let answer = run(&engine, &setup, payload, 60., &worker)
                .await
                .unwrap_or_else(|e| panic!("{expected} {} {}", e.0, e.1));
            let text: String = answer["parts"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|part| part["type"] == "text")
                .filter_map(|part| part["text"].as_str())
                .collect();
            assert_eq!(text, expected, "{answer}");
            session = Some(worker.sessions.lock().unwrap()[0].clone());
            // The result of the run: what it wrote before the engine compacted is still listed, the summary is none of it.
            let rows = engine
                .messages(session.as_deref().unwrap(), None)
                .await
                .unwrap()
                .json()
                .unwrap();
            let written = crate::taskexec_engine::written(rows.as_array().unwrap(), "");
            assert!(
                written.starts_with("First answer.") && written.ends_with(expected),
                "{written:?} {rows}"
            );
            if expected != "First answer." {
                assert_eq!(
                    written,
                    format!("First answer.\n\nBefore the tool.\n\n{expected}"),
                    "{rows}"
                );
            }
            saved = Some(
                engine
                    .export_session(session.as_deref().unwrap())
                    .await
                    .unwrap(),
            );
            engine.close().await;
        }
        let asked = asked.lock().unwrap();
        let steps: Vec<&Value> = asked
            .iter()
            .filter(|r| r["tools"].is_array() && !summarizes(r))
            .collect();
        assert!(asked.len() > steps.len(), "the engine compacted");
        // The instructions a run loads by itself are offered to it by name and description: a typed question about
        // the user's systems has no other way to the rules of the Infrastructure app.
        let first = steps[0].to_string();
        assert!(
            first.contains("lumen-infrastructure")
                && first.contains("any question about these systems"),
            "{first}"
        );
        for (step, request) in steps.iter().enumerate() {
            let sent = request["messages"].to_string();
            assert!(
                sent.contains("LUMEN-SYSTEM-TEXT"),
                "step {step} went without the system text"
            );
        }
    }

    #[tokio::test]
    async fn native_response_streams_and_does_not_repeat_prompt() {
        let (engine, state, server) = peer(Peer::default()).await;
        let worker = Worker::default();
        let payload = json!({"parts":[{"type":"text","text":"Synthetic request"}]});
        let value = run(&engine, &setup(true), payload, 180.0, &worker)
            .await
            .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
        assert_eq!(value["parts"][0]["text"], "Verified final");
        let texts = worker.texts.lock().unwrap();
        assert!(texts.iter().any(|t| t == "Live text"));
        assert_eq!(texts.last().map(String::as_str), Some("Verified final"));
        assert!(worker.traces.load(Ordering::SeqCst) > 0);
        assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
        server.abort();
    }

    #[tokio::test]
    async fn a_finished_reply_does_not_wait_for_the_next_poll() {
        // What kept "Send" locked for a second after the answer was there.
        let (engine, state, server) = peer(Peer {
            lingers: true,
            ..Peer::default()
        })
        .await;
        let value = run(&engine, &setup(true), json!({}), 25., &Worker::default())
            .await
            .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
        let late = state.ended.lock().unwrap().expect("finished").elapsed();
        assert_eq!(value["parts"][0]["text"], "Verified final");
        assert!(late < Duration::from_millis(500), "{late:?}");
        server.abort();
    }

    #[tokio::test]
    async fn cancellation_stops_without_result_and_aborts_once() {
        let (engine, state, server) = peer(Peer {
            blocked: true,
            ..Peer::default()
        })
        .await;
        let worker = Worker {
            revoke: Some(state.clone()),
            ..Worker::default()
        };
        let started = Instant::now();
        let error = run(&engine, &setup(true), json!({}), 180.0, &worker)
            .await
            .unwrap_err();
        assert_eq!(error.1, "Permission revoked");
        assert!(started.elapsed() < Duration::from_secs(2));
        assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
        assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
        server.abort();
    }

    #[tokio::test]
    async fn timeout_includes_the_live_stream() {
        let (engine, state, server) = peer(Peer {
            blocked: true,
            ..Peer::default()
        })
        .await;
        let error = run(&engine, &setup(true), json!({}), 0.2, &Worker::default())
            .await
            .unwrap_err();
        assert_eq!(error.0, StatusCode::GATEWAY_TIMEOUT);
        assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
        server.abort();
    }

    #[tokio::test]
    async fn session_ids_with_path_segments_are_refused_before_a_prompt() {
        for session in [".", "..", "one/two", "one\\two"] {
            let (engine, state, server) = peer(Peer {
                session,
                ..Peer::default()
            })
            .await;
            assert!(
                run(&engine, &setup(false), json!({}), 0.2, &Worker::default())
                    .await
                    .is_err()
            );
            assert_eq!(state.prompts.load(Ordering::SeqCst), 0);
            assert_eq!(state.streams.load(Ordering::SeqCst), 0);
            server.abort();
        }
    }

    #[tokio::test]
    async fn session_fails_before_prompt_when_a_required_connection_is_missing() {
        for missing in ["mcp", "skill"] {
            let (engine, state, server) = peer(if missing == "mcp" {
                Peer {
                    mcp: json!({"lumen":{"status":"failed"}}),
                    ..Peer::default()
                }
            } else {
                Peer {
                    skills: Some(json!([])),
                    ..Peer::default()
                }
            })
            .await;
            assert!(
                run(&engine, &setup(true), json!({}), 180.0, &Worker::default())
                    .await
                    .is_err()
            );
            assert_eq!(state.prompts.load(Ordering::SeqCst), 0);
            assert!(state.creates.lock().unwrap().is_empty());
            server.abort();
        }
    }

    #[tokio::test]
    async fn native_session_permissions_usage_and_ephemeral_cleanup() {
        for unknown in [false, true] {
            let mut usage = Peer::default().usage;
            if unknown {
                usage["data"]["tokens"]["input"] = json!(true);
            }
            let (engine, state, server) = peer(Peer {
                mcp: json!({"lumen":{"status":"connected"},"m_123456789012":{"status":"failed","detail":"private-remote-secret"}}),
                usage,
                ..Peer::default()
            })
            .await;
            let worker = Worker::default();
            let setup = Setup {
                ephemeral: true,
                remote: vec!["m_123456789012".into()],
                resume: None,
                ..setup(true)
            };
            let payload = json!({"system":"Lumen"});
            let value = run(&engine, &setup, payload, 180.0, &worker)
                .await
                .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
            assert_eq!(value["parts"][0]["text"], "Verified final");
            assert_eq!(
                *worker.phases.lock().unwrap(),
                [
                    "mcp_ready",
                    "skills_ready",
                    "session_ready",
                    "model_submitted"
                ]
            );
            assert_eq!(*worker.sessions.lock().unwrap(), ["turn_1"]);
            let creates = state.creates.lock().unwrap();
            assert_eq!(creates.len(), 1);
            assert_eq!(state.aborts.load(Ordering::SeqCst), 1);
            assert_eq!(state.deletes.load(Ordering::SeqCst), 1);
            let permissions = creates[0]["permission"].as_array().unwrap();
            assert_eq!(
                permissions[0],
                json!({"permission":"*","pattern":"*","action":"deny"})
            );
            assert!(permissions.contains(
                &json!({"permission":"m_123456789012_*","pattern":"*","action":"allow"})
            ));
            let system = state.payload.lock().unwrap()["system"].clone();
            let system = system.as_str().unwrap();
            assert!(system.contains("m_123456789012") && !system.contains("private-remote-secret"));
            let counts = if unknown {
                None
            } else {
                Some(json!({"input":6,"output":1,"reasoning":0,"cache_read":0,"cache_write":0}))
            };
            assert_eq!(
                *worker.usage.lock().unwrap(),
                [("turn_1".to_owned(), counts)]
            );
            server.abort();
        }
    }
}
