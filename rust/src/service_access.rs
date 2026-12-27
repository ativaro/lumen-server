//! Existing encrypted services and short-lived explicit unlocks, scoped to the current account.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config, service_login,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{
    collections::HashMap,
    sync::{Mutex, OnceLock},
    time::{Duration, Instant},
};
use uuid::Uuid;
use zeroize::Zeroizing;

fn grants() -> &'static Mutex<HashMap<(Uuid, i32), Instant>> {
    static VALUE: OnceLock<Mutex<HashMap<(Uuid, i32), Instant>>> = OnceLock::new();
    VALUE.get_or_init(|| Mutex::new(HashMap::new()))
}
fn key(row: &Value) -> Result<(Uuid, i32), ApiError> {
    Ok((
        row["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        row["revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(invalid)?,
    ))
}
pub(crate) fn unlocked(row: &Value, cfg: &Value) -> Result<bool, ApiError> {
    if cfg["always_on"] == true {
        return Ok(true);
    }
    let mut values = grants().lock().unwrap_or_else(|e| e.into_inner());
    values.retain(|_, until| *until > Instant::now());
    Ok(values.contains_key(&key(row)?))
}
fn grant(row: &Value) -> Result<(), ApiError> {
    let (id, revision) = key(row)?;
    let mut values = grants().lock().unwrap_or_else(|e| e.into_inner());
    values.retain(|(value, _), until| *value != id && *until > Instant::now());
    values.insert((id, revision), Instant::now() + Duration::from_secs(900));
    Ok(())
}
pub(crate) async fn owned(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Value), ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Dienstzugang nicht gefunden.",
        ))?
        .0;
    let cfg = service_config::config(&row)?;
    if service_config::mcp(&cfg) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Verbindung verwendet Remote-MCP-Werkzeuge.",
        ));
    }
    Ok((row, cfg))
}
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("services")).await?;
    // Her connections and her yes to a call: over a desktop only with her own key.
    if method != Method::GET {
        crate::task_approvals::needs_key(&mut tx).await?;
    }
    Ok(tx)
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let values = entries(&mut tx, true).await?;
    tx.commit().await?;
    Ok(Json(values))
}

pub(crate) async fn list_values(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    entries(tx, false).await
}

/// `sent` adds how each token is sent, for the page's form that changes an access only: what
/// `list_values` returns also reaches the model.
async fn entries(tx: &mut RequestTransaction, sent: bool) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for row in rows {
        let cfg = match service_config::config(&row.0) {
            Ok(cfg) => cfg,
            // Listed with the connections (`mcp_connections::metadata`), where it is connected again or removed.
            Err(error) if service_config::broken(&error) => continue,
            Err(error) => return Err(error),
        };
        if service_config::mcp(&cfg) {
            continue;
        }
        let mut value = metadata(&row.0, &cfg)?;
        if sent {
            value["sent"] = json!({"auth":cfg["auth"],"header":cfg["header"],"prefix":cfg["prefix"],
                "text":cfg["lead"].as_str().is_some_and(|lead| !lead.is_empty())});
            if cfg["auth"] == service_login::KIND {
                value["sent"]["token_url"] = cfg["token_url"].clone();
                value["sent"]["scope"] = cfg["scope"].clone();
            }
        }
        values.push(value);
    }
    Ok(json!(values))
}

/// The caller's own service accesses by name and kind only (`lumen_about`); no address, operation,
/// lock state (it lives in the API process) or secret.
pub(crate) async fn names(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for row in rows {
        values.push(match service_config::config(&row.0) {
            Ok(cfg) => {
                let mcp = service_config::mcp(&cfg);
                json!({"name":row.0["title"],"kind":if mcp {"MCP-Verbindung"} else {"Dienstzugang"}})
            }
            Err(error) if service_config::broken(&error) => {
                json!({"name":row.0["title"],"kind":"Dienstzugang","state":error.1})
            }
            Err(error) => return Err(error),
        });
    }
    Ok(json!(values))
}

