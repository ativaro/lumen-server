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
    _active: Active,
}
impl Probe {
    async fn new(
        db: Database,
        headers: HeaderMap,
        candidate: Option<provider::Configuration>,
    ) -> Result<Self, ApiError> {
        let mut tx = provider::browser(
            &db,
            &headers,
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
            _active: active,
        })
    }
    async fn check(&self) -> Result<(), ApiError> {
        let mut tx = provider::browser(&self.db, &self.headers, &Method::GET).await?;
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
    async fn models(&self, preview: bool) -> Result<Value, ApiError> {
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
                Ok(json!(rows))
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
        let result = catalogue(&result?)?;
        Ok(json!(
            result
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
                .collect::<Vec<_>>()
        ))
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
    let probe = Probe::new(db, headers, None).await?;
    if probe.cfg.as_object().is_none_or(|c| c.is_empty()) || provider::anonymous(&probe.cfg) {
        return Ok(Json(json!([])));
    }
    Ok(Json(probe.models(false).await?))
}
pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body) = provider::input(&db, request).await?;
    let probe = Probe::new(db, headers, Some(body)).await?;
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
    Ok(Json(probe.models(true).await?))
}
