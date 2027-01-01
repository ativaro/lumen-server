//! Bounded, DNS-pinned IMAP over verified TLS. No protocol traffic is logged.
use crate::api::ApiError;
use axum::http::StatusCode;
use base64::Engine;
use futures_util::TryStreamExt;
use serde_json::{Value, json};
use std::{
    io,
    pin::Pin,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
    task::{Context, Poll},
    time::{Duration, Instant},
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

/// What one connection may receive for one read.
const BUDGET: usize = 8 * 1024 * 1024;

pub(crate) struct Bounded<T> {
    inner: T,
    remaining: usize,
    line: Vec<u8>,
    literal: usize,
    nesting: usize,
    quoted: bool,
    escaped: bool,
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
            remaining: BUDGET,
            line: Vec::new(),
            literal: 0,
            nesting: 0,
            quoted: false,
            escaped: false,
        }
    }
    fn inspect(&mut self, bytes: &[u8]) -> io::Result<()> {
        for &byte in bytes {
            if self.literal > 0 {
                self.literal -= 1;
                continue;
            }
            self.line.push(byte);
            if self.escaped {
                self.escaped = false;
            } else if self.quoted && byte == b'\\' {
                self.escaped = true;
            } else if byte == b'"' {
                self.quoted = !self.quoted;
            } else if !self.quoted {
                if byte == b'(' {
                    self.nesting += 1;
                    if self.nesting > 128 {
                        return Err(io::Error::other("IMAP nesting exceeds budget"));
                    }
                } else if byte == b')' {
                    self.nesting = self.nesting.saturating_sub(1);
                }
            }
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
                if self.literal == 0 {
                    self.nesting = 0;
                    self.quoted = false;
                    self.escaped = false;
                }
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
    let socket = secure(socket, host).await?;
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

pub(crate) async fn secure(
    socket: TcpStream,
    host: &str,
) -> Result<TlsStream<TcpStream>, ApiError> {
    let config = if let Some(slot) = crate::inbox_bridge::pool::host(host)? {
        slot.tls()?
    } else {
        let mut roots = rustls::RootCertStore::empty();
        for cert in rustls_native_certs::load_native_certs().certs {
            roots.add(cert).map_err(|_| unavailable())?;
        }
        if roots.is_empty() {
            return Err(unavailable());
        }
        rustls::ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_safe_default_protocol_versions()
        .map_err(|_| unavailable())?
        .with_root_certificates(roots)
        .with_no_client_auth()
    };
    let server = rustls::pki_types::ServerName::try_from(host.trim_matches(['[', ']']).to_owned())
        .map_err(|_| unavailable())?;
    let socket = tokio::time::timeout(
        Duration::from_secs(10),
        TlsConnector::from(Arc::new(config)).connect(server, socket),
    )
    .await
    .map_err(|_| unavailable())?
    .map_err(|_| unavailable())?;
    Ok(socket)
}

pub(crate) type Mailbox = async_imap::Session<Bounded<TlsStream<TcpStream>>>;
type Kept = Vec<([u8; 32], Instant, Mailbox)>;

/// Signed-in sessions between folder reads: connecting, TLS and signing in cost more than the list itself. One per
/// server and credentials (a new password or token is another one). Changes and attachments sign in afresh.
// a list, swept when a folder is read; add a timer if idle connections ever matter on a quiet server.
static KEPT: Mutex<Kept> = Mutex::new(Vec::new());
const KEPT_FOR: Duration = Duration::from_secs(600);

fn kept() -> MutexGuard<'static, Kept> {
    let mut kept = KEPT.lock().unwrap_or_else(PoisonError::into_inner);
    kept.retain(|(_, since, _)| since.elapsed() < KEPT_FOR);
    kept
}

/// Only after a read that ran to its end: a cut off one leaves answers in the pipe.
fn keep(key: [u8; 32], session: Mailbox) {
    let mut kept = kept();
    kept.retain(|(other, ..)| *other != key);
    kept.push((key, Instant::now(), session));
}

/// A signed-in session with `folder` open read-only: the kept one if it still opens the folder, else a new one.
async fn examine(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    folder: &str,
) -> Result<([u8; 32], Mailbox, async_imap::types::Mailbox), ApiError> {
    use sha2::{Digest, Sha256};
    let identity = json!([
        target["host"],
        target["port"],
        target["tls"],
        username,
        password,
        oauth
    ]);
    let key: [u8; 32] = Sha256::digest(identity.to_string()).into();
    let found = {
        let mut kept = kept();
        let at = kept.iter().position(|(other, ..)| *other == key);
        at.map(|at| kept.swap_remove(at).2)
    };
    if let Some(mut session) = found {
        session.get_mut().remaining = BUDGET;
        // The server may have closed it meanwhile; then no folder comes back, and nothing was changed.
        if let Ok(Ok(open)) =
            tokio::time::timeout(Duration::from_secs(5), session.examine(folder)).await
            && open.uid_validity.is_some()
        {
            return Ok((key, session, open));
        }
    }
    let mut session = login(connect(target).await?, username, password, oauth).await?;
    let open = session.examine(folder).await.map_err(|_| unavailable())?;
    Ok((key, session, open))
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
    credentials(username, password)?;
    tokio::time::timeout(Duration::from_secs(30), async {
        let client = connect(target).await?;
        let mut session = login(client, username, password, oauth).await?;
        list(&mut session).await
    })
    .await
    .map_err(|_| unavailable())?
}

pub(crate) fn credentials(username: &str, password: &str) -> Result<(), ApiError> {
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
    Ok(())
}

async fn list<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    session: &mut async_imap::Session<T>,
) -> Result<Value, ApiError> {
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
        if folders.len() < 200 {
            folders.push(json!({"id":id,"name":display_name(label)}));
        }
    }
    // The library ends a command that was refused with NO like an empty answer, here and for SEARCH and FETCH below.
    // A mailbox always has a folder.
    if folders.is_empty() {
        return Err(unavailable());
    }
    Ok(json!({"truncated":folders.len()==200,"folders":folders}))
}

pub struct HeaderPage {
    pub folder: String,
    pub before: Option<u32>,
    pub search: String,
    pub include_folders: bool,
}

pub struct MessagePage {
    pub folder: String,
    pub uid: u32,
    pub validity: u32,
}

