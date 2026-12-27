//! Only public HTTPS raster images named by a currently readable message.
use crate::held::Watched as _;
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::ApiError,
};
use axum::{
    body::Body,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use std::{
    net::{IpAddr, Ipv6Addr, SocketAddr},
    time::Duration,
};
use uuid::Uuid;

const LIMIT: usize = 8 * 1024 * 1024;
static IMAGE_IO: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);

fn unavailable() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Dieses externe Bild konnte nicht sicher geladen werden.",
    )
}

pub(crate) fn public(address: IpAddr) -> bool {
    match address {
        IpAddr::V4(ip) => {
            let n = u32::from(ip);
            if matches!(ip.octets(), [192, 0, 0, 9 | 10]) {
                return true;
            }
            ![
                (0x00000000, 8),
                (0x0a000000, 8),
                (0x64400000, 10),
                (0x7f000000, 8),
                (0xa9fe0000, 16),
                (0xac100000, 12),
                (0xc0000000, 24),
                (0xc0000200, 24),
                (0xc0a80000, 16),
                (0xc6120000, 15),
                (0xc6336400, 24),
                (0xcb007100, 24),
                (0xe0000000, 3),
            ]
            .into_iter()
            .any(|(network, bits)| n >> (32 - bits) == network >> (32 - bits))
        }
        IpAddr::V6(ip) => {
            let n = u128::from(ip);
            let in_net = |network: &str, bits| {
                n >> (128 - bits)
                    == u128::from(network.parse::<Ipv6Addr>().expect("fixed network"))
                        >> (128 - bits)
            };
            // Global unicast only; exclude documentation, transition and special-use ranges.
            if !in_net("2000::", 3)
                || in_net("2001:db8::", 32)
                || in_net("2002::", 16)
                || in_net("3fff::", 20)
            {
                return false;
            }
            if !in_net("2001::", 23) {
                return true;
            }
            [
                ("2001:1::1", 128),
                ("2001:1::2", 128),
                ("2001:3::", 32),
                ("2001:4:112::", 48),
                ("2001:20::", 28),
                ("2001:30::", 28),
            ]
            .into_iter()
            .any(|(network, bits)| in_net(network, bits))
        }
    }
}

fn parse(raw: &str) -> Result<reqwest::Url, ApiError> {
    let normalized = crate::mail_html::image_url(raw).ok_or_else(unavailable)?;
    let url = reqwest::Url::parse(&normalized).map_err(|_| unavailable())?;
    let host = url.host_str().ok_or_else(unavailable)?;
    if host
        .trim_matches(['[', ']'])
        .parse::<IpAddr>()
        .is_ok_and(|ip| !public(ip))
    {
        return Err(unavailable());
    }
    Ok(url)
}

pub(crate) async fn resolve(url: &reqwest::Url) -> Result<SocketAddr, ApiError> {
    let host = url
        .host_str()
        .ok_or_else(unavailable)?
        .trim_matches(['[', ']']);
    crate::held::network();
    let addresses =
        tokio::time::timeout(Duration::from_secs(5), tokio::net::lookup_host((host, 443)))
            .await
            .map_err(|_| unavailable())?
            .map_err(|_| unavailable())?
            .take(33)
            .collect::<Vec<_>>();
    if addresses.is_empty() || addresses.len() > 32 || addresses.iter().any(|v| !public(v.ip())) {
        return Err(unavailable());
    }
    Ok(addresses[0])
}

struct Reply {
    status: StatusCode,
    headers: HeaderMap,
    bytes: Vec<u8>,
}

async fn request(url: reqwest::Url, address: SocketAddr) -> Result<Reply, ApiError> {
    let client = reqwest::Client::builder()
        .no_proxy()
        .https_only(true)
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(20))
        .resolve(url.host_str().ok_or_else(unavailable)?, address)
        .build()
        .map_err(|_| unavailable())?;
    let mut reply = client
        .get(url)
        .header(
            "accept",
            "image/avif,image/webp,image/png,image/jpeg,image/gif",
        )
        .header("accept-encoding", "identity")
        .watched()
        .send()
        .await
        .map_err(|_| unavailable())?;
    let status = reply.status();
    let headers = reply.headers().clone();
    let mut bytes = Vec::new();
    if status == StatusCode::OK {
        if headers.get_all("content-encoding").iter().count() > 1
            || headers
                .get("content-encoding")
                .is_some_and(|v| v.as_bytes() != b"identity")
            || reply.content_length().is_some_and(|n| n > LIMIT as u64)
        {
            return Err(unavailable());
        }
        while let Some(chunk) = reply.chunk().await.map_err(|_| unavailable())? {
            if bytes.len() + chunk.len() > LIMIT {
                return Err(unavailable());
            }
            bytes.extend_from_slice(&chunk);
        }
    }
    Ok(Reply {
        status,
        headers,
        bytes,
    })
}

