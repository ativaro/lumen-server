//! Bounded model discovery and connection checks, without holding a database connection upstream.
use crate::held::Watched as _;
use crate::{
    access::Database,
    api::ApiError,
    engine_process::{Engine, FAILED, engine_has, known_models, model_api, model_info},
    provider,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    sync::{LazyLock, Mutex},
    time::Duration,
};
use uuid::Uuid;

static USERS: LazyLock<Mutex<HashSet<Uuid>>> = LazyLock::new(|| Mutex::new(HashSet::new()));
const NOT_TALKING: &str = "Dieses Modell antwortet nicht im Gespräch. Wähle in der Liste ein anderes. Deine bisherige Verbindung bleibt erhalten.";
const REFUSED: &str = "Der Anbieter hat die Testanfrage abgelehnt. Prüfe Schlüssel, Modellzugriff und Kontingent. Deine bisherige Verbindung bleibt erhalten.";
const PROBE_TIMEOUT: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Das Modell antwortet nicht rechtzeitig. Versuche es erneut oder wähle ein anderes Modell.",
);
// What stands in the way at an address of one's own, with the next step.
const NOBODY: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Unter dieser Adresse antwortet niemand. Läuft das Programm, ist es im Netz erreichbar und stimmt der Port?",
);
const KEY: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Modell-Server verlangt einen gültigen Schlüssel.",
);
const NO_SERVER: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Unter dieser Adresse antwortet kein Modell-Server. Prüfe die Adresse; meist endet sie auf /v1.",
);
struct Active(Uuid);
impl Active {
    fn new(id: Uuid) -> Result<Self, ApiError> {
        if !USERS.lock().map_err(|_| FAILED)?.insert(id) {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Eine Verbindung wird gerade geprüft. Bitte versuche es gleich noch einmal.",
            ));
        }
        Ok(Self(id))
    }
}
impl Drop for Active {
    fn drop(&mut self) {
        if let Ok(mut active) = USERS.lock() {
            active.remove(&self.0);
        }
    }
}

struct Probe {
    db: Database,
    headers: HeaderMap,
    user: Uuid,
    previous: Value,
    cfg: Value,
    access: Access,
    _active: Active,
}
#[derive(Clone, Copy)]
enum Access {
    Settings,
    /// A paired bridge (`true`: the person's own key of the desktop may stand for the device token, for the
    /// check of the model of a task that its route already admitted with that key).
    Paired(bool),
    Mcp(crate::access::McpIdentity),
    Task,
    // audio: the Audio Studio app session may check only its own media task model.
    Audio,
    // audio: the Audio Studio processing summary reads the catalogue under the media reader.
    Media,
    /// The reader of one Code project (`true`: its paired bridge).
    Code(bool, uuid::Uuid),
}
async fn access(
    db: &Database,
    headers: &HeaderMap,
    scope: Access,
    method: &Method,
) -> Result<crate::access::RequestTransaction, ApiError> {
    match scope {
        Access::Mcp(caller) => Ok(caller.begin(db, Some("tasks")).await?),
        Access::Settings => provider::browser(db, headers, method).await,
        Access::Paired(false) => Ok(db.begin_device(headers, "tasks").await?),
        Access::Paired(true) => Ok(db.begin_seat(headers, "tasks").await?),
        Access::Task => crate::task_create::admission(db, headers).await,
        Access::Audio => crate::task_create::audio_admission(db, headers).await,
        Access::Media => crate::audio_media::processing_access(db, headers).await,
        Access::Code(bridge, entry) => {
            crate::code_runtime::model_reader(db, headers, bridge, entry).await
        }
    }
}
struct Models {
    rows: Vec<Value>,
    /// What her provider said about the models only it names, by their id (`model_info`).
    info: HashMap<String, Value>,
}

/// The most a provider's list of its models may weigh; OpenRouter's weighed 1 MB on 25.12.2026.
const LISTING: usize = 4 * 1024 * 1024;