/// Several messages of one folder in one go, so that those likely to be opened next are read together. A message
/// that has gone is left out.
pub(crate) async fn messages(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    pages: &[MessagePage],
) -> Result<Vec<Value>, ApiError> {
    credentials(username, password)?;
    let first = pages.first().ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Ungültige Nachrichtenkennung.",
    ))?;
    let folder = mailbox_name(&first.folder)?;
    if pages.len() > 8
        || pages.iter().any(|page| {
            page.uid == 0
                || page.validity == 0
                || page.folder != first.folder
                || page.validity != first.validity
        })
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültige Nachrichtenkennung.",
        ));
    }
    tokio::time::timeout(Duration::from_secs(30), async {
        let (key, mut session, mailbox) =
            examine(target, username, password, oauth, &folder).await?;
        if mailbox.uid_validity != Some(first.validity) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Mailordner hat sich geändert. Bitte erneut laden.",
            ));
        }
        let mut found = Vec::with_capacity(pages.len());
        for page in pages {
            match one_message(&mut session, page).await {
                Ok(value) => found.push(value),
                Err(ApiError(StatusCode::NOT_FOUND, _)) if pages.len() > 1 => {}
                Err(error) => return Err(error),
            }
        }
        keep(key, session);
        Ok(found)
    })
    .await
    .map_err(|_| unavailable())?
}
pub(crate) async fn message(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    page: MessagePage,
) -> Result<Value, ApiError> {
    messages(
        target,
        username,
        password,
        oauth,
        std::slice::from_ref(&page),
    )
    .await?
    .pop()
    .ok_or_else(unavailable)
}
async fn one_message<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    session: &mut async_imap::Session<T>,
    page: &MessagePage,
) -> Result<Value, ApiError> {
    let (mut value, parts) = {
        let mut response=session.uid_fetch(page.uid.to_string(),"(UID FLAGS BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES)]<0.12000>)").await.map_err(|_|unavailable())?;
        let row = response
            .try_next()
            .await
            .map_err(|_| unavailable())?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Diese Nachricht ist nicht mehr vorhanden.",
            ))?;
        if row.uid != Some(page.uid) {
            return Err(unavailable());
        }
        let mut value = crate::mail_headers::parse(row.header().ok_or_else(unavailable)?)?;
        let flags = row.flags().collect::<Vec<_>>();
        value["unread"] = json!(!flags.contains(&async_imap::types::Flag::Seen));
        value["favorite"] = json!(flags.contains(&async_imap::types::Flag::Flagged));
        let parts = crate::mail_body::parts(row.bodystructure().ok_or_else(unavailable)?)?;
        if response
            .try_next()
            .await
            .map_err(|_| unavailable())?
            .is_some()
        {
            return Err(unavailable());
        }
        (value, parts)
    };
    let requested = crate::mail_body::selected(&parts);
    let mut bodies = Vec::new();
    if !requested.is_empty() {
        let query = format!(
            "(UID {})",
            requested
                .iter()
                .map(|p| format!(
                    "BODY.PEEK[{}]<0.{}>",
                    crate::mail_body::section(p),
                    p.size.min(crate::mail_body::TEXT_LIMIT)
                ))
                .collect::<Vec<_>>()
                .join(" ")
        );
        let mut response = session
            .uid_fetch(page.uid.to_string(), query)
            .await
            .map_err(|_| unavailable())?;
        let row = response
            .try_next()
            .await
            .map_err(|_| unavailable())?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Diese Nachricht ist nicht mehr vorhanden.",
            ))?;
        if row.uid != Some(page.uid) {
            return Err(unavailable());
        }
        for part in requested {
            let key = async_imap::imap_proto::SectionPath::Part(part.section.clone(), None);
            let raw = row
                .section(&key)
                .filter(|raw| raw.len() <= part.size.min(crate::mail_body::TEXT_LIMIT))
                .ok_or_else(unavailable)?;
            bodies.push(raw.to_vec());
        }
        if response
            .try_next()
            .await
            .map_err(|_| unavailable())?
            .is_some()
        {
            return Err(unavailable());
        }
    }
    value.as_object_mut().ok_or_else(unavailable)?.extend(
        crate::mail_body::render(&parts, &bodies)?
            .as_object()
            .ok_or_else(unavailable)?
            .clone(),
    );
    value["uid"] = json!(page.uid);
    value["validity"] = json!(page.validity.to_string());
    value["folder"] = json!(page.folder);
    Ok(value)
}

pub fn mailbox_name(identity: &str) -> Result<String, ApiError> {
    use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};
    let invalid = || ApiError(StatusCode::BAD_REQUEST, "Ungültige Ordnerkennung.");
    if identity.is_empty() || identity.len() > 1400 {
        return Err(invalid());
    }
    let bytes = if identity == "INBOX" {
        b"INBOX".to_vec()
    } else {
        GeneralPurpose::new(
            &base64::alphabet::STANDARD,
            GeneralPurposeConfig::new()
                .with_decode_allow_trailing_bits(true)
                .with_decode_padding_mode(DecodePaddingMode::Indifferent),
        )
        .decode(identity.replace('-', "+").replace('_', "/"))
        .map_err(|_| invalid())?
    };
    if bytes.is_empty() || bytes.len() > 1024 || bytes.iter().any(|b| *b < 32 || *b == 127) {
        return Err(invalid());
    }
    String::from_utf8(bytes).map_err(|_| invalid())
}

