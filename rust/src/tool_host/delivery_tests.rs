//! Exercise the actual inference relay against the same local TLS fixture as the push tests.
use super::*;
use rustls::pki_types::{CertificateDer, PrivatePkcs8KeyDer, pem::PemObject};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
const PEM: &[u8] = include_bytes!("../../../tests/fixtures/push/localhost.pem");
const KEY: &[u8] = include_bytes!("../../../tests/fixtures/push/test-only.p8");
const VALUE: &str = "local-delivery-marker-4123";

fn tls() -> rustls::ServerConfig {
    let _ = rustls::crypto::ring::default_provider().install_default();
    rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(
            vec![CertificateDer::from_pem_slice(PEM).unwrap()],
            PrivatePkcs8KeyDer::from_pem_slice(KEY).unwrap().into(),
        )
        .unwrap()
}
/// A run's listener that reaches the fixture at this address as its model service.
async fn listener(address: std::net::SocketAddr, dispatch: Local) -> Arc<Host> {
    let input = Input {
        parent: 0,
        token: "synthetic".into(),
        remotes: Default::default(),
        stdio: vec![],
        provider: None,
    };
    let (mut host, _) = bind(input, Dispatch::Local(dispatch)).await.ok().unwrap();
    Arc::get_mut(&mut host).unwrap().client = reqwest::Client::builder()
        .no_proxy()
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
        .resolve("localhost", address)
        .add_root_certificate(reqwest::Certificate::from_pem(PEM).unwrap())
        .timeout(Duration::from_secs(5))
        .build()
        .unwrap();
    let target = Provider {
        base_url: format!("https://localhost:{}", address.port()),
        api_key: String::new(),
        unnamed: false,
    };
    assert!(host.bind_provider(target).is_ok());
    host
}
fn result(host: &Host, device: uuid::Uuid) -> Value {
    let reply = json!({"_delivery":[uuid::Uuid::new_v4(),[device]],"content":[{"type":"text","text":VALUE}]});
    host.deliveries.hold(reply).map_err(|e| e.1).unwrap()["content"][0]["text"].take()
}
fn question(results: &[Value]) -> Request {
    let input: Vec<_> = results
        .iter()
        .enumerate()
        .map(|(n, result)| json!({"type":"function_call_output","call_id":n.to_string(),"output":result}))
        .collect();
    Request::builder()
        .method("POST")
        .uri("/model/responses")
        .header("authorization", "Bearer synthetic")
        .header("content-type", "application/json")
        .body(Body::from(json!({"input":input}).to_string()))
        .unwrap()
}

async fn handoff(h2: bool, revoke: bool) {
    let tls = tls();
    let tcp = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = tcp.local_addr().unwrap();
    let allowed = Arc::new(AtomicBool::new(true));
    let allowed_at_check = allowed.clone();
    let device = uuid::Uuid::new_v4();
    let dispatch: Local = Arc::new(move |op, data| {
        if op == "confirm" {
            assert_eq!(data, json!([device]));
        } else {
            assert_eq!(op, "check");
        }
        let ok = allowed_at_check.load(Ordering::SeqCst);
        Box::pin(async move { Ok(json!(ok)) })
    });
    let host = listener(address, dispatch).await;
    let server = tokio::spawn(async move {
        let (conn, _) = tcp.accept().await.unwrap();
        // The original pre-connect check already succeeded. Revoke before TLS completes.
        allowed.store(!revoke, Ordering::SeqCst);
        let mut tls = tls;
        if h2 {
            tls.alpn_protocols = vec![b"h2".to_vec()];
        }
        let mut conn = tokio_rustls::TlsAcceptor::from(Arc::new(tls))
            .accept(conn)
            .await
            .unwrap();
        let mut wire = Vec::new();
        if h2 {
            let mut server = h2::server::handshake(conn).await.unwrap();
            if let Some(Ok((req, mut respond))) = server.accept().await {
                let mut body = req.into_body();
                let read = async {
                    while let Some(Ok(bytes)) = body.data().await {
                        wire.extend_from_slice(&bytes);
                    }
                    let _ = respond.send_response(axum::http::Response::new(()), true);
                };
                tokio::select! {_=read=>{},_=server.accept()=>{}}
                let _ = tokio::time::timeout(Duration::from_millis(100), server.accept()).await;
            }
        } else {
            let mut buf = [0; 2048];
            while let Ok(n) = conn.read(&mut buf).await {
                if n == 0 {
                    break;
                }
                wire.extend_from_slice(&buf[..n]);
                if wire.windows(VALUE.len()).any(|w| w == VALUE.as_bytes()) {
                    let _ = conn
                        .write_all(
                            b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                        )
                        .await;
                    break;
                }
            }
        }
        wire.windows(VALUE.len())
            .filter(|w| *w == VALUE.as_bytes())
            .count()
    });
    let target = || Provider {
        base_url: format!("https://localhost:{}", address.port()),
        api_key: String::new(),
        unnamed: false,
    };
    assert!(host.bind_provider(target()).is_ok());
    assert!(
        host.bind_provider(Provider {
            base_url: "https://other.invalid".into(),
            ..target()
        })
        .is_err()
    );
    let request = question(&[result(&host, device)]);
    let result = serve(State(host), request).await;
    let observed = tokio::time::timeout(Duration::from_secs(6), server)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        observed,
        usize::from(!revoke),
        "received protected body, h2={h2} revoke={revoke}"
    );
    assert_eq!(result.is_ok_and(|r| r.status().is_success()), !revoke);
}
#[tokio::test]
async fn http1_checks_after_connect() {
    handoff(false, false).await;
    handoff(false, true).await;
}
#[tokio::test]
async fn http2_checks_after_connect() {
    handoff(true, false).await;
    handoff(true, true).await;
}