/// What the provider of a connection says about its models, asked with the person's key: the one request for an
/// address of one's own and for a built-in one. The SDK package says how the key goes with it.
async fn listing(user: Uuid, cfg: &Value, time: Duration) -> Result<Value, ApiError> {
    let (package, target) =
        crate::taskexec_engine::endpoint(user, cfg, provider::text(cfg, "provider"), "")
            .map_err(|_| FAILED)?;
    let computer = crate::own_model::computer(provider::text(cfg, "base_url")).is_some();
    let client = client(time)?;
    // Both name only a first page unless asked for more.
    let page = match package.as_str() {
        "@ai-sdk/anthropic" => "?limit=1000",
        "@ai-sdk/google" => "?pageSize=1000",
        _ => "",
    };
    let mut request = client.get(format!("{}/models{page}", target.base_url));
    if package == "@ai-sdk/anthropic" {
        request = request.header("anthropic-version", "2023-06-01");
    }
    if !target.api_key.is_empty() {
        request = match package.as_str() {
            "@ai-sdk/anthropic" => request.header("x-api-key", &target.api_key),
            "@ai-sdk/google" => request.header("x-goog-api-key", &target.api_key),
            _ => request.bearer_auth(&target.api_key),
        };
    }
    // At an address of one's own the reason is hers to mend.
    let own = !provider::text(cfg, "base_url").is_empty();
    let why = |reason: ApiError| if own { reason } else { FAILED };
    let response = request.watched().send().await.map_err(|error| {
        why(if error.is_connect() {
            NOBODY
        } else if computer && error.is_timeout() {
            // Her computer was asked and has not answered within the time of this question.
            ApiError(StatusCode::BAD_GATEWAY, crate::own_model::AWAY)
        } else if error.is_timeout() {
            PROBE_TIMEOUT
        } else {
            NO_SERVER
        })
    })?;
    // A gateway may keep its list to itself and still answer: only nobody ends the check before it starts
    // (`preflight`).
    match response.status() {
        status if status.is_success() => {}
        StatusCode::UNAUTHORIZED => return Err(why(KEY)),
        // The inner way says what stands between her computer and its model.
        _ if computer => {
            let said = crate::own_model::told(&bounded(response).await?);
            let status = StatusCode::BAD_GATEWAY;
            return Err(said.map_or(NO_SERVER, |said| ApiError(status, said)));
        }
        status if status.is_server_error() || status == StatusCode::TOO_MANY_REQUESTS => {
            return Err(why(PROBE_TIMEOUT));
        }
        _ => return Err(why(NO_SERVER)),
    }
    serde_json::from_slice(&bounded(response).await?).map_err(|_| why(NO_SERVER))
}

/// The client of every request to a model server outside the engine: the key goes to this address and no other.
pub(crate) fn client(time: Duration) -> Result<reqwest::Client, ApiError> {
    reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy()
        .connect_timeout(Duration::from_secs(5))
        .timeout(time)
        .build()
        .map_err(|_| FAILED)
}

