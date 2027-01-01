//! Live talking: her voice provider, a connection `live` beside the conversation's own; what she allows it; and
//! the one request that opens its session for her browser. The voice only hears and speaks: neither a tool of Lumen
//! nor one of the provider's goes into the session. What needs more than what was said it hands back to the page
//! (client delegation), which sends her words as an ordinary task.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    held::Watched,
    outflow, provider,
    provider_models::{bounded, client},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

const NOT_SET_UP: &str =
    "Live reden ist noch nicht eingerichtet. Richte es unter Einstellungen → KI und Modelle ein.";
const NO_CONSENT: &str = "Erlaube zuerst unter Einstellungen → KI und Modelle, dass Ton und Antworten an den Anbieter der Stimme gehen.";
const MOVED: &str = "Der Anbieter der Stimme wurde inzwischen geändert. Bitte neu laden.";
const UNSUPPORTED: &str = "Live reden geht bisher nur mit OpenAI oder mit einer eigenen Adresse, die wie OpenAI antwortet.";
const NO_KEY: &str = "Bitte einen API-Schlüssel für Live reden eintragen.";
const SHARED: &str = "Live reden geht nur in deinen eigenen Gesprächen, die niemand sonst liest.";
const NO_ANSWER: &str =
    "Der Anbieter der Stimme antwortet nicht. Bitte versuche es gleich noch einmal.";
const NOT_OPENED: &str = "Der Anbieter hat die Sprachverbindung nicht geöffnet. Prüfe Modell und Zugang unter Einstellungen → KI und Modelle oder versuche es später erneut.";

/// For the voice model. No content and no tool: what Lumen can do is Lumen's to decide in the run.
const INSTRUCTIONS: &str = "You are the voice of Lumen, the person's assistant. You only listen and speak. You cannot look anything up, remember anything or do anything yourself; Lumen does all of that.

# Delegation policy
Lumen can, within the person's rights, answer what needs knowledge, search the web, read and work with their mail, calendar, contacts, files, notes, photos and tasks, use their connected services and carry out longer work.
- Delegate every request that needs more than what has been said in this conversation, and every correction or addition to work that is running. Delegate before you give any answer that depends on Lumen.
- Do not delegate greetings, thanks, or words you did not understand; ask to hear those again.
- Do not ask about the content of a request yourself; Lumen asks if it needs to.
- Never say something is done, sent or found before Lumen says so.

# Speaking
Speak the person's language and keep it short. Read Lumen's results faithfully: names, numbers, dates and times as given. When Lumen waits for the person's permission, say that the question is on the screen; a spoken yes does not grant it.";

/// The provider takes 128 messages and 8,192 tokens of history.
// a token is at least one byte, so a bound in bytes holds but carries fewer turns than would fit.
const ITEMS: usize = 128;
const BYTES: usize = 8000;

fn conflict(sentence: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, sentence)
}
fn refused(sentence: &'static str) -> ApiError {
    ApiError(StatusCode::BAD_GATEWAY, sentence)
}

/// What her page is told of the connection: never the key.
pub(crate) async fn shown(tx: &mut RequestTransaction, cfg: &Value) -> Result<Value, ApiError> {
    let mut shown = provider::public_image(tx, &cfg["live"]).await?;
    shown["consent"] = json!(cfg["live"]["consent"] == true);
    Ok(shown)
}

/// `PUT /api/provider/live`: provider, model, own key or the conversation's (`use_main`); no model turns it off.
pub async fn save(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, mut value, slot) =
        crate::notes::input(&db, request, 32 * 1024, Some(Scope::Profile), "tasks").await?;
    drop(slot);
    let use_main = crate::drive_edit::boolean(&value, "use_main", Some(false))?;
    let off = value["model"]
        .as_str()
        .ok_or_else(invalid)?
        .trim()
        .is_empty();
    let mut tx = provider::browser(&db, &headers, &Method::PUT).await?;
    let (exists, mut cfg) = provider::config(&mut tx, true).await?;
    if off {
        if let Some(all) = cfg.as_object_mut() {
            all.remove("live");
        }
    } else {
        if use_main {
            for key in ["provider", "api_key", "base_url"] {
                value[key] = json!(provider::text(&cfg, key));
            }
        }
        let previous = cfg["live"].clone();
        let body = serde_json::from_value(value).map_err(|_| invalid())?;
        let mut live = provider::prepare(&mut tx, body, &previous).await?;
        let address = provider::text(&live, "base_url");
        if address.starts_with("desktop://")
            || address.is_empty() && provider::text(&live, "provider") != "openai"
        {
            return Err(ApiError(StatusCode::BAD_REQUEST, UNSUPPORTED));
        }
        if address.is_empty() && provider::text(&live, "api_key").is_empty() {
            return Err(ApiError(StatusCode::BAD_REQUEST, NO_KEY));
        }
        // Her yes names the recipient: it holds while provider and address stay.
        if previous["consent"] == true
            && ["provider", "base_url"]
                .iter()
                .all(|key| previous[*key] == live[*key])
        {
            live["consent"] = json!(true);
        }
        cfg["live"] = live;
    }
    provider::store(&mut tx, &cfg, exists).await?;
    let shown = shown(&mut tx, &cfg).await?;
    tx.commit().await?;
    Ok(Json(shown))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Consent {
    agree: bool,
    #[serde(default)]
    provider: String,
    #[serde(default)]
    base_url: String,
}

