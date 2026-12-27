//! Live preview sockets keep the HTTP preview's origin and revocation boundary per frame.
//! Frames are relayed unchanged (no extensions are negotiated), bounded to 1 MiB per message.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    code_preview::{self, COOKIE, Check, ORIGIN},
};
use axum::{
    body::Body,
    extract::Request,
    http::{Method, StatusCode, header},
    response::Response,
};
use std::{
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    net::TcpStream,
    sync::Semaphore,
};

static SLOTS: LazyLock<Arc<Semaphore>> = LazyLock::new(|| Arc::new(Semaphore::new(32)));
const LIMIT: u64 = 1024 * 1024;
const GUID: &str = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const TARGET: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Das Vorschauziel ist nicht verfügbar.",
);
const PATH: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
    .remove(b'_')
    .remove(b'.')
    .remove(b'-')
    .remove(b'~')
    .remove(b'/')
    .remove(b'@');

fn accept(key: &str) -> String {
    use base64::Engine;
    let digest = ring::digest::digest(
        &ring::digest::SHA1_FOR_LEGACY_USE_ONLY,
        format!("{key}{GUID}").as_bytes(),
    );
    base64::engine::general_purpose::STANDARD.encode(digest.as_ref())
}

/// Opens the app's socket through the runtime's selected local tunnel, keeping the window Host.
async fn connect(
    port: u16,
    request: String,
    key: &str,
    offered: &[String],
) -> Result<(BufReader<TcpStream>, Option<String>), ApiError> {
    let stream = TcpStream::connect(("127.0.0.1", port))
        .await
        .map_err(|_| TARGET)?;
    let mut upstream = BufReader::new(stream);
    upstream
        .get_mut()
        .write_all(request.as_bytes())
        .await
        .map_err(|_| TARGET)?;
    let (mut size, mut status, mut accepted, mut protocol) = (0, None, None, None);
    loop {
        let mut line = String::new();
        let read = (&mut upstream)
            .take(16 * 1024 - size as u64)
            .read_line(&mut line)
            .await
            .map_err(|_| TARGET)?;
        size += read;
        if read == 0 || !line.ends_with("\r\n") {
            return Err(TARGET);
        }
        let line = line.trim_end();
        if line.is_empty() {
            break;
        }
        if status.is_none() {
            status = Some(line.starts_with("HTTP/1.1 101"));
            continue;
        }
        let (name, value) = line.split_once(':').ok_or(TARGET)?;
        match name.trim().to_ascii_lowercase().as_str() {
            "sec-websocket-accept" => accepted = Some(value.trim().to_owned()),
            "sec-websocket-protocol" => protocol = Some(value.trim().to_owned()),
            "sec-websocket-extensions" => return Err(TARGET),
            _ => {}
        }
    }
    if status != Some(true)
        || accepted.as_deref() != Some(accept(key).as_str())
        || protocol.as_ref().is_some_and(|p| !offered.contains(p))
    {
        return Err(TARGET);
    }
    Ok((upstream, protocol))
}

pub(crate) async fn handle(
    db: Database,
    mut request: Request,
    netloc: String,
) -> Result<Response, ApiError> {
    let expected = format!("https://{netloc}");
    let headers = request.headers().clone();
    if headers.get(header::ORIGIN).and_then(|v| v.to_str().ok()) != Some(expected.as_str()) {
        return Err(ORIGIN);
    }
    let token = code_preview::cookie(&headers, COOKIE)
        .unwrap_or("")
        .to_owned();
    let grant = code_preview::grant(&db, &token, Some(&expected)).await?;
    if !grant.server {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die statische Vorschau hat keinen App-Server.",
        ));
    }
    let key = headers
        .get(header::SEC_WEBSOCKET_KEY)
        .and_then(|v| v.to_str().ok())
        .filter(|_| {
            request.method() == Method::GET
                && headers
                    .get(header::SEC_WEBSOCKET_VERSION)
                    .is_some_and(|v| v == "13")
        })
        .ok_or_else(invalid)?
        .to_owned();
    let permit = SLOTS.clone().try_acquire_owned().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele offene Vorschau-Verbindungen.",
        )
    })?;
    let mut tx = db.mcp_actor(grant.user).await?;
    let target = code_preview::runtime(&mut tx, grant.entry, Method::GET, "preview-socket").await?;
    tx.commit().await?;
    let port = target["port"]
        .as_u64()
        .filter(|p| (1024..=65535).contains(p) && target["port"].is_u64())
        .ok_or(TARGET)? as u16;
    let mut path = percent_encoding::utf8_percent_encode(
        &percent_encoding::percent_decode_str(request.uri().path()).decode_utf8_lossy(),
        PATH,
    )
    .to_string();
    if let Some(query) = request.uri().query().filter(|q| !q.is_empty()) {
        path += &format!("?{query}");
    }
    let offered: Vec<String> = headers
        .get_all(header::SEC_WEBSOCKET_PROTOCOL)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(','))
        .map(|p| p.trim().to_owned())
        .filter(|p| !p.is_empty())
        .collect();
    let cookies = code_preview::forwarded_cookies(
        &headers
            .get_all(header::COOKIE)
            .iter()
            .filter_map(|v| v.to_str().ok())
            .collect::<Vec<_>>()
            .join("; "),
    );
    use base64::Engine;
    let upstream_key = base64::engine::general_purpose::STANDARD.encode(rand_key()?);
    let mut handshake = format!(
        "GET {path} HTTP/1.1\r\nHost: {netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {upstream_key}\r\nSec-WebSocket-Version: 13\r\nOrigin: {expected}\r\nCookie: {cookies}\r\n"
    );
    if !offered.is_empty() {
        handshake += &format!("Sec-WebSocket-Protocol: {}\r\n", offered.join(", "));
    }
    handshake += "\r\n";
    let (upstream, protocol) = tokio::time::timeout(
        Duration::from_secs(10),
        connect(port, handshake, &upstream_key, &offered),
    )
    .await
    .map_err(|_| TARGET)??;
    let check = Check::Window {
        db: db.clone(),
        token,
        expected,
    };
    check.run().await?;
    let upgrade = hyper::upgrade::on(&mut request);
    tokio::spawn(async move {
        let _permit = permit;
        if let Ok(client) = upgrade.await {
            relay(hyper_util::rt::TokioIo::new(client), upstream, check).await;
        }
    });
    let mut response = Response::builder()
        .status(StatusCode::SWITCHING_PROTOCOLS)
        .header(header::UPGRADE, "websocket")
        .header(header::CONNECTION, "Upgrade")
        .header(header::SEC_WEBSOCKET_ACCEPT, accept(&key));
    if let Some(protocol) = protocol {
        response = response.header(header::SEC_WEBSOCKET_PROTOCOL, protocol);
    }
    response.body(Body::empty()).map_err(|_| TARGET)
}