/// The body of an answer, up to `LISTING`.
pub(crate) async fn bounded(mut response: reqwest::Response) -> Result<Vec<u8>, ApiError> {
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| FAILED)? {
        if bytes.len() + chunk.len() > LISTING {
            return Err(FAILED);
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}

/// Whether a row of such a list is a model one can talk to, where the list says what a model is or gives out.
fn converses(row: &Value) -> bool {
    let text_only = |out: &Value| {
        out.as_array()
            .is_none_or(|all| all.iter().all(|one| one == "text"))
    };
    matches!(row["type"].as_str(), None | Some("chat" | "model"))
        && text_only(&row["architecture"]["output_modalities"])
        && text_only(&row["modalities"]["output"])
        && row["supportedGenerationMethods"]
            .as_array()
            .is_none_or(|all| all.iter().any(|one| one == "generateContent"))
}

/// The day a row of such a list came out. Beside a `release_date`, `created` is only the time of the request.
fn released(row: &Value) -> Option<String> {
    let date = match row["release_date"]
        .as_str()
        .or_else(|| row["created_at"].as_str())
    {
        Some(date) => date.to_owned(),
        None => jiff::Timestamp::from_second(row["created"].as_i64()?)
            .ok()?
            .to_string(),
    };
    Some(date.get(..10)?.to_owned())
}

/// The SDK package and address a model of a provider is reached by without further word of it.
fn usual(provider: &str, model: &str) -> Option<(String, String)> {
    let (package, address) = model_api(provider, model)?;
    let address = match address.as_str() {
        "" => crate::taskexec_engine::sdk_address(&package)?.to_owned(),
        _ => address,
    };
    Some((package, address))
}

/// The models of a provider's answer that Lumen's lists do not name, that came out after their newest and that one can
/// talk to, newest first: for each the row of the page and what goes with the connection when it is chosen.
fn newer_models(
    answer: &Value,
    provider: &str,
    known: &HashSet<String>,
    newest: &str,
) -> Vec<(Value, Value)> {
    let rows = answer["data"]
        .as_array()
        .or_else(|| answer["models"].as_array());
    let count = |values: [&Value; 4]| {
        values
            .iter()
            .find_map(|value| value.as_u64().filter(|count| *count > 0))
    };
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for row in rows.into_iter().flatten() {
        let Some(id) = row["id"]
            .as_str()
            .or_else(|| row["name"].as_str()?.strip_prefix("models/"))
        else {
            continue;
        };
        // A batch copy (`…:batch`) answers later, not in a conversation.
        if id.is_empty()
            || id.chars().count() >= 180
            || id.ends_with(":batch")
            || known.contains(id)
            || !converses(row)
            || !seen.insert(id)
        {
            continue;
        }
        let date = released(row);
        let new = match &date {
            Some(date) => date.as_str() > newest,
            // Google names no date.
            None => row["supportedGenerationMethods"].is_array(),
        };
        if !new {
            continue;
        }
        let name = ["display_name", "displayName", "name"]
            .iter()
            .find_map(|key| row[*key].as_str())
            .filter(|name| {
                !name.is_empty() && !name.starts_with("models/") && name.chars().count() < 180
            })
            .unwrap_or(id);
        let full = format!("{provider}/{id}");
        let mut info = json!({"id":full,"name":name});
        let context = count([
            &row["limit"]["context"],
            &row["context_length"],
            &row["max_input_tokens"],
            &row["inputTokenLimit"],
        ]);
        let output = count([
            &row["limit"]["output"],
            &row["top_provider"]["max_completion_tokens"],
            &row["max_tokens"],
            &row["outputTokenLimit"],
        ]);
        if let (Some(context), Some(output)) = (context, output) {
            info["limit"] = json!({"context":context,"output":output});
        }
        // OpenCode Zen names for each model the way it is reached by.
        if row["api"].is_object() {
            let way = &row["api"][row["recommended_api"].as_str().unwrap_or("")];
            let (Some(package), Some(address), Some(usual)) = (
                way["sdk"]["aisdk"].as_str(),
                way["base_url"].as_str(),
                usual(provider, id),
            ) else {
                continue;
            };
            let address = address.trim_end_matches('/');
            if (package, address) != (usual.0.as_str(), usual.1.as_str()) {
                // Her key goes where her provider is already reached and nowhere else.
                if provider::origin_of(address) != provider::origin_of(&usual.1)
                    || package != "@ai-sdk/openai-compatible"
                        && crate::taskexec_engine::sdk_address(package).is_none()
                {
                    continue;
                }
                info["npm"] = json!(package);
                info["api"] = json!(address);
            }
        }
        let shown = json!({"id":full,"name":name,"provider":provider,"free":false,"new":true});
        out.push((date, shown, info));
    }
    out.sort_by(|a, b| b.0.cmp(&a.0));
    out.into_iter().map(|(_, row, info)| (row, info)).collect()
}
impl Probe {
    async fn new(
        db: Database,
        headers: HeaderMap,
        candidate: Option<provider::Configuration>,
        scope: Access,
    ) -> Result<Self, ApiError> {
        Self::prepared(db, headers, candidate, scope, None).await
    }
    async fn prepared(
        db: Database,
        headers: HeaderMap,
        mut candidate: Option<provider::Configuration>,
        scope: Access,
        // A connection beside the conversation's own (`vision`, `fallback`); `true`: with the access of that one.
        beside: Option<(&'static str, bool)>,
    ) -> Result<Self, ApiError> {
        let mut tx = access(
            &db,
            &headers,
            scope,
            &if candidate.is_some() {
                Method::POST
            } else {
                Method::GET
            },
        )
        .await?;
        let user = tx.session.id;
        let (_, previous) = provider::config(&mut tx, false).await?;
        if let Some((_, true)) = beside
            && let Some(body) = candidate.as_mut()
        {
            body.provider = provider::text(&previous, "provider").to_owned();
            if body.provider.is_empty() {
                body.provider = "opencode".into();
            }
            body.api_key = provider::text(&previous, "api_key").to_owned();
            body.base_url = provider::text(&previous, "base_url").to_owned();
        }
        let base = match beside {
            Some(("vision", false)) => provider::image_config(&previous),
            Some((part, false)) => previous.get(part).cloned().unwrap_or_else(|| json!({})),
            _ => previous.clone(),
        };
        let mut cfg = if let Some(body) = candidate {
            provider::prepare(&mut tx, body, &base).await?
        } else {
            base
        };
        if beside.is_some() {
            let cfg = cfg.as_object_mut().unwrap();
            cfg.remove("vision");
            cfg.remove("fallback");
        }
        tx.commit().await?;
        let active = Active::new(user)?;
        Ok(Self {
            db,
            headers,
            user,
            previous,
            cfg,
            access: scope,
            _active: active,
        })
    }
    async fn check(&self) -> Result<(), ApiError> {
        let mut tx = access(&self.db, &self.headers, self.access, &Method::GET).await?;
        if tx.session.id != self.user {
            return Err(crate::access::Error::Scope.into());
        }
        let (_, current) = provider::config(&mut tx, false).await?;
        if current != self.previous {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.",
            ));
        }
        let url = provider::text(&self.cfg, "base_url");
        if !url.is_empty() && !provider::address_allowed(&mut tx, url).await? {
            return Err(ApiError(StatusCode::FORBIDDEN, provider::refusal(url)));
        }
        tx.commit().await?;
        Ok(())
    }
    async fn wait<T>(
        &self,
        future: impl std::future::Future<Output = Result<T, ApiError>>,
    ) -> Result<T, ApiError> {
        tokio::pin!(future);
        loop {
            self.check().await?;
            tokio::select! {
                result = &mut future => {self.check().await?; return result;},
                _ = tokio::time::sleep(Duration::from_millis(500)) => {}
            }
        }
    }
    /// What her provider names beyond Lumen's lists, asked at its built-in address with her key. For a model `wanted`
    /// that the engine has there is nothing to ask. Whatever goes wrong leaves the list as it is.
    async fn newer(&self, wanted: Option<&str>) -> Vec<(Value, Value)> {
        let name = provider::text(&self.cfg, "provider");
        let key = provider::text(&self.cfg, "api_key");
        let has = |model: &str| {
            model
                .strip_prefix(name)
                .and_then(|model| model.strip_prefix('/'))
                .is_none_or(|id| engine_has(name, id))
        };
        if !provider::text(&self.cfg, "base_url").is_empty()
            || key.is_empty()
            || key == "public"
            || wanted.is_some_and(has)
        {
            return Vec::new();
        }
        let Some((known, newest)) = known_models(name) else {
            return Vec::new();
        };
        match listing(self.user, &self.cfg, Duration::from_secs(5)).await {
            Ok(answer) => newer_models(&answer, name, &known, &newest),
            Err(_) => Vec::new(),
        }
    }
    /// The models of the connection. `preview`: those of its provider, in a list whose choice is saved with what her
    /// provider says about the model. `wanted`: only whether this model is among them matters.
    async fn models(&self, preview: bool, wanted: Option<&str>) -> Result<Models, ApiError> {
        if !provider::text(&self.cfg, "base_url").is_empty() {
            let (user, cfg) = (self.user, &self.cfg);
            return self.wait(async {
                let data = listing(user, cfg, Duration::from_secs(20)).await?;
                let rows = data["data"].as_array().ok_or(NO_SERVER)?.iter().filter_map(|r|r["id"].as_str()).filter(|id|!id.is_empty()&&id.chars().count()<180)
                    .map(|id| json!({"id":format!("{}/{id}",provider::text(cfg,"provider")),"name":id,"provider":cfg["provider"],"free":false})).collect::<Vec<_>>();
                Ok(Models {rows,info:HashMap::new()})
            }).await;
        }
        self.check().await?;
        let mut engine = Engine::spawn(self.user, &self.cfg)?;
        // Her provider is asked beside the engine's start.
        let result = self
            .wait(async {
                let listed = async {
                    engine.ready().await?;
                    Ok::<_, ApiError>(engine.config_providers().await?.json()?)
                };
                let (data, newer) = tokio::join!(listed, self.newer(wanted));
                Ok::<_, ApiError>((data?, newer))
            })
            .await;
        engine.close().await;
        self.check().await?;
        let (data, newer) = result?;
        let mut result = catalogue(&data)?;
        // The provider's row stands for a model the engine lists only because Lumen named it.
        result.retain(|row| newer.iter().all(|(new, _)| new["id"] != row["id"]));
        let mut about = HashMap::new();
        for (row, info) in newer {
            // A list whose choice keeps nothing about the model offers only what is reached without that.
            let id = provider::text(&info, "id").to_owned();
            let way = |info: &Value| (info["npm"].clone(), info["api"].clone());
            if preview
                || info["npm"].is_null()
                || model_info(&self.cfg, &id).is_some_and(|own| way(own) == way(&info))
            {
                result.push(row);
                about.insert(id, info);
            }
        }
        Ok(Models {
            info: about,
            rows: result
                .into_iter()
                .filter(|r| {
                    if preview {
                        r["provider"] == self.cfg["provider"]
                    } else {
                        r["provider"] != "opencode"
                            || provider::text(&self.cfg, "provider") == "opencode"
                                && !provider::anonymous(&self.cfg)
                    }
                })
                .collect::<Vec<_>>(),
        })
    }

    /// Before the engine's check of a model at an address of one's own: whether anyone answers there, which the
    /// engine would find out only after minutes of retries, and the window the list of models names, which the
    /// check already needs where it is small. Whether she needs a key the model itself says.
    async fn preflight(&mut self, model: &str) -> Result<(), ApiError> {
        if provider::text(&self.cfg, "base_url").is_empty() || model.is_empty() {
            return Ok(());
        }
        let (user, cfg) = (self.user, &self.cfg);
        let list = self
            .wait(async { Ok(listing(user, cfg, Duration::from_secs(10)).await) })
            .await?;
        let name = provider::text(&self.cfg, "provider");
        let own = model.strip_prefix(&format!("{name}/")).unwrap_or(model);
        match list {
            Err(error) if error.1 == NOBODY.1 || crate::own_model::SENTENCES.contains(&error.1) => {
                return Err(error);
            }
            Ok(list) => {
                if let Some((window, _)) = crate::own_model::listed(&list, own) {
                    self.cfg["model_info"] =
                        json!({"id":model,"limit":crate::own_model::limit(window)});
                }
            }
            // A server without such a list can still answer.
            Err(_) => {}
        }
        Ok(())
    }

    /// What her own model server says about the model that has just answered (`own_model`); `tools`: also whether
    /// it uses one. A built-in address keeps what her provider said about the model.
    async fn learn(&mut self, model: &str, tools: bool) -> Result<(), ApiError> {
        let cfg = crate::own_model::reach(self.user, &self.cfg)?;
        let text = |key| provider::text(&cfg, key).to_owned();
        let (base, key, name) = (text("base_url"), text("api_key"), text("provider"));
        if base.is_empty() {
            return Ok(());
        }
        let own = model
            .strip_prefix(&format!("{name}/"))
            .unwrap_or(model)
            .to_owned();
        let info = self
            .wait(async { Ok(crate::own_model::learn(&base, &key, model, &own, tools).await) })
            .await?;
        self.cfg["model_info"] = info;
        Ok(())
    }

    /// What an earlier check learned about an own model is not carried into a new one.
    fn forget(&mut self) {
        if !provider::text(&self.cfg, "base_url").is_empty()
            && let Some(cfg) = self.cfg.as_object_mut()
        {
            cfg.remove("model_info");
        }
    }

    async fn verify(&self, chosen: &Value) -> Result<(), ApiError> {
        self.check().await?;
        let mut cfg = self.cfg.clone();
        cfg["model"] = chosen["id"].clone();
        let mut engine = Engine::spawn(self.user, &cfg)?;
        let result = async {
            self.wait(engine.ready()).await?;
            let provider = provider::text(&cfg, "provider");
            let model = provider::text(&cfg, "model")
                .strip_prefix(&format!("{provider}/"))
                .ok_or(FAILED)?;
            let setup = crate::engine_session::Setup {
                title: "Lumen connection check".into(),
                native: false,

                ephemeral: true,
                remote: vec![],
                resume: None,
            };
            let payload = json!({"model":{"providerID":provider,"modelID":model},"parts":[{"type":"text","text":"Reply with only OK."}]});
            crate::taskexec_engine::ask(&engine, &setup, payload, self)
                .await
                .and_then(|message| {
                    let error = &message["info"]["error"];
                    if !error.is_object() {
                        return Ok(());
                    }
                    // No answer at all, or the server's own failure (overloaded, still loading): that says nothing
                    // about the model.
                    if error["down"] == true {
                        return Err(PROBE_TIMEOUT);
                    }
                    if !provider::text(&cfg, "base_url").is_empty() && error["lumen_v2"] == "auth" {
                        return Err(KEY);
                    }
                    // At her own address a refusal that is none of key, balance or load is the model's: an
                    // embedding model, say.
                    let models = !provider::text(&cfg, "base_url").is_empty()
                        && !matches!(error["lumen_v2"].as_str(), Some("auth" | "quota" | "busy"));
                    Err(ApiError(
                        StatusCode::BAD_GATEWAY,
                        if models { NOT_TALKING } else { REFUSED },
                    ))
                })
                .map_err(|e| {
                    if e.0 == StatusCode::GATEWAY_TIMEOUT {
                        PROBE_TIMEOUT
                    } else {
                        e
                    }
                })
        }
        .await;
        engine.close().await;
        result
    }
}

