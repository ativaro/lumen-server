//! taskexec: personal remote MCP connections of one task run. The task's authority and each
//! connection's current revision, context and target are proven when the run starts and at
//! every check; credentials and protocol state stay with the native relay, which the run
//! reaches only through its signed, task-bound ticket.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mcp_tasks::Scope,
    service_config,
    tool_host::Relay,
};
use axum::http::StatusCode;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::BTreeMap, time::Duration};
use uuid::Uuid;

const LIMIT: usize = 16;
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Remote-MCP-Verbindung inzwischen geändert oder widerrufen.",
);
const MAPPING: ApiError = ApiError(StatusCode::CONFLICT, "Ungültige Remote-MCP-Zuordnung.");
/// The `timeout` of a connection's engine entry, in milliseconds. Without one the engine gives up on a tool after
/// the 60 seconds of its MCP SDK. The relay ends an exchange itself after `EXCHANGE`; the engine waits a little
/// longer, so that it hears that answer.
const ENGINE_WAIT: u64 = (crate::mcp_transport::EXCHANGE.as_secs() + 10) * 1000;

/// The task run a connection is used by.
#[derive(Clone, Copy)]
pub(crate) struct Run {
    pub task: Uuid,
    pub actor: Uuid,
    pub generation: i32,
}

#[derive(Default)]
pub(crate) struct Remote {
    /// Engine entries by alias; their URLs point at the run's own listener once it is bound.
    pub entries: Map<String, Value>,
    /// `{id, revision, origin}` of every entry, rechecked while the run lasts.
    pub refs: Vec<Value>,
    /// Listener relays by connection id.
    pub relays: BTreeMap<String, Relay>,
}

pub(crate) fn alias(id: &str) -> String {
    format!(
        "m_{}",
        id.replace('-', "").chars().take(12).collect::<String>()
    )
}

fn base() -> Result<String, ApiError> {
    let base = std::env::var("LUMEN_VAULT_CONNECTOR_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:8090".into());
    let base = base.trim_end_matches('/').to_owned();
    let url = reqwest::Url::parse(&base).map_err(|_| invalid())?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || !matches!(url.path(), "" | "/")
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(invalid());
    }
    Ok(base)
}

fn kind(cfg: &Value) -> &'static str {
    if cfg["vault_ref"].is_object() {
        "vault-mcp"
    } else {
        "remote-mcp"
    }
}

fn relay(run: Run, reference: &Value, kind: &str) -> Result<Relay, ApiError> {
    let id = reference["id"].as_str().ok_or_else(invalid)?;
    Ok(Relay {
        url: format!("{}/api/internal/{kind}/{id}", base()?),
        token: service_config::encrypt(
            &json!({"purpose":kind,"user_id":run.actor,"task_id":run.task,
            "generation":run.generation,"connection_id":id,"revision":reference["revision"]}),
        )?,
    })
}

/// The relay's own answer for this task and connection: `Some(expiry)` while a Vault session
/// grant is live. Any failure reads as "no grant", never as an error of the caller.
pub(crate) async fn grant(run: Run, reference: &Value, kind: &str) -> Option<String> {
    let response = head(run, reference, kind).await?;
    Some(
        response
            .headers()
            .get("x-lumen-grant-expires")
            .and_then(|value| value.to_str().ok())
            .unwrap_or("")
            .to_owned(),
    )
}

/// The relay's answer to `HEAD` for this task and connection, if it accepts both.
async fn head(run: Run, reference: &Value, kind: &str) -> Option<reqwest::Response> {
    let relay = relay(run, reference, kind).ok()?;
    let response = crate::code_preview::runtime_client()
        .head(relay.url)
        .bearer_auth(relay.token)
        .timeout(Duration::from_secs(3))
        .send()
        .await
        .ok()?;
    (response.status() == StatusCode::NO_CONTENT).then_some(response)
}

