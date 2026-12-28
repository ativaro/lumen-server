//! Account-owned, opt-in UI preferences. They never carry authorization or credentials.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    #[serde(
        default,
        deserialize_with = "language",
        skip_serializing_if = "Option::is_none"
    )]
    language: Option<Language>,
    #[serde(default = "appearance")]
    appearance: Appearance,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Language {
    De,
    En,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Appearance {
    Glass,
    Graphite,
    Atelier,
    Midnight,
    Clear,
    System,
}
// A missing field leaves the choice alone. An explicit value must still be a supported language.
fn language<'de, D: serde::Deserializer<'de>>(value: D) -> Result<Option<Language>, D::Error> {
    Language::deserialize(value).map(Some)
}
fn appearance() -> Appearance {
    Appearance::Glass
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    revision: i32,
    enabled: bool,
    profile: Profile,
}

/// Python never admitted Lumen app or mobile sessions to the account preferences.
pub(crate) fn browser(tx: &RequestTransaction) -> Result<(), ApiError> {
    match tx.session.device {
        Device::Browser => Ok(()),
        Device::Mobile(_) => Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
        )),
        Device::Desktop { .. } => Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
        )),
        Device::Paired(_) | Device::Worker => Err(crate::access::Error::Scope.into()),
    }
}
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    bridge: bool,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        return Ok(db.begin_device(headers, "preferences_sync").await?);
    }
    let tx = db.begin(headers, method, Scope::Profile).await?;
    browser(&tx)?;
    Ok(tx)
}
async fn value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('profile',profile,'enabled',enabled,'revision',revision) FROM sync_preferences WHERE user_id=$1")
        .bind(tx.session.id).fetch_optional(tx.connection()).await?;
    Ok(row.map_or_else(
        || json!({"profile":{"appearance":"glass"},"enabled":false,"revision":0}),
        |row| row.0,
    ))
}

pub(crate) async fn read(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let bridge = uri.path().starts_with("/bridge/");
    let mut tx = begin(&db, &headers, &Method::GET, bridge).await?;
    let mut result = value(&mut tx).await?;
    // Lumen Desktop takes a profile only with a language: the one that holds for the account, without storing it.
    if bridge && result["profile"]["language"].is_null() {
        let english = crate::english::chosen(&mut tx).await?;
        result["profile"]["language"] = json!(if english { "en" } else { "de" });
    }
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn write(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let bridge = request.uri().path().starts_with("/bridge/");
    let method = request.method().clone();
    begin(&db, request.headers(), &method, bridge)
        .await?
        .commit()
        .await?;
    let (headers, value, _slot) = crate::notes::body(request, 16 * 1024).await?;
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 {
        return Err(invalid());
    }
    let profile = serde_json::to_value(&body.profile).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &method, bridge).await?;
    let user = tx.session.id;
    let saved: Option<SqlJson<Value>> = if body.revision == 0 {
        sqlx::query_scalar("INSERT INTO sync_preferences(profile,enabled,user_id) VALUES($1,$2,$3) ON CONFLICT(user_id) DO NOTHING RETURNING jsonb_build_object('profile',profile,'enabled',enabled,'revision',revision)")
            .bind(SqlJson(&profile)).bind(body.enabled).bind(user).fetch_optional(tx.connection()).await?
    } else {
        sqlx::query_scalar("UPDATE sync_preferences SET profile=profile || $1::jsonb,enabled=$2,revision=revision+1 WHERE user_id=$3 AND revision=$4 RETURNING jsonb_build_object('profile',profile,'enabled',enabled,'revision',revision)")
            .bind(SqlJson(&profile)).bind(body.enabled).bind(user).bind(body.revision).fetch_optional(tx.connection()).await?
    };
    let saved = saved.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Einstellungen wurden inzwischen geändert. Bitte erneut laden.",
    ))?;
    tx.commit().await?;
    Ok(Json(saved.0))
}
