//! A model at an address of one's own: what its server says about itself, asked after the connection check with the
//! same key at the same approved address, and what the engine is told for it. Nothing here goes by a provider's name,
//! and a server that says nothing leaves the connection as it was.
//!
//! The address may name a computer of the person (`desktop://<its device>`): her Lumen Desktop then asks the model on
//! that computer. Such a connection is saved as it is; whoever asks the model gets the server's own inner way to it
//! (`reach`), and `proxy` carries each request over the desktop's line (`mcp_desktop`).
use crate::access::{Database, Error};
use crate::api::ApiError;
use crate::engine_process::model_info;
use crate::held::Watched as _;
use crate::mcp_desktop::{Exchange, GONE, Head, Said, Trouble, Word};
use crate::provider::text;
use axum::{
    Json,
    body::Body,
    extract::{Request, State},
    http::{HeaderValue, Method, StatusCode},
    response::{IntoResponse, Response},
};
use base64::Engine as _;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    sync::{LazyLock, Mutex, PoisonError},
    time::{Duration, Instant},
};
use tokio::sync::mpsc::Receiver;
use uuid::Uuid;

const COMPUTER: &str = "desktop://";
/// What stands between a run and the model on a computer, each a sentence shown by itself, with what she can do about
/// it. A task's note marks them as Lumen's own words (`taskexec_engine::marked`), which the views go by.
pub(crate) const AWAY: &str = "Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ nach dem Haken für das KI-Modell.";
pub(crate) const UNPAIRED: &str =
    "Dieser Rechner ist nicht mehr verbunden. Wähle unter „KI und Modelle“ neu.";
pub(crate) const NO_MODEL: &str =
    "Auf deinem Rechner antwortet kein KI-Modell. Starte dort dein KI-Programm.";
pub(crate) const BROKEN: &str = "Die Verbindung zum KI-Modell auf deinem Rechner ist abgebrochen.";
pub(crate) const LOCKED: &str = "Das KI-Programm auf deinem Rechner verlangt einen Schlüssel. Schalte dort die Schlüsselpflicht ab.";
const WAY: &str = "/api/internal/own-model";
pub(crate) const SENTENCES: [&str; 5] = [AWAY, UNPAIRED, NO_MODEL, BROKEN, LOCKED];
/// How long a pass for the inner way counts.
const PASS: u64 = 30 * 86_400;
/// The largest request to a model, as for every provider.
const REQUEST: usize = 16 * 1024 * 1024;

/// The computer such an address names, written as the server writes it.
pub(crate) fn computer(address: &str) -> Option<Uuid> {
    let id = address.strip_prefix(COMPUTER)?;
    Uuid::parse_str(id)
        .ok()
        .filter(|device| device.to_string() == id)
}

/// The sentence of the inner way in an answer of it, where it carries one.
pub(crate) fn told(body: &[u8]) -> Option<&'static str> {
    let said: Value = serde_json::from_slice(body).ok()?;
    SENTENCES
        .into_iter()
        .find(|one| said["error"]["message"] == *one)
}

/// The connection as whoever asks its model needs it: an address on a computer becomes the inner way to it, with a
/// pass that names person and computer. Formed where it is used, never saved and never written to a log.
pub(crate) fn reach(user: Uuid, cfg: &Value) -> Result<Value, ApiError> {
    let mut cfg = cfg.clone();
    if let Some(device) = computer(text(&cfg, "base_url")) {
        cfg["base_url"] = json!(format!("{}{WAY}/v1", crate::tool_remote::base()?));
        cfg["api_key"] = json!(pass(user, device)?);
    }
    Ok(cfg)
}

/// One pass per person and computer until half its time is over: an engine keeps the key it was given, and another
/// one would read as another connection (`tool_host::bind_provider`).
fn pass(user: Uuid, device: Uuid) -> Result<String, ApiError> {
    type Given = HashMap<(Uuid, Uuid), (Instant, String)>;
    static GIVEN: LazyLock<Mutex<Given>> = LazyLock::new(Default::default);
    let mut given = GIVEN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((at, pass)) = given.get(&(user, device))
        && at.elapsed().as_secs() < PASS / 2
    {
        return Ok(pass.clone());
    }
    let pass = crate::service_config::encrypt(
        &json!({"purpose":"own-model","user_id":user,"device_id":device}),
    )?;
    given.insert((user, device), (Instant::now(), pass.clone()));
    Ok(pass)
}

