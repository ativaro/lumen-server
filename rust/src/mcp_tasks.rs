//! A signed connector ticket names one actor, running task generation and service revision.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mcp_grants as grants,
    mcp_receipts::{Outcome, Record},
    mcp_transport::{Authority, Credential},
};
use axum::{
    body::Body,
    extract::{Path, State},
    http::{HeaderMap, HeaderValue, Method, Response, StatusCode},
};
use futures_util::future::BoxFuture;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::sync::Arc;
use uuid::Uuid;

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket {
    purpose: String,
    user_id: Uuid,
    task_id: Uuid,
    generation: i32,
    connection_id: Uuid,
    revision: i32,
}
fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Dieser Auftrag ist beendet oder wurde ersetzt.",
    )
}
fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Keine aktuelle MCP-Auftragsfreigabe.",
    )
}

async fn routine(
    tx: &mut RequestTransaction,
    task: &Value,
    cfg: &Value,
    id: Uuid,
) -> Result<(), ApiError> {
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'data_owner',lumen_data_key(data_owner),'revision',revision,'enabled',enabled,'kind',kind,'project_item_id',project_item_id,'watch_project',watch_project,'service_refs',service_refs,'code_plan',code_plan,'prompt',prompt,'name',name,'source_ids',source_ids) FROM routines WHERE id=$1 AND user_id=lumen_uid() FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(denied)?.0;
    if row["revision"] != task["routine_revision"]
        || row["enabled"] != true && task["manual_run"] != true
        || row["kind"] != "assistant"
        || row["data_owner"] != task["data_owner"]
        || !row["project_item_id"].is_null()
        || row["watch_project"] == true
        || row["service_refs"].as_array().is_none_or(|v| !v.is_empty())
        || cfg["routine_ids"]
            .as_array()
            .is_none_or(|v| !v.contains(&json!(id)))
    {
        return Err(denied());
    }
    if let Some(key) = task["idempotency_key"]
        .as_str()
        .filter(|k| k.starts_with("cr:"))
    {
        let parts = key.split(':').collect::<Vec<_>>();
        if parts.len() != 4 {
            return Err(denied());
        }
        let device = parts[1].parse::<Uuid>().map_err(|_| denied())?;
        let version = parts[2]
            .parse::<i32>()
            .ok()
            .filter(|v| *v > 0)
            .ok_or_else(denied)?;
        parts[3].parse::<Uuid>().map_err(|_| denied())?;
        if task["tool_device_id"] != json!(device)
            || task["manual_run"] != true
            || !row["code_plan"].is_null()
            || task["prompt"]
                != if row["prompt"].as_str().is_some_and(|s| !s.is_empty()) {
                    row["prompt"].clone()
                } else {
                    row["name"].clone()
                }
            || task["context_ids"] != row["source_ids"]
            || task["service_refs"] != row["service_refs"]
            || task["tools_enabled"] == true
            || !task["parent_id"].is_null()
            || task["attachments"].as_array().is_none_or(|v| !v.is_empty())
            || !task["media_file"].is_null()
            || !task["photo_import_id"].is_null()
        {
            return Err(denied());
        }
        sqlx::query("SELECT lumen_lock_code_workflow_device($1,$2)")
            .bind(device)
            .bind(version)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    Ok(())
}

struct Access {
    transaction: RequestTransaction,
    connection: Value,
    config: Value,
    grant: Option<Arc<grants::Grant>>,
}

async fn authorize(db: &Database, ticket: &Ticket) -> Result<Access, ApiError> {
    let mut tx = db.mcp_actor(ticket.user_id).await?;
    let (connection, config, grant) = check(db, ticket, &mut tx).await?;
    Ok(Access {
        transaction: tx,
        connection,
        config,
        grant,
    })
}