pub struct HeaderScan {
    pub page: HeaderPage,
    pub validity: Option<u32>,
    pub batch_size: usize,
    pub inventory: bool,
    pub criteria: String,
    /// taskexec: arrivals strictly after this UID, oldest first, so bounded batches never skip mail.
    pub after: Option<u32>,
    /// The first this many listed messages are also read, in the same mailbox session (see `read_ahead`).
    pub ahead: usize,
}
impl HeaderScan {
    pub(crate) fn simple(page: HeaderPage) -> Self {
        Self {
            page,
            validity: None,
            batch_size: 30,
            inventory: false,
            criteria: String::new(),
            after: None,
            ahead: 0,
        }
    }
}
pub(crate) async fn headers(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    page: HeaderPage,
) -> Result<Value, ApiError> {
    scan(target, username, password, oauth, HeaderScan::simple(page)).await
}
pub(crate) async fn scan(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    scan: HeaderScan,
) -> Result<Value, ApiError> {
    credentials(username, password)?;
    validate_scan(&scan)?;
    let folder = mailbox_name(&scan.page.folder)?;
    tokio::time::timeout(Duration::from_secs(30), async {
        let (key, mut session, mailbox) =
            examine(target, username, password, oauth, &folder).await?;
        let mut result = scan_open(&mut session, &scan, mailbox).await?;
        let mut whole = true;
        if scan.ahead > 0 {
            let rows = result["messages"].as_array().ok_or_else(unavailable)?;
            let rows = rows.iter().take(scan.ahead).cloned().collect::<Vec<_>>();
            let mut found = Vec::new();
            // A slow mailbox leaves the rest to the ordinary read: the list never waits longer than this.
            let read =
                tokio::time::timeout(AHEAD_TIME, read_ahead(&mut session, &rows, &mut found)).await;
            whole = matches!(read, Ok(Ok(())));
            result["ahead"] = json!(found);
        }
        if whole {
            keep(key, session);
        }
        Ok(result)
    })
    .await
    .map_err(|_| unavailable())?
}
/// At most this much text is read ahead with a list: enough for the newest mails of an ordinary mailbox, not for a
/// few large ones.
const AHEAD_BYTES: usize = 2 * 1024 * 1024;
const AHEAD_TIME: Duration = Duration::from_secs(2);
/// The readable content of the first listed messages in two or three commands instead of two per message: their
/// structures together, then their text parts together for each distinct set of parts. Attachments are not read,
/// `BODY.PEEK` marks nothing read, and the messages whose text would exceed `AHEAD_BYTES` are left out, like
/// any that fail: opening one of them reads it as before. Found messages are complete rows like `one_message`'s.
async fn read_ahead<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    session: &mut async_imap::Session<T>,
    rows: &[Value],
    found: &mut Vec<Value>,
) -> Result<(), ApiError> {
    let uids = rows
        .iter()
        .map(|row| {
            row["uid"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or_else(unavailable)
        })
        .collect::<Result<Vec<_>, _>>()?;
    if uids.is_empty() {
        return Ok(());
    }
    let mut structures = std::collections::HashMap::new();
    let ids = uids
        .iter()
        .map(u32::to_string)
        .collect::<Vec<_>>()
        .join(",");
    let mut response = session
        .uid_fetch(ids, "(UID BODYSTRUCTURE)")
        .await
        .map_err(|_| unavailable())?;
    while let Some(row) = response.try_next().await.map_err(|_| unavailable())? {
        let uid = row
            .uid
            .filter(|uid| uids.contains(uid))
            .ok_or_else(unavailable)?;
        let parts = crate::mail_body::parts(row.bodystructure().ok_or_else(unavailable)?)?;
        structures.insert(uid, parts);
    }
    drop(response);
    let mut budget = AHEAD_BYTES;
    let mut chosen = Vec::new();
    for (row, uid) in rows.iter().zip(&uids) {
        // A message deleted since the list has no structure and is skipped.
        let Some(parts) = structures.remove(uid) else {
            continue;
        };
        let size = crate::mail_body::selected(&parts)
            .iter()
            .map(|p| p.size.min(crate::mail_body::TEXT_LIMIT))
            .sum::<usize>();
        if size > budget {
            break;
        }
        budget -= size;
        chosen.push((row, *uid, parts));
    }
    let mut groups = std::collections::BTreeMap::<Vec<String>, Vec<u32>>::new();
    for (_, uid, parts) in &chosen {
        let sections = crate::mail_body::selected(parts)
            .into_iter()
            .map(crate::mail_body::section)
            .collect();
        groups.entry(sections).or_default().push(*uid);
    }
    let mut bodies = std::collections::HashMap::<u32, Vec<Vec<u8>>>::new();
    for (sections, members) in groups {
        if sections.is_empty() {
            bodies.extend(members.into_iter().map(|uid| (uid, Vec::new())));
            continue;
        }
        let query = sections
            .iter()
            .map(|s| format!("BODY.PEEK[{s}]<0.{}>", crate::mail_body::TEXT_LIMIT))
            .collect::<Vec<_>>()
            .join(" ");
        let ids = members
            .iter()
            .map(u32::to_string)
            .collect::<Vec<_>>()
            .join(",");
        let mut response = session
            .uid_fetch(ids, format!("(UID {query})"))
            .await
            .map_err(|_| unavailable())?;
        while let Some(row) = response.try_next().await.map_err(|_| unavailable())? {
            let uid = row
                .uid
                .filter(|uid| members.contains(uid))
                .ok_or_else(unavailable)?;
            let (_, _, parts) = chosen
                .iter()
                .find(|(_, id, _)| *id == uid)
                .ok_or_else(unavailable)?;
            let mut raw = Vec::new();
            for part in crate::mail_body::selected(parts) {
                let key = async_imap::imap_proto::SectionPath::Part(part.section.clone(), None);
                let bytes = row.section(&key).ok_or_else(unavailable)?;
                // The same prefix a single read asks for, also where a mailbox states a part too small.
                let length = bytes.len().min(part.size.min(crate::mail_body::TEXT_LIMIT));
                raw.push(bytes[..length].to_vec());
            }
            bodies.insert(uid, raw);
        }
    }
    for (row, uid, parts) in chosen {
        let Some(raw) = bodies.remove(&uid) else {
            continue;
        };
        let mut value = row.clone();
        value.as_object_mut().ok_or_else(unavailable)?.extend(
            crate::mail_body::render(&parts, &raw)?
                .as_object()
                .ok_or_else(unavailable)?
                .clone(),
        );
        found.push(value);
    }
    Ok(())
}
fn validate_scan(scan: &HeaderScan) -> Result<(), ApiError> {
    mailbox_name(&scan.page.folder)?;
    if scan.page.before.is_some_and(|v| v < 2)
        || scan.validity == Some(0)
        || !(1..=200).contains(&scan.batch_size)
        || scan.page.search.chars().count() > 300
        || scan.page.search.chars().any(|c| c < ' ')
        || scan.criteria.len() > 4000
        || scan.criteria.contains(['\r', '\n', '\0'])
        || scan.ahead > 5
        || scan
            .after
            .is_some_and(|v| v == u32::MAX || scan.page.before.is_some())
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültige Nachrichtensuche.",
        ));
    }
    Ok(())
}
async fn scan_page<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    session: &mut async_imap::Session<T>,
    scan: &HeaderScan,
) -> Result<Value, ApiError> {
    let folder = mailbox_name(&scan.page.folder)?;
    let mailbox = session.examine(folder).await.map_err(|_| unavailable())?;
    scan_open(session, scan, mailbox).await
}
/// One page of the folder the session has open.
async fn scan_open<T: AsyncRead + AsyncWrite + Unpin + Send + std::fmt::Debug>(
    session: &mut async_imap::Session<T>,
    scan: &HeaderScan,
    mailbox: async_imap::types::Mailbox,
) -> Result<Value, ApiError> {
    let page = &scan.page;
    let listing = if page.include_folders {
        Some(list(session).await?)
    } else {
        None
    };
    let version = mailbox
        .uid_validity
        .filter(|v| *v > 0)
        .ok_or_else(unavailable)?;
    if scan.validity.is_some_and(|v| v != version) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Mailordner wurde erneuert. Suche erneut starten.",
        ));
    }
    let validity = version.to_string();
    let mut query = page.before.map_or_else(
        || "ALL".to_owned(),
        |before| format!("UID 1:{}", before - 1),
    );
    if let Some(after) = scan.after {
        query.push_str(&format!(" UID {}:*", after + 1));
    }
    if !page.search.is_empty() {
        query.push_str(&format!(
            " TEXT \"{}\"",
            page.search.replace('\\', "\\\\").replace('\"', "\\\"")
        ));
    }
    if !scan.criteria.is_empty() {
        query.push(' ');
        query.push_str(&scan.criteria);
    }
    if !page.search.is_empty() || !scan.criteria.is_empty() {
        query = format!("CHARSET UTF-8 {query}");
    }
    let everything = query == "ALL";
    let found = session.uid_search(query).await.map_err(|_| unavailable())?;
    // A folder that holds mail cannot list none.
    if found.contains(&0) || everything && found.is_empty() && mailbox.exists > 0 {
        return Err(unavailable());
    }
    if scan.inventory && found.len() > 100000 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der Ordner übersteigt die Abgleichgrenze von 100000 Nachrichten.",
        ));
    }
    let inventory = scan.inventory.then(|| {
        let mut values = found.iter().copied().collect::<Vec<_>>();
        values.sort_unstable();
        values
            .into_iter()
            .map(|v| v.to_string())
            .collect::<Vec<_>>()
    });
    let mut ids = found
        .into_iter()
        .filter(|id| page.before.is_none_or(|before| *id < before))
        // `UID n:*` also matches the highest message when n exceeds it.
        .filter(|id| scan.after.is_none_or(|after| *id > after))
        .collect::<Vec<_>>();
    if scan.after.is_some() {
        ids.sort_unstable();
    } else {
        ids.sort_unstable_by(|a, b| b.cmp(a));
    }
    let selected = ids
        .iter()
        .take(scan.batch_size)
        .copied()
        .collect::<Vec<_>>();
    let mut rows = std::collections::BTreeMap::new();
    if !selected.is_empty() {
        let query = selected
            .iter()
            .map(u32::to_string)
            .collect::<Vec<_>>()
            .join(",");
        let mut fetched=session.uid_fetch(query,"(UID FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED)]<0.12000>)").await.map_err(|_|unavailable())?;
        while let Some(row) = fetched.try_next().await.map_err(|_| unavailable())? {
            let uid = row
                .uid
                .filter(|uid| selected.contains(uid))
                .ok_or_else(unavailable)?;
            let mut value = crate::mail_headers::parse(row.header().ok_or_else(unavailable)?)?;
            let flags = row.flags().collect::<Vec<_>>();
            value["uid"] = json!(uid);
            value["validity"] = json!(validity);
            value["folder"] = json!(page.folder);
            value["unread"] = json!(!flags.contains(&async_imap::types::Flag::Seen));
            value["favorite"] = json!(flags.contains(&async_imap::types::Flag::Flagged));
            if rows.insert(uid, value).is_some() {
                return Err(unavailable());
            }
        }
        // Stored as empty, the new mail among them would count as seen and never be told.
        if rows.is_empty() {
            return Err(unavailable());
        }
    }
    let messages = selected
        .iter()
        .filter_map(|id| rows.remove(id))
        .collect::<Vec<_>>();
    let mut result = json!({"messages":messages,"validity":validity,"before":if ids.len()>scan.batch_size {selected.last().copied()}else{None}});
    if let Some(values) = inventory {
        result["inventory_uids"] = json!(values);
    }
    if let Some(Value::Object(listing)) = listing {
        result
            .as_object_mut()
            .ok_or_else(unavailable)?
            .extend(listing);
    }
    Ok(result)
}
pub(crate) async fn search(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    options: crate::inbox_search::Search,
) -> Result<Value, ApiError> {
    credentials(username, password)?;
    let resume = options.resume()?;
    let criteria = options.criteria()?;
    tokio::time::timeout(Duration::from_secs(30), async {
        let mut session = login(connect(target).await?, username, password, oauth).await?;
        let mut listing = list(&mut session).await?;
        let mut folders = listing["folders"]
            .as_array()
            .ok_or_else(unavailable)?
            .iter()
            .filter_map(|v| v["id"].as_str())
            .filter(|v| options.folder.as_deref().is_none_or(|f| f == *v))
            .map(str::to_owned)
            .collect::<Vec<_>>();
        folders.sort();
        let start = if let Some(ref cursor) = resume {
            folders
                .iter()
                .position(|v| v == &cursor.folder)
                .ok_or(ApiError(
                    StatusCode::CONFLICT,
                    "Die Ordnerliste wurde geändert. Suche erneut starten.",
                ))?
        } else {
            0
        };
        let mut messages = Vec::new();
        let mut next = Value::Null;
        for index in start..(start + 5).min(folders.len()) {
            let scan = HeaderScan {
                page: HeaderPage {
                    folder: folders[index].clone(),
                    before: if index == start {
                        resume.as_ref().and_then(|r| r.before)
                    } else {
                        None
                    },
                    search: options.query.clone(),
                    include_folders: false,
                },
                validity: if index == start {
                    resume.as_ref().and_then(|r| r.validity)
                } else {
                    None
                },
                batch_size: 30 - messages.len(),
                inventory: false,
                after: None,
                criteria: criteria.clone(),
                ahead: 0,
            };
            validate_scan(&scan)?;
            let page = scan_page(&mut session, &scan).await?;
            messages.extend(
                page["messages"]
                    .as_array()
                    .ok_or_else(unavailable)?
                    .iter()
                    .cloned(),
            );
            next = if !page["before"].is_null() {
                json!([folders[index], page["before"], page["validity"]])
            } else if index + 1 < folders.len() {
                json!([folders[index + 1], null, null])
            } else {
                Value::Null
            };
            if !page["before"].is_null() || messages.len() >= 30 {
                break;
            }
        }
        listing["messages"] = json!(messages);
        listing["next"] = if next.is_null() {
            Value::Null
        } else {
            json!(
                base64::engine::general_purpose::URL_SAFE_NO_PAD
                    .encode(crate::file_upload::python_json(&next).as_bytes())
            )
        };
        Ok(listing)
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
    let signed_in = if oauth {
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
    };
    signed_in.map_err(|(error, _)| match error {
        // A provider token was just renewed: a refusal of it says nothing lasting.
        async_imap::error::Error::No(said) if !oauth && refused(&said) => {
            crate::account_sign_in::ENDED
        }
        _ => unavailable(),
    })
}

/// A tagged NO to a password refuses it for good, unless the server says that it is only busy.
fn refused(said: &str) -> bool {
    let said = said.to_uppercase();
    [
        "UNAVAILABLE",
        "INUSE",
        "LIMIT",
        "SERVERBUG",
        "TEMPORAR",
        "TOO MANY",
        "TRY AGAIN",
    ]
    .iter()
    .all(|busy| !said.contains(busy))
}

#[derive(Clone)]
pub(crate) struct Change {
    pub folder: String,
    pub validity: u32,
    pub uids: Vec<u32>,
    pub action: String,
    pub destination: Option<String>,
    /// Set with the first command that changes the mailbox: before it, nothing was changed.
    pub asked: std::sync::Arc<std::sync::atomic::AtomicBool>,
}
fn uid_values(
    values: &[async_imap::imap_proto::rfc4315::UidSetMember],
) -> Result<Vec<u32>, ApiError> {
    use async_imap::imap_proto::rfc4315::UidSetMember;
    let mut out = Vec::new();
    for value in values {
        let (start, end) = match value {
            UidSetMember::Uid(v) => (*v, *v),
            UidSetMember::UidRange(v) => (*v.start(), *v.end()),
        };
        if start == 0
            || end == 0
            || start.abs_diff(end) > 200
            || out.len() + start.abs_diff(end) as usize + 1 > 200
        {
            return Err(unavailable());
        }
        if start <= end {
            out.extend(start..=end);
        } else {
            out.extend((end..=start).rev());
        }
    }
    if out.iter().collect::<std::collections::HashSet<_>>().len() != out.len() {
        return Err(unavailable());
    }
    Ok(out)
}
/// A session that stays open (`worker::mail_watch`) starts over what it may receive.
pub(crate) fn refill(session: &mut Mailbox) {
    session.get_mut().remaining = BUDGET;
}

/// The session of one change. Signing in is its own step: it waits for the server with nothing else held.
pub(crate) async fn sign_in(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<Mailbox, ApiError> {
    credentials(username, password)?;
    tokio::time::timeout(Duration::from_secs(30), async {
        login(connect(target).await?, username, password, oauth).await
    })
    .await
    .map_err(|_| unavailable())?
}

pub(crate) async fn change(mut session: Mailbox, mut value: Change) -> Result<Value, ApiError> {
    use async_imap::imap_proto::{Response, ResponseCode, Status};
    let asks = |asked: &std::sync::atomic::AtomicBool| {
        asked.store(true, std::sync::atomic::Ordering::SeqCst)
    };
    let folder = mailbox_name(&value.folder)?;
    value.uids.sort_unstable();
    if value.validity == 0
        || value.uids.is_empty()
        || value.uids.len() > 200
        || value.uids[0] == 0
        || value.uids.windows(2).any(|v| v[0] == v[1])
        || !matches!(
            value.action.as_str(),
            "read" | "unread" | "star" | "unstar" | "move"
        )
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültige Nachrichtenaktion.",
        ));
    }
    let destination = if value.action == "move" {
        let target = value.destination.as_deref().ok_or_else(unavailable)?;
        if target == value.folder {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Quell- und Zielordner sind gleich.",
            ));
        }
        Some(mailbox_name(target)?)
    } else {
        if value.destination.is_some() {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Zielordner nur beim Verschieben verwenden.",
            ));
        }
        None
    };
    tokio::time::timeout(Duration::from_secs(30),async{
        let selected=session.select(folder).await.map_err(|_|unavailable())?;
        if selected.uid_validity!=Some(value.validity){return Err(ApiError(StatusCode::CONFLICT,"Das Postfach wurde erneuert. Bitte neu laden."));}
        let sequence=value.uids.iter().map(u32::to_string).collect::<Vec<_>>().join(",");
        let mut found=session.uid_search(format!("UID {sequence}")).await.map_err(|_|unavailable())?.into_iter().collect::<Vec<_>>();found.sort_unstable();
        if found!=value.uids{return Err(ApiError(StatusCode::CONFLICT,"Die Nachrichtenauswahl wurde geändert."));}
        if let Some(destination)=destination {
            let capabilities=session.capabilities().await.map_err(|_|unavailable())?;
            if !capabilities.has_str("MOVE") || !capabilities.has_str("UIDPLUS"){return Err(ApiError(StatusCode::CONFLICT,"Der Mailserver bestätigt keine sichere Verschiebung. Bitte im Mailprogramm verschieben."));}
            let command=format!("UID MOVE {sequence} \"{}\"",destination.replace('\\',"\\\\").replace('"',"\\\""));
            asks(&value.asked);
            let requested=session.run_command(command).await.map_err(|_|unavailable())?;
            let mut mapping=None;
            for _ in 0..1000 {
                let response=session.read_response().await.map_err(|_|unavailable())?.ok_or_else(unavailable)?;
                let (code,done)=match response.parsed(){
                    Response::Done{tag,status,outcome}=>{if *tag!=requested || *status!=Status::Ok{return Err(unavailable());}(outcome.code.as_ref(),true)},
                    Response::Data{outcome,..}=>(outcome.code.as_ref(),false),_ => (None,false)
                };
                if let Some(ResponseCode::CopyUid(validity,from,to))=code {
                    let from=uid_values(from)?;let to=uid_values(to)?;
                    let mut checked=from.clone();checked.sort_unstable();
                    if *validity==0 || checked!=value.uids || from.len()!=to.len() || mapping.is_some(){return Err(unavailable());}
                    mapping=Some(json!({"folder":value.destination,"validity":validity,"uids":from.into_iter().zip(to).collect::<std::collections::BTreeMap<_,_>>()}));
                }
                if done{return mapping.ok_or_else(unavailable);}
            }
            Err(unavailable())
        }else{
            let flag=if matches!(value.action.as_str(),"read"|"unread"){r"(\Seen)"}else{r"(\Flagged)"};
            let command=if matches!(value.action.as_str(),"read"|"star"){"+FLAGS.SILENT"}else{"-FLAGS.SILENT"};
            // Read to the tagged answer: the library ends a refused `uid_store` like one that was carried out.
            asks(&value.asked);
            let requested=session.run_command(format!("UID STORE {sequence} {command} {flag}")).await.map_err(|_|unavailable())?;
            for _ in 0..1000 {
                let response=session.read_response().await.map_err(|_|unavailable())?.ok_or_else(unavailable)?;
                if let Response::Done{tag,status,..}=response.parsed(){
                    if *tag!=requested || *status!=Status::Ok{break;}
                    return Ok(json!({"folder":value.folder,"validity":value.validity,"uids":value.uids.iter().map(|id|(*id,*id)).collect::<std::collections::BTreeMap<_,_>>()}));
                }
            }
            Err(unavailable())
        }
    }).await.map_err(|_|unavailable())?
}

