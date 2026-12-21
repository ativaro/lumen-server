//! Existing administrator-owned service/provider policies share their runtime allow lists.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeSet;

#[derive(Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Purpose {
    #[default]
    Service,
    Provider,
}
impl Purpose {
    fn name(self) -> &'static str {
        match self {
            Self::Service => "service",
            Self::Provider => "provider",
        }
    }
}
pub(crate) fn managed(purpose: Purpose) -> BTreeSet<String> {
    let values = match purpose {
        Purpose::Service => std::env::var("LUMEN_SERVICE_ORIGINS").unwrap_or_default(),
        Purpose::Provider => {
            std::env::var("LUMEN_PROVIDER_ORIGINS").unwrap_or_else(|_| "https://ollama.com".into())
        }
    };
    values
        .split(',')
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
        .collect()
}
pub(crate) async fn values(
    tx: &mut RequestTransaction,
    purpose: Purpose,
) -> Result<BTreeSet<String>, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let saved: Vec<String> =
        sqlx::query_scalar("SELECT origin FROM service_origins WHERE purpose=$1")
            .bind(purpose.name())
            .fetch_all(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let mut result = managed(purpose);
    result.extend(saved);
    Ok(result)
}
#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
struct Selection {
    #[serde(default)]
    purpose: Purpose,
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::service_access::begin(&db, &headers, &Method::GET).await?;
    let Query(selection) = Query::<Selection>::try_from_uri(&uri).map_err(|_| invalid())?;
    let managed = managed(selection.purpose);
    let rows = values(&mut tx, selection.purpose)
        .await?
        .into_iter()
        .map(|origin| json!({"host_managed":managed.contains(&origin),"origin":origin}))
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(rows)))
}
async fn admin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = crate::service_access::begin(db, headers, method).await?;
    if !tx.session.admin || tx.session.device != Device::Browser {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die Serververwaltung.",
        ));
    }
    Ok(tx)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Origin {
    #[serde(default)]
    purpose: Purpose,
    origin: String,
    #[serde(default)]
    allow_plaintext: bool,
}
const PROVIDER_SHAPE: &str = "Bitte eine Adresse wie https://anbieter.example oder, im eigenen Netz, http://10.0.0.5:11434 angeben, ohne Pfad, Zugangsdaten und Anker.";
const PROVIDER_PLAINTEXT: &str = "Eine http://-Adresse ist unverschlüsselt. Sie wird erst nach ausdrücklicher Erlaubnis freigegeben: allow_plaintext muss gesetzt sein.";
const PROVIDER_NETWORK: &str = "Diese Anbieteradresse ist nicht erreichbar oder nicht erlaubt: Der Server selbst (localhost, 127.0.0.1), link-lokale und Multicast-Adressen bleiben gesperrt. Nimm die Netzadresse des Rechners, auf dem das Modell läuft, etwa http://10.0.0.5:11434.";
pub(crate) async fn change(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    admin(&db, request.headers(), &method)
        .await?
        .commit()
        .await?;
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Origin = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.origin.is_empty() || body.origin.chars().count() > 300 {
        return Err(invalid());
    }
    if method == Method::DELETE && managed(body.purpose).contains(&body.origin) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses Ziel wird von der Host-Konfiguration verwaltet.",
        ));
    }
    if method == Method::POST {
        // An SSH target of the Infrastructure app stands beside the HTTPS service targets and is
        // held to the same network boundary.
        if let Some((host, port)) = crate::service_config::ssh_target(&body.origin)
            .filter(|_| matches!(body.purpose, Purpose::Service) && !body.allow_plaintext)
        {
            crate::service_config::addresses(host, port).await?;
        } else if matches!(body.purpose, Purpose::Service)
            && !body.allow_plaintext
            && crate::service_config::scan_range(&body.origin).is_some()
        {
            // A network the Infrastructure app may search: checked as written, nothing to resolve.
        } else {
            // `http://` is approved only on the explicit say-so, for a service target and a provider address alike.
            let plaintext = body.allow_plaintext;
            if matches!(body.purpose, Purpose::Provider) {
                // The refusal says what a provider address must be, not what a remote MCP target must be. The shape is
                // read as if unencrypted were allowed, so that `http://` alone is refused for what it is.
                let url = crate::service_config::url(&body.origin, &body.origin, true)
                    .map_err(|_| ApiError(StatusCode::BAD_REQUEST, PROVIDER_SHAPE))?;
                if url.scheme() == "http" && !plaintext {
                    return Err(ApiError(StatusCode::BAD_REQUEST, PROVIDER_PLAINTEXT));
                }
                crate::service_config::endpoint(&body.origin, &body.origin, plaintext)
                    .await
                    .map_err(|_| ApiError(StatusCode::BAD_REQUEST, PROVIDER_NETWORK))?;
            } else {
                crate::service_config::endpoint(&body.origin, &body.origin, plaintext).await?;
            }
        }
    }
    // Recheck the administrator after DNS, without holding account locks during resolution.
    let mut tx = admin(&db, &headers, &method).await?;
    let actor = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    if method == Method::POST {
        sqlx::query("INSERT INTO service_origins(origin,approved_by,purpose) VALUES($1,$2,$3) ON CONFLICT DO NOTHING")
            .bind(&body.origin).bind(actor).bind(body.purpose.name()).execute(tx.connection()).await?;
    } else {
        sqlx::query("DELETE FROM service_origins WHERE origin=$1 AND purpose=$2")
            .bind(&body.origin)
            .bind(body.purpose.name())
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
