//! A local TLS/HTTP2 peer and an intentionally public test-only key; never contacts Apple.
use super::*;
use ring::signature::{ECDSA_P256_SHA256_FIXED, KeyPair, UnparsedPublicKey};
use rustls::pki_types::CertificateDer;
use std::sync::Arc;
use tokio::{net::TcpListener, sync::mpsc};

const PEM: &[u8] = include_bytes!("../../../tests/fixtures/push/localhost.pem");
const KEY: &[u8] = include_bytes!("../../../tests/fixtures/push/test-only.p8");
const TOKEN: &str = "abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01";

async fn peer(
    status: u16,
    body: &'static str,
    slow: bool,
    gate: Option<Arc<tokio::sync::Notify>>,
) -> (
    Connection,
    mpsc::Receiver<(axum::http::HeaderMap, String, Vec<u8>)>,
    tokio::task::JoinHandle<()>,
) {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let key = PrivatePkcs8KeyDer::from_pem_slice(KEY).unwrap();
    let signing = EcdsaKeyPair::from_pkcs8(
        &ECDSA_P256_SHA256_FIXED_SIGNING,
        key.secret_pkcs8_der(),
        &SystemRandom::new(),
    )
    .unwrap();
    let mut tls = rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(
            vec![CertificateDer::from_pem_slice(PEM).unwrap()],
            key.into(),
        )
        .unwrap();
    tls.alpn_protocols = vec![b"h2".to_vec()];
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let (tx, rx) = mpsc::channel(8);
    let handle = tokio::spawn(async move {
        let (tcp, _) = listener.accept().await.unwrap();
        let tls = tokio_rustls::TlsAcceptor::from(Arc::new(tls))
            .accept(tcp)
            .await
            .unwrap();
        assert_eq!(tls.get_ref().1.alpn_protocol(), Some(b"h2".as_slice()));
        let mut h2 = h2::server::handshake(tls).await.unwrap();
        while let Some(Ok((request, mut response))) = h2.accept().await {
            let tx = tx.clone();
            let gate = gate.clone();
            tokio::spawn(async move {
                let (parts, mut input) = request.into_parts();
                let mut bytes = Vec::new();
                while let Some(Ok(chunk)) = input.data().await {
                    input.flow_control().release_capacity(chunk.len()).unwrap();
                    bytes.extend_from_slice(&chunk);
                }
                tx.send((parts.headers, parts.uri.path().to_owned(), bytes))
                    .await
                    .unwrap();
                if let Some(gate) = gate {
                    gate.notified().await;
                }
                if slow {
                    tokio::time::sleep(Duration::from_secs(5)).await;
                }
                if let Ok(mut output) = response.send_response(
                    axum::http::Response::builder()
                        .status(status)
                        .body(())
                        .unwrap(),
                    body.is_empty(),
                ) && !body.is_empty()
                {
                    let _ = output.send_data(body.as_bytes().into(), true);
                }
            });
        }
    });
    let connection = Connection {
        provider: Provider {
            key: signing,
            team: "B123456789".into(),
            key_id: "A123456789".into(),
            topic: "li.example.Lumen".into(),
            host: format!("localhost:{}", address.port()),
            identity: [0; 32],
        },
        client: client()
            .add_root_certificate(reqwest::Certificate::from_pem(PEM).unwrap())
            .build()
            .unwrap(),
        jwt: None,
    };
    (connection, rx, handle)
}

pub(crate) async fn testing_transport(
    status: u16,
    body: &'static str,
    gate: Option<Arc<tokio::sync::Notify>>,
) -> (
    Transport,
    mpsc::Receiver<(axum::http::HeaderMap, String, Vec<u8>)>,
    tokio::task::JoinHandle<()>,
) {
    let (connection, received, server) = peer(status, body, false, gate).await;
    (
        Transport {
            connection: Some(connection),
            test_connection: true,
            ..Default::default()
        },
        received,
        server,
    )
}

