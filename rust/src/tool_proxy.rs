//! Only configured task capabilities are reachable through the loopback listener.
use crate::held::Watched as _;
use crate::{
    api::ApiError,
    tool_host::{Host, Provider, Relay},
    torn_answer::Answer,
};
use axum::{
    body::{Body, Bytes, to_bytes},
    extract::Request,
    http::{HeaderMap, StatusCode},
    response::Response,
};
use futures_util::{StreamExt, stream};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{Arc, OnceLock},
    time::Duration,
};
use tokio::{sync::OwnedSemaphorePermit, time::Instant};
use uuid::Uuid;

/// How long a run that waits may take to end its exchange: it looks every second at least.
const ENDING: Duration = Duration::from_secs(10);
/// The results a model request carried with their computers' yes; `Some(None)` inside: they kept it back.
type Said = Arc<OnceLock<Option<BTreeSet<Uuid>>>>;

/// One attempt at a model request: its body leaves only with her computers' yes to what it carries.
async fn model_request(
    host: &Arc<Host>,
    outgoing: reqwest::RequestBuilder,
    raw: Bytes,
) -> Result<(reqwest::Result<reqwest::Response>, Said), ApiError> {
    // A buffered body could leave after a long TLS handshake on an expired grant.
    // Only release bytes when the connected transport asks for its first frame.
    let gate = host.clone();
    let (raw, waiting) = host.prepare_model(raw).await?;
    if raw.len() > MODEL_BYTES {
        return Err(host.fail(TOO_LARGE));
    }
    let said = Said::default();
    let tell = said.clone();
    let sent = outgoing
        .header("content-length", raw.len())
        .body(reqwest::Body::wrap_stream(stream::once(async move {
            let yes = gate.confirm_model(&waiting).await;
            let _ = tell.set(yes.is_ok().then_some(waiting));
            yes.map_err(|_| std::io::Error::other("Task access ended"))?;
            Ok::<Bytes, std::io::Error>(raw)
        })))
        .watched()
        .send()
        .await;
    Ok((sent, said))
}