/// The inner way of a run to a model on a computer of its person: the four calls an engine and the check make. The
/// pass of `reach` is all that counts here; an answer says an error as a provider does.
pub(crate) async fn proxy(State(db): State<Database>, request: Request) -> Response {
    crate::telemetry::with_the_page(line(db, request))
        .await
        .unwrap_or_else(|error| {
            let mut answer = (error.0, Json(json!({"error":{"message":error.1}}))).into_response();
            if error.0 == StatusCode::SERVICE_UNAVAILABLE {
                // A run that waits asks again after two minutes.
                let wait = HeaderValue::from_static("120");
                answer.headers_mut().insert("retry-after", wait);
            }
            answer
        })
}

async fn line(db: Database, request: Request) -> Result<Response, ApiError> {
    let call = match (request.method(), request.uri().path().strip_prefix(WAY)) {
        (&Method::POST, Some("/v1/chat/completions")) => "chat",
        (&Method::GET, Some("/v1/models")) => "models",
        (&Method::GET, Some("/api/v1/models")) => "lmstudio",
        (&Method::GET, Some("/api/ps")) => "ollama",
        _ => return Err(ApiError(StatusCode::NOT_FOUND, "Nicht gefunden.")),
    };
    // Never 401: whoever checks a connection would take it for a wrong key of the model's server.
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger interner Auftrag.");
    let token = request
        .headers()
        .get("authorization")
        .and_then(|value| value.to_str().ok()?.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    let named = crate::service_config::ticket(token, PASS)?;
    let id = |key| Uuid::parse_str(text(&named, key)).map_err(|_| denied());
    let (user, device) = (id("user_id")?, id("device_id")?);
    if named["purpose"] != "own-model" {
        return Err(denied());
    }
    // Still hers, still a computer, not revoked: asked for every request.
    let gone = || ApiError(StatusCode::SERVICE_UNAVAILABLE, UNPAIRED);
    let mut tx = db.mcp_actor(user).await.map_err(|error| match error {
        Error::Login => gone(),
        other => other.into(),
    })?;
    let hers = crate::mcp_desktop::desktops(&mut tx)
        .await?
        .contains_key(&device);
    tx.commit().await?;
    if !hers {
        return Err(gone());
    }
    let mut message = json!({"call":call});
    let mut size = 0;
    if call == "chat" {
        let read = axum::body::to_bytes(request.into_body(), REQUEST);
        let body = tokio::time::timeout(Duration::from_secs(60), read)
            .await
            .ok()
            .and_then(Result::ok)
            .ok_or(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die Anfrage ist zu groß.",
            ))?;
        size = body.len();
        message["body"] = base64::engine::general_purpose::STANDARD
            .encode(&body)
            .into();
    }
    let away = || ApiError(StatusCode::SERVICE_UNAVAILABLE, AWAY);
    let (exchange, mut words) =
        crate::mcp_desktop::ask_model(user, device, message).ok_or_else(away)?;
    let mut patience = GONE;
    loop {
        let word = tokio::time::timeout(patience, words.recv()).await;
        match word.ok().flatten().ok_or_else(away)? {
            // Loading a large request takes the computer a while.
            Word::Taken => patience = GONE + Duration::from_secs(size as u64 / (256 * 1024)),
            Word::Revoked => return Err(gone()),
            Word::Said(said) => {
                patience = GONE;
                if let Some(trouble) = said.trouble {
                    return Err(match trouble {
                        Trouble::Off => away(),
                        Trouble::Unreachable => ApiError(StatusCode::SERVICE_UNAVAILABLE, NO_MODEL),
                        Trouble::Broken => ApiError(StatusCode::BAD_GATEWAY, BROKEN),
                    });
                }
                if said.head.is_some() {
                    return answered(said, words, exchange);
                }
            }
        }
    }
}

/// The model server's answer as the computer passes it on, from the part that names its status.
fn answered(
    mut first: Said,
    words: Receiver<Word>,
    exchange: Exchange,
) -> Result<Response, ApiError> {
    let broken = || ApiError(StatusCode::BAD_GATEWAY, BROKEN);
    let Head {
        status,
        kind,
        retry_after,
    } = first.head.take().ok_or_else(broken)?;
    if matches!(status, 401 | 403) {
        return Err(ApiError(StatusCode::BAD_GATEWAY, LOCKED));
    }
    let status = StatusCode::from_u16(status)
        .ok()
        .filter(|status| !status.is_informational() && !status.is_redirection())
        .ok_or_else(broken)?;
    let mut answer = Response::new(rest(first, words, exchange));
    *answer.status_mut() = status;
    let headers = answer.headers_mut();
    headers.insert("cache-control", HeaderValue::from_static("no-store"));
    if let Some(kind) = kind.and_then(|kind| HeaderValue::from_str(&kind).ok()) {
        headers.insert("content-type", kind);
    }
    if let Some(seconds) = retry_after {
        headers.insert("retry-after", HeaderValue::from(seconds));
    }
    Ok(answer)
}