pub enum AttachmentOutput {
    File(std::fs::File),
    Stream {
        head: tokio::sync::oneshot::Sender<Value>,
        chunks: tokio::sync::mpsc::Sender<Result<Vec<u8>, std::io::Error>>,
    },
}
pub struct AttachmentPage {
    pub message: MessagePage,
    pub part: usize,
    pub output: AttachmentOutput,
    pub limit: u64,
}
pub(crate) async fn attachment<G, F>(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    page: AttachmentPage,
    mut guard: G,
) -> Result<Value, ApiError>
where
    G: FnMut() -> F,
    F: std::future::Future<Output = Result<(), ApiError>>,
{
    use sha2::{Digest, Sha256};
    use tokio::io::AsyncWriteExt;
    credentials(username, password)?;
    let folder = mailbox_name(&page.message.folder)?;
    if page.message.uid == 0 || page.message.validity == 0 || page.part >= 1000 {
        return Err(ApiError(StatusCode::BAD_REQUEST, "Ungültiger Anhang."));
    }
    tokio::time::timeout(Duration::from_secs(600),async{
        guard().await?;
        let mut session=tokio::time::timeout(Duration::from_secs(30),async{login(connect(target).await?,username,password,oauth).await}).await.map_err(|_|unavailable())??;
        let mailbox=tokio::time::timeout(Duration::from_secs(30),session.examine(folder)).await.map_err(|_|unavailable())?.map_err(|_|unavailable())?;
        if mailbox.uid_validity!=Some(page.message.validity){return Err(ApiError(StatusCode::CONFLICT,"Der Mailordner hat sich geändert."));}
        let part={
            let mut response=session.uid_fetch(page.message.uid.to_string(),"(UID BODYSTRUCTURE)").await.map_err(|_|unavailable())?;
            let row=response.try_next().await.map_err(|_|unavailable())?.ok_or_else(unavailable)?;
            if row.uid!=Some(page.message.uid){return Err(unavailable());}
            let part=crate::mail_body::parts(row.bodystructure().ok_or_else(unavailable)?)?.into_iter().filter(|v|v.attachment).nth(page.part).ok_or(ApiError(StatusCode::NOT_FOUND,"Anhang nicht gefunden."))?;
            if response.try_next().await.map_err(|_|unavailable())?.is_some(){return Err(unavailable());}part
        };
        if part.size as u64>page.limit{return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE,"Der Anhang überschreitet das Dateibudget."));}
        let (mut output,reserve,chunks)=match page.output {
            AttachmentOutput::File(file)=>{
                let reserve=file.try_clone().map_err(|_|unavailable())?;
                crate::file_copy::reserve(&reserve,part.size as u64)?;
                (Some(tokio::fs::File::from_std(file)),Some(reserve),None)
            },
            AttachmentOutput::Stream{head,chunks}=>{
                head.send(json!({"name":if part.name.is_empty(){"attachment"}else{&part.name},"size":part.size})).map_err(|_|unavailable())?;
                (None,None,Some(chunks))
            },
        };
        let (mut offset,mut carry,mut written,mut digest)=(0usize,Vec::new(),0usize,Sha256::new());
        while offset<part.size {
            guard().await?;let amount=(part.size-offset).min(256*1024);session.get_mut().remaining=amount+65536;
            let raw=tokio::time::timeout(Duration::from_secs(30),async{
                let query=format!("(UID BODY.PEEK[{}]<{offset}.{amount}>)",crate::mail_body::section(&part));
                let mut response=session.uid_fetch(page.message.uid.to_string(),query).await.map_err(|_|unavailable())?;
                let row=response.try_next().await.map_err(|_|unavailable())?.ok_or_else(unavailable)?;
                if row.uid!=Some(page.message.uid){return Err(unavailable());}
                let path=async_imap::imap_proto::SectionPath::Part(part.section.clone(),None);
                let raw=row.section(&path).filter(|v|!v.is_empty() && v.len()<=amount).ok_or_else(unavailable)?.to_vec();
                if response.try_next().await.map_err(|_|unavailable())?.is_some(){return Err(unavailable());}Ok::<_,ApiError>(raw)
            }).await.map_err(|_|unavailable())??;
            guard().await?;
            offset+=raw.len();carry.extend(raw);
            let boundary=match part.encoding {async_imap::imap_proto::ContentEncoding::Base64=>{carry.retain(|v|!v.is_ascii_whitespace());carry.len()/4*4},async_imap::imap_proto::ContentEncoding::QuotedPrintable if offset<part.size=>{let end=carry.iter().rposition(|v|*v==b'\n').map_or(0,|v|v+1);if end==0 && carry.len()>512*1024{return Err(unavailable());}end},_=>carry.len()};
            if boundary>0 {
                let bytes=crate::mail_body::decode_bytes(&part,&carry[..boundary],false)?;carry.drain(..boundary);
                written+=bytes.len();if written as u64>page.limit || written>part.size{return Err(unavailable());}
                if let Some(reserve)=&reserve {crate::file_copy::reserve(reserve,bytes.len() as u64)?;}
                digest.update(&bytes);write_attachment(&mut output,&chunks,bytes).await?;
            }
        }
        if !carry.is_empty(){
            let bytes=crate::mail_body::decode_bytes(&part,&carry,false)?;written+=bytes.len();
            if written as u64>page.limit || written>part.size{return Err(unavailable());}
            if let Some(reserve)=&reserve {crate::file_copy::reserve(reserve,bytes.len() as u64)?;}
            digest.update(&bytes);write_attachment(&mut output,&chunks,bytes).await?;
        }
        guard().await?;
        if let Some(output)=&mut output {output.flush().await.map_err(|_|unavailable())?;}
        Ok(json!({"name":if part.name.is_empty(){"attachment"}else{&part.name},"mime":part.mime,"size":written,"sha256":digest.finalize().iter().map(|v|format!("{v:02x}")).collect::<String>()}))
    }).await.map_err(|_|unavailable())?
}

