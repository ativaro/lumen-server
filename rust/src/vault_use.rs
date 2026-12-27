//! vault2: one-use Vault consent. Proposals and tool views carry labels only; approval
//! receives the credential envelope once, consumes the request before any network I/O
//! and never stores, logs or returns a credential.
mod plan;

use crate::held::Watched as _;
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    service_access::valid_path,
    vault_sync::{ALL, browser},
};
use axum::{
    Json,
    body::Body,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use futures_util::StreamExt;
use plan::{Outbound, Reply, Stop};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;
use zeroize::Zeroizing;

/// Proposal refusals that MCP renewal reports as an ended Vault session (as Python did).
pub(crate) const STALE_CATALOGUE: &str =
    "Eintragsverzeichnis fehlt oder ist veraltet. Tresor öffnen und abgleichen.";
pub(crate) const UNSUPPORTED_ENTRY: &str =
    "Dieser Eintrag hat keinen unterstützten HTTPS-API-Zugang.";

fn not_found() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Tresor nicht gefunden.")
}
fn bad_access() -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, "Ungültiger Dienstzugang.")
}

/// Current version of a personal or still-shared Vault; membership loss reads as absent.
async fn current(tx: &mut RequestTransaction, scope: &str, lock: bool) -> Result<Uuid, ApiError> {
    let id: Option<Uuid> = if scope == "personal" {
        let sql = if lock {
            "SELECT id FROM vault_versions WHERE current FOR SHARE"
        } else {
            "SELECT id FROM vault_versions WHERE current"
        };
        sqlx::query_scalar(sql)
            .fetch_optional(tx.connection())
            .await?
    } else {
        let vault = scope
            .strip_prefix("shared/")
            .filter(|s| {
                s.len() == 36
                    && s.bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b) || b == b'-')
            })
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(not_found)?;
        // No row lock: shared readers do not pass the version UPDATE policy.
        sqlx::query_scalar("SELECT id FROM shared_vault_versions WHERE vault_id=$1 AND current")
            .bind(vault)
            .fetch_optional(tx.connection())
            .await?
    };
    id.ok_or_else(not_found)
}

/// A pure HTTPS (or consented HTTP) origin without credentials, path, query or fragment.
fn origin(value: &str, allow_http: bool) -> Result<(), ApiError> {
    let invalid_origin = || {
        ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte einen gültigen HTTPS-Ursprung angeben.",
        )
    };
    let parsed = reqwest::Url::parse(value).map_err(|_| invalid_origin())?;
    let authority = value.split_once("://").map(|(_, rest)| rest).unwrap_or("");
    if !(parsed.scheme() == "https" || allow_http && parsed.scheme() == "http")
        || parsed.host_str().is_none_or(str::is_empty)
        || authority.contains(['/', '?', '#', '@'])
        || value
            .chars()
            .any(|c| c.is_whitespace() || c.is_ascii_control())
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte einen reinen HTTPS-Ursprung angeben.",
        ));
    }
    if parsed.port() == Some(0) || !value.is_ascii() {
        return Err(invalid_origin());
    }
    Ok(())
}

async fn approved(tx: &mut RequestTransaction, origin: &str) -> Result<bool, ApiError> {
    Ok(crate::service_config::allowed(tx).await?.contains(origin))
}

fn entry_kinds(action: &Value) -> &'static [&'static str] {
    if action["kind"] == "http" {
        &["login", "token"]
    } else {
        &["token"]
    }
}

