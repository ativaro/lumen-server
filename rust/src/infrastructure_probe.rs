//! `POST /api/infrastructure/probe`: what answers at an address, before a system is entered.
//!
//! The server opens connections here, so the same boundary holds as for every other target:
//! only a person in the browser, only to targets the administration approved (or for an
//! administrator), only addresses the service targets allow, at most four fixed targets per
//! request (SSH and HTTPS on their usual ports and on a port the address names), no login, no
//! credential, nothing sent over SSH, one `GET /` without redirect over HTTPS. What comes back is
//! a few short facts as plain text. Nothing here knows a vendor. A web interface whose certificate
//! no authority vouches for is named with the fingerprint of that certificate, read in a
//! handshake that sends no request, so the owner can compare it and hold it fast.
//!
//! `POST /api/infrastructure/scan` asks the same two questions of every address of a network:
//! only for an administrator, only in a network the administration allowed by name
//! (`scan://network/length`, at most 256 addresses), twice a minute.
//!
//! `POST /api/infrastructure/requests` lets an account that does not administer ask for the
//! targets a look named as not approved: the server tells every administrator in fixed words.
use crate::held::Watched as _;
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    infrastructure_guides as guides,
    service_config::{addresses, allowed, scan_range, ssh_origin, ssh_target},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    net::SocketAddr,
    sync::Mutex,
    time::{Duration, Instant},
};
use tokio::{io::AsyncReadExt, net::TcpStream, time::timeout};
use uuid::Uuid;