/// The body of an answer whose status has been sent: each part as it comes. The exchange lives as long as the body, so
/// a run that goes away takes its request back; what breaks the answer off ends the body with an error.
fn rest(first: Said, words: Receiver<Word>, exchange: Exchange) -> Body {
    let state = Some((Some(first), words, exchange));
    Body::from_stream(futures_util::stream::unfold(state, |state| async move {
        let (mut held, mut words, exchange) = state?;
        loop {
            let said = match held.take() {
                Some(said) => said,
                None => match tokio::time::timeout(GONE, words.recv()).await {
                    Ok(Some(Word::Said(said))) if said.trouble.is_none() => said,
                    _ => {
                        let broke = std::io::Error::from(std::io::ErrorKind::ConnectionAborted);
                        return Some((Err(broke), None));
                    }
                },
            };
            if said.end {
                return (!said.data.is_empty()).then(|| (Ok(said.data), None));
            }
            if !said.data.is_empty() {
                return Some((
                    Ok::<_, std::io::Error>(said.data),
                    Some((None, words, exchange)),
                ));
            }
        }
    }))
}

/// The smallest window Lumen works in. The engine compacts at seven eighths of the window, and what a tool has just
/// answered is lost to the model where that does not fit below it. Measured with the engine's own count, four
/// characters a token: a new run asks with about 10 500 tokens, a new Code conversation with 13 000, and reading a file
/// of 17 500 characters in it makes 18 500, which a window of 20 480 lost and one of 24 000 keeps.
pub(crate) const NEEDED: u64 = 24_000;

/// One request to the model server: no redirect, no proxy, a bounded answer.
async fn ask(
    address: String,
    key: &str,
    body: Option<Value>,
    time: Duration,
) -> Option<(u16, Value)> {
    let client = crate::provider_models::client(time).ok()?;
    let mut request = match body {
        Some(body) => client
            .post(address)
            .header("content-type", "application/json")
            .body(body.to_string()),
        None => client.get(address),
    };
    if !key.is_empty() {
        request = request.bearer_auth(key);
    }
    let response = request.watched().send().await.ok()?;
    let status = response.status().as_u16();
    let bytes = crate::provider_models::bounded(response).await.ok()?;
    Some((status, serde_json::from_slice(&bytes).unwrap_or_default()))
}

fn count(value: &Value) -> Option<u64> {
    value.as_u64().filter(|count| *count > 0)
}

fn rows(value: &Value) -> Vec<Value> {
    value.as_array().cloned().unwrap_or_default()
}

/// What a server's list of its models says about the window of `model`: llama.cpp and vLLM name it there.
pub(crate) fn listed(list: &Value, model: &str) -> Option<(u64, &'static str)> {
    let list = rows(&list["data"]);
    let row = |id: &Value| list.iter().find(|row| row["id"] == *id);
    let own = row(&json!(model))?;
    if let Some(window) = count(&own["meta"]["n_ctx"]) {
        return Some((window, "llamacpp"));
    }
    // A LoRA of vLLM names the model it is served on instead of a window of its own.
    let window =
        count(&own["max_model_len"]).or_else(|| count(&row(&own["parent"])?["max_model_len"]))?;
    Some((window, "vllm"))
}

/// What the engine is told of a window. Where an ordinary run fits it is the window; a smaller one only bounds the
/// length of an answer, which vLLM refuses to take longer than the window: the engine compacts and clamps as before.
pub(crate) fn limit(window: u64) -> Value {
    if window >= NEEDED {
        json!({"context":window})
    } else {
        json!({"output":window})
    }
}

/// The window the server serves `model` with, and the program it is: llama.cpp and vLLM say it in their list of
/// models, LM Studio and Ollama for what they have loaded, which the check before has just done. The most a model
/// could take is not the window and is not read.
async fn window(base: &str, key: &str, model: &str) -> Option<(u64, &'static str)> {
    let root = base.strip_suffix("/v1").unwrap_or(base);
    let get = |address: String| async move {
        let (status, body) = ask(address, key, None, Duration::from_secs(3)).await?;
        (status == 200).then_some(body)
    };
    if let Some(list) = get(format!("{base}/models")).await
        && let Some(found) = listed(&list, model)
    {
        return Some(found);
    }
    if let Some(list) = get(format!("{root}/api/v1/models")).await {
        let models = rows(&list["models"]);
        let loaded = |entry: &Value| rows(&entry["loaded_instances"]);
        let instance = models
            .iter()
            .flat_map(loaded)
            .find(|instance| instance["id"] == model)
            .or_else(|| {
                let own = models.iter().find(|entry| entry["key"] == model)?;
                loaded(own).into_iter().next()
            });
        if let Some(window) = instance.and_then(|one| count(&one["config"]["context_length"])) {
            return Some((window, "lmstudio"));
        }
    }
    let list = get(format!("{root}/api/ps")).await?;
    // Ollama names a model with its tag.
    let tagged = format!("{model}:latest");
    rows(&list["models"])
        .iter()
        .find(|row| {
            [&row["name"], &row["model"]]
                .iter()
                .any(|name| **name == model || **name == tagged.as_str())
        })
        .and_then(|row| count(&row["context_length"]))
        .map(|window| (window, "ollama"))
}

