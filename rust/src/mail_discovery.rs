//! Public mail configuration. Discovery never registers a target or signs in.
use quick_xml::{Reader, events::Event};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::time::timeout;

pub(crate) fn domain(name: &str) -> bool {
    name.len() <= 253
        && name.contains('.')
        && name.split('.').all(|label| {
            (1..=63).contains(&label.len())
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
        && !matches!(
            name.rsplit('.').next(),
            Some("localhost" | "local" | "lan" | "internal" | "home")
        )
        && !name.ends_with(".home.arpa")
        && reqwest::Url::parse(&format!("https://{name}"))
            .is_ok_and(|url| url.domain() == Some(name))
}

async fn public(host: &str) -> bool {
    let Ok(url) = reqwest::Url::parse(&format!("https://{host}")) else {
        return false;
    };
    crate::inbox_images::resolve(&url).await.is_ok()
}

#[derive(Default, serde::Serialize)]
pub(crate) struct Discovery {
    servers: Vec<Value>,
    unsupported: Vec<&'static str>,
}

pub(crate) async fn lookup(domain: &str) -> Discovery {
    discover(
        domain,
        crate::mail_dns::services,
        async |url| crate::web_tools::public_file(url, 64 * 1024).await,
        public,
    )
    .await
}

struct Server {
    protocol: &'static str,
    host: String,
    port: u16,
    tls: &'static str,
    // None means the provider did not publish a login method.
    password: Option<bool>,
}

impl Server {
    fn endpoint(&self) -> (&str, &str, u16) {
        (self.protocol, &self.host, self.port)
    }
}

// RFC 2782 forbids compression in the target. A single root label means no service.
fn service(data: &[u8]) -> Option<(u16, u16, u16, String)> {
    let mut name = String::new();
    let mut labels = data.get(6..)?;
    while let Some((&size, rest)) = labels.split_first() {
        if size == 0 && rest.is_empty() && domain(&name) {
            let number = |i| u16::from_be_bytes([data[i], data[i + 1]]);
            return Some((number(0), number(2), number(4), name));
        }
        if !(1..=63).contains(&size) {
            return None;
        }
        let (label, tail) = rest.split_at_checked(usize::from(size))?;
        if label.contains(&b'.') {
            return None;
        }
        if !name.is_empty() {
            name.push('.');
        }
        name.push_str(&std::str::from_utf8(label).ok()?.to_ascii_lowercase());
        labels = tail;
    }
    None
}

async fn discover(
    name: &str,
    srv: impl AsyncFn(&str) -> Vec<Vec<u8>>,
    fetch: impl AsyncFn(&str) -> Option<Vec<u8>>,
    public: impl AsyncFn(&str) -> bool,
) -> Discovery {
    let mut found = Discovery::default();
    // The deadline cancels only the outstanding work. Already checked servers survive.
    let _ = timeout(
        Duration::from_secs(8),
        collect(name, srv, fetch, public, &mut found),
    )
    .await;
    found
}

async fn collect(
    name: &str,
    srv: impl AsyncFn(&str) -> Vec<Vec<u8>>,
    fetch: impl AsyncFn(&str) -> Option<Vec<u8>>,
    public: impl AsyncFn(&str) -> bool,
    found: &mut Discovery,
) {
    let queries = [
        ("imaps", "imap", "ssl"),
        ("imap", "imap", "starttls"),
        ("submissions", "smtp", "ssl"),
        ("submission", "smtp", "starttls"),
    ];
    let records = futures_util::future::join_all(queries.map(async |(label, protocol, tls)| {
        let query = format!("_{label}._tcp.{name}");
        let answers = timeout(Duration::from_secs(2), srv(&query))
            .await
            .unwrap_or_default();
        // RFC 2782: prefer the lowest priority, draw by weight within that priority.
        // Sort once so a rejected destination can fall through to the next one.
        let mut candidates: Vec<_> = answers
            .iter()
            .filter_map(|data| service(data))
            .filter(|r| r.2 != 0)
            .map(|(priority, weight, port, host)| {
                let random = ring::rand::generate::<[u8; 4]>(&ring::rand::SystemRandom::new())
                    .map(|v| u32::from_be_bytes(v.expose()))
                    .unwrap_or_default();
                let fraction = (f64::from(random) + 1.0) / (f64::from(u32::MAX) + 2.0);
                let rank = -fraction.ln() / f64::from(weight);
                (
                    priority,
                    rank,
                    Server {
                        protocol,
                        host,
                        port,
                        tls,
                        password: None,
                    },
                )
            })
            .collect();
        candidates.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
        candidates.into_iter().map(|(_, _, server)| server)
    }))
    .await;
    // Keep partial results on timeout. Even with both servers available,
    // either Autoconfig source may still rule out a password login.
    let mut sources = vec![records.into_iter().flatten().collect()];
    add_public(found, &sources, &public).await;
    for url in [
        format!("https://autoconfig.{name}/mail/config-v1.1.xml"),
        format!("https://{name}/.well-known/autoconfig/mail/config-v1.1.xml"),
    ] {
        if let Some(bytes) = fetch(&url).await
            && let Some(servers) = config(&bytes, name)
        {
            sources.push(servers);
            add_public(found, &sources, &public).await;
        }
    }
}

async fn add_public(
    found: &mut Discovery,
    sources: &[Vec<Server>],
    public: &impl AsyncFn(&str) -> bool,
) {
    // Combine alternative login methods within each publication only.
    let mut excluded = std::collections::HashSet::new();
    for source in sources {
        let mut passwords = std::collections::HashMap::new();
        for server in source {
            if let Some(supported) = server.password {
                *passwords.entry(server.endpoint()).or_insert(false) |= supported;
            }
        }
        for (endpoint, supported) in passwords {
            if !supported {
                excluded.insert(endpoint);
            }
        }
    }
    for &(protocol, host, port) in &excluded {
        found
            .servers
            .retain(|s| s["protocol"] != protocol || s["host"] != host || s["port"] != port);
    }
    for server in sources.iter().flatten() {
        if found
            .servers
            .iter()
            .any(|v| v["protocol"] == server.protocol)
        {
            continue;
        }
        if excluded.contains(&server.endpoint()) {
            if !found.unsupported.contains(&server.protocol) {
                found.unsupported.push(server.protocol);
            }
        } else if public(&server.host).await {
            found.unsupported.retain(|p| *p != server.protocol);
            found.servers.push(json!({"protocol":server.protocol,"host":server.host,"port":server.port,"tls":server.tls}));
        }
    }
}

// Read only server names, encrypted transport and ports. Do not interpret login templates,
// provider links or entities, and discard the entire document on malformed XML.
fn config(bytes: &[u8], name: &str) -> Option<Vec<Server>> {
    let mut reader = Reader::from_str(std::str::from_utf8(bytes).ok()?);
    let mut depth = 0usize;
    let mut root = false;
    let mut provider = false;
    let mut servers = Vec::new();
    let mut selected = None;
    let mut matches = false;
    loop {
        match reader.read_event().ok()? {
            Event::Start(tag) => {
                let key = tag.name();
                let field = std::str::from_utf8(key.into_inner()).ok()?;
                match (depth, field) {
                    (0, "clientConfig") if !root => root = true,
                    (0, _) => return None,
                    (1, "emailProvider") if !provider => provider = true,
                    (1, "emailProvider") => return None,
                    (1, _) => {
                        reader.read_to_end(key).ok()?;
                        continue;
                    }
                    (2, "domain") => {
                        let domain = reader.read_text(key).ok()?;
                        matches |= domain.decode().ok()?.trim().eq_ignore_ascii_case(name);
                        continue;
                    }
                    (2, "incomingServer" | "outgoingServer") => {
                        let kind = tag.try_get_attribute("type").ok()??;
                        let protocol = match (field, kind.value.as_ref()) {
                            ("incomingServer", b"imap") => "imap",
                            ("outgoingServer", b"smtp") => "smtp",
                            _ => {
                                reader.read_to_end(key).ok()?;
                                continue;
                            }
                        };
                        selected = Some(Server {
                            protocol,
                            host: String::new(),
                            port: 0,
                            tls: "",
                            password: None,
                        });
                    }
                    (3, "hostname" | "port" | "socketType" | "authentication")
                        if selected.is_some() =>
                    {
                        let value = reader.read_text(key).ok()?;
                        let value = value.decode().ok()?;
                        let server = selected.as_mut()?;
                        match field {
                            "authentication" => {
                                // IMAP uses LOGIN. SMTP also supports CRAM-MD5.
                                let method = value.trim().to_ascii_lowercase();
                                let supported = matches!(
                                    method.as_str(),
                                    "password-cleartext" | "plain" | "login"
                                ) || server.protocol == "smtp"
                                    && matches!(method.as_str(), "password-encrypted" | "cram-md5");
                                *server.password.get_or_insert(false) |= supported;
                            }
                            "hostname" => server.host = value.trim().to_ascii_lowercase(),
                            "port" => server.port = value.trim().parse().unwrap_or_default(),
                            _ => {
                                server.tls = match value.trim() {
                                    "SSL" => "ssl",
                                    "STARTTLS" => "starttls",
                                    _ => "",
                                }
                            }
                        }
                        continue;
                    }
                    _ => {}
                }
                depth += 1;
            }
            Event::End(_) => {
                if depth == 3
                    && let Some(server) = selected.take()
                    && domain(&server.host)
                    && server.port != 0
                    && !server.tls.is_empty()
                {
                    servers.push(server);
                }
                depth = depth.checked_sub(1)?;
            }
            Event::DocType(_) => return None,
            Event::Eof => return (depth == 0 && matches).then_some(servers),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const CONFIG: &str = r#"<clientConfig version="1.1"><emailProvider id="post.example">
        <domain>post.example</domain>
        <incomingServer type="imap"><hostname>in.post.example</hostname><port>993</port><socketType>SSL</socketType></incomingServer>
        <outgoingServer type="smtp"><hostname>out.post.example</hostname><port>587</port><socketType>STARTTLS</socketType></outgoingServer>
    </emailProvider></clientConfig>"#;

    fn expected() -> Vec<Value> {
        vec![
            json!({"protocol":"imap","host":"in.post.example","port":993,"tls":"ssl"}),
            json!({"protocol":"smtp","host":"out.post.example","port":587,"tls":"starttls"}),
        ]
    }

    async fn no_srv(_: &str) -> Vec<Vec<u8>> {
        vec![]
    }
    async fn public(host: &str) -> bool {
        matches!(host, "in.post.example" | "out.post.example")
    }

    #[tokio::test]
    async fn srv_before_https() {
        let xml = CONFIG.replace("in.post.example", "backup.post.example");
        let servers = discover(
            "post.example",
            async |name| match name {
                "_imaps._tcp.post.example" => vec![
                    b"\0\x0a\0\0\x03\xe1\x06backup\x04post\x07example\0".to_vec(),
                    b"\0\0\0\0\x03\xe1\x02in\x04post\x07example\0".to_vec(),
                ],
                "_submission._tcp.post.example" => {
                    vec![b"\0\0\0\0\x02\x4b\x03out\x04post\x07example\0".to_vec()]
                }
                _ => vec![],
            },
            async |_| Some(xml.as_bytes().to_vec()),
            async |host| public(host).await || host == "backup.post.example",
        )
        .await;
        assert_eq!(servers.servers, expected());
    }

    #[tokio::test]
    async fn a_private_srv_answer_does_not_hide_a_public_backup() {
        let result = discover(
            "post.example",
            async |name| {
                if name == "_imaps._tcp.post.example" {
                    vec![
                        b"\0\0\0\0\x03\xe1\x07private\x07example\0".to_vec(),
                        b"\0\x01\0\0\x03\xe1\x02in\x04post\x07example\0".to_vec(),
                    ]
                } else {
                    vec![]
                }
            },
            async |_| None,
            public,
        )
        .await;
        assert_eq!(result.servers, expected()[..1]);
    }

    #[tokio::test]
    async fn well_known_when_autoconfig_host_is_missing() {
        let servers = discover(
            "post.example",
            no_srv,
            async |url| match url {
                "https://autoconfig.post.example/mail/config-v1.1.xml" => None,
                "https://post.example/.well-known/autoconfig/mail/config-v1.1.xml" => {
                    Some(CONFIG.as_bytes().to_vec())
                }
                _ => panic!("unexpected request {url}"),
            },
            public,
        )
        .await;
        assert_eq!(servers.servers, expected());
    }

    #[tokio::test]
    async fn a_slow_second_fetch_keeps_the_first_server() {
        let result = discover(
            "post.example",
            no_srv,
            async |url| {
                if url.starts_with("https://autoconfig.") {
                    return Some(CONFIG.replace("STARTTLS", "plain").into_bytes());
                }
                tokio::time::sleep(Duration::from_secs(9)).await;
                Some(CONFIG.as_bytes().to_vec())
            },
            public,
        )
        .await;
        assert_eq!(result.servers, expected()[..1]);
    }

    #[tokio::test]
    async fn autoconfig_needs_a_supported_password_method_when_methods_are_given() {
        let xml = CONFIG.replace("</incomingServer>", "<authentication>OAuth2</authentication></incomingServer>")
            .replace("</outgoingServer>", "<authentication>OAuth2</authentication><authentication>password-cleartext</authentication></outgoingServer>");
        let result = discover(
            "post.example",
            no_srv,
            async |_| Some(xml.as_bytes().to_vec()),
            public,
        )
        .await;
        assert_eq!(result.servers, expected()[1..]);
        assert_eq!(result.unsupported, ["imap"]);
    }

    #[tokio::test]
    async fn no_publication_leaves_manual_fields_empty() {
        let calls = std::sync::atomic::AtomicUsize::new(0);
        let result = discover(
            "post.example",
            no_srv,
            async |_| {
                calls.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                None
            },
            public,
        )
        .await;
        assert!(result.servers.is_empty());
        assert_eq!(calls.into_inner(), 2);
    }

    #[tokio::test]
    async fn unsafe_hosts_and_plaintext_are_never_suggested() {
        for bad in [
            "127.0.0.1",
            "192.168.2.1",
            "office.local",
            "private.example",
            "mail.example/path",
            "name@external.example",
        ] {
            let config = CONFIG
                .replace("in.post.example", bad)
                .replace("STARTTLS", "plain");
            let result = discover(
                "post.example",
                no_srv,
                async |_| Some(config.as_bytes().to_vec()),
                public,
            )
            .await;
            assert!(result.servers.is_empty(), "{bad}");
        }
        let config = CONFIG.replace("in.post.example", "private.example");
        let result = discover(
            "post.example",
            no_srv,
            async |_| Some(config.as_bytes().to_vec()),
            public,
        )
        .await;
        assert_eq!(result.servers, expected()[1..]);
    }

    #[tokio::test]
    async fn oauth_only_autoconfig_rules_out_the_same_srv_target() {
        let xml = CONFIG.replace(
            "</incomingServer>",
            "<authentication>OAuth2</authentication></incomingServer>",
        );
        let smtp_only: String = CONFIG
            .lines()
            .filter(|line| !line.contains("<incomingServer"))
            .collect();
        let password = xml.replace("OAuth2", "password-cleartext");
        for (complete, first, second) in [
            (false, &xml, &xml),
            (true, &xml, &xml),
            (true, &smtp_only, &xml),
            (true, &xml, &smtp_only),
            (true, &xml, &password),
        ] {
            let result = discover(
                "post.example",
                async |name| match name {
                    "_imaps._tcp.post.example" => {
                        vec![b"\0\0\0\0\x03\xe1\x02in\x04post\x07example\0".to_vec()]
                    }
                    "_submission._tcp.post.example" if complete => {
                        vec![b"\0\0\0\0\x02\x4b\x03out\x04post\x07example\0".to_vec()]
                    }
                    _ => vec![],
                },
                async |url| {
                    let source = if url.starts_with("https://autoconfig.") {
                        first
                    } else {
                        second
                    };
                    Some(source.as_bytes().to_vec())
                },
                public,
            )
            .await;
            assert_eq!(result.servers, expected()[1..]);
            assert_eq!(result.unsupported, ["imap"]);
        }
    }
}