pub(crate) fn metadata(row: &Value, cfg: &Value) -> Result<Value, ApiError> {
    Ok(
        json!({"id":row["id"],"title":row["title"],"origin":row["origin"],"revision":row["revision"],"revoked":row["revoked"],"always_on":cfg["always_on"],"unlocked":row["revoked"]!=true && unlocked(row,cfg)?,"operations":cfg["operations"]}),
    )
}

fn get_method() -> String {
    "GET".into()
}
fn header_default() -> String {
    "Authorization".into()
}
fn prefix_default() -> String {
    "Token".into()
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Operation {
    id: String,
    title: String,
    #[serde(default = "get_method")]
    method: String,
    path: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Service {
    id: Uuid,
    #[serde(default)]
    revision: i32,
    title: String,
    origin: String,
    /// How the token is sent. Left out: as the access sends it already, a new one as a bearer token.
    #[serde(default)]
    auth: String,
    #[serde(default = "header_default")]
    header: String,
    #[serde(default = "prefix_default")]
    prefix: String,
    /// Text in front of the token in a header of its own (`api_key`), sent verbatim, such as `Token `.
    /// Not `prefix`: every stored access holds `Token` there.
    #[serde(default)]
    lead: String,
    #[serde(default)]
    token_id: String,
    #[serde(default)]
    token_secret: String,
    /// The sign-in of `client_credentials` (`service_login`): where a token is fetched with the ID and secret,
    /// and for what.
    #[serde(default)]
    token_url: String,
    #[serde(default)]
    scope: String,
    #[serde(default)]
    always_on: bool,
    operations: Vec<Operation>,
    /// Keep what was permitted with this access: the same address, the same actions, the same unattended use.
    #[serde(default)]
    keep: bool,
    /// Try a changed key on the service first, and store it only if the service does not refuse it.
    #[serde(default)]
    check: bool,
}
fn bounded(value: &str, max: usize) -> bool {
    !value.is_empty() && value.chars().count() <= max
}
fn name(value: &str, max: usize) -> bool {
    bounded(value, max)
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}
/// Whether a token may travel in a header of this name: a plain name, and none that the request sets
/// itself or that steers the connection.
pub(crate) fn token_header(value: &str) -> bool {
    let lower = value.to_ascii_lowercase();
    name(value, 64)
        && value.starts_with(|c: char| c.is_ascii_alphabetic())
        && ![
            "host",
            "connection",
            "content-length",
            "content-type",
            "transfer-encoding",
            "accept",
            "accept-encoding",
            "upgrade",
            "te",
            "trailer",
        ]
        .contains(&lower.as_str())
        && !lower.starts_with("sec-")
        && !lower.starts_with("proxy-")
}
pub(crate) fn valid_path(value: &str) -> bool {
    let Ok(decoded) = percent_encoding::percent_decode_str(value).decode_utf8() else {
        return false;
    };
    bounded(value, 500)
        && decoded.starts_with('/')
        && !decoded.starts_with("//")
        && !decoded.contains(['\\', '#'])
        && !decoded.chars().any(|c| c.is_whitespace() || c.is_control())
        && !decoded.split(['/', '?']).any(|s| matches!(s, "." | ".."))
}
impl Service {
    fn validate(&self) -> Result<(), ApiError> {
        service_config::url(&self.origin, &self.origin, false)?;
        if self.revision < 0
            || self.revision == i32::MAX
            || !bounded(&self.title, 100)
            || self.origin.len() > 300
            || !matches!(
                self.auth.as_str(),
                "" | "bearer" | "api_key" | "token_pair" | service_login::KIND
            )
            || self.auth != service_login::KIND
                && !(self.token_url.is_empty() && self.scope.is_empty())
            || self.scope.len() > 1000
            || !self.scope.bytes().all(|b| (32..=126).contains(&b))
            || !token_header(&self.header)
            || !name(&self.prefix, 30)
            || !self.lead.is_empty() && self.auth != "api_key"
            || self.lead.len() > 4000
            || !self.lead.bytes().all(|b| (32..=126).contains(&b))
            || self.token_id.chars().count() > 4000
            || self.token_secret.chars().count() > 4000
            || self.operations.is_empty()
            || self.operations.len() > 20
            || self.operations.iter().any(|op| {
                !name(&op.id, 60)
                    || !bounded(&op.title, 100)
                    || !matches!(
                        op.method.as_str(),
                        "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
                    )
                    || !valid_path(&op.path)
            })
            || self
                .operations
                .iter()
                .map(|op| &op.id)
                .collect::<std::collections::HashSet<_>>()
                .len()
                != self.operations.len()
        {
            return Err(invalid());
        }
        if self.auth == service_login::KIND
            && (self.token_url.len() > 500
                || crate::mcp_oauth_protocol::origin(&self.token_url).is_err())
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Bitte die Adresse der Anmeldung als vollständige https-Adresse angeben.",
            ));
        }
        Ok(())
    }
}