fn catalogue(data: &Value) -> Result<Vec<Value>, ApiError> {
    let providers = data["providers"].as_array().ok_or(FAILED)?;
    let mut out = Vec::new();
    for p in providers {
        let Some(id) = p["id"].as_str() else { continue };
        let Some(models) = p["models"].as_object() else {
            continue;
        };
        // Setup without an explicit model selects the first eligible catalogue
        // entry. Map keys alone would silently change this to alphabetical order.
        let mut ordered: Vec<_> = models.iter().collect();
        ordered.sort_by_key(|(_, value)| value["order"].as_u64().unwrap_or(u64::MAX));
        for (model, value) in ordered {
            if !value.is_object() || value["status"] == "deprecated" {
                continue;
            }
            let free = value["cost"].as_array().is_some_and(|tiers| {
                !tiers.is_empty()
                    && tiers.iter().all(|price| {
                        ["input", "output"]
                            .iter()
                            .all(|k| price[k].as_f64() == Some(0.))
                    })
            });
            let name = value["name"]
                .as_str()
                .filter(|v| !v.is_empty())
                .unwrap_or(model);
            out.push(json!({"id":format!("{id}/{model}"),"name":name,"provider":id,"free":free}));
        }
    }
    Ok(out)
}

pub(crate) async fn get(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let paired = uri.path().starts_with("/bridge/");
    let probe = Probe::new(
        db,
        headers,
        None,
        if paired {
            Access::Paired(false)
        } else {
            Access::Settings
        },
    )
    .await?;
    if probe.cfg.as_object().is_none_or(|c| c.is_empty()) || provider::anonymous(&probe.cfg) {
        return Ok(Json(if paired {
            json!({"selected":"","items":[]})
        } else {
            json!([])
        }));
    }
    let rows = probe.models(false, None).await?.rows;
    Ok(Json(if paired {
        json!({"selected":provider::text(&probe.cfg,"model"),"items":rows})
    } else {
        json!(rows)
    }))
}
/// The models of what stands in the form. The page ends the request when she changes it, which must free her for
/// the next (`telemetry::with_the_page`).
pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(preview_run(db, request)).await
}