/// The relay still accepts this task for the connection (its grant, context and revision).
pub(crate) async fn require(run: Run, reference: &Value, kind: &str) -> Result<(), ApiError> {
    let relay = relay(run, reference, kind)?;
    let response = crate::code_preview::runtime_client()
        .head(relay.url)
        .bearer_auth(relay.token)
        .timeout(Duration::from_secs(3))
        .send()
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die MCP-Freigabe ist vorübergehend nicht prüfbar.",
            )
        })?;
    if response.status() == StatusCode::NO_CONTENT {
        return Ok(());
    }
    let status = match response.status().as_u16() {
        403 | 404 | 409 => response.status(),
        _ => StatusCode::SERVICE_UNAVAILABLE,
    };
    Err(ApiError(status, "Die MCP-Freigabe ist nicht mehr gültig."))
}

/// A connection limited to projects, Code entries or routines serves only those contexts.
pub(crate) fn context_allowed(cfg: &Value, scope: &Scope) -> bool {
    let listed = |field: &str, id: Option<Uuid>| {
        id.is_none_or(|id| {
            cfg[field]
                .as_array()
                .is_some_and(|ids| ids.contains(&json!(id)))
        })
    };
    listed("project_ids", scope.project)
        && listed("code_ids", scope.code)
        && listed("routine_ids", scope.routine)
}

/// The saved connection may still be used with tools, and its target still resolves.
pub(crate) async fn checked(row: &Value, cfg: &Value) -> Result<(), ApiError> {
    if row["revoked"] == true
        || !service_config::mcp(cfg)
        || cfg["enabled"] != true
        || cfg["allow_tools"] != true
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Remote-MCP-Verbindung ist nicht mehr freigegeben.",
        ));
    }
    // A program on the person's computer has no address; the relay proves the computer at every exchange.
    if cfg["kind"] == crate::mcp_desktop::KIND {
        return Ok(());
    }
    let origin = row["origin"].as_str().ok_or_else(invalid)?;
    // A Vault reference names only its origin; a stored endpoint must still belong to it.
    let (value, plaintext) = if cfg["vault_ref"].is_object() {
        (origin, false)
    } else {
        (
            cfg["url"].as_str().ok_or_else(invalid)?,
            cfg["allow_plaintext"] == true,
        )
    };
    service_config::target(value, origin, plaintext)
        .await
        .map(|_| ())
}

async fn rows(tx: &mut RequestTransaction, id: Option<Uuid>) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND ($1::uuid IS NULL AND NOT revoked OR id=$1) ORDER BY id FOR SHARE")
        .bind(id).fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

fn personal(tx: &RequestTransaction) -> Value {
    json!(crate::file_upload::Owner(tx.session.id, None).key())
}

/// The remote connections this run offers its engine. A task without the authority for
/// external services simply has none.
pub(crate) async fn configuration(db: &Database, run: Run) -> Result<Remote, ApiError> {
    let mut tx = db.mcp_actor(run.actor).await?;
    let scope =
        match crate::mcp_tasks::authority(db, &mut tx, run.task, run.generation, false).await {
            Ok(scope) => scope,
            Err(error) if error.0 == StatusCode::FORBIDDEN => return Ok(Remote::default()),
            Err(error) => return Err(error),
        };
    let rows = rows(&mut tx, None).await?;
    let owner = personal(&tx);
    // A run of the Infrastructure app is offered its systems and no other connection.
    let systems = crate::infrastructure::connections(&mut tx, run.task).await?;
    let computers = crate::mcp_desktop::desktops_of(&mut tx, &rows).await?;
    tx.commit().await?;
    let mut remote = Remote::default();
    for row in rows {
        let cfg = service_config::config(&row)?;
        if !service_config::mcp(&cfg) || cfg["enabled"] != true || !context_allowed(&cfg, &scope) {
            continue;
        }
        // A program of a computer that is no longer connected to this account is not offered; the
        // run and its other connections go on.
        if crate::mcp_desktop::Program::of(run.actor, &cfg)
            .is_some_and(|program| !computers.contains_key(&program.device))
        {
            continue;
        }
        let id = row["id"].as_str().ok_or_else(invalid)?;
        if systems
            .as_ref()
            .is_some_and(|systems| !systems.iter().any(|system| system.to_string() == id))
        {
            continue;
        }
        if row["data_owner"] != owner || remote.entries.contains_key(&alias(id)) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die persönliche Remote-MCP-Zuordnung ist ungültig.",
            ));
        }
        let reference = json!({"id":id,"revision":row["revision"],"origin":row["origin"]});
        checked(&row, &cfg).await?;
        let kind = kind(&cfg);
        if kind == "vault-mcp" {
            if grant(run, &reference, kind)
                .await
                .is_none_or(|expires| expires.is_empty())
            {
                if scope.routine.is_some() {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die Vault-Sitzungsfreigabe dieser Routine ist abgelaufen oder fehlt.",
                    ));
                }
                continue;
            }
        } else if cfg["oauth"] == true
            && cfg["oauth_data"]["tokens"]
                .as_object()
                .is_none_or(|tokens| tokens.is_empty())
        {
            continue;
        }
        remote
            .relays
            .insert(id.to_owned(), relay(run, &reference, kind)?);
        remote.entries.insert(
            alias(id),
            json!({"type":"remote","url":format!("{kind}:{id}"),"headers":{},"enabled":true,"oauth":false,"timeout":ENGINE_WAIT}),
        );
        remote.refs.push(reference);
    }
    if remote.refs.len() > LIMIT {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zu viele aktive Remote-MCP-Verbindungen.",
        ));
    }
    Ok(remote)
}