async fn check(
    db: &Database,
    ticket: &Ticket,
    tx: &mut RequestTransaction,
) -> Result<(Value, Value, Option<Arc<grants::Grant>>), ApiError> {
    let task:Option<Json<Value>>=sqlx::query_scalar(r#"SELECT jsonb_build_object(
        'id',id,'data_owner',lumen_data_key(data_owner),'generation',generation,'state',state,'live',lease_until>clock_timestamp(),
        'kind',kind,'target',target,'tools_enabled',tools_enabled,'service_refs',service_refs,'routine_id',routine_id,
        'routine_revision',routine_revision,'manual_run',manual_run,'idempotency_key',idempotency_key,'tool_device_id',tool_device_id,
        'parent_id',parent_id,'rerun_of',rerun_of,'context_ids',context_ids,'attachments',attachments,'media_file',media_file,'photo_import_id',photo_import_id,
        'prompt',CASE WHEN idempotency_key LIKE 'cr:%' THEN prompt ELSE NULL END)
        FROM tasks WHERE id=$1 AND actor_id=lumen_uid() FOR SHARE"#)
        .bind(ticket.task_id).fetch_optional(tx.connection()).await?;
    let task = task.ok_or_else(ended)?.0;
    if task["generation"] != ticket.generation || task["state"] != "running" || task["live"] != true
    {
        return Err(ended());
    }
    if task["kind"] != "assistant"
        || task["target"] != "server"
        || task["tools_enabled"] != true && !task["routine_id"].is_string()
        || task["service_refs"]
            .as_array()
            .is_none_or(|v| !v.is_empty())
        || task["data_owner"] != json!(crate::file_upload::Owner(ticket.user_id, None).key())
    {
        return Err(denied());
    }
    let project_run: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_runs WHERE task_id=$1)")
            .bind(ticket.task_id)
            .fetch_one(tx.connection())
            .await?;
    if project_run {
        return Err(denied());
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(crate::file_upload::Owner(ticket.user_id, None).sql())
        .execute(tx.connection())
        .await?;
    let (row, cfg) = grants::service(tx, ticket.connection_id, false).await?;
    if row["revision"] != ticket.revision
        || cfg["enabled"] != true
        || cfg["allow_tools"] != true
        || cfg["vault_ref"].is_object() != (ticket.purpose == "vault-mcp")
    {
        return Err(denied());
    }
    let code: Option<Json<Value>> =
        sqlx::query_scalar("SELECT jsonb_build_object('mode',mode,'entry_id',entry_id) FROM code_native_turns WHERE task_id=$1")
            .bind(ticket.task_id)
            .fetch_optional(tx.connection())
            .await?;
    let project: Option<Uuid> =
        sqlx::query_scalar("SELECT project_id FROM project_chat_contexts WHERE task_id=$1")
            .bind(ticket.task_id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(code) = code.as_ref() {
        if code.0["mode"] != "build" || project.is_some() || task["routine_id"].is_string() {
            return Err(denied());
        }
        let valid: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,true)")
            .bind(ticket.task_id)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        let entry = code.0["entry_id"]
            .as_str()
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(denied)?;
        let item:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('project_id',project_id) FROM code_library WHERE id=$1 AND NOT archived AND kind='code' FOR SHARE").bind(entry).fetch_optional(tx.connection()).await?;
        let item = item.ok_or_else(denied)?.0;
        if !valid
            || cfg["code_ids"]
                .as_array()
                .is_none_or(|a| !a.contains(&json!(entry)))
        {
            return Err(denied());
        }
        if let Some(project) = item["project_id"].as_str() {
            crate::project_collections::current(tx, project.parse().map_err(|_| denied())?).await?;
        }
    } else if let Some(project) = project {
        if task["routine_id"].is_string() {
            return Err(denied());
        }
        sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
            .bind(ticket.task_id)
            .bind(db.origin())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        let row = crate::project_collections::current(tx, project).await?;
        if row["archived"] == true
            || !matches!(row["role"].as_str(), Some("manager" | "editor"))
            || cfg["project_ids"]
                .as_array()
                .is_none_or(|a| !a.contains(&json!(project)))
        {
            return Err(denied());
        }
    }
    if let Some(id) = task["routine_id"].as_str() {
        routine(tx, &task, &cfg, id.parse().map_err(|_| denied())?).await?;
    }
    crate::code_workflow::task(db, tx, &task).await?;
    if let Some(device) = task["tool_device_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
    {
        let mut areas = vec!["services", if code.is_some() { "code" } else { "tasks" }];
        if project.is_some() {
            areas.push("projects");
        }
        crate::code_content::device(tx, device, &areas).await?;
    }
    crate::service_config::approved(tx, row["origin"].as_str().ok_or_else(denied)?).await?;
    let grant = if ticket.purpose == "vault-mcp" {
        Some(grants::live(db, ticket.connection_id, i64::from(ticket.revision)).await?)
    } else {
        None
    };
    if grant.is_none() {
        grants::prune_task_scopes(
            tx,
            &format!("stored:{}:{}", ticket.connection_id, ticket.revision),
        )
        .await?;
    }
    Ok((row, cfg, grant))
}

pub(crate) async fn receipt(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    row: &Value,
) -> Result<(), ApiError> {
    let meta = row["source_revisions"]["_remote_mcp"]
        .as_object()
        .ok_or_else(denied)?;
    if meta.len() != 6
        || [
            "id",
            "revision",
            "origin",
            "generation",
            "tool",
            "request_hash",
        ]
        .iter()
        .any(|k| !meta.contains_key(*k))
        || meta["generation"].as_i64().is_none()
        || meta["revision"].as_i64().is_none()
        || row["actor_id"] != task["actor_id"]
        || row["data_owner"] != task["data_owner"]
    {
        return Err(denied());
    }
    let connection_id = meta["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(denied)?;
    let (service, cfg) = grants::service(tx, connection_id, false).await?;
    if service["revision"] != meta["revision"]
        || service["origin"] != meta["origin"]
        || service["data_owner"] != crate::photo_publish::owner(task)?.key()
    {
        return Err(denied());
    }
    let ticket = Ticket {
        purpose: if cfg["vault_ref"].is_object() {
            "vault-mcp"
        } else {
            "remote-mcp"
        }
        .into(),
        user_id: tx.session.id,
        task_id: task["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(denied)?,
        generation: task["generation"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(denied)?,
        connection_id,
        revision: meta["revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(denied)?,
    };
    check(db, &ticket, tx).await?;
    Ok(())
}

struct TaskAuthority {
    db: Database,
    ticket: Ticket,
    nonce: Option<Uuid>,
    origin: String,
    record: tokio::sync::Mutex<Option<Arc<Record>>>,
}
impl TaskAuthority {
    async fn current(&self) -> Result<RequestTransaction, ApiError> {
        let access = authorize(&self.db, &self.ticket).await?;
        if access.grant.as_ref().map(|g| g.nonce) != self.nonce {
            return Err(grants::ended());
        }
        Ok(access.transaction)
    }
}
impl Authority for TaskAuthority {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async {
            self.current().await?.commit().await?;
            Ok(())
        })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let tx = self.current().await?;
            let secret = std::env::var("LUMEN_SECRET_KEY").map_err(|_| invalid())?;
            if secret.chars().count() < 32 {
                return Err(invalid());
            }
            let record = Arc::new(Record::prepare(
                self.ticket.user_id,
                self.ticket.task_id,
                self.ticket.generation,
                &json!({"id":self.ticket.connection_id,"revision":self.ticket.revision,"origin":self.origin}),
                &request,
                secret.as_bytes(),
            )?);
            let mut slot = self.record.lock().await;
            if slot.is_some() {
                return Err(ended());
            }
            *slot = Some(record.clone());
            record.reserve(tx).await
        })
    }
    fn accept(&self, response: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let mut slot = self.record.lock().await;
            let Some(record) = slot.as_ref() else {
                return Ok(());
            };
            let Some(outcome) = record.accept(&response) else {
                return Ok(());
            };
            let (tx, outcome) = match self.current().await {
                Ok(tx) => (tx, outcome),
                Err(_) => (
                    self.db.mcp_actor(self.ticket.user_id).await?,
                    Outcome::unknown(),
                ),
            };
            record.finish(tx, outcome).await?;
            *slot = None;
            Ok(())
        })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {
            let mut slot = self.record.lock().await;
            if let Some(record) = slot.as_ref()
                && let Ok(tx) = self.db.mcp_actor(self.ticket.user_id).await
                && record.finish(tx, Outcome::unknown()).await.is_ok()
            {
                *slot = None;
            }
        })
    }
}

