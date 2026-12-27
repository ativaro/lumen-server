//! The browser never contacts a pod, and the pod receives no Lumen cookie.
//! Only the presentation routes are public. Service credentials stay internal.
use super::*;
use crate::held::Watched as _;
use axum::{body::Body, http::header, response::Response};
use std::time::Duration;

async fn access(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    id: Uuid,
    role: &str,
) -> Result<Uuid, ApiError> {
    let mut tx = calendar_shared::begin(db, headers, method).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    let owner = tx.session.id;
    let p = profile(owner, id)?;
    if role == "dav" && p.address.is_empty() {
        return Err(CHOOSE);
    }
    targets(&mut tx, &p).await?;
    tx.commit().await?;
    Ok(owner)
}
fn allowed(role: &str, path: &str, method: &Method) -> bool {
    if !matches!(role, "mail" | "dav") {
        return false;
    }
    if method == Method::POST {
        return role == "dav" && matches!(path, "connect" | "status");
    }
    if method != Method::GET {
        return false;
    }
    matches!(path, "" | "client.js" | "style.css")
        || role == "mail"
            && (path == "screen"
                || (path.starts_with("client/")
                    && path.ends_with(".js")
                    && path.split('/').all(|p| {
                        !p.is_empty()
                            && !p.starts_with('.')
                            && p.bytes()
                                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
                    })))
}
pub(crate) async fn serve(
    State(db): State<Database>,
    mut request: Request,
) -> Result<Response, ApiError> {
    let parts = request
        .uri()
        .path()
        .strip_prefix("/api/inbox/bridges/session/")
        .ok_or_else(invalid)?
        .splitn(3, '/')
        .collect::<Vec<_>>();
    let [id, role, path] = parts.as_slice() else {
        return Err(invalid());
    };
    let id = Uuid::parse_str(id).map_err(|_| invalid())?;
    if request.uri().query().is_some() || !allowed(role, path, request.method()) {
        return Err(invalid());
    }
    let role = role.to_string();
    let headers = request.headers().clone();
    let method = request.method().clone();
    let owner = access(&db, &headers, &method, id, &role).await?;
    let mut upstream = pool::get(id)?.request(owner, &role, path, method)?;
    let screen = *path == "screen";
    if screen {
        if headers.get(header::ORIGIN).and_then(|h| h.to_str().ok())
            != Some(
                std::env::var("LUMEN_ORIGIN")
                    .map_err(|_| invalid())?
                    .as_str(),
            )
            || !headers
                .get(header::UPGRADE)
                .is_some_and(|v| v.as_bytes().eq_ignore_ascii_case(b"websocket"))
            || headers
                .get(header::SEC_WEBSOCKET_VERSION)
                .is_none_or(|v| v != "13")
        {
            return Err(invalid());
        }
        upstream = upstream
            .header(header::UPGRADE, "websocket")
            .header(header::CONNECTION, "Upgrade")
            .header(header::SEC_WEBSOCKET_VERSION, "13")
            .header(
                header::SEC_WEBSOCKET_KEY,
                headers
                    .get(header::SEC_WEBSOCKET_KEY)
                    .ok_or_else(invalid)?
                    .clone(),
            );
    }
    let reply = upstream.watched().send().await.map_err(|_| UNAVAILABLE)?;
    let mut out = Response::builder()
        .status(reply.status())
        .header(header::CACHE_CONTROL, "private, no-store");
    if screen {
        if reply.status() != StatusCode::SWITCHING_PROTOCOLS {
            return Err(UNAVAILABLE);
        }
        out = out
            .header(header::UPGRADE, "websocket")
            .header(header::CONNECTION, "Upgrade")
            .header(
                header::SEC_WEBSOCKET_ACCEPT,
                reply
                    .headers()
                    .get(header::SEC_WEBSOCKET_ACCEPT)
                    .ok_or(UNAVAILABLE)?,
            );
        let mut remote = reply.upgrade().await.map_err(|_| UNAVAILABLE)?;
        let upgrade = hyper::upgrade::on(&mut request);
        tokio::spawn(async move {
            let Ok(client) = upgrade.await else { return };
            let mut browser = hyper_util::rt::TokioIo::new(client);
            let transfer = tokio::io::copy_bidirectional(&mut browser, &mut remote);
            tokio::pin!(transfer);
            loop {
                tokio::select! {
                    _=&mut transfer=>break,
                    _=tokio::time::sleep(Duration::from_secs(10))=>{
                        if access(&db,&headers,&Method::GET,id,&role).await.ok()!=Some(owner){break}
                    }
                }
            }
        });
        return out.body(Body::empty()).map_err(|_| UNAVAILABLE);
    }
    for key in [
        header::CONTENT_TYPE,
        header::CONTENT_SECURITY_POLICY,
        header::HeaderName::from_static("cross-origin-opener-policy"),
    ] {
        if let Some(value) = reply.headers().get(&key) {
            out = out.header(key, value);
        }
    }
    out.body(Body::from_stream(reply.bytes_stream()))
        .map_err(|_| UNAVAILABLE)
}
#[test]
fn private_endpoints_are_not_dispatched() {
    for path in [
        "identity",
        "client/../identity.js",
        "../identity",
        "show",
        "%69dentity",
        "client/core/%2e.js",
    ] {
        for role in ["mail", "dav"] {
            for m in [Method::GET, Method::POST] {
                assert!(!allowed(role, path, &m));
            }
        }
    }
    assert!(allowed("mail", "client/core/rfb.js", &Method::GET));
    assert!(!allowed("dav", "screen", &Method::GET));
    assert!(!allowed("dav", "connect", &Method::GET));
}