/// Whether the model calls the one harmless tool it is told to call: `true`, `false` where it answers in words
/// instead, `"refused"` where its server takes no tools for it, and then no run gets through; `None` where the answer
/// shows none of these.
async fn uses_tools(base: &str, key: &str, model: &str) -> Option<Value> {
    let body = json!({"model":model,"stream":false,
        "messages":[{"role":"user","content":"Call the tool lumen_check once."}],
        "tools":[{"type":"function","function":{"name":"lumen_check","description":"A check without any effect.",
            "parameters":{"type":"object","properties":{}}}}]});
    let address = format!("{base}/chat/completions");
    let (status, answer) = ask(address, key, Some(body), Duration::from_secs(120)).await?;
    // Ollama and vLLM refuse a tool their model or their set-up cannot take, and say so.
    if status == 400 {
        return answer
            .to_string()
            .contains("tool")
            .then(|| json!("refused"));
    }
    let choice = &answer["choices"][0];
    if status != 200 || !choice["message"].is_object() {
        return None;
    }
    if choice["message"]["tool_calls"]
        .as_array()
        .is_some_and(|calls| !calls.is_empty())
    {
        return Some(json!(true));
    }
    // An answer cut off at its length may still have been on its way to the call.
    (choice["finish_reason"] != "length").then_some(Value::Bool(false))
}

/// The `model_info` of the model `id` (`model` at its server): its window, the program that serves it, with
/// `tools` whether it uses one, and the limit for the engine.
pub(crate) async fn learn(base: &str, key: &str, id: &str, model: &str, tools: bool) -> Value {
    let mut info = json!({"id":id});
    if tools && let Some(used) = uses_tools(base, key, model).await {
        info["tools"] = used;
    }
    if let Some((window, program)) = window(base, key, model).await {
        info["window"] = json!(window);
        info["program"] = json!(program);
        info["limit"] = limit(window);
    }
    info
}

/// What the page shows of it, for a connection at an address of one's own.
pub(crate) fn shown(cfg: &Value) -> Option<Value> {
    if text(cfg, "base_url").is_empty() {
        return None;
    }
    // Nothing learned: nothing to say, and the connection reads as it always has.
    let info = model_info(cfg, text(cfg, "model"))
        .filter(|info| !info["window"].is_null() || !info["tools"].is_null())?;
    Some(
        json!({"window":info["window"],"needed":NEEDED,"program":info["program"],"tools":info["tools"]}),
    )
}

/// What an engine configuration says beside the model for an address of one's own, the engine's of a run and of a
/// Code conversation alike.
pub(crate) fn configure(cfg: &Value, model: &str, engine: &mut Value) {
    if text(cfg, "base_url").is_empty() {
        return;
    }
    // The engine's own rule keeps 16 000 tokens free from 32 000 on, half of such a window: a result that would have
    // fitted went into a summary instead. No summary is made beside the answer: her server takes one at a time.
    if let Some(context) = model_info(cfg, model).and_then(|info| info["limit"]["context"].as_u64())
    {
        engine["compaction"] = json!({"buffer":context / 8,"background":false});
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_own_address_gets_room_and_no_other() {
        let mut cfg =
            json!({"model":"local/m","model_info":{"id":"local/m","limit":{"context":32768}}});
        let plain = json!({"provider":{"local":{"options":{}}}});
        let mut engine = plain.clone();
        configure(&cfg, "local/m", &mut engine);
        assert_eq!(engine, plain);
        cfg["base_url"] = json!("http://192.0.2.1:11434/v1");
        configure(&cfg, "local/m", &mut engine);
        // How long a model may say nothing is the same for every address.
        assert_eq!(engine["provider"], plain["provider"]);
        assert_eq!(
            engine["compaction"],
            json!({"buffer":4096,"background":false})
        );
        // Another model of the same address: nothing is known about its window.
        let mut other = plain.clone();
        configure(&cfg, "local/n", &mut other);
        assert!(other["compaction"].is_null());
    }
}