/// The proposing task run still holds its Vault authority. Only MCP renewals from a
/// browser carry no task. Checked in a savepoint so a refused lock leaves `tx` usable.
async fn bound(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let Some(task) = row["task_id"].as_str().and_then(|s| s.parse::<Uuid>().ok()) else {
        return Ok(row["task_id"].is_null() && row["action"]["kind"] == "mcp");
    };
    sqlx::query("SAVEPOINT vault_task")
        .execute(tx.connection())
        .await?;
    // Her yes is for the request, not for the attempt that made it: the run goes into its next generation when it is put
    // back, restarts or hears from a service, also while her yes is carried out. Only a handoff leaves the request behind.
    let generation: Option<i32> = sqlx::query_scalar("SELECT t.generation FROM tasks t JOIN vault_use_requests v ON v.task_id=t.id WHERE v.id=$1 AND NOT EXISTS(SELECT 1 FROM handoffs h WHERE h.task_id=t.id AND h.generation>v.task_generation) FOR SHARE OF t")
        .bind(
            row["id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(invalid)?,
        )
        .fetch_optional(tx.connection())
        .await?;
    let held = match generation {
        Some(generation) => {
            crate::access::confirmation_authority(tx, task, generation, "lumen_vault_request")
                .await
                .is_ok()
        }
        None => false,
    };
    let end = if held {
        "RELEASE SAVEPOINT vault_task"
    } else {
        "ROLLBACK TO SAVEPOINT vault_task"
    };
    sqlx::query(end).execute(tx.connection()).await?;
    Ok(held)
}

/// Published entry of the request's exact catalogue version, unchanged origin and kind.
async fn published(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let scope = row["scope"].as_str().ok_or_else(invalid)?;
    let catalogue: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT jsonb_build_object('version_id',version_id,'entries',entries) FROM vault_catalogues WHERE scope=$1 FOR SHARE")
            .bind(scope)
            .fetch_optional(tx.connection())
            .await?;
    let Some(SqlJson(catalogue)) = catalogue else {
        return Ok(false);
    };
    if catalogue["version_id"] != row["version_id"] {
        return Ok(false);
    }
    let kinds = entry_kinds(&row["action"]);
    let listed = catalogue["entries"].as_array().is_some_and(|entries| {
        entries.iter().any(|e| {
            e["id"] == row["entry_id"]
                && e["origin"] == row["origin"]
                && e["kind"].as_str().is_some_and(|k| kinds.contains(&k))
        })
    });
    Ok(listed && json!(current(tx, scope, true).await.ok()) == row["version_id"])
}

/// Exact token API action proposed by the model (no credentials, host or headers).
fn token_action(method: &str, path: &str, body: Value) -> Result<Value, ApiError> {
    if !matches!(method, "GET" | "POST" | "PUT" | "PATCH" | "DELETE")
        || !valid_path(path)
        || !(body.is_null() || body.is_object() || body.is_array())
        || matches!(method, "GET" | "DELETE") && !body.is_null()
        || serde_json::to_vec(&body).map_err(|_| invalid())?.len() > 32768
    {
        return Err(invalid());
    }
    Ok(json!({"id": "vault", "title": "Vault", "method": method, "path": path, "body": body}))
}

/// The intent stays reviewable while its destination still needs administrator approval;
/// execution keeps the live target-policy check before any network activity.
pub(crate) async fn propose(
    tx: &mut RequestTransaction,
    id: Uuid,
    scope: &str,
    entry_id: &str,
    action: Value,
    reason: &str,
    run: Option<(Uuid, i32)>,
) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("vault-use:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(r) FROM vault_use_requests r WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(SqlJson(old)) = old {
        if old["scope"] != scope
            || old["entry_id"] != entry_id
            || old["action"] != action
            || old["reason"] != reason
            || old["task_id"] != json!(run.map(|r| r.0))
            || old["task_generation"] != json!(run.map(|r| r.1))
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Anfragekennung bereits anders verwendet.",
            ));
        }
        return Ok(());
    }
    let catalogue: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT jsonb_build_object('version_id',version_id,'entries',entries) FROM vault_catalogues WHERE scope=$1")
            .bind(scope)
            .fetch_optional(tx.connection())
            .await?;
    let missing = || ApiError(StatusCode::CONFLICT, STALE_CATALOGUE);
    let SqlJson(catalogue) = catalogue.ok_or_else(missing)?;
    if json!(current(tx, scope, false).await?) != catalogue["version_id"] {
        return Err(missing());
    }
    let http_plan = action["kind"] == "http";
    if action["kind"] == "mcp" && scope != "personal" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "MCP-Sitzungen benötigen einen persönlichen Tresoreintrag.",
        ));
    }
    let kinds = entry_kinds(&action);
    let entry = catalogue["entries"]
        .as_array()
        .and_then(|entries| entries.iter().find(|e| e["id"] == entry_id))
        .filter(|e| {
            e["kind"].as_str().is_some_and(|k| kinds.contains(&k))
                && e["origin"].as_str().is_some_and(|o| !o.is_empty())
        })
        .ok_or(ApiError(StatusCode::BAD_REQUEST, UNSUPPORTED_ENTRY))?;
    let entry_origin = entry["origin"].as_str().ok_or_else(invalid)?;
    origin(entry_origin, http_plan)?;
    let recent: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM vault_use_requests WHERE created>now()-interval '1 hour'",
    )
    .fetch_one(tx.connection())
    .await?;
    if recent >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Tresoranfragen. Bitte später erneut versuchen.",
        ));
    }
    let version: Uuid =
        serde_json::from_value(catalogue["version_id"].clone()).map_err(|_| invalid())?;
    sqlx::query("INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason,task_id,task_generation) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)")
        .bind(id)
        .bind(tx.session.id)
        .bind(scope)
        .bind(version)
        .bind(entry_id)
        .bind(entry["title"].as_str().unwrap_or_default())
        .bind(entry_origin)
        .bind(SqlJson(&action))
        .bind(reason)
        .bind(run.map(|r| r.0))
        .bind(run.map(|r| r.1))
        .execute(tx.connection())
        .await?;
    // Delivered only on commit; idempotent retries above emit no hint.
    sqlx::query("SELECT pg_notify('lumen_vault_use',$1)")
        .bind(id.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn catalogues(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> =
        sqlx::query_scalar("SELECT jsonb_build_object('scope',scope,'version_id',version_id,'entries',entries,'updated',updated) FROM vault_catalogues ORDER BY scope")
            .fetch_all(tx.connection())
            .await?;
    let mut result = Vec::new();
    for SqlJson(mut row) in rows {
        let scope = row["scope"].as_str().unwrap_or_default().to_owned();
        let Ok(version) = current(tx, &scope, false).await else {
            continue; // Membership revoked: no labels or old results are exposed.
        };
        let stale = row["version_id"] != json!(version);
        if stale {
            row["entries"] = json!([]); // An encrypted update may have hidden any of these entries.
        }
        row["stale"] = json!(stale);
        result.push(row);
    }
    Ok(result)
}

async fn entries(
    tx: &mut RequestTransaction,
    query: &str,
    offset: usize,
) -> Result<Value, ApiError> {
    let published = catalogues(tx).await?;
    let needle = caseless::default_case_fold_str(query);
    let mut rows = Vec::new();
    for catalogue in &published {
        for entry in catalogue["entries"].as_array().into_iter().flatten() {
            let (title, address) = (
                entry["title"].as_str().unwrap_or(""),
                entry["origin"].as_str().unwrap_or(""),
            );
            if !caseless::default_case_fold_str(&format!("{title} {address}")).contains(&needle) {
                continue;
            }
            let kind = entry["kind"].as_str().unwrap_or("");
            let mut row = entry.clone();
            row["scope"] = catalogue["scope"].clone();
            row["stale"] = catalogue["stale"].clone();
            row["updated"] = catalogue["updated"].clone();
            row["api_request_supported"] =
                json!(kind == "token" && address.starts_with("https://"));
            row["http_request_supported"] =
                json!(matches!(kind, "login" | "token") && !address.is_empty());
            rows.push(row);
        }
    }
    let state = if published.iter().any(|c| c["stale"] == true) {
        "needs_refresh"
    } else if published.is_empty() {
        "not_published"
    } else {
        "current"
    };
    Ok(json!({
        "entries": rows.iter().skip(offset).take(20).collect::<Vec<_>>(),
        "next_offset": (rows.len() > offset + 20).then_some(offset + 20),
        "catalogue_state": state,
        "catalogue_scope": "published_entries",
        "requires_confirmation": true,
        "secrets_available": false,
    }))
}

pub(crate) async fn status(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let mut row = crate::mcp_vault::visible(tx)
        .await?
        .into_iter()
        .find(|v| v["id"] == json!(id))
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Tresoranfrage nicht gefunden.",
        ))?;
    if row["action"]["kind"] == "mcp" {
        row["grant_expires"] = Value::Null;
    }
    Ok(row)
}

