//! Bounded model discovery and connection checks, without holding a database connection upstream.
use crate::{
    access::Database,
    api::{ApiError, reject_retired_scope},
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
    Paired,
    Task,
}
async fn access(
    db: &Database,
    headers: &HeaderMap,
    scope: Access,
    method: &Method,
) -> Result<crate::access::RequestTransaction, ApiError> {
    match scope {
        Access::Settings => provider::browser(db, headers, method).await,
        Access::Paired => Ok(db.begin_device(headers, "tasks").await?),
        Access::Task => crate::task_create::admission(db, headers).await,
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
        let cfg = if let Some(body) = candidate {
            provider::prepare(&mut tx, body, &previous).await?
        } else {
            previous.clone()
        };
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
        if !url.is_empty() {
            let (_, address) = url.split_once("://").ok_or(FAILED)?;
            let authority = address.split('/').next().ok_or(FAILED)?;
            if !provider::origin_allowed(&mut tx, &format!("https://{authority}")).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Diese Anbieteradresse ist nicht mehr freigegeben.",
                ));
            }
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
                self.wait(engine.request(Method::GET, "/config/providers", None))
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
            let created = self.wait(engine.request(Method::POST,"/session",Some(json!({"title":"Lumen connection check","permission":[{"permission":"*","pattern":"*","action":"deny"}]})))).await?;
            let id = created["id"].as_str().filter(|v|!v.is_empty()&&v.len()<=512).ok_or(FAILED)?;
            let path = format!("/session/{}",percent_encoding::utf8_percent_encode(id,percent_encoding::NON_ALPHANUMERIC));
            let result = async {
                let provider = provider::text(&cfg,"provider");
                let model = provider::text(&cfg,"model").strip_prefix(&format!("{provider}/")).ok_or(FAILED)?;
                self.wait(engine.request(Method::POST,&format!("{path}/prompt_async"),Some(json!({"model":{"providerID":provider,"modelID":model},"parts":[{"type":"text","text":"Reply with only OK."}]})))).await?;
                let deadline = tokio::time::Instant::now()+Duration::from_secs(45);
                while tokio::time::Instant::now()<deadline {
                    let value = tokio::time::timeout_at(deadline,self.wait(engine.request(Method::GET,&format!("{path}/message"),None))).await.map_err(|_|PROBE_TIMEOUT)??;
                    for message in value.as_array().ok_or(FAILED)?.iter().rev() {
                        let info = &message["info"];
                        if info["role"]!="assistant" {continue;}
                        if info.get("error").is_some_and(|v|!v.is_null() && v!=&json!({}) && v!=&json!(false)) {
                            return Err(ApiError(StatusCode::BAD_GATEWAY,"Der Anbieter hat die Testanfrage abgelehnt. Prüfe Schlüssel, Modellzugriff und Kontingent. Deine bisherige Verbindung bleibt erhalten."));
                        }
                        if info["time"]["completed"].as_f64().is_some_and(|v|v>0.)
                            && message["parts"].as_array().is_some_and(|parts|parts.iter().any(|p|p["type"]=="text" && p["text"].as_str().is_some_and(|t|!t.trim().is_empty()))) {return Ok(());}
                    }
                    self.wait(async {tokio::time::sleep(Duration::from_secs(1)).await; Ok(())}).await?;
                }
                Err(PROBE_TIMEOUT)
            }.await;
            let _ = tokio::time::timeout(Duration::from_secs(5),engine.request(Method::DELETE,&path,None)).await;
            result
        }.await;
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
        for (model, value) in models {
            if !value.is_object() || value["status"] == "deprecated" {
                continue;
            }
            let free = ["input", "output"]
                .iter()
                .all(|k| value["cost"][k].as_f64() == Some(0.));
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
    reject_retired_scope(&uri)?;
    let paired = uri.path().starts_with("/bridge/");
    let probe = Probe::new(
        db,
        headers,
        None,
        if paired {
            Access::Paired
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

pub(crate) async fn setup(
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

pub(crate) async fn available(
    db: &Database,
    headers: &HeaderMap,
    model: &str,
) -> Result<bool, ApiError> {
    let access = if headers.contains_key(axum::http::header::AUTHORIZATION) {
        Access::Paired
    } else {
        Access::Task
    };
    let probe = Probe::new(db.clone(), headers.clone(), None, access).await?;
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