const WAIT: Duration = Duration::from_secs(4);
const PAGE: usize = 64 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Body {
    address: String,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Way {
    Ssh,
    Api,
}

#[derive(PartialEq, Debug)]
struct Target {
    host: String,
    user: Option<String>,
    ways: Vec<(Way, u16)>,
}

/// What the user typed: a name or an address, optionally with scheme, user, port and path.
/// The targets are SSH on 22 and HTTPS on 443, and both on a port the address names.
fn parse(value: &str) -> Option<Target> {
    let value = value.trim();
    if value.is_empty() || value.len() > 300 {
        return None;
    }
    let (scheme, rest) = match value.split_once("://") {
        Some((scheme, rest)) => (Some(scheme.to_ascii_lowercase()), rest),
        None => (None, value),
    };
    let first = match scheme.as_deref() {
        Some("https" | "http") => Some(Way::Api),
        Some("ssh") => Some(Way::Ssh),
        Some(_) => return None,
        None => None,
    };
    let rest = &rest[..rest.find(['/', '?', '#']).unwrap_or(rest.len())];
    let (user, rest) = match rest.rsplit_once('@') {
        Some((user, rest)) => (Some(user), rest),
        None => (None, rest),
    };
    if user.is_some_and(|user| {
        user.is_empty()
            || user.len() > 64
            || !user
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    }) {
        return None;
    }
    let (host, port) = if let Some(inner) = rest.strip_prefix('[') {
        let (host, after) = inner.split_once(']')?;
        (host, after.strip_prefix(':'))
    } else if rest.matches(':').count() == 1 {
        rest.split_once(':')
            .map(|(host, port)| (host, Some(port)))?
    } else {
        (rest, None)
    };
    let port = match port {
        Some(port) => Some(port.parse::<u16>().ok().filter(|port| *port > 0)?),
        None if rest.ends_with(']') || !rest.starts_with('[') => None,
        None => return None,
    };
    let host = host.to_ascii_lowercase();
    ssh_target(&ssh_origin(&host, 22))?;
    let mut ways = Vec::new();
    for way in [first.unwrap_or(Way::Ssh), Way::Ssh, Way::Api] {
        let usual = if way == Way::Ssh { 22 } else { 443 };
        // A named port belongs to the named scheme; without a scheme both are asked there.
        for port in [
            port.filter(|_| first.is_none_or(|first| first == way)),
            Some(usual),
        ] {
            if let Some(port) = port
                && !ways.contains(&(way, port))
                && !(way == Way::Ssh && port == 443 || way == Way::Api && port == 22)
            {
                ways.push((way, port));
            }
        }
    }
    Some(Target {
        host,
        user: user.map(str::to_owned),
        ways,
    })
}

fn origin(host: &str, way: Way, port: u16) -> String {
    match way {
        Way::Ssh => ssh_origin(host, port),
        Way::Api => {
            let host = if host.contains(':') {
                format!("[{host}]")
            } else {
                host.to_owned()
            };
            if port == 443 {
                format!("https://{host}")
            } else {
                format!("https://{host}:{port}")
            }
        }
    }
}

/// A short fact from a foreign system as plain text.
fn short(value: &str) -> String {
    let plain = value.replace(char::is_control, " ");
    let words = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    words.chars().take(80).collect()
}

/// The software an SSH server names in its greeting. Nothing is sent.
async fn ssh(address: SocketAddr) -> Option<String> {
    crate::held::network();
    let mut stream = TcpStream::connect(address).await.ok()?;
    let mut buffer = [0u8; 255];
    let mut filled = 0;
    while filled < buffer.len() && !buffer[..filled].contains(&b'\n') {
        match stream.read(&mut buffer[filled..]).await.ok()? {
            0 => break,
            read => filled += read,
        }
    }
    let text = String::from_utf8_lossy(&buffer[..filled]);
    let line = text.lines().next()?.strip_prefix("SSH-")?;
    Some(short(
        line.split_once('-').map_or(line, |(_, software)| software),
    ))
}

pub(crate) fn title(page: &[u8]) -> Option<String> {
    let text = String::from_utf8_lossy(page);
    let lower = text.to_ascii_lowercase();
    let open = lower.find("<title")?;
    let start = open + lower[open..].find('>')? + 1;
    let end = start + lower[start..].find("</title")?;
    Some(short(text.get(start..end)?)).filter(|title| !title.is_empty())
}

/// One `GET /` without credential and without following a redirect; TLS verifies the named host.
/// `Err` when something listens there that does not speak HTTPS with a valid certificate; `None`
/// when nothing listens or the answer does not come in time.
async fn https(host: &str, port: u16, address: SocketAddr) -> Option<Result<String, ()>> {
    crate::held::network();
    TcpStream::connect(address).await.ok()?;
    let _ = rustls::crypto::ring::default_provider().install_default();
    let name = if host.contains(':') {
        format!("[{host}]")
    } else {
        host.to_owned()
    };
    let work = async {
        let client = reqwest::Client::builder()
            .no_proxy()
            .https_only(true)
            .retry(reqwest::retry::never())
            .redirect(reqwest::redirect::Policy::none())
            .resolve(host, address)
            .build()
            .map_err(|_| ())?;
        let mut reply = client
            .get(format!("https://{name}:{port}/"))
            .watched()
            .send()
            .await
            .map_err(|_| ())?;
        let server = reply
            .headers()
            .get("server")
            .and_then(|value| value.to_str().ok())
            .map(short);
        let mut page = Vec::new();
        while page.len() < PAGE
            && let Ok(Some(chunk)) = reply.chunk().await
        {
            page.extend_from_slice(&chunk[..chunk.len().min(PAGE - page.len())]);
        }
        let facts = [server, title(&page).map(|title| format!("„{title}“"))];
        Ok(facts.into_iter().flatten().collect::<Vec<_>>().join(" · "))
    };
    timeout(WAIT, work).await.ok()
}

/// What the start page of an entered web system shows to anyone: the status, the `Server` header,
/// where it redirects to (not followed) and the page's title, each short. One `GET /` without a
/// credential; a held certificate is the only one accepted. `None` if it does not answer. What
/// comes back is foreign data: the caller says so wherever it passes it on.
pub(crate) async fn look(origin: &str, pin: Option<&str>) -> Option<String> {
    let (url, addresses) = crate::service_config::target(&format!("{origin}/"), origin, false)
        .await
        .ok()?;
    let _ = rustls::crypto::ring::default_provider().install_default();
    let mut client = reqwest::Client::builder()
        .no_proxy()
        .https_only(true)
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
        .resolve_to_addrs(url.host_str()?, &addresses);
    if let Some(pin) = pin {
        client = client.tls_backend_preconfigured(crate::tls_pin::pinned(pin)?);
    }
    let client = client.build().ok()?;
    let work = async {
        let mut reply = client.get(url).watched().send().await.ok()?;
        let header = |name: &str| {
            reply
                .headers()
                .get(name)
                .and_then(|value| value.to_str().ok())
                .map(short)
                .filter(|value| !value.is_empty())
        };
        let mut facts = vec![format!("Status {}", reply.status().as_u16())];
        facts.extend(header("server").map(|value| format!("Server „{value}“")));
        facts.extend(header("location").map(|value| format!("Weiterleitung nach „{value}“")));
        let mut page = Vec::new();
        while page.len() < PAGE
            && let Ok(Some(chunk)) = reply.chunk().await
        {
            page.extend_from_slice(&chunk[..chunk.len().min(PAGE - page.len())]);
        }
        facts.extend(title(&page).map(|title| format!("Titel „{title}“")));
        Some(facts.join("; "))
    };
    timeout(WAIT, work).await.ok().flatten()
}

/// What a web interface answers: `open` with valid HTTPS, `unverified` with a certificate no
/// authority vouches for (its fingerprint comes along), `untrusted` when it speaks no TLS.
async fn web(host: &str, port: u16, address: SocketAddr) -> (&'static str, String, Option<String>) {
    match timeout(WAIT, https(host, port, address)).await {
        Ok(Some(Ok(facts))) => ("open", facts, None),
        Ok(Some(Err(()))) => {
            match timeout(WAIT, crate::tls_pin::shown(host, address))
                .await
                .ok()
                .flatten()
            {
                Some(certificate) => ("unverified", String::new(), Some(certificate)),
                None => ("untrusted", String::new(), None),
            }
        }
        _ => ("closed", String::new(), None),
    }
}

type Seen = Mutex<Option<HashMap<Uuid, (Instant, u32)>>>;

/// At most `limit` requests a minute per account.
fn throttled(seen: &Seen, account: Uuid, limit: u32) -> bool {
    // counted in this process; a shared counter if the API ever runs as several pods.
    let Ok(mut seen) = seen.lock() else {
        return true;
    };
    let seen = seen.get_or_insert_with(HashMap::new);
    let now = Instant::now();
    seen.retain(|_, (start, _)| now.duration_since(*start) < Duration::from_secs(60));
    let entry = seen.entry(account).or_insert((now, 0));
    entry.1 += 1;
    entry.1 > limit
}

const BUSY: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Zu viele Anfragen. Bitte warte eine Minute.",
);