async fn preview_run(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, body) = provider::input(&db, request).await?;
    let probe = Probe::new(db, headers, Some(body), Access::Settings).await?;
    if provider::anonymous(&probe.cfg) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.",
        ));
    }
    if provider::text(&probe.cfg, "provider") != "opencode"
        && provider::text(&probe.cfg, "api_key").is_empty()
        && provider::text(&probe.cfg, "base_url").is_empty()
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte den API-Schlüssel deines Anbieters einfügen.",
        ));
    }
    Ok(Json(json!(probe.models(true, None).await?.rows)))
}

/// The check of a connection, then its saving: "Abbrechen" of the page ends the request, and a connection that was
/// cancelled must not be saved after it (`telemetry::with_the_page`).
pub(crate) async fn setup(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(setup_run(db, request)).await
}

async fn setup_run(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, body) = provider::input(&db, request).await?;
    let mut probe = Probe::new(db, headers, Some(body), Access::Settings).await?;
    if provider::anonymous(&probe.cfg) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.",
        ));
    }
    if provider::text(&probe.cfg, "provider") != "opencode"
        && provider::text(&probe.cfg, "api_key").is_empty()
        && provider::text(&probe.cfg, "base_url").is_empty()
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte den API-Schlüssel deines Anbieters einfügen.",
        ));
    }
    let mut models = if !provider::text(&probe.cfg, "base_url").is_empty()
        && !provider::text(&probe.cfg, "model").is_empty()
    {
        Models {
            rows: vec![
                json!({"id":probe.cfg["model"],"name":provider::text(&probe.cfg,"model").strip_prefix(&format!("{}/",provider::text(&probe.cfg,"provider"))).unwrap_or(""),"provider":probe.cfg["provider"],"free":false}),
            ],
            info: HashMap::new(),
        }
    } else {
        probe.models(true, None).await?
    };
    let own = !provider::text(&probe.cfg, "base_url").is_empty();
    if models.rows.is_empty() && own {
        return Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Unter dieser Adresse gibt es noch kein Modell. Lade eines in deinem Programm und versuche es erneut.",
        ));
    }
    // The model she named; else the first of her provider's list. At an address of one's own each is asked in the
    // list's order until one answers in a conversation.
    let candidates: Vec<Value> = if !provider::text(&probe.cfg, "model").is_empty() {
        vec![
            models
                .rows
                .iter()
                .find(|m| m["id"] == probe.cfg["model"])
                .ok_or(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Dieses Modell ist für den ausgewählten Zugang nicht verfügbar.",
                ))?
                .clone(),
        ]
    } else if own {
        models.rows.clone()
    } else {
        models.rows.first().cloned().into_iter().collect()
    };
    let mut answered = Err(ApiError(
        StatusCode::BAD_GATEWAY,
        "Für diesen Anbieter ist gerade kein passendes Modell verfügbar. Wähle einen anderen Anbieter oder gib eine Modell-ID ein.",
    ));
    for candidate in candidates {
        // What her provider says about a model Lumen's lists lack goes with it, into the check and the saved connection.
        probe.forget();
        if let Some(info) = models.info.remove(provider::text(&candidate, "id")) {
            probe.cfg["model_info"] = info;
        }
        probe.preflight(provider::text(&candidate, "id")).await?;
        answered = probe.verify(&candidate).await.map(|()| candidate);
        // Only a model that takes no conversation leads on to the next; key, balance, load, time and a failing server
        // end the check.
        if !matches!(&answered, Err(error) if error.1 == NOT_TALKING) {
            break;
        }
    }
    // She chose no model, so none is the one to take another for.
    if probe.cfg["model"].as_str().unwrap_or_default().is_empty()
        && matches!(&answered, Err(error) if error.1 == NOT_TALKING)
    {
        return Err(ApiError(StatusCode::BAD_GATEWAY, REFUSED));
    }
    let chosen = &answered?;
    probe.learn(provider::text(chosen, "id"), true).await?;
    probe.check().await?;
    let mut tx = provider::browser(&probe.db, &probe.headers, &Method::POST).await?;
    let (exists, previous) = provider::config(&mut tx, true).await?;
    if previous != probe.previous {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    let mut cfg = probe.cfg.clone();
    cfg["model"] = chosen["id"].clone();
    cfg["model_name"] = chosen["name"].clone();
    cfg["verified_at"] = json!(jiff::Timestamp::now().to_string());
    provider::store(&mut tx, &cfg, exists).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true,"model":chosen,"models":models.rows})))
}