/// Every offered connection is unchanged, still allowed for this context and, for Vault
/// references, still granted.
pub(crate) async fn check(db: &Database, run: Run, refs: &[Value]) -> Result<(), ApiError> {
    if refs.len() > LIMIT {
        return Err(MAPPING);
    }
    if refs.is_empty() {
        return Ok(());
    }
    let mut tx = db.mcp_actor(run.actor).await?;
    let scope = crate::mcp_tasks::authority(db, &mut tx, run.task, run.generation, false).await?;
    let owner = personal(&tx);
    let mut delegated = Vec::new();
    for reference in refs {
        let id: Uuid = reference["id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or(MAPPING)?;
        let row = rows(&mut tx, Some(id)).await?.pop().ok_or(CHANGED)?;
        if row["data_owner"] != owner
            || row["revision"] != reference["revision"]
            || row["origin"] != reference["origin"]
        {
            return Err(CHANGED);
        }
        let cfg = service_config::config(&row)?;
        if !context_allowed(&cfg, &scope) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Dienst ist für das aktuelle Projekt nicht mehr freigegeben.",
            ));
        }
        checked(&row, &cfg).await?;
        if cfg["vault_ref"].is_object() {
            delegated.push(reference);
        }
    }
    tx.commit().await?;
    for reference in delegated {
        if grant(run, reference, "vault-mcp")
            .await
            .is_none_or(|expires| expires.is_empty())
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Vault-Sitzungsfreigabe wurde beendet.",
            ));
        }
    }
    Ok(())
}

/// `lumen_vault_mcp_status`: owned connection labels, public origins and the current
/// session-grant expiry. No token, endpoint or credential.
pub(crate) async fn status(db: &Database, run: Run) -> Result<Value, ApiError> {
    let mut tx = db.mcp_actor(run.actor).await?;
    crate::mcp_tasks::authority(db, &mut tx, run.task, run.generation, false).await?;
    let mut values = crate::mcp_connections::metadata(&mut tx).await?;
    tx.commit().await?;
    for value in &mut values {
        if value["credential_source"] == "vault" {
            let expires = grant(run, value, "vault-mcp")
                .await
                .filter(|e| !e.is_empty());
            value["grant_expires"] = json!(expires);
        } else if !value["program"].is_null() {
            // The mailbox is in the relay's process.
            let there = head(run, value, "remote-mcp")
                .await
                .is_some_and(|r| r.headers().contains_key(crate::mcp_tasks::CONNECTED));
            value["connected"] = json!(there);
        }
    }
    let mut tx = db.mcp_actor(run.actor).await?;
    crate::mcp_tasks::authority(db, &mut tx, run.task, run.generation, false).await?;
    tx.commit().await?;
    Ok(json!(values))
}