fn title(value: &str) -> Result<(), ApiError> {
    (1..=200)
        .contains(&value.chars().count())
        .then_some(())
        .ok_or_else(invalid)
}
fn scope(value: &str) -> Result<(), ApiError> {
    let shared = value.strip_prefix("shared/").is_some_and(|s| {
        s.len() == 36
            && s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b) || b == b'-')
    });
    (value == "personal" || shared)
        .then_some(())
        .ok_or_else(invalid)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: u16,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    scope: String,
    entry_id: String,
    method: String,
    path: String,
    reason: String,
    #[serde(default)]
    body: Value,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct HttpRequest {
    scope: String,
    entry_id: String,
    requests: Vec<Value>,
    reason: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Status {
    id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct McpPropose {
    entry_id: String,
    title: String,
    reason: String,
    #[serde(default)]
    path: String,
    #[serde(default)]
    connection_id: Option<Uuid>,
}

fn arguments<T: serde::de::DeserializeOwned>(call: &ToolCall) -> Result<T, ApiError> {
    serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())
}

/// Model tools: labels, proposals and status only; nothing here can approve or read secrets.
pub(crate) async fn tool(call: &mut ToolCall, operation: Option<Uuid>) -> Result<Value, ApiError> {
    match call.name.as_str() {
        "lumen_vault_entries" => {
            let args: Search = arguments(call)?;
            if args.query.chars().count() > 200 || args.offset > 5000 {
                return Err(invalid());
            }
            entries(&mut call.request, &args.query, usize::from(args.offset)).await
        }
        "lumen_vault_request_status" => {
            let args: Status = arguments(call)?;
            status(&mut call.request, args.id).await
        }
        "lumen_vault_status" => {
            if call.arguments.as_object().is_none_or(|o| !o.is_empty()) {
                return Err(invalid());
            }
            let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'current',current,'created',created,'size',size) FROM vault_versions ORDER BY created DESC LIMIT 20")
                .fetch_all(call.request.connection())
                .await?;
            Ok(json!(rows.into_iter().map(|r| r.0).collect::<Vec<_>>()))
        }
        "lumen_vault_request" | "lumen_vault_http_request" => {
            let id = operation.ok_or_else(invalid)?;
            let (scope_name, entry, reason, action) = if call.name == "lumen_vault_request" {
                let args: Request = arguments(call)?;
                let action = token_action(&args.method, &args.path, args.body)?;
                (args.scope, args.entry_id, args.reason, action)
            } else {
                let args: HttpRequest = arguments(call)?;
                let steps =
                    plan::plan(&json!({"requests": args.requests})).map_err(|_| invalid())?;
                (args.scope, args.entry_id, args.reason, plan::dump(&steps))
            };
            scope(&scope_name)?;
            title(&entry)?;
            title(&reason)?;
            let run = call.run();
            propose(
                &mut call.request,
                id,
                &scope_name,
                &entry,
                action,
                &reason,
                run,
            )
            .await?;
            status(&mut call.request, id).await
        }
        "lumen_vault_mcp_propose" => {
            let id = operation.ok_or_else(invalid)?;
            let args: McpPropose = arguments(call)?;
            title(&args.entry_id)?;
            title(&args.reason)?;
            let run = call.run();
            let tx = &mut call.request;
            let connection = args.connection_id.unwrap_or(id);
            let action = crate::mcp_vault::proposal(
                tx,
                &args.entry_id,
                &args.title,
                &args.path,
                connection,
                args.connection_id.is_some(),
            )
            .await?;
            propose(
                tx,
                id,
                "personal",
                &args.entry_id,
                action,
                &args.reason,
                run,
            )
            .await?;
            status(tx, id).await
        }
        _ => Err(invalid()),
    }
}