async fn proxy(
    db: Database,
    id: Uuid,
    method: Method,
    headers: HeaderMap,
    body: Body,
    purpose: &str,
) -> Result<Response<Body>, ApiError> {
    let mut tokens = headers.get_all("authorization").iter();
    let token = tokens
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .filter(|s| s.len() <= 8192)
        .ok_or_else(denied)?;
    if tokens.next().is_some() {
        return Err(denied());
    }
    let ticket: Ticket = serde_json::from_value(crate::service_config::ticket(token, 3600)?)
        .map_err(|_| denied())?;
    if ticket.purpose != purpose
        || ticket.connection_id != id
        || ticket.generation < 0
        || ticket.revision < 1
    {
        return Err(denied());
    }
    let access = authorize(&db, &ticket).await?;
    access.transaction.commit().await?;
    if method == Method::HEAD {
        let mut response = Response::new(Body::empty());
        *response.status_mut() = StatusCode::NO_CONTENT;
        response
            .headers_mut()
            .insert("cache-control", HeaderValue::from_static("no-store"));
        if let Some(grant) = access.grant.as_ref() {
            response.headers_mut().insert(
                "x-lumen-grant-expires",
                HeaderValue::from_str(&grant.expires).map_err(|_| invalid())?,
            );
        }
        return Ok(response);
    }
    let authority = Arc::new(TaskAuthority {
        db: db.clone(),
        ticket: ticket.clone(),
        nonce: access.grant.as_ref().map(|g| g.nonce),
        origin: access.connection["origin"]
            .as_str()
            .ok_or_else(denied)?
            .to_owned(),
        record: tokio::sync::Mutex::new(None),
    });
    let cfg = &access.config;
    let mut outgoing = HeaderMap::new();
    let (url, plaintext, secrets, scope) = if let Some(grant) = access.grant.as_ref() {
        outgoing.insert(
            axum::http::header::AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {}", grant.token)).map_err(|_| invalid())?,
        );
        (
            grant.url.clone(),
            false,
            vec![grant.token.clone()],
            grant.nonce.to_string(),
        )
    } else {
        if cfg["oauth"] == true {
            let token = crate::mcp_oauth_tokens::ensure(
                id,
                || async {
                    let access = authorize(&db, &ticket).await?;
                    Ok((access.transaction, access.connection, access.config))
                },
                authority.clone(),
            )
            .await?;
            outgoing.insert(
                axum::http::header::AUTHORIZATION,
                HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| invalid())?,
            );
        } else {
            for (name, value) in cfg["headers"].as_object().ok_or_else(denied)? {
                outgoing.append(
                    axum::http::HeaderName::from_bytes(name.as_bytes()).map_err(|_| denied())?,
                    HeaderValue::from_str(value.as_str().ok_or_else(denied)?)
                        .map_err(|_| denied())?,
                );
            }
        }
        (
            cfg["url"].as_str().ok_or_else(denied)?.to_owned(),
            cfg["allow_plaintext"] == true,
            vec![],
            format!("stored:{id}:{}", ticket.revision),
        )
    };
    let credential = Credential {
        url,
        origin: authority.origin.clone(),
        plaintext,
        headers: outgoing,
        secrets,
        scope: crate::mcp_sessions::Scope {
            grant: scope,
            task: format!("{}:{}", ticket.task_id, ticket.generation),
        },
        authority,
    };
    crate::mcp_transport::relay(
        method,
        headers,
        body,
        credential,
        grants::hub().sessions.clone(),
    )
    .await
}

pub(crate) async fn vault_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "vault-mcp").await
}
pub(crate) async fn remote_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "remote-mcp").await
}
