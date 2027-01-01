//! Provider configuration uses the existing encrypted row and an explicit operator origin grant.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};

/// The one sentence for a provider address the administration has not approved, also for one it withdrew since.
pub(crate) const NOT_APPROVED: &str =
    "Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.";
const ORIGIN: ApiError = ApiError(StatusCode::BAD_REQUEST, NOT_APPROVED);
const SCHEME: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Bitte eine Adresse wie https://anbieter.example/v1 angeben, ohne Zugangsdaten, Abfrage und Anker. Eine http://-Adresse kann nur die Serververwaltung ausdrücklich freigeben.",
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
pub fn text<'a>(cfg: &'a Value, key: &str) -> &'a str {
    cfg[key].as_str().unwrap_or("")
}
fn trim(value: &str) -> &str {
    value.trim_matches(lumen_memory::unicode::whitespace)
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
pub(crate) async fn public_image(
    tx: &mut RequestTransaction,
    cfg: &Value,
) -> Result<Value, ApiError> {
    let approved = approved(tx, cfg).await?;
    Ok(with_own_model(
        cfg,
        json!({"provider":text(cfg,"provider"),"base_url":text(cfg,"base_url"),"address_approved":approved,"model":text(cfg,"model"),"has_key":!text(cfg,"api_key").is_empty(),"configured":!text(cfg,"model").is_empty() && !anonymous(cfg)}),
    ))
}

/// Whether the administration still holds the saved address, or the computer is still hers: the page does not show a
/// withdrawn one as working.
async fn approved(tx: &mut RequestTransaction, cfg: &Value) -> Result<bool, ApiError> {
    let url = text(cfg, "base_url");
    Ok(url.is_empty() || address_allowed(tx, url).await?)
}

/// What the page shows of a model at an address of one's own goes with its connection (`own_model`).
fn with_own_model(cfg: &Value, mut shown: Value) -> Value {
    if let Some(own) = crate::own_model::shown(cfg) {
        shown["own_model"] = own;
    }
    shown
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

pub async fn config(tx: &mut RequestTransaction, lock: bool) -> Result<(bool, Value), ApiError> {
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

/// The origin of an address over http or https, as a browser writes it: `https://host` or
/// `http://10.0.0.5:11434`, names in small letters and without the port that goes without saying. The scheme
/// belongs to the origin, so an approved `https://host` is not an approval of `http://host`.
pub(crate) fn origin_of(address: &str) -> Option<String> {
    let url = reqwest::Url::parse(address)
        .ok()
        .filter(|url| matches!(url.scheme(), "http" | "https"))?;
    Some(url.origin().ascii_serialization())
}

/// Why a saved address that `address_allowed` refuses is not used.
pub(crate) fn refusal(address: &str) -> &'static str {
    match crate::own_model::computer(address) {
        Some(_) => crate::own_model::UNPAIRED,
        None => NOT_APPROVED,
    }
}

pub async fn address_allowed(tx: &mut RequestTransaction, address: &str) -> Result<bool, ApiError> {
    // Her own computer, reached through Lumen Desktop, needs no approval: it has to be hers and not revoked.
    if let Some(device) = crate::own_model::computer(address) {
        return Ok(crate::mcp_desktop::desktops(tx)
            .await?
            .contains_key(&device));
    }
    let Some(origin) = origin_of(address) else {
        return Ok(false);
    };
    // Both sides are read alike: an approval saved as written counts for every way to write it.
    let purpose = crate::service_origins::Purpose::Provider;
    Ok(crate::service_origins::values(tx, purpose)
        .await?
        .iter()
        .any(|one| origin_of(one).as_ref() == Some(&origin)))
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
    if body.base_url.starts_with("desktop://") {
        // Her own computer: it takes no key of hers.
        if !address_allowed(tx, &body.base_url).await? {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                crate::own_model::UNPAIRED,
            ));
        }
        body.api_key.clear();
    } else if !body.base_url.is_empty() {
        // An `http://` address passes only where the administration approved exactly that address.
        let parsed = reqwest::Url::parse(&body.base_url).map_err(|_| SCHEME)?;
        if !matches!(parsed.scheme(), "http" | "https")
            || !parsed.username().is_empty()
            || parsed.password().is_some()
            || parsed.query().is_some()
            || parsed.fragment().is_some()
            || body.base_url.contains('\\')
        {
            return Err(SCHEME);
        }
        if !address_allowed(tx, &body.base_url).await? {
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
    // What her provider, or her own model server, said about her model stays with that model at that address
    // (`provider_models`, `own_model`).
    if previous["model_info"]["id"] == body.model.as_str()
        && text(previous, "base_url").trim_end_matches('/') == body.base_url
    {
        cfg["model_info"] = previous["model_info"].clone();
    }
    // Her replacement model and her voice for talking live (`live`) are connections of their own and stay until
    // she changes them.
    for beside in ["fallback", "live"] {
        if let Some(kept) = previous.get(beside) {
            cfg[beside] = kept.clone();
        }
    }
    Ok(cfg)
}

pub(crate) async fn input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Configuration), ApiError> {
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

pub async fn get(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = browser(&db, &headers, &Method::GET).await?;
    let (_, cfg) = config(&mut tx, false).await?;
    let approved = approved(&mut tx, &cfg).await?;
    let vision = public_image(&mut tx, &image_config(&cfg)).await?;
    let fallback = public_image(&mut tx, &cfg["fallback"]).await?;
    let live = crate::live::shown(&mut tx, &cfg).await?;
    // Her computers for the choice of a model, and the ones her saved connections name.
    let named: Vec<uuid::Uuid> = [
        text(&cfg, "base_url"),
        text(&image_config(&cfg), "base_url"),
        text(&cfg["fallback"], "base_url"),
    ]
    .into_iter()
    .filter_map(crate::own_model::computer)
    .collect();
    let computers = crate::mcp_desktop::model_computers(&mut tx, &named).await?;
    tx.commit().await?;
    Ok(Json(with_own_model(
        &cfg,
        json!({"computers":computers,"provider":text(&cfg,"provider"),"model":text(&cfg,"model"),"vision":vision,"fallback":fallback,"live":live,"has_key":!text(&cfg,"api_key").is_empty(),"base_url":text(&cfg,"base_url"),"address_approved":approved,"model_name":text(&cfg,"model_name"),"verified_at":cfg.get("verified_at").cloned().unwrap_or(Value::Null),"configured":!text(&cfg,"provider").is_empty() && !anonymous(&cfg)}),
    )))
}

pub async fn save(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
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
    let (_, before) = config(tx, false).await?;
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
    let connection = ["provider", "model", "api_key", "base_url"];
    if connection
        .iter()
        .any(|key| text(&before, key) != text(cfg, key))
        || before.get("fallback") != cfg.get("fallback")
    {
        crate::taskexec_later::wake(tx).await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::origin_of;

    #[test]
    fn the_scheme_is_part_of_the_origin_and_written_small() {
        assert_eq!(
            origin_of("https://model.test/v1").unwrap(),
            "https://model.test"
        );
        assert_eq!(
            origin_of("HTTP://10.0.0.5:11434/v1/").unwrap(),
            "http://10.0.0.5:11434"
        );
        assert_eq!(
            origin_of("http://10.0.0.5:11434").unwrap(),
            "http://10.0.0.5:11434"
        );
        assert_ne!(
            origin_of("http://model.test"),
            origin_of("https://model.test")
        );
        assert_eq!(origin_of("model.test/v1"), None);
    }
}
