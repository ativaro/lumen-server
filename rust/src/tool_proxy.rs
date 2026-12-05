//! Only configured task capabilities are reachable through the loopback listener.
use crate::{
    api::ApiError,
    tool_host::{Host, Provider, Relay},
};
use axum::{
    body::{Body, Bytes, to_bytes},
    extract::Request,
    http::{HeaderMap, StatusCode},
    response::Response,
};
use futures_util::{StreamExt, stream};
use std::{collections::BTreeMap, sync::Arc, time::Duration};
use tokio::{sync::OwnedSemaphorePermit, time::Instant};

/// The largest request relayed to a connected service.
pub(crate) const RELAY_BYTES: usize = 1024 * 1024;
fn invalid() -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, "Ungültige Werkzeuganfrage.")
}
const FAILED: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Die freigegebene Verbindung ist nicht erreichbar.",
);
pub(crate) fn validate(
    remotes: &BTreeMap<String, Relay>,
    provider: Option<&Provider>,
) -> Result<(), Box<dyn std::error::Error>> {
    for (id, relay) in remotes {
        id.parse::<uuid::Uuid>()
            .map_err(|_| "Invalid MCP identity")?;
        let url = reqwest::Url::parse(&relay.url)?;
        if !matches!(url.scheme(), "http" | "https")
            || url.host_str().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
            || url.fragment().is_some()
            || relay.token.len() > 8192
        {
            return Err("Invalid connector capability".into());
        }
    }
    if let Some(provider) = provider {
        let url = reqwest::Url::parse(&provider.base_url)?;
        if url.scheme() != "https"
            || url.host_str().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
            || provider.api_key.len() > 8192
        {
            return Err("Invalid model capability".into());
        }
    }
    Ok(())
}
fn inference(path: &str) -> bool {
    if matches!(
        path,
        "chat/completions"
            | "openai/chat/completions"
            | "chat"
            | "responses"
            | "messages"
            | "messages/count_tokens"
            | "completions"
            | "embeddings"
    ) {
        return true;
    }
    if let Some(model) = path.strip_prefix("models/") {
        return model.split_once(':').is_some_and(|(model, method)| {
            !model.is_empty()
                && !model.contains(['/', ':'])
                && matches!(
                    method,
                    "generateContent" | "streamGenerateContent" | "countTokens" | "embedContent"
                )
        });
    }
    if let Some(model) = path.strip_prefix("model/") {
        return model.split_once('/').is_some_and(|(model, method)| {
            !model.is_empty()
                && matches!(
                    method,
                    "invoke" | "invoke-with-response-stream" | "converse" | "converse-stream"
                )
        });
    }
    false
}
fn copied(input: &HeaderMap, names: &[&str]) -> HeaderMap {
    names
        .iter()
        .filter_map(|name| {
            input
                .get(*name)
                .map(|value| ((*name).parse().unwrap(), value.clone()))
        })
        .collect()
}
pub(crate) async fn forward(
    host: Arc<Host>,
    request: Request,
    permit: OwnedSemaphorePermit,
) -> Result<Response, ApiError> {
    let path = request.uri().path();
    let model = path.starts_with("/model/");
    let (url, headers) = if model {
        let provider = host.input.provider.as_ref().ok_or_else(invalid)?;
        let path = path.strip_prefix("/model/").unwrap();
        if request.method() != "POST" || !inference(path) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Modellfunktion gehört nicht zur Inferenzfreigabe.",
            ));
        }
        let mut url = reqwest::Url::parse(&format!(
            "{}/{}",
            provider.base_url.trim_end_matches('/'),
            path
        ))
        .map_err(|_| invalid())?;
        if let Some(query) = request.uri().query() {
            url.query_pairs_mut()
                .extend_pairs(
                    form_urlencoded::parse(query.as_bytes()).filter(|(name, _)| {
                        !matches!(
                            name.to_ascii_lowercase().as_str(),
                            "key" | "api_key" | "token"
                        )
                    }),
                );
        }
        let mut headers = copied(
            request.headers(),
            &[
                "content-type",
                "accept",
                "anthropic-version",
                "anthropic-beta",
            ],
        );
        if !provider.api_key.is_empty() {
            for name in ["x-api-key", "api-key", "x-goog-api-key"] {
                headers.insert(name, provider.api_key.parse().map_err(|_| invalid())?);
            }
            headers.insert(
                "authorization",
                format!("Bearer {}", provider.api_key)
                    .parse()
                    .map_err(|_| invalid())?,
            );
        }
        (url, headers)
    } else {
        let id = path.strip_prefix("/remote/").ok_or_else(invalid)?;
        let remote = host.input.remotes.get(id).ok_or_else(invalid)?;
        if !matches!(request.method().as_str(), "GET" | "POST" | "DELETE") {
            return Err(invalid());
        }
        let mut headers = copied(
            request.headers(),
            &[
                "content-type",
                "accept",
                "mcp-session-id",
                "mcp-protocol-version",
                "last-event-id",
                "mcp-method",
                "mcp-name",
            ],
        );
        headers.insert(
            "authorization",
            format!("Bearer {}", remote.token)
                .parse()
                .map_err(|_| invalid())?,
        );
        (
            reqwest::Url::parse(&remote.url).map_err(|_| invalid())?,
            headers,
        )
    };
    host.check().await?;
    let method = request.method().clone();
    let raw = tokio::time::timeout(
        Duration::from_secs(10),
        to_bytes(
            request.into_body(),
            if model { 16 * 1024 * 1024 } else { RELAY_BYTES },
        ),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Anfrage zu groß."))?;
    let response = host
        .client
        .request(method, url)
        .headers(headers)
        .body(raw)
        .send()
        .await
        .map_err(|_| FAILED)?;
    let status = response.status();
    let headers = copied(
        response.headers(),
        if model {
            &["content-type"]
        } else {
            &["content-type", "mcp-session-id", "mcp-protocol-version"]
        },
    );
    if model && !status.is_success() {
        let mut content = vec![];
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| FAILED)?;
            if content.len() + chunk.len() > 1024 * 1024 {
                return Err(FAILED);
            }
            content.extend_from_slice(&chunk);
        }
        host.check().await?;
        let key = &host.input.provider.as_ref().unwrap().api_key;
        let text = String::from_utf8_lossy(&content);
        let safe = if key.is_empty() {
            text.into_owned()
        } else {
            text.replace(key, "[redacted]")
        };
        let mut result = Response::new(Body::from(safe));
        *result.status_mut() = status;
        *result.headers_mut() = headers;
        return Ok(result);
    }
    host.check().await?;
    let stream = stream::try_unfold(
        (response.bytes_stream(), host, Instant::now(), permit),
        |(mut upstream, host, mut checked, permit)| async move {
            let Some(bytes) = upstream.next().await else {
                return Ok::<_, std::io::Error>(None);
            };
            let bytes: Bytes = bytes.map_err(std::io::Error::other)?;
            if !host.is_active() || checked.elapsed() >= Duration::from_secs(1) {
                host.check()
                    .await
                    .map_err(|_| std::io::Error::other("Task capability ended"))?;
                checked = Instant::now();
            }
            Ok(Some((bytes, (upstream, host, checked, permit))))
        },
    );
    let mut result = Response::new(Body::from_stream(stream));
    *result.status_mut() = status;
    *result.headers_mut() = headers;
    result
        .headers_mut()
        .insert("cache-control", "no-store".parse().unwrap());
    Ok(result)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn model_capability_is_inference_only() {
        for path in [
            "chat/completions",
            "models/gemini:streamGenerateContent",
            "model/name/converse-stream",
        ] {
            assert!(inference(path));
        }
        for path in [
            "files",
            "keys",
            "../keys",
            "models/a/b:generateContent",
            "model/name/config",
        ] {
            assert!(!inference(path));
        }
    }
}