const REFUSED: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Der Dienst hat den Schlüssel nicht angenommen. Der bisherige bleibt gespeichert.",
);
const SILENT: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Der Dienst hat nicht geantwortet, der Schlüssel ließ sich nicht prüfen. Der bisherige bleibt gespeichert.",
);
const NO_READ: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Dieser Zugang hat keine lesende Aktion, mit der sich der Schlüssel prüfen lässt. Der bisherige bleibt gespeichert.",
);
const SHUT: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Der Zugang ist gesperrt, der Schlüssel ließ sich nicht prüfen. Der bisherige bleibt gespeichert.",
);
pub(crate) const HELD: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Das System ist gesperrt oder der Not-Aus ist an, deshalb wurde nichts gesendet. Der bisherige Schlüssel bleibt gespeichert.",
);
fn changed() -> ApiError {
    ApiError(StatusCode::CONFLICT, "Dienstzugang inzwischen geändert.")
}

/// Whether a system of the Infrastructure app reaches this access (as its way or its Lesezugang), whether
/// one of them is locked, and the certificate held fast for it.
async fn used_by(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(bool, bool, Option<String>), ApiError> {
    Ok(sqlx::query_as("SELECT count(*)>0,coalesce(bool_or(locked),false),max(pin) FROM infrastructure_systems WHERE user_id=lumen_uid() AND (service_id=$1 OR reader->>'service_id'=$1::text)")
        .bind(id)
        .fetch_one(tx.connection())
        .await?)
}

/// One read with `cfg` before it is stored: `accepted`, or `unclear` where the answer is not the
/// service's data (a sign-in page answers any key). Only this word leaves here.
pub(crate) async fn try_key(cfg: &Value, pin: Option<&str>) -> Result<&'static str, ApiError> {
    let op = cfg["operations"]
        .as_array()
        .and_then(|ops| ops.iter().find(|op| op["method"] == "GET"))
        .ok_or(NO_READ)?;
    let call = json!({"operation":op["id"],"body":{}});
    match crate::service_decision::send_held(cfg, &call, pin).await {
        Ok((401 | 403, _)) => Err(REFUSED),
        Ok((200..=299, value)) if value.get("page").is_none() => Ok("accepted"),
        Ok(_) => Ok("unclear"),
        // What a sign-in answered has its own sentence.
        Err(failed) if failed.error.0 == StatusCode::FAILED_DEPENDENCY => Err(failed.error),
        Err(_) => Err(SILENT),
    }
}

/// What a save would store, decided under the caller's lock before anything is sent or written.
struct Plan {
    value: Value,
    old: Option<Value>,
    storage: String,
    /// The same access at the same address with the same actions and unattended use, not revoked.
    same: bool,
    /// The key or the way it is sent differs from what is stored.
    new_key: bool,
    /// Usable now without the passphrase, or new.
    open: bool,
}