struct Token {
    auth: String,
    header: String,
    id_header: String,
    token_id: Zeroizing<String>,
    secret: Zeroizing<String>,
}

fn text(value: &Value, key: &str) -> Option<Zeroizing<String>> {
    value[key].as_str().map(|s| Zeroizing::new(s.to_owned()))
}

/// A browser sends this only after the exact action is confirmed. Never persisted.
fn token(value: &Value, expected: &str) -> Option<Token> {
    let map = value.as_object()?;
    let keys = [
        "origin",
        "auth",
        "header",
        "id_header",
        "token_id",
        "token_secret",
    ];
    if map.len() != keys.len()
        || !keys.iter().all(|k| {
            map.get(*k).and_then(Value::as_str).is_some_and(|v| {
                v.chars().count() <= 4096 && !v.chars().any(|c| (c as u32) < 32 || c as u32 == 127)
            })
        })
    {
        return None;
    }
    let cfg = Token {
        auth: map["auth"].as_str()?.to_owned(),
        header: map["header"].as_str()?.to_owned(),
        id_header: map["id_header"].as_str()?.to_owned(),
        token_id: text(value, "token_id")?,
        secret: text(value, "token_secret")?,
    };
    if map["origin"] != expected || cfg.secret.is_empty() {
        return None;
    }
    if !matches!(
        cfg.auth.as_str(),
        "bearer" | "token_pair" | "api_key" | "headers"
    ) || matches!(cfg.auth.as_str(), "token_pair" | "headers") && cfg.token_id.is_empty()
    {
        return None;
    }
    let headers: &[&str] = match cfg.auth.as_str() {
        "headers" => &[&cfg.header, &cfg.id_header],
        "api_key" => &[&cfg.header],
        _ => &[],
    };
    // As before for a vault token: `Authorization` belongs to the adapter's own forms, `Cookie`, `Origin` and `Referer`
    // to its logins, and a name has no underscore.
    if headers.iter().any(|header| {
        !crate::service_access::token_header(header)
            || header.contains('_')
            || ["authorization", "cookie", "origin", "referer"]
                .iter()
                .any(|own| header.eq_ignore_ascii_case(own))
    }) {
        return None;
    }
    if cfg.auth == "headers" && cfg.header.eq_ignore_ascii_case(&cfg.id_header)
        || cfg.auth == "token_pair" && (cfg.token_id.contains(':') || cfg.secret.contains(':'))
    {
        return None;
    }
    Some(cfg)
}

