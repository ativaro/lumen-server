//! Revision-bound incoming events for one explicitly selected own service.
use crate::{
    access::{Database, Error, RequestTransaction},
    api::{ApiError, invalid},
    code_library::{Route, begin, identity, principal},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

const MAX_CURRENT_EVENTS: i64 = 5000;
const MAX_RETAINED_EVENTS: i64 = 20000;
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dienst inzwischen geändert. Neu laden.",
);
const KEY: ApiError = ApiError(StatusCode::UNAUTHORIZED, "Ungültiger Ereignisschlüssel.");

/// Samples selected by saved or unfinished v3 automations stay available for deduplication.
const PROTECTED: &str = "SELECT coalesce(array_agg(DISTINCT sample::uuid),'{}') FROM (SELECT ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb->'trigger'->>'sample_id' AS sample FROM code_library e WHERE NOT e.archived AND e.definition ? 'flow' AND (e.definition->>'flow')::jsonb->'version'='3'::jsonb UNION ALL SELECT (b.value->'plan'->'nodes'->0->>'config')::jsonb->'trigger'->>'sample_id' FROM code_block_runs b WHERE b.state NOT IN ('completed','cancelled') AND b.value->'plan'->'version'='3'::jsonb) samples WHERE coalesce(sample,'')<>''";

async fn lock(tx: &mut RequestTransaction, service: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("code-service:{service}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn binding(tx: &mut RequestTransaction, service: &Value) -> Result<(i32, String), ApiError> {
    let id: Uuid = service["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let row: Option<(i32, i32, String)> = sqlx::query_as(
        "SELECT revision,service_revision,token_hash FROM code_service_inputs WHERE service_id=$1 FOR SHARE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    match row {
        Some((revision, current, hash)) if service["revision"] == current => Ok((revision, hash)),
        _ => Err(ApiError(
            StatusCode::CONFLICT,
            "Den Ereigniseingang dieser Dienstfassung zuerst einrichten.",
        )),
    }
}

fn hex_digest(token: &str) -> String {
    ring::digest::digest(&ring::digest::SHA256, token.as_bytes())
        .as_ref()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn detail(status: StatusCode, detail: String) -> Response {
    (
        status,
        [("cache-control", "no-store")],
        Json(json!({ "detail": detail })),
    )
        .into_response()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Setup {
    revision: i64,
}

pub(crate) async fn setup(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(crate::access::Scope::Profile),
        "code",
    )
    .await?;
    let id = identity(&id)?;
    let body: Setup = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::ServiceSetup).await?;
    principal(&mut tx).await?;
    let (service, _) = crate::service_access::owned(&mut tx, id).await?;
    if service["revision"] != body.revision {
        return Err(CHANGED);
    }
    lock(&mut tx, id).await?;
    let retained: i64 =
        sqlx::query_scalar("SELECT count(*) FROM code_service_events WHERE service_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if retained >= MAX_RETAINED_EVENTS {
        return Ok(detail(
            StatusCode::CONFLICT,
            format!(
                "Die Aufbewahrung dieses Dienstes ist voll. Betroffene Automationen pausieren und ältere Meldungen ausdrücklich unter /api/code-library/service-inputs/{id}/events entfernen."
            ),
        ));
    }
    let token = {
        use base64::Engine;
        use ring::rand::SecureRandom;
        let mut bytes = [0; 32];
        ring::rand::SystemRandom::new()
            .fill(&mut bytes)
            .map_err(|_| invalid())?;
        base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
    };
    sqlx::query("INSERT INTO code_service_inputs(service_id,owner_id,service_revision,token_hash) VALUES($1,$2,$3,$4) ON CONFLICT(service_id) DO UPDATE SET service_revision=excluded.service_revision,token_hash=excluded.token_hash,revision=code_service_inputs.revision+1")
        .bind(id).bind(tx.session.id).bind(i32::try_from(body.revision).map_err(|_| invalid())?)
        .bind(hex_digest(&token)).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!({"path":format!("/api/code-library/service-events/{id}"),"token":token,"authorization":"Bearer","service_revision":body.revision,"warning":"Diesen Schlüssel nur im gewählten Dienst hinterlegen. Er wird nur jetzt angezeigt. Erneutes Einrichten entzieht den bisherigen Schlüssel."})).into_response())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Clear {
    revision: i64,
    confirm_discard_history: bool,
}