const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser MCP-Ausführungsbeleg ist nicht freigegeben.",
);

/// The connection a remote call's receipt names (`{id, revision, origin}`), once the receipt is
/// well formed and belongs to this run's person. `meta` is its `_remote_mcp` entry.
pub(crate) fn reference(run: Run, meta: &Value, actor: &Value) -> Result<Value, ApiError> {
    let meta = meta.as_object().ok_or(DENIED)?;
    let keys = [
        "id",
        "revision",
        "origin",
        "generation",
        "tool",
        "request_hash",
    ];
    if meta.len() != keys.len()
        || keys.iter().any(|key| !meta.contains_key(*key))
        || !meta["generation"].is_i64()
        || !meta["revision"].is_i64()
        || actor != &json!(run.actor.to_string())
    {
        return Err(DENIED);
    }
    Ok(json!({"id":meta["id"],"revision":meta["revision"],"origin":meta["origin"]}))
}

/// Whether the current run still holds the grant a remote call was made under: the connection
/// is unchanged, still allowed for this context and still accepted by the relay.
pub(crate) async fn permits(db: &Database, run: Run, reference: &Value) -> Result<(), ApiError> {
    let id: Uuid = reference["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or(DENIED)?;
    let mut tx = db.mcp_actor(run.actor).await?;
    let scope = crate::mcp_tasks::authority(db, &mut tx, run.task, run.generation, false).await?;
    let owner = personal(&tx);
    let saved = rows(&mut tx, Some(id)).await?.pop();
    let saved = saved
        .filter(|saved| {
            saved["revision"] == reference["revision"]
                && saved["origin"] == reference["origin"]
                && saved["data_owner"] == owner
        })
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Die MCP-Verbindung wurde geändert oder widerrufen.",
        ))?;
    let cfg = service_config::config(&saved)?;
    if !context_allowed(&cfg, &scope) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Kontext ist nicht mehr für die MCP-Verbindung freigegeben.",
        ));
    }
    checked(&saved, &cfg).await?;
    tx.commit().await?;
    require(run, reference, kind(&cfg)).await
}

/// The readable part of a remote call's receipt, once the current run still holds the grant
/// the call was made under.
pub(crate) async fn receipt(db: &Database, run: Run, row: &Value) -> Result<Value, ApiError> {
    let reference = reference(
        run,
        &row["source_revisions"]["_remote_mcp"],
        &row["actor_id"],
    )?;
    permits(db, run, &reference).await?;
    let stored = &row["result"];
    let mut value = Map::new();
    for key in [
        "status",
        "uncertain",
        "truncated",
        "content_bytes",
        "omitted",
    ] {
        if let Some(field) = stored.get(key) {
            value.insert(key.into(), field.clone());
        }
    }
    if let Some(cipher) = stored["content_cipher"].as_str() {
        let content = crate::file_storage::config(Some(cipher))?;
        if serde_json::to_vec(&content).map_err(|_| invalid())?.len() > 65536 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der MCP-Ausführungsbeleg überschreitet die Inhaltsgrenze.",
            ));
        }
        value.insert("content".into(), content);
        value.insert("untrusted_source".into(), json!(true));
    }
    Ok(Value::Object(value))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn aliases_and_context_limits_follow_the_saved_connection() {
        assert_eq!(
            alias("0a1b2c3d-4e5f-6789-abcd-ef0123456789"),
            "m_0a1b2c3d4e5f"
        );
        let project = Uuid::from_u128(7);
        let scope = |project| Scope {
            code: None,
            project,
            routine: None,
            watched: true,
        };
        let cfg = json!({"project_ids":[project]});
        assert!(context_allowed(&cfg, &scope(None)));
        assert!(context_allowed(&cfg, &scope(Some(project))));
        assert!(!context_allowed(&cfg, &scope(Some(Uuid::from_u128(8)))));
        assert!(!context_allowed(&json!({}), &scope(Some(project))));
    }
}