async fn fetch_with<F, Fut>(raw: &str, mut send: F) -> Result<(String, Vec<u8>), ApiError>
where
    F: FnMut(reqwest::Url) -> Fut,
    Fut: std::future::Future<Output = Result<Reply, ApiError>>,
{
    let mut url = parse(raw)?;
    for hop in 0..4 {
        let reply = send(url.clone()).await?;
        if matches!(reply.status.as_u16(), 301 | 302 | 303 | 307 | 308) {
            if hop == 3 {
                return Err(unavailable());
            }
            let location = reply
                .headers
                .get("location")
                .and_then(|v| v.to_str().ok())
                .ok_or_else(unavailable)?;
            url = parse(url.join(location).map_err(|_| unavailable())?.as_str())?;
            continue;
        }
        let kind = reply
            .headers
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        if reply.status != StatusCode::OK
            || !matches!(
                kind.as_str(),
                "image/png" | "image/jpeg" | "image/webp" | "image/gif" | "image/avif"
            )
        {
            return Err(unavailable());
        }
        return Ok((kind, reply.bytes));
    }
    Err(unavailable())
}

async fn source(tx: &mut RequestTransaction, id: Uuid, index: usize) -> Result<String, ApiError> {
    let row = crate::inbox_messages::reference(tx, id, false).await?;
    row["metadata"]["external_images"]
        .get(index)
        .and_then(|v| v["src"].as_str())
        .map(str::to_owned)
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Externes Bild nicht gefunden.",
        ))
}

pub(crate) async fn image(
    State(db): State<Database>,
    Path((id, index)): Path<(Uuid, usize)>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    image_with(&db, &headers, id, index, async |address: String| {
        fetch_with(&address, async |url| {
            let peer = resolve(&url).await?;
            request(url, peer).await
        })
        .await
    })
    .await
}