pub(crate) async fn clear(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(crate::access::Scope::Profile),
        "code",
    )
    .await?;
    let id = identity(&id)?;
    let body: Clear = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    if !body.confirm_discard_history {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Das endgültige Entfernen älterer Meldungen ausdrücklich bestätigen; auch unverarbeitete Meldungen können betroffen sein.",
        ));
    }
    let mut tx = begin(&db, &headers, &Method::DELETE, &uri, Route::ServiceClear).await?;
    principal(&mut tx).await?;
    let (service, _) = crate::service_access::owned(&mut tx, id).await?;
    if service["revision"] != body.revision {
        return Err(CHANGED);
    }
    lock(&mut tx, id).await?;
    let active: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_block_triggers t JOIN code_library e ON e.id=t.entry_id WHERE t.enabled AND e.definition->>'flow' IS NOT NULL AND (e.definition->>'flow')::jsonb->'nodes'->0->>'config' IS NOT NULL AND ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb->'trigger'->>'service_id'=$1)")
        .bind(id.to_string()).fetch_one(tx.connection()).await?;
    if active {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die betroffenen Automationen zuerst pausieren. Danach alte Meldungen ausdrücklich entfernen.",
        ));
    }
    let (revision, _) = binding(&mut tx, &service).await?;
    let protected: Vec<Uuid> = sqlx::query_scalar(PROTECTED)
        .fetch_one(tx.connection())
        .await?;
    let removed = sqlx::query("DELETE FROM code_service_events WHERE service_id=$1 AND input_revision<$2 AND NOT id=ANY($3::uuid[])")
        .bind(id).bind(revision).bind(&protected).execute(tx.connection()).await?.rows_affected();
    let retained: Vec<Uuid> = sqlx::query_scalar(PROTECTED)
        .fetch_one(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(
        json!({"removed":removed,"retained_samples":retained.len(),"history":"Aktuelle Ereigniskennungen bleiben zur Deduplizierung erhalten. Für einen neuen Eingang den Schlüssel ausdrücklich erneut einrichten. Entfernte historische Quellmeldungen sind nicht erneut lesbar."}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Event {
    id: String,
    #[serde(default)]
    event: String,
    text: String,
}

fn header(text: &str, limit: usize) -> bool {
    text.chars().count() <= limit && !text.chars().any(|c| c < '\u{20}')
}

/// The single bearer-only route has no cookie authority and accepts no arbitrary URL.
pub(crate) async fn receive(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: axum::body::Bytes,
) -> Result<Response, ApiError> {
    let authorization = headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let shaped = id.len() == 36 && id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-');
    if !(shaped && authorization.starts_with("Bearer "))
        && headers.get("origin").and_then(|v| v.to_str().ok()) != Some(db.origin())
    {
        return Err(Error::Origin.into());
    }
    let id = identity(&id)?;
    let body: Event = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if body.id.is_empty()
        || !header(&body.id, 160)
        || !header(&body.event, 160)
        || body.text.chars().count() > 16000
        || body.text.contains('\0')
    {
        return Err(invalid());
    }
    if std::env::var("LUMEN_CODE_EVENTS").unwrap_or_else(|_| "true".into()) != "true" {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Ereigniseingang wird gerade gewartet. Mit derselben Ereigniskennung erneut versuchen.",
        ));
    }
    let token = authorization
        .strip_prefix("Bearer ")
        .filter(|_| (32..=200).contains(&authorization.chars().count()))
        .ok_or(KEY)?;
    let (mut tx, hash) = db.service_event(id, token).await.map_err(|e| match e {
        Error::Database => ApiError::from(e),
        _ => KEY,
    })?;
    let (service, _) = crate::service_access::owned(&mut tx, id).await?;
    lock(&mut tx, id).await?;
    let (revision, current) = binding(&mut tx, &service).await?;
    if !bool::from(subtle::ConstantTimeEq::ct_eq(
        current.as_bytes(),
        hash.as_bytes(),
    )) {
        return Err(KEY);
    }
    let payload = json!({"text": body.text});
    let previous: Option<(Uuid, String, sqlx::types::Json<Value>)> = sqlx::query_as("SELECT id,event,payload FROM code_service_events WHERE service_id=$1 AND service_revision=$2 AND input_revision=$3 AND external_id=$4")
        .bind(id).bind(service["revision"].as_i64().ok_or_else(invalid)? as i32).bind(revision).bind(&body.id)
        .fetch_optional(tx.connection()).await?;
    if let Some((previous, event, stored)) = previous {
        if event != body.event || stored.0 != payload {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Ereigniskennung wurde bereits anders verwendet.",
            ));
        }
        tx.commit().await?;
        return Ok(Json(json!({"id":previous,"accepted":true,"duplicate":true})).into_response());
    }
    let (all, current): (i64, i64) = sqlx::query_as("SELECT count(*),count(*) FILTER(WHERE input_revision=$1) FROM code_service_events WHERE service_id=$2")
        .bind(revision).bind(id).fetch_one(tx.connection()).await?;
    if all >= MAX_RETAINED_EVENTS {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Die Aufbewahrung dieses Dienstes ist voll. Automationen pausieren und ältere Meldungen ausdrücklich entfernen.",
        ));
    }
    if current >= MAX_CURRENT_EVENTS {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Der Ereigniseingang ist voll. Automationen pausieren, Ereignisse prüfen und den Eingang ausdrücklich mit neuem Schlüssel einrichten.",
        ));
    }
    let event = Uuid::new_v4();
    sqlx::query("INSERT INTO code_service_events(id,service_id,owner_id,service_revision,input_revision,external_id,event,payload) VALUES($1,$2,$3,$4,$5,$6,$7,$8)")
        .bind(event).bind(id).bind(tx.session.id).bind(service["revision"].as_i64().ok_or_else(invalid)? as i32)
        .bind(revision).bind(&body.id).bind(&body.event).bind(sqlx::types::Json(&payload))
        .execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!({"id":event,"accepted":true,"duplicate":false})).into_response())
}