fn login(value: &Value, expected: &str) -> Option<plan::Login> {
    let map = value.as_object()?;
    let keys = ["origin", "auth", "username", "password"];
    if map
        .keys()
        .any(|k| !keys.contains(&k.as_str()) && k != "allow_plaintext")
        || !keys.iter().all(|k| {
            map.get(*k)
                .and_then(Value::as_str)
                .is_some_and(|v| v.len() <= 4096)
        })
        || map["origin"] != expected
        || map["auth"] != "login"
        || map["password"] == ""
    {
        return None;
    }
    let plaintext = map.get("allow_plaintext") == Some(&json!(true));
    if expected.starts_with("http:") && !plaintext {
        return None;
    }
    Some(plan::Login {
        username: text(value, "username")?,
        password: text(value, "password")?,
        plaintext,
    })
}

fn client(host: &str, addresses: &[std::net::SocketAddr]) -> Result<reqwest::Client, Stop> {
    reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .http1_only()
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(15))
        .resolve_to_addrs(host, addresses)
        .build()
        .map_err(|_| Stop)
}

/// One bounded request: DNS fixed beforehand, TLS verifies the approved host, no redirects.
async fn exchange(
    client: &reqwest::Client,
    origin: &str,
    request: Outbound,
) -> Result<Reply, Stop> {
    let url = reqwest::Url::parse(&format!("{origin}{}", request.path)).map_err(|_| Stop)?;
    tokio::time::timeout(Duration::from_secs(15), async {
        let method = request
            .method
            .parse::<reqwest::Method>()
            .map_err(|_| Stop)?;
        let mut outbound = client.request(method, url);
        for (name, value) in &request.headers {
            outbound = outbound.header(name.as_str(), value.as_str());
        }
        if let Some(body) = request.body {
            outbound = outbound.body(body);
        }
        let response = outbound.watched().send().await.map_err(|_| Stop)?;
        let status = response.status().as_u16();
        if (300..400).contains(&status) {
            return Err(Stop);
        }
        let header = |name: &str| {
            response
                .headers()
                .get(name)
                .and_then(|v| v.to_str().ok())
                .map(str::to_ascii_lowercase)
        };
        let content_type = header("content-type").unwrap_or_default();
        let identity = header("content-encoding").is_none_or(|v| v == "identity");
        let cookies = response
            .headers()
            .get_all("set-cookie")
            .iter()
            .filter_map(|v| v.to_str().ok().map(str::to_owned))
            .collect();
        let mut stream = response.bytes_stream();
        let mut payload = Vec::new();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| Stop)?;
            if payload.len() + chunk.len() > request.limit {
                return Err(Stop);
            }
            payload.extend_from_slice(&chunk);
        }
        Ok(Reply {
            status,
            content_type,
            identity,
            cookies,
            payload,
        })
    })
    .await
    .map_err(|_| Stop)?
}