/// The largest mail whose signature is checked; a larger one stays „nicht geprüft“.
const ORIGINAL_LIMIT: usize = 40 * 1024 * 1024;

/// The mail as the mailbox holds it, byte for byte, and when it arrived; `None` for one too large to check.
pub(crate) async fn original(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
    page: MessagePage,
) -> Result<Option<(Vec<u8>, Option<i64>)>, ApiError> {
    credentials(username, password)?;
    let folder = mailbox_name(&page.folder)?;
    if page.uid == 0 || page.validity == 0 {
        return Err(unavailable());
    }
    tokio::time::timeout(Duration::from_secs(40), async {
        // The kept session: a list of checked mails asks for one after the other.
        let (key, mut session, mailbox) =
            examine(target, username, password, oauth, &folder).await?;
        if mailbox.uid_validity != Some(page.validity) {
            return Err(unavailable());
        }
        let uid = page.uid.to_string();
        let (size, arrived) = {
            let mut response = session
                .uid_fetch(&uid, "(UID RFC822.SIZE INTERNALDATE)")
                .await
                .map_err(|_| unavailable())?;
            let row = response
                .try_next()
                .await
                .map_err(|_| unavailable())?
                .filter(|row| row.uid == Some(page.uid))
                .ok_or_else(unavailable)?;
            let found = (
                row.size.ok_or_else(unavailable)? as usize,
                row.internal_date().map(|date| date.timestamp()),
            );
            if response
                .try_next()
                .await
                .map_err(|_| unavailable())?
                .is_some()
            {
                return Err(unavailable());
            }
            found
        };
        if size > ORIGINAL_LIMIT {
            return Ok(None);
        }
        let mut raw = Vec::with_capacity(size);
        while raw.len() < size {
            let amount = (size - raw.len()).min(256 * 1024);
            session.get_mut().remaining = amount + 65536;
            let query = format!("(UID BODY.PEEK[]<{}.{amount}>)", raw.len());
            let mut response = session
                .uid_fetch(&uid, query)
                .await
                .map_err(|_| unavailable())?;
            let row = response
                .try_next()
                .await
                .map_err(|_| unavailable())?
                .filter(|row| row.uid == Some(page.uid))
                .ok_or_else(unavailable)?;
            let part = row
                .body()
                .filter(|part| !part.is_empty() && part.len() <= amount)
                .ok_or_else(unavailable)?
                .to_vec();
            if response
                .try_next()
                .await
                .map_err(|_| unavailable())?
                .is_some()
            {
                return Err(unavailable());
            }
            raw.extend(part);
        }
        keep(key, session);
        Ok(Some((raw, arrived)))
    })
    .await
    .map_err(|_| unavailable())?
}