/// Whether the account's catalogue holds `model`. `seat`: the task's route took the person's own key of the
/// desktop, which the check, that opens its own transactions with the same headers, must take as well.
pub(crate) async fn available(
    db: &Database,
    headers: &HeaderMap,
    model: &str,
    media: bool,
    seat: bool,
) -> Result<bool, ApiError> {
    let access = if headers.contains_key(axum::http::header::AUTHORIZATION) {
        Access::Paired(seat)
    } else if media {
        Access::Audio
    } else {
        Access::Task
    };
    contains_model(db, headers.clone(), model, access).await
}

pub(crate) async fn available_to_program(
    db: &Database,
    caller: crate::access::McpIdentity,
    model: &str,
) -> Result<bool, ApiError> {
    contains_model(db, HeaderMap::new(), model, Access::Mcp(caller)).await
}

/// Without an address of its own a provider's list is the engine's: while the program is still being fetched it cannot
/// be asked.
fn waits_for_program(cfg: &Value) -> bool {
    provider::text(cfg, "base_url").is_empty() && crate::engine_program::binary().is_none()
}

async fn contains_model(
    db: &Database,
    headers: HeaderMap,
    model: &str,
    access: Access,
) -> Result<bool, ApiError> {
    let probe = Probe::new(db.clone(), headers, None, access).await?;
    if probe.cfg.as_object().is_none_or(|c| c.is_empty()) || provider::anonymous(&probe.cfg) {
        return Ok(false);
    }
    // The task is taken and waits for the program.
    if waits_for_program(&probe.cfg) {
        probe.check().await?;
        return Ok(true);
    }
    Ok(probe
        .models(false, Some(model))
        .await?
        .rows
        .iter()
        .any(|row| row["id"] == model))
}