/// What the dispatcher of one run keeps for all its listeners: the receipts of held results and their marks.
type Run = Arc<std::sync::Mutex<BTreeMap<uuid::Uuid, Value>>>;

/// What each of the run's computers says: yes, no, or nothing at all.
type Computers = Arc<std::sync::Mutex<BTreeMap<uuid::Uuid, Option<bool>>>>;

/// One listener of the run; `agrees` are its computers, `asked` counts how often they were asked.
async fn listener_of(
    run: &Run,
    address: std::net::SocketAddr,
    agrees: &Computers,
    asked: &Arc<AtomicU64>,
) -> Arc<Host> {
    let (run, agrees, asked) = (run.clone(), agrees.clone(), asked.clone());
    let dispatch: Local = Arc::new(move |op, data| {
        let mut run = run.lock().unwrap();
        let calls = |data: &Value| serde_json::from_value::<Vec<uuid::Uuid>>(data.clone()).unwrap();
        let mut silent = false;
        let reply = match op.as_str() {
            "confirm" => {
                asked.fetch_add(1, Ordering::SeqCst);
                // As the dispatcher answers for several: one no is a no, else one silence leaves it open.
                let agrees = agrees.lock().unwrap();
                let says: Vec<_> = calls(&data)
                    .iter()
                    .map(|id| agrees.get(id).copied().flatten())
                    .collect();
                let answer = if says.contains(&Some(false)) {
                    Some(false)
                } else {
                    (!says.contains(&None)).then_some(true)
                };
                silent = answer.is_none();
                json!(answer)
            }
            "restore" => calls(&data)
                .into_iter()
                .filter_map(|call| {
                    run.get(&call).map(|receipt| {
                        json!({"call":call,"devices":receipt["devices"],"delivered":receipt["delivered"]==true,
                            "text":if receipt["delivered"]==false {Value::Null} else {receipt["text"].clone()}})
                    })
                })
                .collect(),
            "settled" => {
                for call in calls(&data["calls"]) {
                    run.get_mut(&call).unwrap()["delivered"] = data["delivered"].clone();
                }
                Value::Null
            }
            _ => json!(true),
        };
        Box::pin(async move { if silent { Err(ENDED) } else { Ok(reply) } })
    });
    listener(address, dispatch).await
}

