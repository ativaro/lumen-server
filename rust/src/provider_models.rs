//! Bounded model discovery and connection checks, without holding a database connection upstream.
use crate::{
    access::Database,
    api::ApiError,
    engine_process::{Engine, FAILED},
    provider,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    sync::{LazyLock, Mutex},
    time::Duration,
};
use uuid::Uuid;

static USERS: LazyLock<Mutex<HashSet<Uuid>>> = LazyLock::new(|| Mutex::new(HashSet::new()));
const PROBE_TIMEOUT: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Das Modell antwortet nicht rechtzeitig. Versuche es erneut oder wähle unter Erweitert ein anderes Modell.",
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
    preferred: Option<String>,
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
            return Err(ApiError(StatusCode::FORBIDDEN, provider::NOT_APPROVED));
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
    async fn models(&self, preview: bool) -> Result<Models, ApiError> {
        if !provider::text(&self.cfg, "base_url").is_empty() {
            let cfg = &self.cfg;
            return self.wait(async {
                let client = reqwest::Client::builder().redirect(reqwest::redirect::Policy::none()).no_proxy().timeout(Duration::from_secs(20)).build().map_err(|_|FAILED)?;
                let mut request = client.get(format!("{}/models",provider::text(cfg,"base_url")));
                if !provider::text(cfg,"api_key").is_empty() {request = request.bearer_auth(provider::text(cfg,"api_key"));}
                let mut response = request.send().await.map_err(|_|FAILED)?;
                if !response.status().is_success() {return Err(FAILED);}
                let mut bytes = Vec::new();
                while let Some(chunk) = response.chunk().await.map_err(|_|FAILED)? {
                    if bytes.len()+chunk.len()>2*1024*1024 {return Err(FAILED);}
                    bytes.extend_from_slice(&chunk);
                }
                let data: Value = serde_json::from_slice(&bytes).map_err(|_|FAILED)?;
                let rows = data["data"].as_array().ok_or(FAILED)?.iter().filter_map(|r|r["id"].as_str()).filter(|id|!id.is_empty()&&id.chars().count()<180)
                    .map(|id| json!({"id":format!("{}/{id}",provider::text(cfg,"provider")),"name":id,"provider":cfg["provider"],"free":false})).collect::<Vec<_>>();
                Ok(Models {rows,preferred:None})
            }).await;
        }
        self.check().await?;
        let mut engine = Engine::spawn(self.user, &self.cfg)?;
        let result = match self.wait(engine.ready()).await {
            Ok(()) => {
                self.wait(async { Ok::<_, ApiError>(engine.config_providers().await?.json()?) })
                    .await
            }
            Err(error) => Err(error),
        };
        engine.close().await;
        self.check().await?;
        let data = result?;
        let preferred = data["default"][provider::text(&self.cfg, "provider")]
            .as_str()
            .map(|id| format!("{}/{id}", provider::text(&self.cfg, "provider")));
        let result = catalogue(&data)?;
        Ok(Models {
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
            preferred,
        })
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
                    if message["info"]["error"].is_object() {
                        Err(ApiError(StatusCode::BAD_GATEWAY, "Der Anbieter hat die Testanfrage abgelehnt. Prüfe Schlüssel, Modellzugriff und Kontingent. Deine bisherige Verbindung bleibt erhalten."))
                    } else {
                        Ok(())
                    }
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
    let rows = probe.models(false).await?.rows;
    Ok(Json(if paired {
        json!({"selected":provider::text(&probe.cfg,"model"),"items":rows})
    } else {
        json!(rows)
    }))
}
pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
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
    Ok(Json(json!(probe.models(true).await?.rows)))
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
    let models = if !provider::text(&probe.cfg, "base_url").is_empty()
        && !provider::text(&probe.cfg, "model").is_empty()
    {
        Models {
            rows: vec![
                json!({"id":probe.cfg["model"],"name":provider::text(&probe.cfg,"model").strip_prefix(&format!("{}/",provider::text(&probe.cfg,"provider"))).unwrap_or(""),"provider":probe.cfg["provider"],"free":false}),
            ],
            preferred: None,
        }
    } else {
        probe.models(true).await?
    };
    let chosen = if !provider::text(&probe.cfg, "model").is_empty() {
        models
            .rows
            .iter()
            .find(|m| m["id"] == probe.cfg["model"])
            .ok_or(ApiError(
                StatusCode::BAD_REQUEST,
                "Dieses Modell ist für den ausgewählten Zugang nicht verfügbar.",
            ))?
    } else {
        models.rows.iter().find(|m|m["id"].as_str()==models.preferred.as_deref()).or(models.rows.first()).ok_or(ApiError(StatusCode::BAD_GATEWAY,"Für diesen Anbieter ist gerade kein passendes Modell verfügbar. Wähle einen anderen Anbieter oder ein Modell unter Erweitert."))?
    };
    probe.verify(chosen).await?;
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
    Ok(probe
        .models(false)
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
    let rows =
        if probe.cfg.as_object().is_none_or(|c| c.is_empty()) || provider::anonymous(&probe.cfg) {
            Vec::new()
        } else {
            probe.models(false).await?.rows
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
            .models(false)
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
    let probe = Probe::prepared(db, headers, Some(body), Access::Settings, beside).await?;
    if !save {
        if provider::anonymous(&probe.cfg) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Der anonyme OpenCode-Zugang ist derzeit deaktiviert.",
            ));
        }
        return Ok(Json(json!(probe.models(true).await?.rows)));
    }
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
            crate::taskexec_engine::endpoint(&selected, provider_id, model_id).map_err(|_| {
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
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Das Modell hat die Bildprüfung nicht bestanden. Die bisherige Auswahl bleibt erhalten.",
                ));
            }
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
    tx.commit().await?;
    Ok(Json(provider::public_image(&selected)))
}
