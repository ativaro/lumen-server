//! Selected read-only project tools use the same credential relay as ordinary MCP calls.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_client::Client,
    mcp_grants as grants,
    mcp_transport::{Authority, Credential},
    service_config,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode, Uri},
};
use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use std::{
    sync::{Arc, Mutex},
    time::Duration,
};
use uuid::Uuid;

#[derive(Clone)]
enum Principal {
    Session(HeaderMap),
    Actor(Uuid),
}

struct Watch {
    db: Database,
    principal: Principal,
    project: Uuid,
    id: Uuid,
    revision: i64,
    nonce: Option<Uuid>,
    selected: Mutex<Option<String>>,
}
async fn checked(
    db: &Database,
    principal: &Principal,
    project: Uuid,
    id: Uuid,
    revision: Option<i64>,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    let mut tx = match principal {
        Principal::Session(headers) => {
            db.begin(headers, &Method::GET, Scope::Area("projects"))
                .await?
        }
        Principal::Actor(actor) => db.mcp_actor(*actor).await?,
    };
    if tx.project_resource_grants().await?.is_some_and(|v| {
        !["projects", "services"]
            .iter()
            .all(|area| v.iter().any(|v| v == area))
    }) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Gerät benötigt Projekt- und Dienstzugriff.",
        ));
    }
    let project_row = crate::project_collections::current(&mut tx, project).await?;
    if project_row["archived"] == true
        || !matches!(project_row["role"].as_str(), Some("manager" | "editor"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Das beobachtete Projekt ist nicht freigegeben.",
        ));
    }
    let (row, cfg) = grants::service(&mut tx, id, false).await?;
    if cfg["enabled"] != true
        || cfg["allow_tools"] != true
        || revision.is_some_and(|v| row["revision"] != v)
    {
        return Err(grants::ended());
    }
    if cfg["project_ids"]
        .as_array()
        .is_none_or(|v| !v.contains(&json!(project)))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diesen Dienst zuerst ausdrücklich für das Projekt freigeben.",
        ));
    }
    service_config::approved(&mut tx, row["origin"].as_str().ok_or_else(invalid)?).await?;
    Ok((tx, row, cfg))
}

async fn state(
    db: &Database,
    principal: &Principal,
    project: Uuid,
    id: Uuid,
    revision: Option<i64>,
) -> Result<(Value, Value), ApiError> {
    let (tx, row, cfg) = checked(db, principal, project, id, revision).await?;
    tx.commit().await?;
    Ok((row, cfg))
}

async fn oauth_token(
    db: &Database,
    principal: &Principal,
    project: Uuid,
    id: Uuid,
    revision: i64,
) -> Result<String, ApiError> {
    let authority = Arc::new(Watch {
        db: db.clone(),
        principal: principal.clone(),
        project,
        id,
        revision,
        nonce: None,
        selected: Mutex::new(None),
    });
    crate::mcp_oauth_tokens::ensure(
        id,
        || checked(db, principal, project, id, Some(revision)),
        authority,
    )
    .await
}
impl Authority for Watch {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async {
            let (_, cfg) = state(
                &self.db,
                &self.principal,
                self.project,
                self.id,
                Some(self.revision),
            )
            .await?;
            if let Some(nonce) = self.nonce {
                let live = grants::live(&self.db, self.id, self.revision).await?;
                if live.nonce != nonce {
                    return Err(grants::ended());
                }
            } else if cfg["vault_ref"].is_object() {
                return Err(grants::ended());
            }
            Ok(())
        })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let selected = self
                .selected
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            if selected.is_none() || request["params"]["name"].as_str() != selected.as_deref() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Nur das ausdrücklich gewählte Lesewerkzeug ist freigegeben.",
                ));
            }
            self.check().await
        })
    }
    fn accept(&self, _: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        // Transport polling covers progress frames; observe rechecks before publishing the result.
        Box::pin(async { Ok(()) })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
}

