//! Bounded, DNS-pinned IMAP over verified TLS. No protocol traffic is logged.
use crate::api::ApiError;
use axum::http::StatusCode;
use base64::Engine;
use futures_util::TryStreamExt;
use serde_json::{Value, json};
use std::{
    io,
    pin::Pin,
    sync::Arc,
    task::{Context, Poll},
    time::Duration,
};
use tokio::{
    io::{AsyncRead, AsyncWrite, ReadBuf},
    net::TcpStream,
};
use tokio_rustls::{TlsConnector, client::TlsStream};

fn unavailable() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Das Postfach konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit.",
    )
}

struct Bounded<T> {
    inner: T,
    remaining: usize,
    line: Vec<u8>,
    literal: usize,
}
impl<T> std::fmt::Debug for Bounded<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("BoundedMailStream")
    }
}
impl<T> Bounded<T> {
    fn new(inner: T) -> Self {
        Self {
            inner,
            remaining: 8 * 1024 * 1024,
            line: Vec::new(),
            literal: 0,
        }
    }
    fn inspect(&mut self, bytes: &[u8]) -> io::Result<()> {
        for &byte in bytes {
            if self.literal > 0 {
                self.literal -= 1;
                continue;
            }
            self.line.push(byte);
            if self.line.len() > 1024 * 1024 {
                return Err(io::Error::other("IMAP line exceeds budget"));
            }
            if byte == b'\n' {
                let line = self.line.strip_suffix(b"\r\n").unwrap_or(&self.line);
                if let Some(end) = line.strip_suffix(b"}")
                    && let Some(start) = end.iter().rposition(|b| *b == b'{')
                {
                    let digits = end[start + 1..]
                        .strip_suffix(b"+")
                        .unwrap_or(&end[start + 1..]);
                    if !digits.is_empty() && digits.iter().all(u8::is_ascii_digit) {
                        let length = std::str::from_utf8(digits)
                            .ok()
                            .and_then(|s| s.parse::<usize>().ok())
                            .filter(|n| *n <= 2 * 1024 * 1024)
                            .ok_or_else(|| io::Error::other("IMAP literal exceeds budget"))?;
                        self.literal = length;
                    }
                }
                self.line.clear();
            }
        }
        Ok(())
    }
}
impl<T: AsyncRead + Unpin> AsyncRead for Bounded<T> {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        if buf.remaining() == 0 {
            return Poll::Ready(Ok(()));
        }
        if self.remaining == 0 {
            return Poll::Ready(Err(io::Error::other("IMAP response exceeds budget")));
        }
        let mut bytes = [0u8; 16384];
        let size = bytes.len().min(buf.remaining()).min(self.remaining);
        let mut read = ReadBuf::new(&mut bytes[..size]);
        match Pin::new(&mut self.inner).poll_read(cx, &mut read) {
            Poll::Pending => Poll::Pending,
            Poll::Ready(Err(error)) => Poll::Ready(Err(error)),
            Poll::Ready(Ok(())) => {
                let bytes = read.filled();
                self.inspect(bytes)?;
                self.remaining -= bytes.len();
                buf.put_slice(bytes);
                Poll::Ready(Ok(()))
            }
        }
    }
}
impl<T: AsyncWrite + Unpin> AsyncWrite for Bounded<T> {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.inner).poll_write(cx, buf)
    }
    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.inner).poll_flush(cx)
    }
    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.inner).poll_shutdown(cx)
    }
}