async fn plan(tx: &mut RequestTransaction, body: &Service) -> Result<Plan, ApiError> {
    let user = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(user.to_string())
        .execute(tx.connection())
        .await?;
    service_config::approved(tx, &body.origin).await?;
    let old:Option<(SqlJson<Value>,String)>=sqlx::query_as("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)),data_owner::text FROM service_access s WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(body.id).fetch_optional(tx.connection()).await?;
    let previous = old
        .as_ref()
        .map(|(row, _)| service_config::config(&row.0))
        .transpose()?;
    if previous.as_ref().is_some_and(service_config::mcp)
        || old.as_ref().map_or(body.revision != 0, |(row, _)| {
            row.0["revision"] != body.revision
        })
    {
        return Err(changed());
    }
    let owner = crate::file_upload::Owner(user, None);
    let storage = old.as_ref().map_or_else(|| owner.sql(), |(_, s)| s.clone());
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(&storage)
        .execute(tx.connection())
        .await?;
    let auth = if body.auth.is_empty() {
        "bearer"
    } else {
        &body.auth
    };
    let mut value = json!({"id":body.id,"user_id":user,"data_owner":old.as_ref().map_or_else(||json!(owner.key()),|(row,_)|row.0["data_owner"].clone()),
        "title":body.title,"origin":body.origin,"auth":auth,"header":body.header,"prefix":body.prefix,"lead":body.lead,"token_id":body.token_id,"token_secret":body.token_secret,"token_url":body.token_url,"scope":body.scope,"always_on":body.always_on,"operations":body.operations});
    let row = old.map(|(row, _)| row.0);
    let open = match (&row, &previous) {
        (Some(row), Some(previous)) if row["revoked"] != true => unlocked(row, previous)?,
        _ => true,
    };
    if let Some(previous) = &previous {
        // An access stored without `lead` has none.
        if body.auth.is_empty() {
            for k in ["auth", "header", "prefix", "lead", "token_url", "scope"] {
                value[k] = json!(previous[k].as_str().unwrap_or_default());
            }
        }
        let moved = previous["origin"] != value["origin"];
        if moved && used_by(tx, body.id).await?.0 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Ein System in der Infrastruktur benutzt diesen Zugang. Für eine andere Adresse das System mit einem neuen Zugang anlegen.",
            ));
        }
        // A stored token, ID and text before the token go to the address they were entered for, and to no other.
        if moved && body.auth.is_empty() && !value["lead"].as_str().unwrap_or_default().is_empty() {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Für eine andere Adresse bitte den Text vor dem Token neu eingeben.",
            ));
        }
        let other_sign_in = previous["token_url"].as_str().unwrap_or_default()
            != value["token_url"].as_str().unwrap_or_default();
        if value["token_secret"] == "" {
            // The secret goes to the sign-in it was entered for, and a sign-in's secret never to the service.
            if other_sign_in {
                return Err(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Für eine andere Anmeldung bitte das Geheimnis neu eingeben.",
                ));
            }
            if moved {
                return Err(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Für eine andere Adresse bitte den Token neu eingeben.",
                ));
            }
            // Unattended use is opened only by who can use the access now, or knows its token.
            if !open && body.always_on && previous["always_on"] != true {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Der Zugang ist gesperrt. Erst entsperren oder den Token neu eingeben.",
                ));
            }
            value["token_secret"] = previous["token_secret"].clone();
        }
        if value["token_id"] == "" && !moved && !other_sign_in {
            value["token_id"] = previous["token_id"].clone();
        }
    }
    let secret = value["token_secret"].as_str().ok_or_else(invalid)?;
    let token_id = value["token_id"].as_str().unwrap_or_default();
    if secret.len() < 8
        || ((value["auth"] == "token_pair" || value["auth"] == service_login::KIND)
            && token_id.is_empty())
        || secret
            .bytes()
            .chain(token_id.bytes())
            .any(|b| !(32..=126).contains(&b))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.",
        ));
    }
    service_config::approved_access(tx, &value).await?;
    if row.as_ref().is_none_or(|row| row["revoked"] == true) {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM service_access WHERE user_id=lumen_uid() AND NOT revoked",
        )
        .fetch_one(tx.connection())
        .await?;
        if count >= 50 {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Maximal 50 aktive Dienstzugänge.",
            ));
        }
    }
    let differs = |previous: &Value, k: &&str| {
        previous[*k].as_str().unwrap_or_default() != value[*k].as_str().unwrap_or_default()
    };
    let new_key = previous.as_ref().is_none_or(|previous| {
        [
            "origin",
            "auth",
            "header",
            "prefix",
            "lead",
            "token_id",
            "token_secret",
            "token_url",
            "scope",
        ]
        .iter()
        .any(|k| differs(previous, k))
    });
    let same = row.as_ref().is_some_and(|row| row["revoked"] != true)
        && previous.as_ref().is_some_and(|previous| {
            ["origin", "operations", "always_on"]
                .iter()
                .all(|k| previous[*k] == value[*k])
                && !differs(previous, &"token_url")
        });
    Ok(Plan {
        value,
        old: row,
        storage,
        same,
        new_key,
        open,
    })
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        65536,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Service = serde_json::from_value(value).map_err(|_| invalid())?;
    body.validate()?;
    let mut tried = None;
    if body.check {
        let mut tx = begin(&db, &headers, &method).await?;
        let planned = plan(&mut tx, &body).await?;
        if planned.new_key {
            // A locked access is not used; a token typed now is the person's to send.
            if !planned.open && body.token_secret.is_empty() {
                return Err(SHUT);
            }
            let (used, locked, pin) = used_by(&mut tx, body.id).await?;
            if used && (locked || crate::infrastructure_changes::stopped(&mut tx).await?) {
                return Err(HELD);
            }
            // Neither a transaction nor a place for reading request bodies waits on the service.
            tx.commit().await?;
            drop(slot);
            let seen = try_key(&planned.value, pin.as_deref()).await?;
            tried = Some((seen, planned.value));
        }
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let Plan {
        mut value,
        old,
        storage,
        same,
        open,
        ..
    } = plan(&mut tx, &body).await?;
    // Only what was tried is stored.
    if tried.as_ref().is_some_and(|(_, sent)| *sent != value) {
        return Err(changed());
    }
    // Permissions, waiting requests and event inputs name the revision: it stays where what they
    // were given for stays.
    let revision = if body.keep && same {
        body.revision
    } else {
        body.revision + 1
    };
    value["revision"] = json!(revision);
    service_config::prepare(&mut tx).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5,$6) ON CONFLICT(id) DO UPDATE SET title=excluded.title,origin=excluded.origin,config_cipher=excluded.config_cipher,revision=excluded.revision,revoked=false WHERE service_access.user_id=lumen_uid() AND service_access.revision=$7 RETURNING to_jsonb(service_access)")
        .bind(body.id).bind(storage).bind(&body.title).bind(&body.origin).bind(service_config::encrypt(&value)?).bind(revision).bind(body.revision).fetch_optional(tx.connection()).await
        .map_err(|error| crate::task_read::policy(error, "Keine Berechtigung für diesen Dienstzugang."))?
        .ok_or_else(changed)?;
    tx.commit().await?;
    // Entering nothing new unlocks nothing.
    if old.is_none_or(|old| old["revoked"] == true) || open || !body.token_secret.is_empty() {
        grant(&row.0)?;
    }
    let mut shown = metadata(&row.0, &value)?;
    if let Some((seen, _)) = tried {
        shown["checked"] = json!(seen);
    }
    Ok(Json(shown))
}