/// `PUT /api/live/consent`: she allows the recipient the page showed her, or takes that back.
pub async fn consent(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 4 * 1024, Some(Scope::Profile), "tasks").await?;
    drop(slot);
    let body: Consent = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = provider::browser(&db, &headers, &Method::PUT).await?;
    let (exists, mut cfg) = provider::config(&mut tx, true).await?;
    let live = &cfg["live"];
    if provider::text(live, "model").is_empty() {
        return Err(conflict(NOT_SET_UP));
    }
    if body.agree
        && (body.provider != provider::text(live, "provider")
            || body.base_url != provider::text(live, "base_url"))
    {
        return Err(conflict(MOVED));
    }
    cfg["live"]["consent"] = json!(body.agree);
    provider::store(&mut tx, &cfg, exists).await?;
    let shown = shown(&mut tx, &cfg).await?;
    tx.commit().await?;
    Ok(Json(shown))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Offer {
    sdp: String,
    #[serde(default)]
    parent_id: Option<Uuid>,
}

/// `POST /api/live`: the browser's SDP offer for the provider's answer. The sound then goes between the two.
pub async fn open(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(connect(db, request)).await
}

async fn connect(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 64 * 1024, Some(Scope::Profile), "tasks").await?;
    drop(slot);
    let offer: Offer = serde_json::from_value(value).map_err(|_| invalid())?;
    if offer.sdp.is_empty() {
        return Err(invalid());
    }
    let mut tx = provider::browser(&db, &headers, &Method::POST).await?;
    let user = tx.session.id;
    let (_, cfg) = provider::config(&mut tx, false).await?;
    let live = &cfg["live"];
    let name = provider::text(live, "provider");
    let model = provider::text(live, "model");
    let address = provider::text(live, "base_url");
    if model.is_empty() {
        return Err(conflict(NOT_SET_UP));
    }
    if live["consent"] != true {
        return Err(conflict(NO_CONSENT));
    }
    // An address the administration withdrew since takes no sound.
    if !address.is_empty() && !provider::address_allowed(&mut tx, address).await? {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            provider::refusal(address),
        ));
    }
    let input = match offer.parent_id {
        Some(turn) => said_before(&db, &mut tx, turn).await?,
        None => vec![],
    };
    tx.commit().await?;

    let model = model.strip_prefix(&format!("{name}/")).unwrap_or(model);
    let (_, upstream) = crate::taskexec_engine::endpoint(user, live, name, model)
        .map_err(|_| refused(NOT_OPENED))?;
    // The provider's idle pause, as long as it takes one: without it the session stays active, and billed so.
    let mut session = json!({"model":model,"instructions":INSTRUCTIONS,"delegation":{"type":"client"},
        "store":false,"wake_policy":{"type":"speech"},"idle_timeout_s":60});
    if !input.is_empty() {
        session["input"] = json!(input);
    }
    let body = json!({"session":session,"transport":{"type":"webrtc","sdp":offer.sdp}});
    let mut request = client(Duration::from_secs(30))?
        .post(format!(
            "{}/live/sessions",
            upstream.base_url.trim_end_matches('/')
        ))
        .header(reqwest::header::CONTENT_TYPE, "application/json")
        .body(serde_json::to_vec(&body).map_err(|_| invalid())?);
    if !upstream.api_key.is_empty() {
        request = request.bearer_auth(&upstream.api_key);
    }
    // Asked once: a second session would be billed as well.
    let response = request
        .watched()
        .send()
        .await
        .map_err(|_| refused(NO_ANSWER))?;
    let status = response.status();
    let bytes = bounded(response).await.map_err(|_| refused(NO_ANSWER))?;
    let reply: Value = serde_json::from_slice(&bytes).unwrap_or_default();
    if !status.is_success() {
        crate::worker::log("live_refused", status.as_str());
        return Err(refused(sentence(status.as_u16(), &reply["error"])));
    }
    match reply["transport"]["sdp"].as_str() {
        Some(sdp) if !sdp.is_empty() => Ok(Json(json!({"sdp":sdp}))),
        _ => Err(refused(NOT_OPENED)),
    }
}