async fn connect(
    target: &Value,
) -> Result<async_imap::Client<Bounded<TlsStream<TcpStream>>>, ApiError> {
    let host = target["host"]
        .as_str()
        .filter(|s| {
            !s.is_empty()
                && s.len() <= 253
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".-:[]".contains(&b))
        })
        .ok_or_else(unavailable)?;
    let port = target["port"]
        .as_u64()
        .and_then(|p| u16::try_from(p).ok())
        .filter(|p| *p > 0)
        .ok_or_else(unavailable)?;
    let address = *crate::service_config::addresses(host.trim_matches(['[', ']']), port)
        .await
        .map_err(|_| unavailable())?
        .first()
        .ok_or_else(unavailable)?;
    let mut socket = tokio::time::timeout(Duration::from_secs(10), TcpStream::connect(address))
        .await
        .map_err(|_| unavailable())?
        .map_err(|_| unavailable())?;
    let starttls = match target["tls"].as_str() {
        Some("ssl") => false,
        Some("starttls") => true,
        _ => return Err(unavailable()),
    };
    if starttls {
        let mut client = async_imap::Client::new(Bounded::new(socket));
        client
            .read_response()
            .await
            .map_err(|_| unavailable())?
            .ok_or_else(unavailable)?;
        client
            .run_command_and_check_ok("STARTTLS", None)
            .await
            .map_err(|_| unavailable())?;
        socket = client.into_inner().inner;
    }
    let mut roots = rustls::RootCertStore::empty();
    for cert in rustls_native_certs::load_native_certs().certs {
        roots.add(cert).map_err(|_| unavailable())?;
    }
    if roots.is_empty() {
        return Err(unavailable());
    }
    let config = rustls::ClientConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_safe_default_protocol_versions()
    .map_err(|_| unavailable())?
    .with_root_certificates(roots)
    .with_no_client_auth();
    let server = rustls::pki_types::ServerName::try_from(host.trim_matches(['[', ']']).to_owned())
        .map_err(|_| unavailable())?;
    let socket = tokio::time::timeout(
        Duration::from_secs(10),
        TlsConnector::from(Arc::new(config)).connect(server, socket),
    )
    .await
    .map_err(|_| unavailable())?
    .map_err(|_| unavailable())?;
    let mut client = async_imap::Client::new(Bounded::new(socket));
    if !starttls {
        client
            .read_response()
            .await
            .map_err(|_| unavailable())?
            .ok_or_else(unavailable)?;
    }
    Ok(client)
}

struct OAuth<'a> {
    username: &'a str,
    token: &'a str,
}
impl async_imap::Authenticator for OAuth<'_> {
    type Response = String;
    fn process(&mut self, challenge: &[u8]) -> String {
        if challenge.is_empty() {
            format!(
                "user={}\x01auth=Bearer {}\x01\x01",
                self.username, self.token
            )
        } else {
            String::new()
        }
    }
}

fn display_name(value: &str) -> String {
    let mut out = String::new();
    let mut remaining = value;
    while let Some(start) = remaining.find('&') {
        out.push_str(&remaining[..start]);
        remaining = &remaining[start..];
        let Some(end) = remaining.find('-') else {
            break;
        };
        let code = &remaining[1..end];
        let decoded = if code.is_empty() {
            Some("&".to_owned())
        } else {
            let code = code.replace(',', "/");
            let code = format!("{code}{}", "=".repeat((4 - code.len() % 4) % 4));
            base64::engine::general_purpose::STANDARD
                .decode(code)
                .ok()
                .filter(|v| v.len() % 2 == 0)
                .and_then(|v| {
                    String::from_utf16(
                        &v.as_chunks::<2>()
                            .0
                            .iter()
                            .map(|p| u16::from_be_bytes([p[0], p[1]]))
                            .collect::<Vec<_>>(),
                    )
                    .ok()
                })
        };
        out.push_str(decoded.as_deref().unwrap_or(&remaining[..=end]));
        remaining = &remaining[end + 1..];
    }
    out.push_str(remaining);
    out
}

fn inbox_case(raw: &[u8]) -> Option<&str> {
    let end = raw.windows(2).position(|v| v == b"\r\n")?;
    let line = &raw[..end];
    let value = if line.ends_with(b"{5}") {
        raw.get(end + 2..end + 7)?
    } else if line.ends_with(b"\"") {
        line.get(line.len().checked_sub(6)?..line.len() - 1)?
    } else {
        line.get(line.len().checked_sub(5)?..)?
    };
    value
        .eq_ignore_ascii_case(b"INBOX")
        .then(|| std::str::from_utf8(value).ok())
        .flatten()
}