/// Whether the token and ID of `cfg` may be stored by an exchange, or sent to try them.
pub(crate) fn exchangeable(cfg: &Value) -> Result<(), ApiError> {
    let secret = cfg["token_secret"].as_str().unwrap_or_default();
    let token = cfg["token_id"].as_str().unwrap_or_default();
    if !(8..=4000).contains(&secret.chars().count())
        || token.chars().count() > 4000
        || ((cfg["auth"] == "token_pair" || cfg["auth"] == service_login::KIND) && token.is_empty())
        || secret
            .bytes()
            .chain(token.bytes())
            .any(|b| !(32..=126).contains(&b))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.",
        ));
    }
    Ok(())
}

/// A new credential for one of the caller's service accesses, taken as `save` takes it: everything
/// else of the access stays, and neither the old nor the new value is returned.
pub(crate) async fn replace_secret(
    tx: &mut RequestTransaction,
    id: Uuid,
    secret: &str,
    token_id: Option<&str>,
    keep: bool,
) -> Result<(), ApiError> {
    let old:Option<(SqlJson<Value>,String)>=sqlx::query_as("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)),data_owner::text FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let (SqlJson(row), storage) = old.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Dienstzugang nicht gefunden.",
    ))?;
    let mut value = service_config::config(&row)?;
    if service_config::mcp(&value) {
        return Err(invalid());
    }
    value["token_secret"] = json!(secret);
    if let Some(token) = token_id {
        value["token_id"] = json!(token);
    }
    exchangeable(&value)?;
    let was = row["revision"]
        .as_i64()
        .and_then(|v| i32::try_from(v).ok())
        .filter(|v| *v < i32::MAX)
        .ok_or_else(invalid)?;
    let revision = was + i32::from(!keep);
    value["revision"] = json!(revision);
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(&storage)
        .execute(tx.connection())
        .await?;
    service_config::prepare(tx).await?;
    let saved:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE service_access SET config_cipher=$2,revision=$3 WHERE id=$1 AND user_id=lumen_uid() AND revision=$4 RETURNING to_jsonb(service_access)")
        .bind(id).bind(service_config::encrypt(&value)?).bind(revision).bind(was).fetch_optional(tx.connection()).await?;
    // Not unlocked by this: an access that needs its owner's unlock still does.
    saved.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Dienstzugang inzwischen geändert.",
    ))?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Unlock {
    password: String,
}