async fn write_attachment(
    output: &mut Option<tokio::fs::File>,
    chunks: &Option<tokio::sync::mpsc::Sender<Result<Vec<u8>, std::io::Error>>>,
    bytes: Vec<u8>,
) -> Result<(), ApiError> {
    use tokio::io::AsyncWriteExt;
    if let Some(output) = output {
        output.write_all(&bytes).await.map_err(|_| unavailable())?;
    } else {
        chunks
            .as_ref()
            .ok_or_else(unavailable)?
            .send(Ok(bytes))
            .await
            .map_err(|_| unavailable())?;
    }
    Ok(())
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

/// The provider's own bin of a mailbox and what lies in it (`purge/mail.rs`).
pub(crate) struct Bin {
    pub folder: String,
    pub validity: u32,
    pub uids: Vec<u32>,
    /// The subjects of the newest twenty.
    pub names: Vec<String>,
}
const NO_UIDPLUS: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Mailserver kann nicht genau diese Mails löschen. Bitte im Mailprogramm leeren.",
);
const NO_BIN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Mailserver sagt nicht eindeutig, welcher Ordner der Papierkorb ist. Bitte im Mailprogramm leeren.",
);

/// Only the one folder the server itself marks `\Trash` (RFC 6154), never one guessed by its name, and only of a
/// server that can expunge single messages (`UIDPLUS`).
pub(crate) async fn bin_folder(session: &mut Mailbox) -> Result<String, ApiError> {
    use async_imap::types::NameAttribute;
    tokio::time::timeout(Duration::from_secs(30), async {
        let capabilities = session.capabilities().await.map_err(|_| unavailable())?;
        if !capabilities.has_str("UIDPLUS") {
            return Err(NO_UIDPLUS);
        }
        let mut stream = session
            .list(None, Some("\"*\""))
            .await
            .map_err(|_| unavailable())?;
        let mut found = Vec::new();
        while let Some(name) = stream.try_next().await.map_err(|_| unavailable())? {
            let attributes = name.attributes();
            if attributes.contains(&NameAttribute::Trash)
                && !attributes.contains(&NameAttribute::NoSelect)
            {
                found.push(if name.name() == "INBOX" {
                    "INBOX".to_owned()
                } else {
                    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(name.name())
                });
            }
        }
        match found.as_slice() {
            [one] if one != "INBOX" => Ok(one.clone()),
            _ => Err(NO_BIN),
        }
    })
    .await
    .map_err(|_| unavailable())?
}