pub(crate) async fn folders(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<Value, ApiError> {
    if username.is_empty()
        || password.is_empty()
        || username.len() > 1200
        || password.len() > 32768
        || username
            .chars()
            .chain(password.chars())
            .any(|c| matches!(c, '\r' | '\n' | '\0'))
    {
        return Err(unavailable());
    }
    tokio::time::timeout(Duration::from_secs(30), async {
        let client = connect(target).await?;
        let mut session = login(client, username, password, oauth).await?;
        let mut stream = session
            .list(None, Some("\"*\""))
            .await
            .map_err(|_| unavailable())?;
        let mut folders = Vec::new();
        while let Some(name) = stream.try_next().await.map_err(|_| unavailable())? {
            if name
                .attributes()
                .iter()
                .any(|a| matches!(a, async_imap::types::NameAttribute::NoSelect))
            {
                continue;
            }
            // The protocol parser canonicalizes INBOX; retain the server's display spelling.
            let label = if name.name() == "INBOX" {
                inbox_case(name.borrow_owner().borrow_owner()).unwrap_or(name.name())
            } else {
                name.name()
            };
            let raw = label.as_bytes();
            if raw.is_empty() || raw.len() > 1024 || raw.iter().any(|b| *b < 32 || *b == 127) {
                return Err(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Ungültige Ordnerkennung.",
                ));
            }
            let id = if raw.eq_ignore_ascii_case(b"INBOX") {
                "INBOX".to_owned()
            } else {
                base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(raw)
            };
            folders.push(json!({"id":id,"name":display_name(label)}));
            if folders.len() == 200 {
                return Ok(json!({"folders":folders,"truncated":true}));
            }
        }
        Ok(json!({"folders":folders,"truncated":false}))
    })
    .await
    .map_err(|_| unavailable())?
}

async fn login<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    client: async_imap::Client<T>,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<async_imap::Session<T>, ApiError> {
    if oauth {
        client
            .authenticate(
                "XOAUTH2",
                OAuth {
                    username,
                    token: password,
                },
            )
            .await
    } else {
        client.login(username, password).await
    }
    .map_err(|_| unavailable())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn utf7_names_and_literal_allocation_limit() {
        assert_eq!(display_name("A&-B"), "A&B");
        assert_eq!(display_name("&U,BTFw-"), "台北");
        assert_eq!(display_name("broken &--"), "broken &-");
        let mut stream = Bounded::new(());
        assert!(stream.inspect(b"* LIST () / {524288000}\r\n").is_err());
        let mut stream = Bounded::new(());
        stream.inspect(b"* LIST () / {5}\r\n{9}\r\n\r\n").unwrap();
        assert_eq!(stream.literal, 0);
        for raw in [
            b"* LIST () \"/\" \"inbox\"\r\n".as_slice(),
            b"* LIST () NIL inbox\r\n",
            b"* LIST () NIL {5}\r\ninbox\r\n",
        ] {
            assert_eq!(inbox_case(raw), Some("inbox"));
        }
    }
    #[tokio::test]
    async fn oauth_sasl_uses_only_the_current_token() {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        let (client, server) = tokio::io::duplex(4096);
        let peer = tokio::spawn(async move {
            let (read, mut write) = tokio::io::split(server);
            let mut read = BufReader::new(read);
            let mut line = String::new();
            write.write_all(b"* OK test\r\n").await.unwrap();
            read.read_line(&mut line).await.unwrap();
            let tag = line.split_whitespace().next().unwrap().to_owned();
            assert!(line.contains("AUTHENTICATE XOAUTH2"));
            write.write_all(b"+ \r\n").await.unwrap();
            line.clear();
            read.read_line(&mut line).await.unwrap();
            assert_eq!(
                base64::engine::general_purpose::STANDARD
                    .decode(line.trim())
                    .unwrap(),
                b"user=user@example.test\x01auth=Bearer current-token\x01\x01"
            );
            write
                .write_all(format!("{tag} OK accepted\r\n").as_bytes())
                .await
                .unwrap();
        });
        let mut client = async_imap::Client::new(client);
        client.read_response().await.unwrap();
        assert!(
            login(client, "user@example.test", "current-token", true)
                .await
                .is_ok()
        );
        peer.await.unwrap();
    }
}