#[tokio::test]
async fn actual_tls_http2_payload_and_cached_signed_jwt() {
    let (mut c, mut captured, server) = peer(200, "", false, None).await;
    let payload = json!({"aps":{"alert":"Lumen: Neue Mitteilungen warten auf dich."},"lumen_notification_id":"123"});
    assert_eq!(
        c.send(TOKEN, &payload, 12345, "lumen-notification-123")
            .await
            .0,
        Delivery::Accepted
    );
    let (headers, path, body) = captured.recv().await.unwrap();
    assert_eq!(path, format!("/3/device/{TOKEN}"));
    assert_eq!(serde_json::from_slice::<Value>(&body).unwrap(), payload);
    assert_eq!(headers["apns-topic"], "li.example.Lumen");
    assert_eq!(headers["apns-push-type"], "alert");
    assert_eq!(headers["apns-priority"], "10");
    assert_eq!(headers["apns-expiration"], "12345");
    assert_eq!(headers["apns-collapse-id"], "lumen-notification-123");
    let token = headers["authorization"]
        .to_str()
        .unwrap()
        .strip_prefix("bearer ")
        .unwrap();
    let segments = token.split('.').collect::<Vec<_>>();
    assert_eq!(segments.len(), 3);
    let header: Value =
        serde_json::from_slice(&URL_SAFE_NO_PAD.decode(segments[0]).unwrap()).unwrap();
    let claims: Value =
        serde_json::from_slice(&URL_SAFE_NO_PAD.decode(segments[1]).unwrap()).unwrap();
    assert_eq!(
        header,
        json!({"alg":"ES256","kid":"A123456789","typ":"JWT"})
    );
    assert_eq!(claims["iss"], "B123456789");
    assert!(
        claims["iat"].as_u64().unwrap().abs_diff(
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_secs()
        ) < 3
    );
    UnparsedPublicKey::new(&ECDSA_P256_SHA256_FIXED, c.provider.key.public_key())
        .verify(
            format!("{}.{}", segments[0], segments[1]).as_bytes(),
            &URL_SAFE_NO_PAD.decode(segments[2]).unwrap(),
        )
        .unwrap();
    assert!(c.authorization().unwrap().is_sensitive());
    assert_eq!(
        c.send(TOKEN, &payload, 12345, "lumen-notification-123")
            .await
            .0,
        Delivery::Accepted
    );
    assert_eq!(
        headers["authorization"],
        captured.recv().await.unwrap().0["authorization"]
    );
    c.jwt.as_mut().unwrap().1 = Instant::now() - Duration::from_secs(1801);
    assert_ne!(headers["authorization"], c.authorization().unwrap());
    server.abort();
}

#[tokio::test]
async fn protocol_errors_are_bounded_and_private() {
    let (mut c, _captured, server) = peer(410, "{\"reason\":\"Unregistered\"}", false, None).await;
    assert_eq!(
        c.send(TOKEN, &json!({}), 1, "test").await.0,
        Delivery::InvalidToken
    );
    server.abort();
    let (mut c, _captured, server) =
        peer(500, "{\"reason\":\"InternalServerError\"}", false, None).await;
    assert_eq!(
        c.send(TOKEN, &json!({}), 1, "test").await,
        (Delivery::Deferred, Duration::from_secs(900))
    );
    server.abort();
    let (mut c, _captured, server) = peer(200, "", true, None).await;
    let start = Instant::now();
    assert_eq!(
        c.send(TOKEN, &json!({}), 1, "test").await.0,
        Delivery::Deferred
    );
    assert!(start.elapsed() < Duration::from_secs(4));
    server.abort();
}

#[tokio::test]
async fn invalid_payload_and_token_do_not_reach_peer() {
    let (mut c, mut captured, server) = peer(200, "", false, None).await;
    assert_eq!(
        c.send("not-a-token", &json!({}), 1, "test").await.0,
        Delivery::Deferred
    );
    assert_eq!(
        c.send(TOKEN, &json!({"body":"x".repeat(4097)}), 1, "test")
            .await
            .0,
        Delivery::Deferred
    );
    assert!(captured.try_recv().is_err());
    server.abort();
}

#[test]
fn response_classification_never_hot_loops() {
    for (status, reason, kind, seconds) in [
        (410, Some("Unregistered"), Delivery::InvalidToken, 0),
        (400, Some("BadDeviceToken"), Delivery::InvalidToken, 0),
        (400, Some("DeviceTokenNotForTopic"), Delivery::Deferred, 900),
        (429, Some("TooManyRequests"), Delivery::Deferred, 60),
        (500, None, Delivery::Deferred, 900),
        (503, None, Delivery::Deferred, 900),
        (403, Some("ExpiredProviderToken"), Delivery::Deferred, 900),
        (400, None, Delivery::Deferred, 30),
    ] {
        assert_eq!(
            classify(status, reason),
            (kind, Duration::from_secs(seconds))
        );
    }
}

#[tokio::test]
async fn a_call_takes_the_voip_topic_rings_once_and_holds_no_hint_back() {
    let once = (7, uuid::Uuid::from_u128(1));
    let payload = json!({"meeting":"synthetic"});
    let (mut transport, mut captured, server) = testing_transport(200, "", None).await;
    for _ in 0..2 {
        assert_eq!(
            transport.ring(TOKEN, &payload, once).await,
            Delivery::Accepted
        );
    }
    let (headers, path, _) = captured.recv().await.unwrap();
    assert_eq!(path, format!("/3/device/{TOKEN}"));
    assert_eq!(headers["apns-topic"], "li.example.Lumen.voip");
    assert_eq!(headers["apns-push-type"], "voip");
    assert_eq!(headers["apns-priority"], "10");
    assert_eq!(headers["apns-expiration"], "0");
    assert!(!headers.contains_key("apns-collapse-id"));
    assert!(captured.try_recv().is_err(), "One phone rings once");
    server.abort();

    let (mut refused, mut captured, server) =
        testing_transport(400, r#"{"reason":"DeviceTokenNotForTopic"}"#, None).await;
    assert_eq!(
        refused.ring(TOKEN, &payload, once).await,
        Delivery::Deferred
    );
    assert!(captured.recv().await.is_some());
    assert_eq!(
        refused
            .send(TOKEN, &payload, 1, "lumen-notification-7")
            .await,
        Delivery::Deferred
    );
    assert!(captured.recv().await.is_some(), "The hint still goes out");
    server.abort();
}