// audio: the account configuration and catalogue for `GET /api/media/processing`.
pub(crate) async fn media(
    db: &Database,
    headers: &HeaderMap,
) -> Result<(Value, Vec<Value>), ApiError> {
    let probe = Probe::new(db.clone(), headers.clone(), None, Access::Media).await?;
    let rows = if probe.cfg.as_object().is_none_or(|c| c.is_empty())
        || provider::anonymous(&probe.cfg)
        || waits_for_program(&probe.cfg)
    {
        Vec::new()
    } else {
        probe.models(false, None).await?.rows
    };
    probe.check().await?;
    Ok((probe.previous.clone(), rows))
}
// audio: end.

/// The models of the account's own provider for a Code project's conversation.
pub(crate) async fn code(
    db: &Database,
    headers: &HeaderMap,
    bridge: bool,
    entry: uuid::Uuid,
) -> Result<Value, ApiError> {
    let probe = Probe::new(
        db.clone(),
        headers.clone(),
        None,
        Access::Code(bridge, entry),
    )
    .await?;
    let cfg = &probe.previous;
    let chosen = provider::text(cfg, "provider");
    let chosen = if chosen.is_empty() {
        provider::text(cfg, "model").split('/').next().unwrap_or("")
    } else {
        chosen
    };
    let anonymous = cfg.as_object().is_none_or(|c| c.is_empty()) || provider::anonymous(cfg);
    let items: Vec<Value> = if anonymous {
        Vec::new()
    } else {
        probe
            .models(false, None)
            .await?
            .rows
            .into_iter()
            .filter(|row| {
                row["id"]
                    .as_str()
                    .and_then(|id| id.split('/').next())
                    .is_some_and(|provider| provider == chosen)
            })
            .collect()
    };
    probe.check().await?;
    Ok(
        json!({"selected": if anonymous { "" } else { provider::text(cfg, "model") },
        "provider": chosen, "items": items}),
    )
}

impl crate::engine_response::Observer for Probe {
    type Error = ApiError;
    async fn check(&self) -> Result<(), ApiError> {
        Probe::check(self).await
    }
    async fn text(&self, _text: &str) -> Result<(), ApiError> {
        Ok(())
    }
}

/// The same for a connection beside the conversation's own, the image model (`/api/provider/vision`) or the replacement
/// model (`/api/provider/fallback`): listing its models (POST) or checking it and saving it (PUT).
pub(crate) async fn beside(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(beside_run(db, request)).await
}