async fn target(origin: &str) -> Result<(reqwest::Client, String, bool), Stop> {
    let url = reqwest::Url::parse(origin).map_err(|_| Stop)?;
    let host = url
        .host_str()
        .ok_or(Stop)?
        .trim_matches(['[', ']'])
        .to_owned();
    let port = url.port_or_known_default().ok_or(Stop)?;
    let addresses = crate::service_config::addresses(&host, port)
        .await
        .map_err(|_| Stop)?;
    Ok((client(&host, &addresses)?, host, url.scheme() == "https"))
}

fn reflected(text: &str, payload: &[u8]) -> bool {
    use base64::Engine;
    let raw = text.as_bytes();
    let forms = [
        raw.to_vec(),
        base64::engine::general_purpose::STANDARD
            .encode(raw)
            .into_bytes(),
        raw.iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
            .into_bytes(),
        raw.iter()
            .map(|b| format!("{b:02X}"))
            .collect::<String>()
            .into_bytes(),
        plan::quote(text).into_bytes(),
    ];
    forms
        .iter()
        .any(|form| payload.windows(form.len()).any(|w| w == form.as_slice()))
}

fn mentions(value: &Value, forms: &[String]) -> bool {
    match value {
        Value::String(s) => forms.iter().any(|f| s.contains(f.as_str())),
        Value::Array(items) => items.iter().any(|v| mentions(v, forms)),
        Value::Object(map) => map
            .iter()
            .any(|(k, v)| forms.iter().any(|f| k.contains(f.as_str())) || mentions(v, forms)),
        _ => false,
    }
}

/// The legacy token adapter: exactly one request with the confirmed token.
async fn send_once(cfg: &Token, origin: &str, action: &Value) -> Result<Value, Stop> {
    let method = action["method"].as_str().ok_or(Stop)?;
    let path = action["path"]
        .as_str()
        .filter(|p| valid_path(p))
        .ok_or(Stop)?;
    let secret = cfg.secret.as_str();
    let mut headers = match cfg.auth.as_str() {
        "bearer" => vec![("Authorization".to_owned(), format!("Bearer {secret}"))],
        "token_pair" => vec![(
            "Authorization".to_owned(),
            format!("Token {}:{secret}", cfg.token_id.as_str()),
        )],
        "headers" => vec![
            (cfg.header.clone(), secret.to_owned()),
            (cfg.id_header.clone(), cfg.token_id.to_string()),
        ],
        _ => vec![(cfg.header.clone(), secret.to_owned())],
    };
    headers.extend(plan::json_headers(false));
    let body = (!action["body"].is_null()).then(|| action["body"].to_string().into_bytes());
    let (client, _, _) = target(origin).await?;
    let request = Outbound {
        method: method.to_owned(),
        path: path.to_owned(),
        body,
        headers,
        limit: 1024 * 1024,
    };
    let reply = exchange(&client, origin, request).await?;
    if !reply.identity || !reply.payload.is_empty() && !reply.content_type.contains("json") {
        return Err(Stop);
    }
    // Reject reflection before any output is persisted or exposed to the model.
    let combined = Zeroizing::new(format!("{}:{secret}", cfg.token_id.as_str()));
    for text in [secret, cfg.token_id.as_str(), combined.as_str()] {
        if !text.is_empty() && reflected(text, &reply.payload) {
            return Err(Stop);
        }
    }
    let data: Value = if reply.payload.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&reply.payload).map_err(|_| Stop)?
    };
    let mut forms = Vec::new();
    for value in [
        secret.to_owned(),
        cfg.token_id.to_string(),
        combined.to_string(),
        format!("Bearer {secret}"),
        format!("Token {}", combined.as_str()),
    ] {
        if !value.is_empty() {
            use base64::Engine;
            forms.push(base64::engine::general_purpose::STANDARD.encode(value.as_bytes()));
            forms.push(plan::quote(&value));
            forms.push(value);
        }
    }
    let encoded = mentions(&data, &forms);
    forms.iter_mut().for_each(zeroize::Zeroize::zeroize);
    if encoded {
        return Err(Stop);
    }
    Ok(json!({"http_status": reply.status, "data": data, "untrusted_content": true}))
}