/// Everything that lies in the bin now. Opens it read-only.
pub(crate) async fn bin(session: &mut Mailbox, folder: &str) -> Result<Bin, ApiError> {
    tokio::time::timeout(Duration::from_secs(30), async {
        let scan = HeaderScan {
            page: HeaderPage {
                folder: folder.to_owned(),
                before: None,
                search: String::new(),
                include_folders: false,
            },
            validity: None,
            batch_size: 20,
            inventory: true,
            criteria: String::new(),
            after: None,
            ahead: 0,
        };
        let value = scan_page(session, &scan).await?;
        let number = |v: &Value| v.as_str().and_then(|v| v.parse::<u32>().ok());
        Ok(Bin {
            folder: folder.to_owned(),
            validity: number(&value["validity"]).ok_or_else(unavailable)?,
            uids: value["inventory_uids"]
                .as_array()
                .ok_or_else(unavailable)?
                .iter()
                .map(|v| number(v).ok_or_else(unavailable))
                .collect::<Result<_, _>>()?,
            names: value["messages"]
                .as_array()
                .ok_or_else(unavailable)?
                .iter()
                .map(|m| m["subject"].as_str().unwrap_or_default().to_owned())
                .collect(),
        })
    })
    .await
    .map_err(|_| unavailable())?
}