/// The largest request relayed to a connected service.
pub(crate) const RELAY_BYTES: usize = 1024 * 1024;
const MODEL_BYTES: usize = 16 * 1024 * 1024;
const TOO_LARGE: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Die einzelne Modellanfrage ist größer als 16 MiB. Bitte verkleinere den Inhalt und prüfe vor einem neuen Versuch die bisherigen Schritte.",
);
fn invalid() -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, "Ungültige Werkzeuganfrage.")
}
pub(crate) const FAILED: ApiError = ApiError(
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
        // An own provider address may be `http://`; `taskexec_engine::endpoint` decides which one reaches here.
        if !matches!(url.scheme(), "http" | "https")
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
            // Gemini through OpenCode Zen: the engine speaks Google's Interactions API, one POST per answer. Only this
            // path; what is stored under it (`interactions/{id}`) stays closed.
            | "interactions"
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
/// As far as `forward` reads a model request.
#[derive(serde::Deserialize)]
struct Asks {
    #[serde(default)]
    tools: Vec<serde::de::IgnoredAny>,
}
/// Where nobody names the model's window, the engine shortens its conversation only after a refusal whose words say that
/// it is too long, and it does not know all words. So there a refused request that holds an earlier answer of the model
/// goes to the engine as too long: it shortens what came before and asks again, else every later message of the
/// conversation fails the same way. A first text, however long, is refused as the provider said it.
fn too_long(request: &[u8], refusal: String) -> String {
    let answered = serde_json::from_slice::<Value>(request).is_ok_and(|request| {
        ["messages", "input", "contents"]
            .iter()
            .filter_map(|key| request[key].as_array())
            .flatten()
            .any(|turn| {
                turn["role"] == "assistant"
                    || turn["role"] == "model"
                    || turn["type"] == "function_call"
                    || turn["type"] == "model_output"
            })
    });
    if !answered {
        return refusal;
    }
    json!({"error":{"code":"context_length_exceeded","type":"invalid_request_error","message":refusal}}).to_string()
}
pub(crate) async fn forward(
    host: Arc<Host>,
    request: Request,
    permit: Option<OwnedSemaphorePermit>,
) -> Result<Response, ApiError> {
    let path = request.uri().path();
    let model = path.starts_with("/model/");
    let (url, headers) = if model {
        let provider = host.provider.get().ok_or_else(invalid)?;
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
    if model && axum::body::HttpBody::size_hint(request.body()).lower() > MODEL_BYTES as u64 {
        return Err(host.fail(TOO_LARGE));
    }
    let raw = tokio::time::timeout(
        Duration::from_secs(10),
        to_bytes(
            request.into_body(),
            if model { MODEL_BYTES } else { RELAY_BYTES },
        ),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Anfrage zu groß."))?;
    if model
        || (method == "POST"
            && serde_json::from_slice::<Value>(&raw).is_ok_and(|msg| msg["method"] == "tools/call"))
    {
        // Debug builds only: the engine's model request reaches Lumen late (tests/test_provider_wait.py).
        #[cfg(debug_assertions)]
        if model
            && let Some(late) = std::env::var("LUMEN_TEST_LATE_MODEL_MS")
                .ok()
                .and_then(|ms| ms.parse().ok())
        {
            tokio::time::sleep(Duration::from_millis(late)).await;
        }
        host.before_action().await?;
        // A run that waits for her or for its subtasks ends with this step: its model is not asked once more, for words
        // that would come by chance and cost a whole request. One that does not end by then is asked as ever.
        if model
            && host
                .checkpoint
                .get()
                .is_some_and(|journal| journal.pausing())
        {
            let until = Instant::now() + ENDING;
            while host.is_active() && Instant::now() < until {
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
            if !host.is_active() {
                return Err(FAILED);
            }
        }
    }
    // Only a request that offers tools is the run's own: a title is asked for beside it, often of another model.
    let asks = model
        && serde_json::from_slice::<Asks>(&raw).is_ok_and(|request| !request.tools.is_empty());
    let outgoing = host.client.request(method, url).headers(headers);
    // A connected service gets a clock for the whole request. A model request gets none for the whole: only its silence
    // is bounded, before the first word and between two, the same for every address (`tool_host::silence`).
    let outgoing = if model {
        outgoing
    } else {
        outgoing.timeout(crate::tool_host::RELAY)
    };
    let request = model.then(|| raw.clone());
    let (sent, said) = if model {
        let attempt = outgoing.try_clone().ok_or_else(invalid)?;
        let (mut sent, mut said) = model_request(&host, attempt, raw.clone()).await?;
        // Kept back at its first byte: it goes once more, without what her computers did not agree to.
        if sent.is_err() && said.get().is_some_and(Option::is_none) && host.is_active() {
            (sent, said) = model_request(&host, outgoing, raw).await?;
        }
        (sent, said)
    } else {
        (outgoing.body(raw).watched().send().await, Said::default())
    };
    // Kept back for her computers is no word of the provider.
    if asks && sent.is_err() && !said.get().is_some_and(Option::is_none) {
        host.answered(502, None, b"");
    }
    let response = sent.map_err(|_| FAILED)?;
    let status = response.status();
    let headers = copied(
        response.headers(),
        if model {
            &["content-type", "retry-after"]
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
        let provider = host.provider.get().ok_or_else(invalid)?;
        let key = &provider.api_key;
        let text = String::from_utf8_lossy(&content);
        let safe = if key.is_empty() {
            text.into_owned()
        } else {
            text.replace(key, "[redacted]")
        };
        if asks {
            let retry = headers
                .get("retry-after")
                .and_then(|value| value.to_str().ok());
            host.answered(status.as_u16(), retry, safe.as_bytes());
        }
        let safe = match &request {
            Some(request) if asks && provider.unnamed && matches!(status.as_u16(), 400 | 422) => {
                too_long(request, safe)
            }
            _ => safe,
        };
        let mut result = Response::new(Body::from(safe));
        *result.status_mut() = status;
        *result.headers_mut() = headers;
        return Ok(result);
    }
    // Only her yes to this very request counts: an answer can arrive before the computer's.
    if let Some(Some(carried)) = said.get() {
        host.delivered(carried).await;
    }
    host.check().await?;
    if asks {
        host.answered(status.as_u16(), None, b"");
    }
    let event_stream = headers
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| value.starts_with("text/event-stream"));
    let answer = request.map(|request| Answer::new(request, event_stream));
    let stream = stream::try_unfold(
        (
            response.bytes_stream(),
            host,
            Instant::now(),
            permit,
            answer,
        ),
        move |(mut upstream, host, mut checked, permit, mut answer)| async move {
            let bytes: Bytes = match upstream.next().await {
                Some(Ok(bytes)) => bytes,
                // A model's reply that breaks off is the engine's to ask for again, like a refusal; what the
                // broken one already carried out stays in its history, and what it cost is counted before the
                // engine learns of the break.
                ended => {
                    let broke = ended.is_some() && !answer.as_ref().is_some_and(Answer::over);
                    let refused = answer.as_ref().is_some_and(Answer::refused);
                    let lost = answer.and_then(|answer| answer.torn(broke));
                    // One that broke off, or ended without its closing event, is asked for again like a refusal.
                    if asks && !refused {
                        if !broke && lost.is_none() {
                            host.whole();
                        } else {
                            host.answered(502, None, b"");
                        }
                    }
                    if let Some(lost) = lost
                        && let Some(journal) = host.checkpoint.get()
                    {
                        journal.torn(&lost).await;
                    }
                    return match ended {
                        Some(Err(error)) if broke => Err(std::io::Error::other(error)),
                        _ => Ok(None),
                    };
                }
            };
            if let Some(answer) = &mut answer {
                answer.read(&bytes);
                // The engine may stop reading here, so the end of the stream may never be seen.
                if asks && answer.over() && !answer.refused() {
                    host.whole();
                }
            }
            if !host.is_active() || checked.elapsed() >= Duration::from_secs(1) {
                host.check()
                    .await
                    .map_err(|_| std::io::Error::other("Task capability ended"))?;
                checked = Instant::now();
            }
            Ok::<_, std::io::Error>(Some((bytes, (upstream, host, checked, permit, answer))))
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
            "interactions",
        ] {
            assert!(inference(path));
        }
        for path in [
            "files",
            "keys",
            "../keys",
            "models/a/b:generateContent",
            "model/name/config",
            "interactions/abc",
            "interactions/abc/cancel",
        ] {
            assert!(!inference(path));
        }
    }
}
