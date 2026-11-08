//! Provider configuration uses the existing encrypted row and an explicit operator origin grant.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};

const ORIGIN: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.",
);
const ANONYMOUS: &str = "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.";

#[derive(Deserialize)]
pub(crate) struct Configuration {
    #[serde(default = "default_provider")]
    pub provider: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default)]
    model: String,
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    clear_key: bool,
}
fn default_provider() -> String {
    "opencode".into()
}
pub(crate) fn text<'a>(cfg: &'a Value, key: &str) -> &'a str {
    cfg[key].as_str().unwrap_or("")
}
fn trim(value: &str) -> &str {
    value.trim_matches(crate::note_unicode::whitespace)
}

pub(crate) fn anonymous(cfg: &Value) -> bool {
    let configured = text(cfg, "provider");
    let selected = if configured.is_empty() {
        text(cfg, "model").split('/').next().unwrap_or("")
    } else {
        configured
    };
    selected == "opencode"
        && !(configured == "opencode"
            && (!text(cfg, "api_key").is_empty() && text(cfg, "api_key") != "public"
                || !text(cfg, "base_url").is_empty()))
}

pub(crate) fn image_config(cfg: &Value) -> Value {
    if let Some(value) = cfg.get("vision") {
        return value.clone();
    }
    if !text(cfg, "vision_model").is_empty() {
        return json!({"provider":text(cfg,"provider"),"api_key":text(cfg,"api_key"),"base_url":text(cfg,"base_url"),"model":text(cfg,"vision_model")});
    }
    json!({})
}
pub(crate) fn public_image(cfg: &Value) -> Value {
    json!({"provider":text(cfg,"provider"),"base_url":text(cfg,"base_url"),"model":text(cfg,"model"),"has_key":!text(cfg,"api_key").is_empty(),"configured":!text(cfg,"model").is_empty() && !anonymous(cfg)})
}

pub(crate) async fn browser(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Profile).await?;
    if tx.session.device != Device::Browser {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}

pub(crate) async fn config(
    tx: &mut RequestTransaction,
    lock: bool,
) -> Result<(bool, Value), ApiError> {
    let user = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let raw: Option<String> = sqlx::query_scalar(if lock {
        "SELECT config_cipher FROM providers WHERE user_id=$1 FOR UPDATE"
    } else {
        "SELECT config_cipher FROM providers WHERE user_id=$1"
    })
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let cfg = crate::file_storage::config(raw.as_deref())?;
    if !cfg.is_object() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die gespeicherte KI-Anbindung ist ungültig.",
        ));
    }
    Ok((raw.is_some(), cfg))
}