async fn image_with<F, Fut>(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
    index: usize,
    load: F,
) -> Result<Response, ApiError>
where
    F: FnOnce(String) -> Fut,
    Fut: std::future::Future<Output = Result<(String, Vec<u8>), ApiError>>,
{
    let mut tx = db
        .begin(headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    let address = source(&mut tx, id, index).await?;
    tx.commit().await?;
    // A mail with many images asks for them together: they wait for one of the four slots instead of
    // being refused at once, which showed most images of a newsletter as unavailable.
    let _slot = tokio::time::timeout(Duration::from_secs(20), IMAGE_IO.acquire())
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Bilder werden geladen. Bitte erneut versuchen.",
            )
        })?
        .map_err(|_| unavailable())?;
    let (kind, bytes) = tokio::time::timeout(Duration::from_secs(30), load(address.clone()))
        .await
        .map_err(|_| unavailable())??;
    let mut tx = db
        .begin(headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    if source(&mut tx, id, index).await? != address {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Nachricht wurde geändert. Bitte erneut laden.",
        ));
    }
    tx.commit().await?;
    Response::builder()
        .header("content-type", kind)
        .header("cache-control", "no-store")
        .header("x-content-type-options", "nosniff")
        .header("content-security-policy", "default-src 'none'; sandbox")
        .body(Body::from(bytes))
        .map_err(|_| unavailable())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn public_addresses_exclude_internal_and_transition_ranges() {
        for address in [
            "8.8.8.8",
            "1.1.1.1",
            "192.0.0.9",
            "192.0.0.10",
            "2606:4700:4700::1111",
            "2001:4860::8888",
            "2001:1::1",
            "2001:3::1",
        ] {
            assert!(public(address.parse().unwrap()), "{address}");
        }
        for address in [
            "0.0.0.1",
            "127.0.0.1",
            "10.0.0.1",
            "100.64.0.1",
            "169.254.169.254",
            "192.0.0.8",
            "192.0.2.1",
            "172.31.255.255",
            "192.168.1.1",
            "198.18.0.1",
            "198.51.100.1",
            "203.0.113.1",
            "224.0.0.1",
            "255.255.255.255",
            "::1",
            "::ffff:8.8.8.8",
            "64:ff9b::808:808",
            "2001::1",
            "2001:db8::1",
            "2002:808:808::1",
            "3fff::1",
            "fc00::1",
            "fe80::1",
            "ff00::1",
        ] {
            assert!(!public(address.parse().unwrap()), "{address}");
        }
    }
    #[tokio::test]
    async fn redirects_preserve_the_public_https_boundary() {
        for destination in [
            "http://example.test/a",
            "https://127.0.0.1/a",
            "https://[::1]/",
            "https://user:pass@example.test/",
            "https://example.test:8443/",
        ] {
            let mut calls = 0;
            let value = fetch_with("https://example.test/a", |_| {
                calls += 1;
                std::future::ready(Ok(Reply {
                    status: StatusCode::FOUND,
                    headers: HeaderMap::from_iter([(
                        "location".parse().unwrap(),
                        destination.parse().unwrap(),
                    )]),
                    bytes: vec![],
                }))
            })
            .await;
            assert!(value.is_err());
            assert_eq!(calls, 1);
        }
        let mut calls = 0;
        assert!(
            fetch_with("https://example.test/a", |_| {
                calls += 1;
                std::future::ready(Ok(Reply {
                    status: StatusCode::FOUND,
                    headers: HeaderMap::from_iter([(
                        "location".parse().unwrap(),
                        "/again".parse().unwrap(),
                    )]),
                    bytes: vec![],
                }))
            })
            .await
            .is_err()
        );
        assert_eq!(calls, 4);
    }

    #[tokio::test]
    async fn only_supported_raster_content_is_returned() {
        for kind in [
            "image/png",
            "image/svg+xml",
            "text/html",
            "application/octet-stream",
        ] {
            let result = fetch_with("https://example.test/a", |_| {
                std::future::ready(Ok(Reply {
                    status: StatusCode::OK,
                    headers: HeaderMap::from_iter([(
                        "content-type".parse().unwrap(),
                        kind.parse().unwrap(),
                    )]),
                    bytes: vec![1, 2, 3],
                }))
            })
            .await;
            assert_eq!(result.is_ok(), kind == "image/png");
        }
        for url in [
            "https://2130706433/a",
            "https://0x7f000001/a",
            "https://127.1/a",
        ] {
            assert!(parse(url).is_err());
        }
    }

    #[tokio::test]
    #[ignore = "The isolated Python fixture supplies a temporary TLS server and independent IP matrix"]
    async fn tls_contract() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let fixture: serde_json::Value = serde_json::from_slice(
            &std::fs::read(
                std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required"),
            )
            .unwrap(),
        )
        .unwrap();
        for value in fixture["addresses"].as_array().unwrap() {
            assert_eq!(
                public(value["address"].as_str().unwrap().parse().unwrap()),
                value["public"].as_bool().unwrap(),
                "{}",
                value["address"]
            );
        }
        let host: IpAddr = fixture["host"].as_str().unwrap().parse().unwrap();
        assert!(!public(host));
        let peer = SocketAddr::new(host, fixture["port"].as_u64().unwrap().try_into().unwrap());
        let endpoint = format!("https://{peer}");
        for (path, success) in [
            ("/png", true),
            ("/encoding", false),
            ("/large", false),
            ("/redirect", true),
            ("/chunked", false),
        ] {
            let result = request(
                reqwest::Url::parse(&format!("{endpoint}{path}")).unwrap(),
                peer,
            )
            .await;
            assert_eq!(result.is_ok(), success, "{path}");
            if path == "/png" {
                let result = result.unwrap_or_else(|_| panic!("image request"));
                assert_eq!(result.status, StatusCode::OK);
                assert_eq!(
                    result.bytes,
                    fixture["png"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v.as_u64().unwrap() as u8)
                        .collect::<Vec<_>>()
                );
            }
        }
        assert!(
            request(
                reqwest::Url::parse(&format!("https://wrong.example.test:{}/png", peer.port()))
                    .unwrap(),
                peer
            )
            .await
            .is_err()
        );
        let raw_url = fixture["database"].as_str().unwrap();
        let parsed = reqwest::Url::parse(raw_url).unwrap();
        let suffix = parsed
            .path()
            .strip_prefix("/lumen_acceptance_test_")
            .filter(|v| v.len() == 12)
            .or_else(|| {
                parsed
                    .path()
                    .strip_prefix("/lumen_case_")
                    .filter(|v| v.len() == 32)
            })
            .unwrap();
        assert!(suffix.bytes().all(|v| v.is_ascii_hexdigit()));
        let db = Database::connect(raw_url, "http://testserver")
            .await
            .unwrap();
        let pool = sqlx::PgPool::connect(raw_url).await.unwrap();
        let id: Uuid = fixture["message"].as_str().unwrap().parse().unwrap();
        let account: Uuid = fixture["account"].as_str().unwrap().parse().unwrap();
        let headers = HeaderMap::from_iter([(
            "cookie".parse().unwrap(),
            fixture["cookie"].as_str().unwrap().parse().unwrap(),
        )]);
        let response = image_with(&db, &headers, id, 0, |_| async {
            Ok(("image/png".into(), vec![1, 2, 3]))
        })
        .await
        .unwrap_or_else(|_| panic!("authorized image"));
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(response.headers()["cache-control"], "no-store");
        let changed = image_with(&db, &headers, id, 0, |_| async {
            sqlx::query("UPDATE inbox_message_states SET metadata=jsonb_set(metadata,'{external_images,0,src}',to_jsonb($2::text)) WHERE id=$1")
                .bind(id).bind("https://changed.example.test/a.png").execute(&pool).await.unwrap();
            Ok(("image/png".into(), vec![1,2,3]))
        }).await;
        assert!(matches!(changed, Err(ApiError(StatusCode::CONFLICT, _))));
        let revoked = image_with(&db, &headers, id, 0, |_| async {
            sqlx::query("UPDATE mail_accounts SET revoked=true WHERE id=$1")
                .bind(account)
                .execute(&pool)
                .await
                .unwrap();
            Ok(("image/png".into(), vec![1, 2, 3]))
        })
        .await;
        assert!(matches!(revoked, Err(ApiError(StatusCode::NOT_FOUND, _))));
        pool.close().await;
    }
}