struct Live<'a> {
    db: &'a Database,
    headers: &'a HeaderMap,
    row: &'a Value,
    client: reqwest::Client,
}
impl plan::Transport for Live<'_> {
    async fn check(&mut self) -> Result<(), Stop> {
        let result: Result<bool, ApiError> = async {
            // The approving login must still be live, as must the request, catalogue and target.
            let mut tx = browser(self.db, self.headers, &Method::POST, ALL).await?;
            let live: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM vault_use_requests WHERE id=$1 AND state='executing' AND expires>now())")
                .bind(self.row["id"].as_str().and_then(|s| s.parse::<Uuid>().ok()))
                .fetch_one(tx.connection())
                .await?;
            let ok = live
                && published(&mut tx, self.row).await?
                && bound(&mut tx, self.row).await?
                && approved(&mut tx, self.row["origin"].as_str().unwrap_or_default()).await?;
            tx.commit().await?;
            Ok(ok)
        }
        .await;
        result.ok().filter(|ok| *ok).map(|_| ()).ok_or(Stop)
    }
    async fn send(&mut self, request: Outbound) -> Result<Reply, Stop> {
        exchange(
            &self.client,
            self.row["origin"].as_str().ok_or(Stop)?,
            request,
        )
        .await
    }
}

async fn body(body: Body) -> Result<Zeroizing<Vec<u8>>, ApiError> {
    let mut raw = Zeroizing::new(Vec::new());
    let mut stream = body.into_data_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| invalid())?;
        if raw.len() + chunk.len() > 20000 {
            return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Freigabe zu groß."));
        }
        raw.extend_from_slice(&chunk);
    }
    Ok(raw)
}

enum Credential {
    Token(Token),
    Login(plan::Login),
}