fn rand_key() -> Result<[u8; 16], ApiError> {
    use ring::rand::SecureRandom;
    let mut key = [0; 16];
    ring::rand::SystemRandom::new()
        .fill(&mut key)
        .map_err(|_| TARGET)?;
    Ok(key)
}

async fn relay<C: AsyncRead + AsyncWrite>(client: C, upstream: BufReader<TcpStream>, check: Check) {
    let (mut client_read, mut client_write) = tokio::io::split(client);
    let (mut upstream_read, mut upstream_write) = tokio::io::split(upstream);
    let code = {
        let incoming = frames(&mut client_read, &mut upstream_write, true, &check);
        let outgoing = frames(&mut upstream_read, &mut client_write, false, &check);
        let validity = async {
            loop {
                tokio::time::sleep(Duration::from_secs(1)).await;
                if check.run().await.is_err() {
                    return Some(1008);
                }
            }
        };
        tokio::select! {
            code = incoming => code,
            code = outgoing => code,
            code = validity => code,
        }
    };
    if let Some(code) = code {
        let [high, low] = u16::to_be_bytes(code);
        let _ = client_write.write_all(&[0x88, 2, high, low]).await;
    }
    let _ = client_write.shutdown().await;
    let _ = upstream_write.shutdown().await;
    if code.is_some() {
        // Dropping a socket with unread input resets it and can discard the close frame just sent;
        // read what the peer is still sending, bounded in time and size, so it sees the close code.
        let (mut rest, mut sink) = ((&mut client_read).take(4 * LIMIT), tokio::io::sink());
        let _ = tokio::time::timeout(
            Duration::from_secs(2),
            tokio::io::copy(&mut rest, &mut sink),
        )
        .await;
    }
}

/// Relays frames of one direction; returns the close code for the browser, or None at EOF.
async fn frames<R, W>(from: &mut R, to: &mut W, browser: bool, check: &Check) -> Option<u16>
where
    R: AsyncRead + Unpin,
    W: AsyncWrite + Unpin,
{
    let mut message = 0u64;
    loop {
        let mut head = [0u8; 14];
        from.read_exact(&mut head[..2]).await.ok()?;
        let (opcode, masked) = (head[0] & 0x0f, head[1] & 0x80 != 0);
        if head[0] & 0x70 != 0 || masked != browser || !matches!(opcode, 0 | 1 | 2 | 8 | 9 | 10) {
            return Some(1002);
        }
        let mut used = 2;
        let mut size = u64::from(head[1] & 0x7f);
        if size >= 126 {
            let extra = if size == 126 { 2 } else { 8 };
            from.read_exact(&mut head[2..2 + extra]).await.ok()?;
            size = head[2..2 + extra]
                .iter()
                .fold(0, |v, b| (v << 8) | u64::from(*b));
            used += extra;
        }
        if masked {
            from.read_exact(&mut head[used..used + 4]).await.ok()?;
            used += 4;
        }
        if opcode & 0x08 != 0 {
            if size > 125 || head[0] & 0x80 == 0 {
                return Some(1002);
            }
        } else {
            if opcode != 0 {
                message = 0;
            }
            message = message.saturating_add(size);
            if message > LIMIT {
                return Some(if browser { 1009 } else { 1011 });
            }
            if check.run().await.is_err() {
                return Some(1008);
            }
        }
        if to.write_all(&head[..used]).await.is_err() {
            return Some(1011);
        }
        let copied = tokio::io::copy(&mut (&mut *from).take(size), to)
            .await
            .unwrap_or(0);
        if copied != size || to.flush().await.is_err() {
            return Some(1011);
        }
    }
}
