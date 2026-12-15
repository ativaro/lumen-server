//! Exercise the actual inference relay against the same local TLS fixture as the push tests.
use super::*;
use rustls::pki_types::{CertificateDer, PrivatePkcs8KeyDer, pem::PemObject};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
const PEM: &[u8] = include_bytes!("../../../tests/fixtures/push/localhost.pem");
const KEY: &[u8] = include_bytes!("../../../tests/fixtures/push/test-only.p8");
const VALUE: &str = "local-delivery-marker-4123";

async fn handoff(h2: bool, revoke: bool) {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let tls = rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(
            vec![CertificateDer::from_pem_slice(PEM).unwrap()],
            PrivatePkcs8KeyDer::from_pem_slice(KEY).unwrap().into(),
        )
        .unwrap();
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
    };
    assert!(host.bind_provider(target()).is_ok());
    assert!(host.bind_provider(target()).is_ok());
    assert!(
        host.bind_provider(Provider {
            base_url: "https://other.invalid".into(),
            ..target()
        })
        .is_err()
    );
    let held=host.deliveries.hold(json!({"_delivery":[uuid::Uuid::new_v4(),[device]],"content":[{"type":"text","text":VALUE}]})).map_err(|e|e.1).unwrap();
    let request = Request::builder()
        .method("POST")
        .uri("/model/responses")
        .header("authorization", "Bearer synthetic")
        .header("content-type", "application/json")
        .body(Body::from(json!({"input":[{"type":"function_call_output","call_id":"one","output":held["content"][0]["text"]}]}).to_string()))
        .unwrap();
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