/// `POST /api/vault/assistant/requests/{id}/approve`: executes the exact request once.
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    payload: Body,
) -> Result<Json<Value>, ApiError> {
    let mut tx = browser(&db, &headers, &Method::POST, ALL).await?;
    let id = crate::vault_sync::uuid(&id)?;
    let raw = body(payload).await?;
    let mut value: Value = serde_json::from_slice(&raw)
        .map_err(|_| ApiError(StatusCode::UNPROCESSABLE_ENTITY, "Ungültige Freigabe."))?;
    drop(raw);
    let actor = tx.session.id;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('valid',expires>now()) FROM vault_use_requests r WHERE id=$1 FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let row = row
        .map(|r| r.0)
        .filter(|r| r["state"] == "pending" && r["valid"] == true)
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Anfrage abgelaufen, abgelehnt oder bereits verwendet.",
        ))?;
    if !bound(&mut tx, &row).await? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der anfragende Auftrag ist nicht mehr aktiv. Bitte neu anfordern.",
        ));
    }
    let scope = row["scope"].as_str().ok_or_else(invalid)?;
    if json!(current(&mut tx, scope, false).await?) != row["version_id"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Tresor inzwischen geändert. Neue Anfrage erforderlich.",
        ));
    }
    let entries: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT entries FROM vault_catalogues WHERE scope=$1 FOR SHARE")
            .bind(scope)
            .fetch_optional(tx.connection())
            .await?;
    let kinds = entry_kinds(&row["action"]);
    let listed = entries.is_some_and(|SqlJson(e)| {
        e.as_array().is_some_and(|e| {
            e.iter().any(|e| {
                e["id"] == row["entry_id"]
                    && e["origin"] == row["origin"]
                    && e["kind"].as_str().is_some_and(|k| kinds.contains(&k))
            })
        })
    });
    if !listed {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eintrag nicht mehr verfügbar.",
        ));
    }
    let target_origin = row["origin"].as_str().ok_or_else(invalid)?.to_owned();
    let http_plan = row["action"]["kind"] == "http";
    // Waits run only as the user saw them: the exact per-step timing is acknowledged, so an
    // older open client that cannot show waits is refused before consumption.
    let delays: Vec<u64> = row["action"]["requests"]
        .as_array()
        .filter(|_| http_plan)
        .map(|steps| {
            steps
                .iter()
                .map(|s| s["delay_before_ms"].as_u64().unwrap_or(0))
                .collect()
        })
        .unwrap_or_default();
    if delays.iter().any(|d| *d > 0) {
        let confirmed = value
            .as_object_mut()
            .and_then(|m| m.remove("confirmed_delays"));
        if confirmed != Some(json!(delays)) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte Lumen neu laden und den Ablauf mit seinen Wartezeiten in der aktuellen Vorschau erneut erlauben.",
            ));
        }
    }
    // MCP grants have their own consent route and envelope.
    let credential = match row["action"]["kind"].as_str() {
        Some("http") => login(&value, &target_origin).map(Credential::Login),
        None => token(&value, &target_origin).map(Credential::Token),
        Some(_) => None,
    }
    .ok_or_else(bad_access)?;
    drop(value);
    origin(&target_origin, http_plan)?;
    if !approved(&mut tx, &target_origin).await? {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Dieses Dienstziel ist noch nicht von der Serververwaltung freigegeben.",
        ));
    }
    // Consume before network I/O: retries and concurrent confirmations cannot resend.
    sqlx::query("UPDATE vault_use_requests SET state='executing',started=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let result: Result<Value, Stop> = match &credential {
        Credential::Token(cfg) => {
            async {
                let mut tx = browser(&db, &headers, &Method::POST, ALL)
                    .await
                    .map_err(|_| Stop)?;
                if !published(&mut tx, &row).await.map_err(|_| Stop)?
                    || !bound(&mut tx, &row).await.map_err(|_| Stop)?
                {
                    return Err(Stop);
                }
                // No connection is held while the service answers; the rights are asked again below, before
                // the answer is kept.
                tx.commit().await.map_err(|_| Stop)?;
                send_once(cfg, &target_origin, &row["action"]).await
            }
            .await
        }
        Credential::Login(login) => {
            async {
                let steps = plan::plan(&row["action"]).map_err(|_| Stop)?;
                let (client, host, https) = target(&target_origin).await?;
                if !https && !login.plaintext {
                    return Err(Stop);
                }
                let mut live = Live {
                    db: &db,
                    headers: &headers,
                    row: &row,
                    client,
                };
                Ok(plan::send_plan(&mut live, &steps, login, &host, https).await)
            }
            .await
        }
    };
    drop(credential);
    let read = row["action"]["method"] == "GET";
    let (state, result) = match result {
        Ok(value) => {
            let state = if value["uncertain"] == true {
                "uncertain"
            } else if value.get("error").is_some() {
                "failed"
            } else if value["http_status"]
                .as_u64()
                .is_some_and(|s| (200..300).contains(&s))
            {
                "completed"
            } else {
                "failed"
            };
            (state, value)
        }
        Err(Stop) => (
            if http_plan || !read {
                "uncertain"
            } else {
                "failed"
            },
            Value::Null,
        ),
    };
    let mut tx = db.mcp_actor(actor).await?;
    // The action may have run, but revoked task or scope authority cannot receive its reply.
    sqlx::query("SAVEPOINT vault_scope")
        .execute(tx.connection())
        .await?;
    let scoped = published(&mut tx, &row).await.unwrap_or(false);
    let end = if scoped {
        "RELEASE SAVEPOINT vault_scope"
    } else {
        "ROLLBACK TO SAVEPOINT vault_scope"
    };
    sqlx::query(end).execute(tx.connection()).await?;
    let (state, result) = if scoped && bound(&mut tx, &row).await? {
        (state, result)
    } else {
        ("uncertain", Value::Null)
    };
    sqlx::query("UPDATE vault_use_requests SET state=$2,result=$3 WHERE id=$1")
        .bind(id)
        .bind(state)
        .bind(SqlJson(&result))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"state": state, "result": result})))
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_vault_token_never_travels_in_a_header_of_the_adapter() {
        let origin = "https://dienst.example";
        let entry = |header: &str| serde_json::json!({"origin":origin,"auth":"api_key","header":header,"id_header":"","token_id":"","token_secret":"s"});
        assert!(super::token(&entry("X-API-Key"), origin).is_some());
        for header in ["Authorization", "cookie", "Origin", "Referer", "X_Key"] {
            assert!(super::token(&entry(header), origin).is_none(), "{header}");
        }
    }

    #[test]
    fn reflections_cover_every_finite_encoding() {
        let secret = "s3cr\u{e9}t";
        for form in [
            secret,
            "czNjcsOpdA==",
            "73336372c3a974",
            "73336372C3A974",
            &super::plan::quote(secret),
        ] {
            assert!(
                super::reflected(secret, format!("x{form}y").as_bytes()),
                "{form}"
            );
        }
        assert!(!super::reflected(secret, b"unrelated reply"));
    }

    #[test]
    fn origins_refuse_ascii_controls() {
        for value in [
            "https://a.example\u{1}",
            "https://a.example\u{7f}",
            "https://a.\u{0}example",
        ] {
            assert!(super::origin(value, false).is_err(), "{value:?}");
        }
        assert!(super::origin("https://a.example", false).is_ok());
    }
}
