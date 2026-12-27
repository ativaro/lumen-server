//! Personal, explicitly delegated remote MCP connections: create/edit and context grants.
//! Listing stays in `mcp_connections`; task-time checks remain with the transport owners.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    mcp_desktop, service_config,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

const LIMIT: usize = 16;
macro_rules! rows {
    ($tail:literal) => {
        concat!(
            "SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s ",
            $tail
        )
    };
}

fn yes() -> bool {
    true
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Connection {
    id: Uuid,
    #[serde(default)]
    revision: i32,
    title: String,
    #[serde(default)]
    url: Option<String>,
    #[serde(default)]
    headers: Option<BTreeMap<String, String>>,
    #[serde(default = "yes")]
    enabled: bool,
    #[serde(default)]
    allow_plaintext: Option<bool>,
    allow_tools: bool,
    /// The rights the sign-in asks for; empty: everything the service names. Left out: as before.
    #[serde(default)]
    scopes: Option<Vec<String>>,
    #[serde(default)]
    oauth: Option<bool>,
    /// A program on the person's computer instead of an endpoint.
    #[serde(default)]
    program: Option<Pick>,
    /// The directory entry this connection was set up from, where it asked for something: the directory finds
    /// the connection again by it. Kept while the address stays.
    #[serde(default)]
    entry: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pick {
    device: Uuid,
    id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Projects {
    revision: i32,
    project_ids: Vec<Uuid>,
    #[serde(default)]
    allow_tools: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Contexts {
    revision: i32,
    ids: Vec<Uuid>,
    #[serde(default)]
    allow_tools: bool,
}

fn bad(detail: &'static str) -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, detail)
}

fn conflict(detail: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, detail)
}

/// Python truthiness of stored configuration values.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(v) => v.as_f64().is_some_and(|v| v != 0.0),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}

fn alias(id: &str) -> String {
    let simple = id.replace('-', "");
    format!("m_{}", simple.get(..12).unwrap_or(&simple))
}

/// The full endpoint is a secret; validation errors never reproduce it.
async fn endpoint(
    tx: &mut RequestTransaction,
    value: &str,
    plaintext: bool,
) -> Result<(String, (String, u16)), ApiError> {
    let rejected = || bad("Bitte einen erlaubten Remote-MCP-Endpunkt angeben.");
    let start = value.find("://").ok_or_else(rejected)?;
    let rest = &value[start + 3..];
    let netloc = &rest[..rest.find(['/', '?', '#']).unwrap_or(rest.len())];
    let origin = format!("{}://{netloc}", value[..start].to_ascii_lowercase());
    let url = service_config::url(value, &origin, plaintext).map_err(|_| rejected())?;
    if !service_config::allowed(tx).await?.contains(&origin) {
        return Err(rejected());
    }
    let host = url
        .host_str()
        .ok_or_else(rejected)?
        .trim_matches(['[', ']']);
    let port = url.port_or_known_default().ok_or_else(rejected)?;
    Ok((origin, (host.to_owned(), port)))
}

fn header_values(values: BTreeMap<String, String>) -> Result<Value, ApiError> {
    const RESERVED: [&str; 16] = [
        "host",
        "connection",
        "content-length",
        "transfer-encoding",
        "upgrade",
        "te",
        "trailer",
        "proxy-authorization",
        "proxy-authenticate",
        "keep-alive",
        "accept",
        "content-type",
        "mcp-session-id",
        "mcp-protocol-version",
        "last-event-id",
        "origin",
    ];
    let mut names = BTreeSet::new();
    for (name, value) in &values {
        let lower = name.to_ascii_lowercase();
        if !(1..=64).contains(&name.len())
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+.^_`|~-".contains(&b))
            || RESERVED.contains(&lower.as_str())
            || !names.insert(lower)
            || !(1..=4096).contains(&value.chars().count())
            || value.chars().any(|c| !(' '..='~').contains(&c))
        {
            return Err(bad(
                "Bitte gültige, eindeutige Authentifizierungsheader angeben.",
            ));
        }
    }
    Ok(json!(values))
}

async fn metadata(
    tx: &mut RequestTransaction,
    row: &Value,
    cfg: &Value,
) -> Result<Value, ApiError> {
    let allowed = service_config::allowed(tx).await?;
    let computer = cfg["kind"] == mcp_desktop::KIND;
    let mut value = json!({"id":row["id"],"title":row["title"],"origin":row["origin"],"revision":row["revision"],
        "enabled":cfg["enabled"],"has_headers":truthy(&cfg["headers"]),
        "allow_tools":cfg["allow_tools"],"allow_plaintext":cfg["allow_plaintext"],
        "target_approval_required":!computer&&!allowed.contains(row["origin"].as_str().ok_or_else(invalid)?),
        "credential_source":if truthy(&cfg["vault_ref"]){"vault"}else{"stored"},"grant_expires":null,
        "oauth":cfg["oauth"].as_bool().unwrap_or(false),
        "oauth_ready":truthy(&cfg["oauth_data"]["tokens"]),"scopes":cfg["scopes"]});
    for key in ["project_ids", "code_ids", "routine_ids"] {
        value[key] = cfg.get(key).cloned().unwrap_or_else(|| json!([]));
    }
    if computer {
        value["program"] = cfg["program"].clone();
    }
    Ok(value)
}

/// Connection administration is limited to browser sessions; device sessions only use delegated tools.
async fn begin(
    db: &crate::access::Database,
    request: Request,
) -> Result<
    (
        RequestTransaction,
        Value,
        tokio::sync::SemaphorePermit<'static>,
    ),
    ApiError,
> {
    let method = request.method().clone();
    let headers = request.headers().clone();
    let tx = crate::service_access::begin(db, &headers, &method).await?;
    match tx.session.device {
        Device::Browser => {}
        Device::Mobile(_) => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
            ));
        }
        Device::Desktop { .. } => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ));
        }
        _ => return Err(crate::access::Error::Scope.into()),
    }
    tx.commit().await?;
    let (_, value, slot) = crate::notes::body(request, 65536).await?;
    let tx = crate::service_access::begin(db, &headers, &method).await?;
    Ok((tx, value, slot))
}

fn unchangeable(error: sqlx::Error) -> ApiError {
    let code = error
        .as_database_error()
        .and_then(|e| e.code())
        .map(|c| c.into_owned());
    if matches!(code.as_deref(), Some("23505" | "42501")) {
        return conflict("Dieser Dienstzugang kann nicht geändert werden.");
    }
    error.into()
}

/// The endpoint and transport a saved connection is meant to have.
fn wanted(body: &Connection, previous: &Value) -> Result<(String, bool), ApiError> {
    let url = body
        .url
        .clone()
        .or_else(|| previous["url"].as_str().map(str::to_owned))
        .filter(|v| !v.is_empty())
        .ok_or_else(|| bad("Bitte einen Remote-MCP-Endpunkt angeben."))?;
    // Transport consent is inherited only for the same endpoint.
    let plaintext = body.allow_plaintext.unwrap_or_else(|| {
        previous["url"].as_str() == Some(url.as_str()) && previous["allow_plaintext"] == true
    });
    Ok((url, plaintext))
}

/// A connection to an address: the approved endpoint, its headers or its login.
async fn at_address(
    tx: &mut RequestTransaction,
    body: &Connection,
    previous: &Value,
) -> Result<(String, Value), ApiError> {
    let (url, plaintext) = wanted(body, previous)?;
    let same = previous["url"].as_str() == Some(url.as_str());
    let (target, _) = endpoint(tx, &url, plaintext).await?;
    if truthy(previous)
        && previous["origin"] != target.as_str()
        && body.headers.is_none()
        && truthy(&previous["headers"])
    {
        return Err(bad(
            "Bei geändertem Dienstziel bitte die Authentifizierungsheader erneut angeben.",
        ));
    }
    let headers = match &body.headers {
        Some(values) => header_values(values.clone())?,
        None => previous
            .get("headers")
            .cloned()
            .unwrap_or_else(|| json!({})),
    };
    let oauth = body.oauth.unwrap_or_else(|| previous["oauth"] == true);
    if oauth && (truthy(&headers) || plaintext) {
        return Err(bad(
            "OAuth benötigt HTTPS ohne eigene Authentifizierungsheader.",
        ));
    }
    let kept = previous
        .get("scopes")
        .filter(|_| same)
        .cloned()
        .unwrap_or(Value::Null);
    let scopes = match &body.scopes {
        Some(list) => {
            crate::mcp_oauth_protocol::right_names(list)?;
            if list.is_empty() {
                Value::Null
            } else {
                json!(list)
            }
        }
        None => kept.clone(),
    };
    let mut oauth_data = previous
        .get("oauth_data")
        .filter(|_| oauth && same)
        .cloned()
        .unwrap_or_else(|| json!({}));
    // Other rights ask for another sign-in: what was granted before does not stay in use.
    if scopes != kept
        && let Some(data) = oauth_data.as_object_mut()
    {
        for key in ["tokens", "expires_at", "chosen"] {
            data.remove(key);
        }
    }
    let mut cfg = json!({"kind":"remote_mcp","url":url,"headers":headers,"allow_plaintext":plaintext,"oauth":oauth,
        "scopes":scopes,"oauth_data":oauth_data});
    if let Some(entry) = &body.entry {
        cfg["entry"] = json!(entry);
    } else if let Some(entry) = previous.get("entry").filter(|_| same) {
        cfg["entry"] = entry.clone();
    }
    Ok((target, cfg))
}

/// A connection to a program on the person's computer: no address, header or login, and no approval
/// of a target, since the server dials nowhere. The program is the picked one as its desktop names it
/// now, or the saved one.
async fn on_computer(
    tx: &mut RequestTransaction,
    body: &Connection,
    previous: &Value,
) -> Result<(String, Value), ApiError> {
    if body.url.is_some()
        || body.scopes.is_some()
        || body.headers.as_ref().is_some_and(|v| !v.is_empty())
        || body.oauth == Some(true)
        || body.allow_plaintext == Some(true)
        || body.entry.is_some()
    {
        return Err(invalid());
    }
    let program = match &body.program {
        Some(pick)
            if previous["program"]["device"] != json!(pick.device)
                || previous["program"]["id"] != pick.id.as_str() =>
        {
            let mut program = json!({"device":pick.device,"id":pick.id});
            let computers = mcp_desktop::desktops(tx).await?;
            let name = mcp_desktop::Program::saved(tx.session.id, &program)
                .filter(|program| computers.contains_key(&program.device))
                .and_then(|program| program.offered())
                .ok_or_else(|| {
                    conflict("Dein Rechner nennt dieses Programm gerade nicht. Bitte die Liste neu laden.")
                })?;
            program["name"] = json!(name);
            program
        }
        _ => previous["program"].clone(),
    };
    let device = program["device"].as_str().ok_or_else(invalid)?;
    // `operations` and `always_on`: a release without programs lists the entry as a locked access
    // without actions.
    Ok((
        format!("desktop://{device}"),
        json!({"kind":mcp_desktop::KIND,"program":program,"headers":{},"allow_plaintext":false,"oauth":false,"operations":[],"always_on":false}),
    ))
}

pub(crate) async fn save(
    State(db): State<crate::access::Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, method) = (request.headers().clone(), request.method().clone());
    let (mut tx, value, _) = begin(&db, request).await?;
    let body: Connection = serde_json::from_value(value).map_err(|_| invalid())?;
    if !(0..i32::MAX).contains(&body.revision)
        || !(1..=100).contains(&body.title.chars().count())
        || body.title.contains('\0')
        || body.url.as_ref().is_some_and(|v| v.chars().count() > 4096)
        || body.headers.as_ref().is_some_and(|v| v.len() > 16)
        || body.entry.as_ref().is_some_and(|v| v.len() > 64)
    {
        return Err(invalid());
    }
    // The endpoint's name is looked up with no transaction open; the pass after it checks everything again.
    let mut looked_up = None;
    loop {
        let user = tx.session.id;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(user.to_string())
            .execute(tx.connection())
            .await?;
        let old: Option<SqlJson<Value>> =
            sqlx::query_scalar(rows!("WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE"))
                .bind(body.id)
                .fetch_optional(tx.connection())
                .await?;
        let old = old.map(|row| row.0);
        // A broken entry is connected anew: nothing of what cannot be read is carried over, releases included.
        let previous = match old.as_ref().map(service_config::config) {
            Some(Err(error)) if !service_config::broken(&error) => return Err(error),
            found => found.and_then(Result::ok).unwrap_or_else(|| json!({})),
        };
        if truthy(&previous["vault_ref"]) {
            return Err(conflict(
                "Vault-Verbindungen werden ausschließlich im Tresor erneut freigegeben.",
            ));
        }
        if truthy(&previous) && !service_config::mcp(&previous) {
            return Err(conflict(
                "Dieser Dienstzugang hat einen anderen Verbindungstyp.",
            ));
        }
        let computer = body.program.is_some() || previous["kind"] == mcp_desktop::KIND;
        if truthy(&previous) && computer != (previous["kind"] == mcp_desktop::KIND) {
            return Err(conflict(
                "Ein Dienst unter einer Adresse und ein Programm auf deinem Rechner sind verschiedene Verbindungen. Bitte eine neue anlegen.",
            ));
        }
        if old
            .as_ref()
            .map_or(body.revision != 0, |row| row["revision"] != body.revision)
        {
            return Err(conflict("Dienstzugang inzwischen geändert."));
        }
        let owner = Owner(user, None);
        if old
            .as_ref()
            .is_some_and(|row| row["data_owner"] != owner.key())
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Dienstzugang ist nicht persönlich zugeordnet.",
            ));
        }
        if !computer {
            let (url, plaintext) = wanted(&body, &previous)?;
            let (_, name) = endpoint(&mut tx, &url, plaintext).await?;
            if looked_up.as_ref() != Some(&name) {
                tx.commit().await?;
                service_config::addresses(&name.0, name.1)
                    .await
                    .map_err(|_| bad("Bitte einen erlaubten Remote-MCP-Endpunkt angeben."))?;
                looked_up = Some(name);
                tx = crate::service_access::begin(&db, &headers, &method).await?;
                continue;
            }
        }
        let (target, mut cfg) = if computer {
            on_computer(&mut tx, &body, &previous).await?
        } else {
            at_address(&mut tx, &body, &previous).await?
        };
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(rows!(
            "WHERE user_id=lumen_uid() AND NOT revoked AND id<>$1"
        ))
        .bind(body.id)
        .fetch_all(tx.connection())
        .await?;
        let mut active = 0;
        for SqlJson(row) in &rows {
            // A broken one keeps its identifier and counts to no limit of the active ones.
            let cfg = match service_config::config(row) {
                Err(error) if !service_config::broken(&error) => return Err(error),
                found => found.ok(),
            };
            if cfg.as_ref().is_some_and(|cfg| !service_config::mcp(cfg)) {
                continue;
            }
            if alias(row["id"].as_str().unwrap_or("")) == alias(&body.id.to_string()) {
                return Err(conflict(
                    "Bitte die Verbindung mit einer neuen Kennung anlegen.",
                ));
            }
            active += usize::from(cfg.is_some_and(|cfg| cfg["enabled"] == true));
        }
        if rows.len() >= 50 || body.enabled && active >= LIMIT {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Maximal 16 aktive Remote-MCP-Verbindungen und 50 Dienstzugänge.",
            ));
        }
        for (key, value) in [
            ("id", json!(body.id)),
            ("user_id", json!(user)),
            ("data_owner", json!(owner.key())),
            ("revision", json!(body.revision + 1)),
            ("origin", json!(target)),
            ("enabled", json!(body.enabled)),
            ("allow_tools", json!(body.allow_tools)),
        ] {
            cfg[key] = value;
        }
        for key in ["project_ids", "code_ids", "routine_ids"] {
            cfg[key] = previous.get(key).cloned().unwrap_or_else(|| json!([]));
        }
        service_config::prepare(&mut tx).await?;
        let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5,$6) ON CONFLICT(id) DO UPDATE SET title=excluded.title,origin=excluded.origin,config_cipher=excluded.config_cipher,revision=excluded.revision,revoked=false WHERE service_access.user_id=lumen_uid() RETURNING to_jsonb(service_access)")
        .bind(body.id).bind(owner.sql()).bind(&body.title).bind(&target).bind(service_config::encrypt(&cfg)?).bind(body.revision + 1)
        .fetch_optional(tx.connection()).await.map_err(unchangeable)?
        .ok_or_else(|| conflict("Dieser Dienstzugang kann nicht geändert werden."))?;
        let result = metadata(&mut tx, &row.0, &cfg).await?;
        tx.commit().await?;
        return Ok(Json(result));
    }
}

/// Whether the stored connection answers with what is stored: the guide for a service that takes a key saves
/// it without the tools switch, asks here, and only then switches the tools on.
pub(crate) async fn check(
    State(db): State<crate::access::Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (tx, _, _) = begin(&db, request).await?;
    let user = tx.session.id;
    tx.commit().await?;
    // The session is proven before the path is judged.
    let identity: Uuid = identity.parse().map_err(|_| invalid())?;
    let mut service = crate::service_client::connect(&db, user, identity).await?;
    Ok(Json(json!({"tools": service.tools().await?.len()})))
}

/// Code entries follow the scheduler's Routine-then-Entry lock order.
async fn code_entry(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let missing = || ApiError(StatusCode::NOT_FOUND, "Sammlungseintrag nicht gefunden.");
    let routine: Option<Option<String>> =
        sqlx::query_scalar("SELECT definition->>'routine_id' FROM code_library WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let routine = routine.ok_or_else(missing)?.filter(|v| !v.is_empty());
    if let Some(routine) = &routine {
        sqlx::query("SELECT id FROM routines WHERE id::text=$1 AND user_id=lumen_uid() FOR UPDATE")
            .bind(routine)
            .fetch_all(tx.connection())
            .await?;
    }
    let row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(c) FROM code_library c WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(missing)?;
    let row = row.0;
    let bound = row["definition"]["routine_id"]
        .as_str()
        .filter(|v| !v.is_empty());
    if bound.is_some() && bound != routine.as_deref() {
        return Err(conflict("Routine inzwischen geändert. Bitte neu laden."));
    }
    if row["kind"] != "code"
        || row["archived"] == true
        || row["owner_id"] != tx.session.id.to_string()
    {
        return Err(conflict(
            "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.",
        ));
    }
    if let Some(project) = row["project_id"].as_str() {
        let project = project.parse().map_err(|_| invalid())?;
        crate::project_collections::current(tx, project).await?;
    }
    Ok(())
}

async fn delegate(
    mut tx: RequestTransaction,
    identity: Uuid,
    revision: i32,
    identities: Vec<Uuid>,
    allow_tools: bool,
    area: &str,
) -> Result<Json<Value>, ApiError> {
    if !(1..i32::MAX).contains(&revision) || identities.len() > 100 {
        return Err(invalid());
    }
    if !identities.is_empty() && !allow_tools {
        return Err(bad(
            "Bitte die Dienstwerkzeuge für den gewählten Kontext ausdrücklich freigeben.",
        ));
    }
    let selected: BTreeSet<String> = identities.iter().map(Uuid::to_string).collect();
    if selected.len() != identities.len() {
        return Err(bad("Jeden Eintrag nur einmal auswählen."));
    }
    let owner = Owner(tx.session.id, None).key();
    let mut ordered = identities;
    ordered.sort();
    // Context locks precede connection locks, as in the executing task.
    for context in &ordered {
        match area {
            "projects" => {
                let project = crate::project_collections::writable(&mut tx, *context).await?;
                if project["archived"] == true {
                    return Err(conflict(
                        "Archivierte Projekte erhalten keinen Dienstzugriff.",
                    ));
                }
            }
            "code" => code_entry(&mut tx, *context).await?,
            _ => {
                let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('data_owner',lumen_data_key(r.data_owner)) FROM routines r WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
                    .bind(context).fetch_optional(tx.connection()).await?;
                if row.is_none_or(|SqlJson(row)| {
                    row["data_owner"] != owner.as_str()
                        || row["kind"] != "assistant"
                        || truthy(&row["service_refs"])
                }) {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Bitte eine eigene KI-Routine ohne feste HTTP-Dienstquellen auswählen.",
                    ));
                }
            }
        }
    }
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(rows!(
        "WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE"
    ))
    .bind(identity)
    .fetch_optional(tx.connection())
    .await?;
    let mut row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Remote-MCP-Verbindung nicht gefunden.",
        ))?
        .0;
    let mut cfg = service_config::config(&row)?;
    if !service_config::mcp(&cfg) || row["data_owner"] != owner.as_str() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Verbindung gehört nicht zum persönlichen Dienstzugang.",
        ));
    }
    if row["revision"] != revision {
        return Err(conflict("Diese Verbindung wurde inzwischen geändert."));
    }
    let field = match area {
        "projects" => "project_ids",
        "code" => "code_ids",
        _ => "routine_ids",
    };
    let selected = json!(selected);
    if cfg.get(field).unwrap_or(&json!([])) != &selected {
        cfg[field] = selected;
        cfg["revision"] = json!(revision + 1);
        let updated: SqlJson<Value> = sqlx::query_scalar("UPDATE service_access SET config_cipher=$1,revision=$2 WHERE id=$3 RETURNING to_jsonb(service_access)")
            .bind(service_config::encrypt(&cfg)?).bind(revision + 1).bind(identity)
            .fetch_one(tx.connection()).await?;
        row = updated.0;
    }
    let result = metadata(&mut tx, &row, &cfg).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn projects(
    State(db): State<crate::access::Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (tx, value, _slot) = begin(&db, request).await?;
    // The session is proven before the path is judged; an invalid id is the usual 422.
    let identity: Uuid = identity.parse().map_err(|_| invalid())?;
    let body: Projects = serde_json::from_value(value).map_err(|_| invalid())?;
    delegate(
        tx,
        identity,
        body.revision,
        body.project_ids,
        body.allow_tools,
        "projects",
    )
    .await
}

pub(crate) async fn code(
    State(db): State<crate::access::Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (tx, value, _slot) = begin(&db, request).await?;
    // The session is proven before the path is judged; an invalid id is the usual 422.
    let identity: Uuid = identity.parse().map_err(|_| invalid())?;
    let body: Contexts = serde_json::from_value(value).map_err(|_| invalid())?;
    delegate(
        tx,
        identity,
        body.revision,
        body.ids,
        body.allow_tools,
        "code",
    )
    .await
}

pub(crate) async fn routines(
    State(db): State<crate::access::Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (tx, value, _slot) = begin(&db, request).await?;
    // The session is proven before the path is judged; an invalid id is the usual 422.
    let identity: Uuid = identity.parse().map_err(|_| invalid())?;
    let body: Contexts = serde_json::from_value(value).map_err(|_| invalid())?;
    delegate(
        tx,
        identity,
        body.revision,
        body.ids,
        body.allow_tools,
        "routines",
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn aliases_and_header_rules_match_the_engine_contract() {
        assert_eq!(
            alias("0123abcd-4567-89ef-0123-456789abcdef"),
            "m_0123abcd4567"
        );
        let ok = BTreeMap::from([("Authorization".to_owned(), "Bearer a b".to_owned())]);
        assert!(header_values(ok).is_ok());
        for (name, value) in [
            ("Host", "x"),
            ("Bad Name", "x"),
            ("X-Empty", ""),
            ("X-Control", "a\u{7}"),
            ("X-Wide", "ä"),
        ] {
            let values = BTreeMap::from([(name.to_owned(), value.to_owned())]);
            assert!(header_values(values).is_err(), "{name}");
        }
        let duplicate = BTreeMap::from([
            ("X-A".to_owned(), "1".to_owned()),
            ("x-a".to_owned(), "2".to_owned()),
        ]);
        assert!(header_values(duplicate).is_err());
        assert!(truthy(&json!({"a":1})) && !truthy(&json!({})) && !truthy(&json!(null)));
    }
}