pub(crate) async fn probe(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Body = serde_json::from_value(value).map_err(|_| invalid())?;
    let target = parse(&body.address).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Das ist keine Adresse. Gib einen Namen oder eine Adresse an, zum Beispiel speicher-04.intern.example.",
    ))?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let (admin, account) = (tx.session.admin, tx.session.id);
    let listed = allowed(&mut tx).await?;
    tx.commit().await?;
    static LOOKS: Seen = Mutex::new(None);
    if throttled(&LOOKS, account, 10) {
        return Err(BUSY);
    }
    let mut ways = Vec::new();
    for (way, port) in target.ways {
        let origin = origin(&target.host, way, port);
        let approved = listed.contains(&origin);
        let (state, detail, certificate) = if !approved && !admin {
            ("unapproved", String::new(), None)
        } else {
            // Resolved and checked for every target; the connection goes to the checked address.
            let address = addresses(&target.host, port).await.map_err(|_| {
                ApiError(
                    StatusCode::BAD_REQUEST,
                    "Diese Adresse ist nicht erreichbar oder nicht erlaubt.",
                )
            })?[0];
            match way {
                Way::Ssh => match timeout(WAIT, ssh(address)).await.ok().flatten() {
                    Some(software) => ("open", software, None),
                    None => ("closed", String::new(), None),
                },
                Way::Api => web(&target.host, port, address).await,
            }
        };
        ways.push(
            json!({"way":if way == Way::Ssh { "ssh" } else { "api" },"port":port,"origin":origin,
            "approved":approved,"state":state,"detail":detail,"certificate":certificate}),
        );
    }
    // A name to start with: the first label of a host name, or the address itself.
    let name = match target.host.parse::<std::net::IpAddr>() {
        Ok(_) => target.host.replace(':', "-"),
        Err(_) => target.host.split('.').next().unwrap_or_default().to_owned(),
    };
    Ok(Json(
        json!({"host":target.host,"user":target.user,"name":name,"ways":ways}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wanted {
    origins: Vec<String>,
}

/// `POST /api/infrastructure/requests`: ask the administration to approve targets. Nothing is
/// approved or opened by this; each administrator gets one notice that names the targets as the
/// look named them and who asks.
pub(crate) async fn request(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Wanted = serde_json::from_value(value).map_err(|_| invalid())?;
    // Targets as a look writes them: `ssh://host:port` or the origin of a web interface.
    let written = |origin: &String| {
        ssh_target(origin).is_some()
            || origin.len() <= 300 && crate::service_config::url(origin, origin, false).is_ok()
    };
    if !(1..=4).contains(&body.origins.len()) || !body.origins.iter().all(written) {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let (account, name) = (tx.session.id, short(&tx.session.name));
    let listed = allowed(&mut tx).await?;
    let missing: Vec<&str> = body
        .origins
        .iter()
        .filter(|origin| !listed.contains(*origin))
        .map(String::as_str)
        .collect();
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let admins: Vec<Uuid> =
        sqlx::query_scalar("SELECT id FROM users WHERE admin AND active ORDER BY id LIMIT 20")
            .fetch_all(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    if missing.is_empty() {
        return Ok(Json(json!({"asked":0})));
    }
    static REQUESTS: Seen = Mutex::new(None);
    if throttled(&REQUESTS, account, 5) {
        return Err(BUSY);
    }
    let text = format!(
        "{name} möchte in der Infrastruktur-App ein System erfassen und bittet um die Freigabe: {}. Freigeben kannst du unter Einstellungen → Dienstzugänge → Erlaubte Dienstziele. Bis dahin öffnet Lumen dorthin keine Verbindung.",
        missing.join(", ")
    );
    let key = format!("infrastructure-target:{account}:{}", missing[0]);
    for admin in &admins {
        let mut tx = db.mcp_actor(*admin).await?;
        let prefs = crate::notification_delivery::settings(&mut tx).await?;
        crate::notification_delivery::publish(
            &mut tx,
            crate::notification_delivery::Notice {
                task_id: None,
                title: "Infrastruktur: Freigabe eines Ziels angefragt",
                body: &text,
                kind: "decision",
                key: &key,
                origin: json!({"kind":"infrastructure","id":account,"item_ref":"targets"}),
                attention: true,
                proactive: false,
                visible: jiff::Timestamp::now(),
            },
            &prefs,
        )
        .await?;
        tx.commit().await?;
    }
    Ok(Json(json!({"asked":admins.len()})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Range {
    range: String,
}

/// What answers at one address of a searched network: the SSH greeting on 22 and one `GET /` on
/// 443, as in a look. `None` when nothing answers within a moment.
async fn device(address: std::net::Ipv4Addr) -> Option<Value> {
    const MOMENT: Duration = Duration::from_millis(1500);
    let at = |port| SocketAddr::from((address, port));
    let name = address.to_string();
    let mut ways = Vec::new();
    if let Some(software) = timeout(MOMENT, ssh(at(22))).await.ok().flatten() {
        ways.push(json!({"way":"ssh","port":22,"state":"open","detail":software}));
    }
    crate::held::network();
    if timeout(MOMENT, TcpStream::connect(at(443)))
        .await
        .is_ok_and(|open| open.is_ok())
    {
        let (state, detail, certificate) = web(&name, 443, at(443)).await;
        if state != "closed" {
            ways.push(json!({"way":"api","port":443,"state":state,"detail":detail,"certificate":certificate}));
        }
    }
    (!ways.is_empty()).then(|| json!({"address":name,"ways":ways}))
}

/// `POST /api/infrastructure/scan`: which addresses of a network answer over SSH or HTTPS.
pub(crate) async fn scan(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Range = serde_json::from_value(value).map_err(|_| invalid())?;
    let origin = format!("scan://{}", body.range.trim());
    let devices = scan_range(&origin).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Das ist kein Bereich, den Lumen durchsuchen kann. Schreibe ihn als Netzadresse mit Länge, zum Beispiel 192.168.110.0/24 (höchstens 256 Adressen).",
    ))?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let (admin, account) = (tx.session.admin, tx.session.id);
    let listed = allowed(&mut tx).await?.contains(&origin);
    tx.commit().await?;
    if !admin {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die Serververwaltung.",
        ));
    }
    if !listed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht erlaubt. Die Serververwaltung erlaubt ihn ausdrücklich, bevor Lumen dort sucht.",
        ));
    }
    static SCANS: Seen = Mutex::new(None);
    if throttled(&SCANS, account, 2) {
        return Err(BUSY);
    }
    let asked = devices.len();
    let mut found: Vec<Value> = futures_util::stream::iter(devices)
        .map(device)
        .buffer_unordered(48)
        .filter_map(|answer| async move { answer })
        .collect()
        .await;
    found.sort_by_key(|row| {
        row["address"]
            .as_str()
            .and_then(|address| address.parse::<std::net::Ipv4Addr>().ok())
    });
    Ok(Json(
        json!({"range":body.range.trim(),"asked":asked,"found":found}),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ways(value: &str) -> Vec<(Way, u16)> {
        parse(value).map(|target| target.ways).unwrap_or_default()
    }

    #[test]
    fn addresses_are_read_into_fixed_targets() {
        use Way::{Api, Ssh};
        assert_eq!(ways("speicher-04.intern.example"), [(Ssh, 22), (Api, 443)]);
        assert_eq!(
            ways("https://Cluster.example:6443/api?x#y"),
            [(Api, 6443), (Api, 443), (Ssh, 22)]
        );
        assert_eq!(
            ways("ssh://root@host.example:2222"),
            [(Ssh, 2222), (Ssh, 22), (Api, 443)]
        );
        assert_eq!(
            ways("192.168.110.20:8006"),
            [(Ssh, 8006), (Ssh, 22), (Api, 8006), (Api, 443)]
        );
        assert_eq!(ways("host.example:22"), [(Ssh, 22), (Api, 443)]);
        assert_eq!(
            ways("[fd00::1]:8443"),
            [(Ssh, 8443), (Ssh, 22), (Api, 8443), (Api, 443)]
        );
        assert_eq!(ways("fd00::1"), [(Ssh, 22), (Api, 443)]);
        let target = parse("https://Cluster.example:6443/api").unwrap();
        assert_eq!(
            (target.host.as_str(), target.user),
            ("cluster.example", None)
        );
        assert_eq!(
            parse("admin@host.example").unwrap().user.as_deref(),
            Some("admin")
        );
        assert_eq!(origin("fd00::1", Api, 8443), "https://[fd00::1]:8443");
        assert_eq!(origin("host.example", Api, 443), "https://host.example");
        assert_eq!(origin("host.example", Ssh, 22), "ssh://host.example:22");
        for bad in [
            "",
            "ftp://host",
            "host:0",
            "host:99999",
            "a b",
            "us er@host",
            "@host",
            "-host",
            "[fd00::1",
            "ho$t",
        ] {
            assert_eq!(parse(bad), None, "{bad}");
        }
    }

    #[test]
    fn facts_from_a_system_are_short_plain_text() {
        assert_eq!(
            title(b"<html><TITLE lang=de>\n Speicher\t04 \x07</title>").as_deref(),
            Some("Speicher 04")
        );
        assert_eq!(title(b"<title></title>"), None);
        assert_eq!(short(&"x".repeat(200)).len(), 80);
    }
}