pub(crate) async fn origin_allowed(
    tx: &mut RequestTransaction,
    origin: &str,
) -> Result<bool, ApiError> {
    let configured = std::env::var("LUMEN_PROVIDER_ORIGINS")
        .unwrap_or_else(|_| "https://ollama.com".into())
        .split(',')
        .any(|v| v == origin);
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let found: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM service_origins WHERE purpose='provider' AND origin=$1)",
    )
    .bind(origin)
    .fetch_one(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(configured || found)
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    mut body: Configuration,
    previous: &Value,
) -> Result<Value, ApiError> {
    if body.provider.is_empty()
        || body.provider.len() > 80
        || !body
            .provider
            .bytes()
            .all(|v| v.is_ascii_alphanumeric() || matches!(v, b'_' | b'-'))
        || body.api_key.chars().count() > 4000
        || body.model.chars().count() > 200
        || body.base_url.chars().count() > 300
    {
        return Err(invalid());
    }
    body.provider = trim(&body.provider).to_owned();
    body.model = trim(&body.model).to_owned();
    body.api_key = trim(&body.api_key).to_owned();
    body.base_url = trim(&body.base_url).trim_end_matches('/').to_owned();
    if !body.base_url.is_empty() {
        let parsed = reqwest::Url::parse(&body.base_url).map_err(|_| ORIGIN)?;
        if parsed.scheme() != "https"
            || !parsed.username().is_empty()
            || parsed.password().is_some()
            || parsed.query().is_some()
            || parsed.fragment().is_some()
            || body.base_url.contains('\\')
        {
            return Err(ORIGIN);
        }
        let (scheme, address) = body.base_url.split_once("://").ok_or(ORIGIN)?;
        if !scheme.eq_ignore_ascii_case("https") {
            return Err(ORIGIN);
        }
        let authority = address.split('/').next().ok_or(ORIGIN)?;
        if !origin_allowed(tx, &format!("https://{authority}")).await? {
            return Err(ORIGIN);
        }
    }
    if !body.model.is_empty() && !body.model.starts_with(&format!("{}/", body.provider)) {
        body.model = format!("{}/{}", body.provider, body.model);
    }
    if body.api_key.is_empty()
        && !body.clear_key
        && text(previous, "provider") == body.provider
        && text(previous, "base_url").trim_end_matches('/') == body.base_url
    {
        body.api_key = text(previous, "api_key").to_owned();
    }
    let mut cfg = json!({"provider":body.provider,"api_key":body.api_key,"model":body.model,"base_url":body.base_url});
    if previous.get("vision").is_some()
        || !image_config(previous)
            .as_object()
            .is_none_or(|v| v.is_empty())
    {
        cfg["vision"] = image_config(previous);
    }
    Ok(cfg)
}

pub(crate) async fn input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Configuration), ApiError> {
    reject_retired_scope(request.uri())?;
    let (headers, mut value, slot) =
        crate::notes::input(db, request, 32 * 1024, Some(Scope::Profile), "tasks").await?;
    value["clear_key"] = json!(crate::drive_edit::boolean(
        &value,
        "clear_key",
        Some(false)
    )?);
    let body = serde_json::from_value(value).map_err(|_| invalid())?;
    drop(slot);
    Ok((headers, body))
}

pub(crate) async fn get(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = browser(&db, &headers, &Method::GET).await?;
    let (_, cfg) = config(&mut tx, false).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"provider":text(&cfg,"provider"),"model":text(&cfg,"model"),"vision":public_image(&image_config(&cfg)),"has_key":!text(&cfg,"api_key").is_empty(),"base_url":text(&cfg,"base_url"),"model_name":text(&cfg,"model_name"),"verified_at":cfg.get("verified_at").cloned().unwrap_or(Value::Null),"configured":!text(&cfg,"provider").is_empty() && !anonymous(&cfg)}),
    ))
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body) = input(&db, request).await?;
    let mut tx = browser(&db, &headers, &Method::POST).await?;
    let (exists, previous) = config(&mut tx, true).await?;
    let cfg = prepare(&mut tx, body, &previous).await?;
    if anonymous(&cfg) {
        return Err(ApiError(StatusCode::BAD_REQUEST, ANONYMOUS));
    }
    if !text(&cfg, "base_url").is_empty() && text(&cfg, "model").is_empty() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte ein Modell auswählen oder die einfache Einrichtung verwenden.",
        ));
    }
    store(&mut tx, &cfg, exists).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn store(
    tx: &mut RequestTransaction,
    cfg: &Value,
    exists: bool,
) -> Result<(), ApiError> {
    let cipher =
        crate::file_storage::encrypt_config(&serde_json::to_vec(&cfg).map_err(|_| invalid())?)?;
    let user = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let changed = if exists {
        sqlx::query("UPDATE providers SET config_cipher=$1,updated=now() WHERE user_id=$2")
            .bind(cipher)
            .bind(user)
            .execute(tx.connection())
            .await?
            .rows_affected()
    } else {
        sqlx::query("INSERT INTO providers(user_id,config_cipher) VALUES($1,$2) ON CONFLICT(user_id) DO NOTHING").bind(user).bind(cipher).execute(tx.connection()).await?.rows_affected()
    };
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if changed != 1 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    Ok(())
}