pub(crate) async fn unlock(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Unlock = serde_json::from_value(value).map_err(|_| invalid())?;
    let password = Zeroizing::new(body.password);
    if password.chars().count() > 512 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let (initial, _) = owned(&mut tx, id).await?;
    let user = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let digest = Sha256::digest(format!("service-unlock:{user}").as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let attempts:i32=sqlx::query_scalar("INSERT INTO login_limits VALUES($1,1,now()+interval '10 minutes') ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN login_limits.until<now() THEN 1 ELSE login_limits.attempts+1 END,until=CASE WHEN login_limits.until<now() THEN now()+interval '10 minutes' ELSE login_limits.until END RETURNING attempts")
        .bind(digest).fetch_one(tx.connection()).await?;
    let encoded: Option<String> =
        sqlx::query_scalar("SELECT password_hash FROM users WHERE id=$1 AND active")
            .bind(user)
            .fetch_optional(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    if attempts > 10 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Versuche. Bitte in zehn Minuten erneut versuchen.",
        ));
    }
    if !crate::passwords::verify(
        crate::passwords::turn().await?,
        encoded.ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Passphrase nicht bestätigt.",
        ))?,
        password,
    )
    .await?
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Passphrase nicht bestätigt.",
        ));
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let (row, _) = owned(&mut tx, id).await?;
    if row["revision"] != initial["revision"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dienstzugang inzwischen geändert.",
        ));
    }
    tx.commit().await?;
    grant(&row)?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE).await?;
    // Disconnecting forgets a sign-in: tokens and an own client's secret do not outlive it.
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    // Unreadable entries are still disconnected.
    if let Some(mut cfg) = row.and_then(|row| service_config::config(&row.0).ok())
        && cfg["oauth_data"].as_object().is_some_and(|v| !v.is_empty())
    {
        cfg["oauth_data"] = json!({});
        sqlx::query("UPDATE service_access SET config_cipher=$2 WHERE id=$1")
            .bind(id)
            .bind(service_config::encrypt(&cfg)?)
            .execute(tx.connection())
            .await?;
    }
    let changed =
        sqlx::query("UPDATE service_access SET revoked=true WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    tx.commit().await?;
    if changed > 0 {
        service_login::drop_token(id);
        grants()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .retain(|(value, _), _| *value != id);
    }
    Ok(Json(json!({"ok":true})))
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_path_names_the_address_it_is_sent_to() {
        for path in [
            "/a/../b",
            "/a/..?x=1",
            "/a/%2E%2e?x=1",
            "/a/.?x",
            "//b",
            "/a#b",
        ] {
            assert!(!super::valid_path(path), "{path}");
        }
        for path in ["/a/b?x=1", "/a..b/.well-known?next=/c", "/"] {
            assert!(super::valid_path(path), "{path}");
        }
    }
}