async fn observe(
    db: &Database,
    principal: &Principal,
    project: Uuid,
    id: Uuid,
    selection: Option<&Value>,
    expected: Option<i64>,
) -> Result<Value, ApiError> {
    let operation = async {
        let (row, cfg) = state(db, principal, project, id, expected).await?;
        let revision = row["revision"].as_i64().ok_or_else(invalid)?;
        let mut values = HeaderMap::new();
        let (url, secrets, nonce, scope) = if cfg["vault_ref"].is_object() {
            let grant = grants::live(db, id, revision).await?;
            values.insert(
                "authorization",
                HeaderValue::from_str(&format!("Bearer {}", grant.token)).map_err(|_| invalid())?,
            );
            (
                grant.url.clone(),
                vec![grant.token.clone()],
                Some(grant.nonce),
                grant.nonce.to_string(),
            )
        } else {
            if cfg["oauth"] == true {
                let token = oauth_token(db, principal, project, id, revision).await?;
                values.insert(
                    "authorization",
                    HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| invalid())?,
                );
            } else {
                for (name, value) in cfg["headers"].as_object().ok_or_else(invalid)? {
                    values.append(
                        HeaderName::from_bytes(name.as_bytes()).map_err(|_| invalid())?,
                        HeaderValue::from_str(value.as_str().ok_or_else(invalid)?)
                            .map_err(|_| invalid())?,
                    );
                }
            }
            (
                cfg["url"].as_str().ok_or_else(invalid)?.to_owned(),
                vec![],
                None,
                format!("stored:{id}:{revision}"),
            )
        };
        let authority = Arc::new(Watch {
            db: db.clone(),
            principal: principal.clone(),
            project,
            id,
            revision,
            nonce,
            selected: Mutex::new(None),
        });
        let credential = Credential {
            url,
            origin: row["origin"].as_str().ok_or_else(invalid)?.to_owned(),
            plaintext: cfg["allow_plaintext"] == true,
            headers: values,
            secrets,
            scope: crate::mcp_sessions::Scope {
                grant: scope,
                task: format!("watch:{project}:{}", Uuid::new_v4()),
            },
            authority: authority.clone(),
        };
        let mut client = Client::new(credential, grants::hub().sessions.clone());
        client.initialize().await?;
        let tools = client.tools().await?;
        let result = if let Some(selection) = selection {
            let name = selection["tool"].as_str().ok_or_else(invalid)?;
            let tool = tools.iter().find(|t| t["name"] == name).ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Nur ausdrücklich lesende MCP-Werkzeuge können beobachtet werden.",
            ))?;
            *authority.selected.lock().unwrap_or_else(|e| e.into_inner()) = Some(name.to_owned());
            let text = client
                .call(
                    tool,
                    selection
                        .get("arguments")
                        .cloned()
                        .unwrap_or_else(|| json!({})),
                )
                .await?;
            json!({"revision":revision,"text":text,"title":format!("{} · {name}",row["title"].as_str().ok_or_else(invalid)?)})
        } else {
            json!(tools)
        };
        authority.check().await?;
        Ok(result)
    };
    tokio::time::timeout(Duration::from_secs(30), operation)
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Die MCP-Quelle antwortet nicht rechtzeitig.",
            )
        })?
}

pub(crate) struct Capture {
    pub value: Value,
    pub nonce: Option<Uuid>,
}

pub(crate) async fn capture(
    db: &Database,
    headers: &HeaderMap,
    project: Uuid,
    selection: &Value,
) -> Result<Capture, ApiError> {
    capture_as(db, Principal::Session(headers.clone()), project, selection).await
}

pub(crate) async fn capture_actor(
    db: &Database,
    actor: Uuid,
    project: Uuid,
    selection: &Value,
) -> Result<Capture, ApiError> {
    capture_as(db, Principal::Actor(actor), project, selection).await
}

async fn capture_as(
    db: &Database,
    principal: Principal,
    project: Uuid,
    selection: &Value,
) -> Result<Capture, ApiError> {
    let id = selection["connection_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let (row, cfg) = state(db, &principal, project, id, None).await?;
    let revision = row["revision"].as_i64().ok_or_else(invalid)?;
    let nonce = if cfg["vault_ref"].is_object() {
        Some(grants::live(db, id, revision).await?.nonce)
    } else {
        None
    };
    let value = observe(db, &principal, project, id, Some(selection), Some(revision)).await?;
    if let Some(nonce) = nonce
        && grants::live(db, id, revision).await?.nonce != nonce
    {
        return Err(grants::ended());
    }
    Ok(Capture { value, nonce })
}

pub(crate) async fn tools(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    Ok(Json(
        observe(&db, &Principal::Session(headers), project, id, None, None).await?,
    ))
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket {
    purpose: String,
    user_id: Uuid,
    project_id: Uuid,
    selection: Selection,
    revision: i64,
}
#[derive(serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    kind: String,
    connection_id: Uuid,
    tool: String,
    #[serde(default = "empty_arguments")]
    arguments: Value,
}
fn empty_arguments() -> Value {
    json!({})
}

pub(crate) async fn internal(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger Beobachtungsauftrag.");
    let mut values = headers.get_all("authorization").iter();
    let header = values
        .next()
        .and_then(|h| h.to_str().ok())
        .and_then(|h| h.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if values.next().is_some() {
        return Err(denied());
    }
    let ticket: Ticket =
        serde_json::from_value(service_config::ticket(header, 60)?).map_err(|_| denied())?;
    if !["project-watch-mcp", "project-watch-mcp-check"].contains(&ticket.purpose.as_str())
        || ticket.selection.kind != "mcp"
        || ticket.selection.tool.is_empty()
        || ticket.selection.tool.chars().count() > 200
        || !ticket.selection.arguments.is_object()
        || ticket.selection.arguments.to_string().len() > 16000
        || ticket.revision < 1
    {
        return Err(denied());
    }
    let principal = Principal::Actor(ticket.user_id);
    if ticket.purpose == "project-watch-mcp-check" {
        let (row, cfg) = state(
            &db,
            &principal,
            ticket.project_id,
            ticket.selection.connection_id,
            Some(ticket.revision),
        )
        .await?;
        if cfg["vault_ref"].is_object() {
            grants::live(&db, ticket.selection.connection_id, ticket.revision).await?;
        } else {
            service_config::endpoint(
                cfg["url"].as_str().ok_or_else(invalid)?,
                row["origin"].as_str().ok_or_else(invalid)?,
                cfg["allow_plaintext"] == true,
            )
            .await?;
        }
        return Ok(Json(json!({"revision":ticket.revision})));
    }
    Ok(Json(
        observe(
            &db,
            &principal,
            ticket.project_id,
            ticket.selection.connection_id,
            Some(&serde_json::to_value(ticket.selection).map_err(|_| invalid())?),
            Some(ticket.revision),
        )
        .await?,
    ))
}