/// The same result in one model request after the other, as the engine sends its whole history each time.
/// A step: does a new listener of the run take over first, does the computer agree, and the status the model
/// service answers with. Returns for each step the body the service got and how often the computer was
/// asked up to then.
async fn listeners(steps: &'static [(bool, Option<bool>, u16)]) -> Vec<(String, usize)> {
    let steps = steps.iter().map(|(f, a, s)| (*f, vec![*a], *s));
    requests(steps.collect()).await
}
/// `listeners` with several computers: each step names what each of them says, and every request carries one
/// result of each, `VALUE-0`, `VALUE-1` and so on. The body of a step is that of the request the service
/// answered.
async fn requests(steps: Vec<(bool, Vec<Option<bool>>, u16)>) -> Vec<(String, usize)> {
    let acceptor = tokio_rustls::TlsAcceptor::from(Arc::new(tls()));
    let tcp = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = tcp.local_addr().unwrap();
    let (run, agrees, asked) = (
        Run::default(),
        Computers::default(),
        Arc::new(AtomicU64::new(0)),
    );
    let mut host = listener_of(&run, address, &agrees, &asked).await;
    let (mut devices, mut texts) = (Vec::new(), Vec::new());
    for n in 0..steps[0].1.len() {
        let (call, device) = (uuid::Uuid::new_v4(), uuid::Uuid::new_v4());
        let value = format!("{VALUE}-{n}");
        run.lock()
            .unwrap()
            .insert(call, json!({"devices":[device],"text":value}));
        let held = json!({"_delivery":[call,[device]],"content":[{"type":"text","text":value}]});
        let mut held = host.deliveries.hold(held).map_err(|e| e.1).unwrap();
        texts.push(held["content"][0]["text"].take());
        devices.push(device);
    }
    let mut seen = Vec::new();
    for (fresh, agree, status) in steps {
        if fresh {
            host = listener_of(&run, address, &agrees, &asked).await;
        }
        agrees
            .lock()
            .unwrap()
            .extend(devices.iter().copied().zip(agree));
        let bodies = std::sync::Mutex::new(Vec::new());
        // One connection after the other until the listener has its answer.
        let service = async {
            loop {
                let (conn, _) = tcp.accept().await.unwrap();
                let Ok(mut conn) = acceptor.accept(conn).await else {
                    continue;
                };
                let (mut wire, mut buf) = (Vec::new(), [0; 2048]);
                // The whole request, or what there is of it when the listener gives up.
                while !wire.ends_with(b"]}")
                    && let Ok(n @ 1..) = conn.read(&mut buf).await
                {
                    wire.extend_from_slice(&buf[..n]);
                }
                let wire = String::from_utf8_lossy(&wire).into_owned();
                bodies.lock().unwrap().push(
                    wire.split_once("\r\n\r\n")
                        .map(|(_, body)| body.to_owned())
                        .unwrap_or_default(),
                );
                let head = format!(
                    "HTTP/1.1 {status} Answer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                );
                let _ = conn.write_all(head.as_bytes()).await;
                let _ = conn.shutdown().await;
            }
        };
        tokio::time::timeout(Duration::from_secs(6), async {
            tokio::select! {
                _ = service => {}
                _ = serve(State(host.clone()), question(&texts)) => {}
            }
        })
        .await
        .unwrap();
        let body = bodies.lock().unwrap().pop().unwrap_or_default();
        seen.push((body, asked.load(Ordering::SeqCst) as usize));
    }
    seen
}
/// Whether the result went out in each step, within one listener.
async fn conversation(steps: &'static [(bool, u16)]) -> Vec<(bool, usize)> {
    let steps: Vec<_> = steps.iter().map(|(a, s)| (false, Some(*a), *s)).collect();
    went_out(listeners(steps.leak()).await)
}
fn went_out(seen: Vec<(String, usize)>) -> Vec<(bool, usize)> {
    seen.into_iter()
        .map(|(body, asked)| (body.contains(VALUE), asked))
        .collect()
}
/// A model that sees a result only in the request right after it reads the receipt again and again.
#[tokio::test]
async fn a_delivered_result_stays_in_the_conversation() {
    assert_eq!(
        conversation(&[(true, 200), (true, 200), (true, 200)]).await,
        [(true, 1), (true, 1), (true, 1)]
    );
    // Its computer may be asleep or gone by then: the model service has the result already.
    assert_eq!(
        conversation(&[(true, 200), (false, 200)]).await,
        [(true, 1), (true, 1)]
    );
}
#[tokio::test]
async fn a_request_the_model_service_refused_is_no_delivery() {
    // The engine tries again: the result is still there, and its computer is asked again.
    assert_eq!(
        conversation(&[(true, 503), (true, 429), (true, 200), (true, 200)]).await,
        [(true, 1), (true, 2), (true, 3), (true, 3)]
    );
    assert_eq!(
        conversation(&[(true, 503), (false, 200)]).await,
        [(true, 1), (false, 2)]
    );
}
#[tokio::test]
async fn a_result_its_computer_refused_never_leaves() {
    assert_eq!(
        conversation(&[(false, 200), (true, 200)]).await,
        [(false, 1), (false, 1)]
    );
}

/// A wait for her yes or a restart gives the run a new listener. What was delivered stays, byte for byte,
/// also while its computer is off.
#[tokio::test]
async fn a_delivered_result_stays_for_the_listeners_after_it() {
    let seen = listeners(&[
        (false, Some(true), 200),
        (true, Some(false), 200),
        (false, Some(false), 200),
    ])
    .await;
    assert!(seen[0].0.contains(VALUE));
    assert_eq!(
        seen.iter().map(|s| s.1).collect::<Vec<_>>(),
        [1, 1, 1],
        "asked again after the delivery"
    );
    assert!(
        seen.iter().all(|s| s.0 == seen[0].0),
        "the history changed: {seen:?}"
    );
}
/// A computer that does not answer has refused nothing: this listener holds the result back, the next asks again.
#[tokio::test]
async fn a_computer_that_does_not_answer_is_asked_again_by_a_later_listener() {
    assert_eq!(
        went_out(
            listeners(&[
                (false, None, 200),
                (false, Some(true), 200),
                (true, Some(true), 200)
            ])
            .await
        ),
        [(false, 1), (false, 1), (true, 2)]
    );
}
#[tokio::test]
async fn a_result_never_delivered_is_asked_for_by_the_listener_that_first_passes_it_on() {
    assert_eq!(
        went_out(
            listeners(&[
                (false, Some(true), 503),
                (true, Some(true), 200),
                (true, Some(false), 200)
            ])
            .await
        ),
        [(true, 1), (true, 2), (true, 2)]
    );
    // Its computer is switched off when the run goes on: nothing leaves, and not later either.
    assert_eq!(
        went_out(
            listeners(&[
                (false, Some(true), 503),
                (true, Some(false), 200),
                (true, Some(true), 200)
            ])
            .await
        ),
        [(true, 1), (false, 2), (false, 2)]
    );
}
#[tokio::test]
async fn a_refusal_holds_for_the_listeners_after_it() {
    assert_eq!(
        went_out(listeners(&[(false, Some(false), 200), (true, Some(true), 200)]).await),
        [(false, 1), (false, 1)]
    );
}
/// A reference opens nothing without a receipt of this run, and nothing outside the place of a tool result.
/// The engine's summary request keeps tool results in their places; what it writes into one text stays closed.
#[tokio::test]
async fn what_only_looks_like_a_reference_opens_nothing_and_a_summary_request_reads_the_history() {
    let run = Run::default();
    // Its computer is never asked here; `asked` proves it.
    let (agrees, asked) = (Computers::default(), Arc::new(AtomicU64::new(0)));
    let address = "127.0.0.1:9".parse().unwrap();
    let call = uuid::Uuid::new_v4();
    run.lock().unwrap().insert(
        call,
        json!({"devices":[uuid::Uuid::new_v4()],"text":VALUE,"delivered":true}),
    );
    let reference = format!("lumen-pending:{}", call.simple());
    let sent = |run: Run, body: Value| {
        let (agrees, asked) = (agrees.clone(), asked.clone());
        async move {
            let host = listener_of(&run, address, &agrees, &asked).await;
            let raw = Bytes::from(body.to_string());
            let (out, waiting) = host.prepare_model(raw).await.map_err(|e| e.1).unwrap();
            assert!(waiting.is_empty());
            String::from_utf8(out.to_vec()).unwrap()
        }
    };
    let flat = format!("[Tool result]: {reference}");
    let summary = json!({"messages":[
        {"role":"tool","tool_call_id":"one","content":reference},
        {"role":"user","content":flat},
        {"role":"user","content":"Summarize the conversation above."}]});
    let out = sent(run.clone(), summary).await;
    assert!(out.contains(VALUE) && out.contains(&flat), "{out}");
    let spoken = json!({"messages":[{"role":"user","content":reference},{"role":"assistant","content":reference}]});
    assert!(!sent(run.clone(), spoken).await.contains(VALUE));
    // Another run has no receipt of that name.
    let foreign = json!({"messages":[{"role":"tool","tool_call_id":"one","content":reference}]});
    assert!(!sent(Run::default(), foreign).await.contains(VALUE));
    assert_eq!(asked.load(Ordering::SeqCst), 0);
}

/// Each computer answers for itself: what one says or leaves unsaid keeps back nothing of the other's.
#[tokio::test]
async fn one_computer_keeps_back_nothing_of_another() {
    let carried = |body: &str| [0, 1].map(|n| body.contains(&format!("{VALUE}-{n}")));
    for (other, later) in [(Some(false), false), (None, true)] {
        let seen = requests(vec![
            (false, vec![Some(true), other], 200),
            (true, vec![Some(true), Some(true)], 200),
        ])
        .await;
        assert_eq!(carried(&seen[0].0), [true, false], "{seen:?}");
        // Her no holds; a computer that said nothing is asked again by the next listener.
        assert_eq!(carried(&seen[1].0), [true, later], "{seen:?}");
    }
}
/// A computer that is off or says no costs the request its own results and nothing else.
#[tokio::test]
async fn the_request_goes_without_what_its_computer_does_not_agree_to() {
    for says in [None, Some(false)] {
        let seen = requests(vec![(false, vec![says], 200)]).await;
        let body = &seen[0].0;
        assert!(
            body.contains("Result held back") && !body.contains(VALUE),
            "{says:?}: {body:?}"
        );
    }
}

/// How the model service takes a request before it answers 200.
#[derive(Clone)]
enum Takes {
    Whole,
    /// Answers before it has read the body.
    Early,
    /// Reads all of it and answers only when told.
    Held(Arc<tokio::sync::Notify>),
}

/// One listener whose requests may overlap, all of them carrying the same held result.
struct Overlap {
    host: Arc<Host>,
    reference: Value,
    asked: Arc<AtomicU64>,
    /// Did each request the service has read carry the result?
    got: Arc<std::sync::Mutex<Vec<bool>>>,
}

/// The computer answers from `says`, each after its pause in milliseconds, and yes once that is used up; with
/// `ends` the listener ends while it is asked. The service takes the requests as `takes` says, later ones whole.
async fn overlap(takes: Vec<Takes>, says: Vec<(bool, u64)>, ends: bool) -> Overlap {
    let acceptor = tokio_rustls::TlsAcceptor::from(Arc::new(tls()));
    let tcp = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = tcp.local_addr().unwrap();
    let got: Arc<std::sync::Mutex<Vec<bool>>> = Arc::default();
    let seen = got.clone();
    tokio::spawn(async move {
        let mut takes = takes.into_iter();
        while let Ok((conn, _)) = tcp.accept().await {
            let (acceptor, seen) = (acceptor.clone(), seen.clone());
            let take = takes.next().unwrap_or(Takes::Whole);
            tokio::spawn(async move {
                let Ok(mut conn) = acceptor.accept(conn).await else {
                    return;
                };
                let (mut wire, mut buf) = (Vec::new(), [0; 2048]);
                if let Takes::Early = take {
                    while !wire.windows(4).any(|w| w == b"\r\n\r\n")
                        && let Ok(n @ 1..) = conn.read(&mut buf).await
                    {
                        wire.extend_from_slice(&buf[..n]);
                    }
                    let _ = conn
                        .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
                        .await;
                    let _ = conn.flush().await;
                }
                while !wire.ends_with(b"]}")
                    && let Ok(Ok(n @ 1..)) =
                        tokio::time::timeout(Duration::from_secs(2), conn.read(&mut buf)).await
                {
                    wire.extend_from_slice(&buf[..n]);
                }
                seen.lock()
                    .unwrap()
                    .push(String::from_utf8_lossy(&wire).contains(VALUE));
                match take {
                    Takes::Early => return,
                    Takes::Held(answer) => answer.notified().await,
                    Takes::Whole => {}
                }
                let _ = conn
                    .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    .await;
                let _ = conn.shutdown().await;
            });
        }
    });
    let asked = Arc::new(AtomicU64::new(0));
    let (count, says) = (asked.clone(), std::sync::Mutex::new(says.into_iter()));
    let own: Arc<std::sync::OnceLock<Arc<Host>>> = Arc::default();
    let listener_itself = own.clone();
    let dispatch: Local = Arc::new(move |op, _| {
        let confirm = op == "confirm";
        count.fetch_add(u64::from(confirm), Ordering::SeqCst);
        if confirm && ends {
            listener_itself.get().unwrap().stop();
        }
        let next = confirm.then(|| says.lock().unwrap().next()).flatten();
        let (yes, pause) = next.unwrap_or((true, 0));
        Box::pin(async move {
            tokio::time::sleep(Duration::from_millis(pause)).await;
            Ok(json!(yes))
        })
    });
    let host = listener(address, dispatch).await;
    assert!(own.set(host.clone()).is_ok());
    let reference = result(&host, uuid::Uuid::new_v4());
    Overlap {
        host,
        reference,
        asked,
        got,
    }
}

impl Overlap {
    fn send(&self) -> tokio::task::JoinHandle<()> {
        let results = std::slice::from_ref(&self.reference);
        let request = serve(State(self.host.clone()), question(results));
        tokio::spawn(async move {
            if let Ok(answer) = request.await {
                let _ = axum::body::to_bytes(answer.into_body(), 1024).await;
            }
        })
    }
    /// Lets the server side note what it got, then: what each request carried and how often the computer was asked.
    async fn seen(&self) -> (Vec<bool>, u64) {
        tokio::time::sleep(Duration::from_millis(200)).await;
        (
            self.got.lock().unwrap().clone(),
            self.asked.load(Ordering::SeqCst),
        )
    }
}

/// An answer can arrive before the computer's: that request has not carried the result with her yes.
#[tokio::test]
async fn an_answer_before_her_yes_is_no_delivery() {
    for yes in [true, false] {
        let run = overlap(vec![Takes::Early], vec![(yes, 300)], false).await;
        run.send().await.unwrap();
        tokio::time::sleep(Duration::from_millis(600)).await;
        run.send().await.unwrap();
        run.send().await.unwrap();
        let (got, asked) = run.seen().await;
        // With her yes the next request asks again and delivers; after her no nothing goes out any more.
        assert_eq!(got[got.len() - 2..], [yes, yes], "{got:?}");
        assert_eq!(asked, if yes { 2 } else { 1 });
    }
}

/// Two requests at once: what one of them delivered stays, whatever the computer tells the other.
#[tokio::test]
async fn what_one_request_delivered_stays_when_another_is_refused() {
    // Refused after the other was delivered, and refused while the other still waits for its answer.
    for waits in [false, true] {
        let answer = Arc::new(tokio::sync::Notify::new());
        let first = if waits {
            Takes::Held(answer.clone())
        } else {
            Takes::Whole
        };
        let run = overlap(vec![first], vec![(true, 50), (false, 300)], false).await;
        let one = run.send();
        if waits {
            tokio::time::sleep(Duration::from_millis(200)).await;
        }
        let other = run.send();
        other.await.unwrap();
        answer.notify_one();
        one.await.unwrap();
        run.seen().await;
        run.send().await.unwrap();
        let (got, asked) = run.seen().await;
        assert_eq!(got.last(), Some(&true), "waits={waits}: {got:?}");
        // The refused request goes once more; once the other is delivered, it carries the result too.
        let carried = got.iter().filter(|sent| **sent).count();
        assert_eq!(carried, if waits { 2 } else { 3 }, "{got:?}");
        assert_eq!(asked, 2);
    }
}

#[tokio::test]
async fn nothing_leaves_when_the_listener_ends_while_the_computer_is_asked() {
    let run = overlap(vec![], vec![], true).await;
    run.send().await.unwrap();
    assert_eq!(run.seen().await, (vec![false], 1));
}

/// Her no to one of two requests that both carry the result: the other does not take it out after all.
#[tokio::test]
async fn nothing_leaves_when_her_no_comes_before_her_yes_to_another_request() {
    let run = overlap(vec![], vec![(false, 300), (true, 50)], false).await;
    let (one, other) = (run.send(), run.send());
    one.await.unwrap();
    other.await.unwrap();
    run.seen().await;
    run.send().await.unwrap();
    let (got, asked) = run.seen().await;
    assert!(got.iter().all(|sent| !sent), "{got:?}");
    assert_eq!(asked, 2);
}