/// Lumen's one sentence for a refusal of the provider; none of its words are passed on.
fn sentence(status: u16, error: &Value) -> &'static str {
    let code = provider::text(error, "code");
    let spent = provider::text(error, "type") == "insufficient_quota"
        || code == "insufficient_quota"
        || code == "credit_balance_exhausted"
        || code.ends_with("spend_limit_exceeded")
        || code.ends_with("usage_limit_exceeded");
    let known = match status {
        401 => Some("auth"),
        402 => Some("quota"),
        429 if spent => Some("quota"),
        429 => Some("busy"),
        404 => Some("model"),
        _ if matches!(code, "model_not_found" | "invalid_model") => Some("model"),
        _ => None,
    };
    crate::taskexec_engine::provider_message(known).unwrap_or(NOT_OPENED)
}

/// The last turns of the conversation she names, so the voice knows what is talked about: her words as `user`,
/// Lumen's answers as `assistant`, never as instructions. Only a conversation of her own that nobody else reads.
async fn said_before(
    db: &Database,
    tx: &mut RequestTransaction,
    turn: Uuid,
) -> Result<Vec<Value>, ApiError> {
    // What she may open at all: the read fence of every task.
    crate::task_api::result(tx, turn, db.origin(), crate::task_read::Columns::Id).await?;
    let SqlJson(task): SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(turn)
            .fetch_one(tx.connection())
            .await?;
    let user = json!(tx.session.id);
    if task["kind"] != "assistant" {
        return Err(invalid());
    }
    if task["actor_id"] != user
        || task["data_owner"]["user_id"] != user
        || !task["data_owner"]["project_id"].is_null()
    {
        return Err(ApiError(StatusCode::FORBIDDEN, SHARED));
    }
    // A conversation that does not go on, since something it had read was deleted or taken from Lumen: nothing of it
    // goes to the voice, and no session is paid for whose first request would be refused.
    if !crate::proposal_sources::carries_on(db, tx, turn).await? {
        return Err(conflict(crate::taskexec::SOURCE_GONE));
    }
    // The turns the next run of this conversation would be given.
    let mut turns = crate::taskexec_context::history(tx, turn).await?;
    let selected = crate::conversation_context::load(tx, &task).await?;
    turns.retain(|row| selected.rows.iter().any(|one| one["id"] == row["id"]));
    let ids: Vec<Uuid> = turns
        .iter()
        .filter_map(|row| row["id"].as_str()?.parse().ok())
        .collect();
    for id in &ids {
        if crate::project_chat::shared(tx, *id).await? {
            return Err(ApiError(StatusCode::FORBIDDEN, SHARED));
        }
    }
    // What a connected service keeps closed stays closed. A finished turn may ask no service anything
    // (`mcp_tasks::authority`), so what came out of one stays out of the voice's history, connected or not.
    let shut = crate::proposal_sources::closed(db, tx, &task, &ids).await?;
    let mut said = Vec::new();
    for row in &turns {
        if row["asked"] != false && !outflow::put_together(row) {
            said.push(("user", &row["prompt"]));
        }
        for added in row["said"].as_array().into_iter().flatten() {
            if added["read"] == true && !outflow::handed(&added["text"]) {
                said.push(("user", &added["text"]));
            }
        }
        if !shut.iter().any(|id| row["id"] == json!(id)) {
            said.push(("assistant", &row["result"]));
        }
    }
    Ok(newest(&said))
}

/// The provider's history messages from the newest back, as far as its bounds allow, in the order they were said.
fn newest(said: &[(&str, &Value)]) -> Vec<Value> {
    let mut left = BYTES;
    let mut items = Vec::new();
    for (role, text) in said.iter().rev() {
        let text = text.as_str().unwrap_or_default().trim();
        if text.is_empty() {
            continue;
        }
        // One long answer must not crowd out the others.
        let text = cut(text, BYTES / 4);
        // A few tokens go with every message besides its words.
        let cost = text.len() + 8;
        if cost > left || items.len() == ITEMS {
            break;
        }
        left -= cost;
        let kind = if *role == "user" {
            "input_text"
        } else {
            "output_text"
        };
        items.push(json!({"type":"message","role":role,"content":[{"type":kind,"text":text}]}));
    }
    items.reverse();
    items
}

fn cut(text: &str, bytes: usize) -> String {
    if text.len() <= bytes {
        return text.to_owned();
    }
    let mut end = bytes - '…'.len_utf8();
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}…", &text[..end])
}