/// One command read to its tagged OK, with the numbers a `SEARCH` listed. The library ends a refused command like an
/// empty answer: a refused search after an expunge would read as "all gone".
async fn told(session: &mut Mailbox, command: String) -> Result<Vec<u32>, ApiError> {
    use async_imap::imap_proto::{MailboxDatum, Response, Status};
    tokio::time::timeout(Duration::from_secs(30), async {
        let requested = session
            .run_command(command)
            .await
            .map_err(|_| unavailable())?;
        let mut found = Vec::new();
        loop {
            let response = session
                .read_response()
                .await
                .map_err(|_| unavailable())?
                .ok_or_else(unavailable)?;
            match response.parsed() {
                Response::MailboxData(MailboxDatum::Search(ids)) => found.extend_from_slice(ids),
                Response::Done { tag, status, .. } if *tag == requested => {
                    return if *status == Status::Ok {
                        Ok(found)
                    } else {
                        Err(unavailable())
                    };
                }
                _ => (),
            }
        }
    })
    .await
    .map_err(|_| unavailable())?
}
fn set(uids: &[u32]) -> String {
    uids.iter()
        .map(u32::to_string)
        .collect::<Vec<_>>()
        .join(",")
}
async fn open_bin(session: &mut Mailbox, folder: &str, validity: u32) -> Result<(), ApiError> {
    let folder = mailbox_name(folder)?;
    let selected = tokio::time::timeout(Duration::from_secs(30), session.select(folder))
        .await
        .map_err(|_| unavailable())?
        .map_err(|_| unavailable())?;
    if selected.uid_validity != Some(validity) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Postfach wurde erneuert. Bitte neu laden.",
        ));
    }
    Ok(())
}
/// Which of `uids` the open folder holds, and whether with `more`.
async fn held(session: &mut Mailbox, uids: &[u32], more: &str) -> Result<Vec<u32>, ApiError> {
    let mut found = told(session, format!("UID SEARCH UID {}{more}", set(uids))).await?;
    found.retain(|uid| uids.contains(uid));
    Ok(found)
}
/// What one deletion has done so far: set before the first command that changes the mailbox.
#[derive(Default)]
pub(crate) struct Marking {
    /// Of the shown messages, those that were there.
    pub present: Vec<u32>,
    /// Of those, the ones another program had already marked `\Deleted`.
    marked: Vec<u32>,
}

/// Deletes exactly `uids` from the bin for good; answers which of them are still there. The only place that expunges,
/// and only the person's click reaches it (`purge/mail.rs`). `UID EXPUNGE`, never `EXPUNGE` or `CLOSE`: those would
/// take messages others marked.
pub(crate) async fn expunge(
    session: &mut Mailbox,
    folder: &str,
    validity: u32,
    uids: &[u32],
    marking: &mut Marking,
) -> Result<Vec<u32>, ApiError> {
    open_bin(session, folder, validity).await?;
    let present = held(session, uids, "").await?;
    if present.is_empty() {
        return Ok(present);
    }
    marking.marked = held(session, &present, " DELETED").await?;
    marking.present = present.clone();
    told(
        session,
        format!("UID STORE {} +FLAGS.SILENT (\\Deleted)", set(&present)),
    )
    .await?;
    told(session, format!("UID EXPUNGE {}", set(&present))).await?;
    held(session, &present, "").await
}

/// After a deletion broke off: which messages are still there, and our own marks taken off them again. Nothing is
/// expunged a second time. `false`: a mark may remain.
pub(crate) async fn settle(
    session: &mut Mailbox,
    folder: &str,
    validity: u32,
    marking: &Marking,
) -> Result<(Vec<u32>, bool), ApiError> {
    open_bin(session, folder, validity).await?;
    let left = held(session, &marking.present, "").await?;
    let ours = left
        .iter()
        .copied()
        .filter(|uid| !marking.marked.contains(uid))
        .collect::<Vec<_>>();
    let unmarked = ours.is_empty()
        || told(
            session,
            format!("UID STORE {} -FLAGS.SILENT (\\Deleted)", set(&ours)),
        )
        .await
        .is_ok();
    Ok((left, unmarked))
}