async fn beside_run(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    use base64::Engine as _;
    let save = request.method() == Method::PUT;
    let part = match request.uri().path().starts_with("/api/provider/fallback") {
        true => "fallback",
        false => "vision",
    };
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        32 * 1024,
        Some(crate::access::Scope::Profile),
        "tasks",
    )
    .await?;
    let use_main = crate::drive_edit::boolean(&value, "use_main", Some(false))?;
    let mut value = value;
    value["clear_key"] = json!(crate::drive_edit::boolean(
        &value,
        "clear_key",
        Some(false)
    )?);
    let body: provider::Configuration =
        serde_json::from_value(value).map_err(|_| crate::api::invalid())?;
    drop(slot);
    let beside = Some((part, use_main));
    let mut probe = Probe::prepared(db, headers, Some(body), Access::Settings, beside).await?;
    if !save {
        if provider::anonymous(&probe.cfg) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Der anonyme OpenCode-Zugang ist derzeit deaktiviert.",
            ));
        }
        return Ok(Json(json!(probe.models(true, None).await?.rows)));
    }
    // As for the conversation's model: what her provider says about one the engine lacks goes with it.
    let wanted = provider::text(&probe.cfg, "model").to_owned();
    if !wanted.is_empty() && !provider::anonymous(&probe.cfg) {
        let newer = probe.newer(Some(&wanted)).await;
        if let Some((_, info)) = newer
            .into_iter()
            .find(|(_, info)| info["id"] == wanted.as_str())
        {
            probe.cfg["model_info"] = info;
        }
    }
    probe.forget();
    probe.preflight(&wanted).await?;
    let mut selected = probe.cfg.clone();
    if provider::text(&selected, "model").is_empty() {
        selected = json!({});
    } else {
        if provider::anonymous(&selected) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Der anonyme OpenCode-Zugang ist derzeit deaktiviert.",
            ));
        }
        let model = provider::text(&selected, "model");
        let provider_id = provider::text(&selected, "provider");
        let model_id = model
            .strip_prefix(&format!("{provider_id}/"))
            .filter(|s| !s.is_empty())
            .ok_or_else(crate::api::invalid)?;
        if part == "fallback" {
            // What the run could not ask it with later is not saved.
            crate::taskexec_engine::endpoint(probe.user, &selected, provider_id, model_id)
                .map_err(|_| {
                    ApiError(
                        StatusCode::BAD_REQUEST,
                        "Dieses Modell ist für die Anbieteranbindung nicht bekannt.",
                    )
                })?;
            probe.verify(&json!({ "id": model })).await?;
            selected["model_name"] = json!(model_id);
        } else {
            let pixels = base64::engine::general_purpose::STANDARD
                .encode(include_bytes!("../assets/vision-check.jpg"));
            let mut engine = crate::engine_process::Engine::spawn_runtime(
                probe.user,
                &selected,
                &crate::engine_process::Runtime {
                    native: None,
                    vision: true,
                },
            )?;
            let setup = crate::engine_session::Setup {
                title: "Lumen image analysis".into(),
                native: false,

                ephemeral: true,
                remote: vec![],
                resume: None,
            };
            let payload = json!({"agent":"lumen-image","model":{"providerID":provider_id,"modelID":model_id},"parts":[
            {"type":"text","text":"What are the dominant colors of the left and right halves? Reply only as JSON with keys left and right, using one English color word for each."},
            {"type":"file","filename":"check.jpg","mime":"image/jpeg","url":format!("data:image/jpeg;base64,{pixels}")}]});
            let result = async {
                probe.wait(engine.ready()).await?;
                crate::taskexec_engine::ask(&engine, &setup, payload, &probe).await
            }
            .await;
            engine.close().await;
            let message = result?;
            probe.check().await?;
            let text = message["parts"]
                .as_array()
                .map(|rows| {
                    rows.iter()
                        .filter(|r| r["type"] == "text")
                        .filter_map(|r| r["text"].as_str())
                        .collect::<String>()
                })
                .unwrap_or_default();
            let text = text.to_lowercase();
            let text = text
                .trim()
                .strip_prefix("```json")
                .or_else(|| text.trim().strip_prefix("```"))
                .unwrap_or(text.trim())
                .trim()
                .trim_end_matches("```")
                .trim();
            if text.len() > 12000
                || message["info"]["error"].is_object()
                || message["info"]["finish"] != "stop"
                || serde_json::from_str::<Value>(text).ok()
                    != Some(json!({"left":"red","right":"blue"}))
            {
                if !provider::text(&selected, "base_url").is_empty()
                    && message["info"]["error"]["lumen_v2"] == "auth"
                {
                    return Err(KEY);
                }
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Das Modell hat die Bildprüfung nicht bestanden. Die bisherige Auswahl bleibt erhalten.",
                ));
            }
        }
        probe.learn(&wanted, part == "fallback").await?;
        if let Some(info) = probe.cfg.get("model_info") {
            selected["model_info"] = info.clone();
        }
        selected["verified_at"] = json!(jiff::Timestamp::now().to_string());
    }
    probe.check().await?;
    let mut tx = provider::browser(&probe.db, &probe.headers, &Method::PUT).await?;
    let (exists, previous) = provider::config(&mut tx, true).await?;
    if previous != probe.previous {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    let mut cfg = previous;
    let saved = cfg.as_object_mut().unwrap();
    if part == "vision" {
        saved.insert("vision".into(), selected.clone());
        saved.remove("vision_model");
    } else if selected.get("model").is_some() {
        saved.insert("fallback".into(), selected.clone());
    } else {
        saved.remove("fallback");
    }
    provider::store(&mut tx, &cfg, exists).await?;
    let shown = provider::public_image(&mut tx, &selected).await?;
    tx.commit().await?;
    Ok(Json(shown))
}
