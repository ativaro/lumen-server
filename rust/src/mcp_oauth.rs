//! Browser-approved MCP OAuth: one bounded flow, bound to its original login and connection revision.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_oauth_protocol as protocol, mcp_oauth_tokens as tokens,
    mcp_transport::{Authority, Credential},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri},
    response::{Html, IntoResponse, Response},
};
use base64::Engine;
use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{
        Arc, Mutex, OnceLock,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use uuid::Uuid;

fn expired() -> ApiError {
    ApiError(
        StatusCode::GONE,
        "Diese MCP-Anmeldung ist nicht mehr verfügbar.",
    )
}
fn random() -> Result<String, ApiError> {
    use ring::rand::SecureRandom;
    let mut bytes = [0u8; 32];
    ring::rand::SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| tokens::denied())?;
    Ok(base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes))
}
#[derive(Default)]
struct Phase {
    status: &'static str,
    url: Option<String>,
    code: Option<String>,
    issuer: Option<String>,
    require_issuer: bool,
    /// The person's own client is in play or needed: the answer carries the redirect address.
    own: bool,
    /// The rights this sign-in chooses among, and the ones chosen (`None`: all of them).
    offered: Vec<String>,
    chosen: Option<Vec<String>>,
    /// Her connections whose own client signs in at the same place: offered for this one.
    reuse: Vec<Value>,
}
struct Flow {
    main: String,
    db: Database,
    id: Uuid,
    user: Uuid,
    session: String,
    revision: i64,
    /// Identifier and secret the person just typed or took over from another connection; kept in memory until
    /// the sign-in succeeds.
    typed: Option<(String, String)>,
    /// Where a client taken over was made: it is sent nowhere else.
    taken_from: Option<String>,
    /// The rights the person just chose.
    picked: Option<Vec<String>>,
    /// How the own client hands over its secret, where the service lists no way: named by the guide or taken
    /// over with the client.
    secret_way: Option<String>,
    nonce: String,
    deadline: Instant,
    cancelled: AtomicBool,
    phase: Mutex<Phase>,
    wake: tokio::sync::Notify,
}
fn flows() -> &'static Mutex<HashMap<Uuid, Arc<Flow>>> {
    static FLOWS: OnceLock<Mutex<HashMap<Uuid, Arc<Flow>>>> = OnceLock::new();
    FLOWS.get_or_init(Mutex::default)
}
fn lock<T>(value: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}

impl Flow {
    async fn current(&self) -> Result<(RequestTransaction, Value, Value), ApiError> {
        if self.cancelled.load(Ordering::Acquire) || Instant::now() >= self.deadline {
            return Err(expired());
        }
        let mut tx = self.db.grant_session(&self.session, self.user).await?;
        let (row, cfg) = crate::mcp_grants::service(&mut tx, self.id, false).await?;
        if Database::main_on(tx.connection(), self.db.origin()).await? != self.main {
            return Err(expired());
        }
        if row["revision"] != self.revision
            || cfg["oauth"] != true
            || cfg["vault_ref"].is_object()
            || cfg["enabled"] != true
        {
            return Err(tokens::denied());
        }
        crate::service_config::approved(&mut tx, row["origin"].as_str().ok_or_else(invalid)?)
            .await?;
        let waiting_url = lock(&self.phase).url.clone();
        if let Some(url) = waiting_url {
            crate::service_config::approved(&mut tx, &protocol::origin(&url)?).await?;
        }
        Ok((tx, row, cfg))
    }
    async fn request(
        self: &Arc<Self>,
        url: &str,
        method: Method,
        headers: HeaderMap,
        body: Option<Vec<u8>>,
    ) -> Result<tokens::Reply, ApiError> {
        let (mut tx, _, _) = self.current().await?;
        crate::service_config::approved(&mut tx, &protocol::origin(url)?).await?;
        tx.commit().await?;
        let reply = crate::mcp_transport::Watch::new(self.clone())
            .wait(tokens::send(url, method, headers, body))
            .await?;
        let (mut tx, _, _) = self.current().await?;
        crate::service_config::approved(&mut tx, &protocol::origin(url)?).await?;
        tx.commit().await?;
        Ok(reply)
    }
    async fn document(self: &Arc<Self>, url: &str) -> Result<(Option<Value>, bool), ApiError> {
        let mut headers = HeaderMap::new();
        headers.insert(
            "mcp-protocol-version",
            HeaderValue::from_static("2026-07-28"),
        );
        let reply = self.request(url, Method::GET, headers, None).await?;
        let unavailable =
            reply.status.is_server_error() || reply.status == StatusCode::TOO_MANY_REQUESTS;
        Ok((
            (reply.status == StatusCode::OK)
                .then(|| crate::mcp_frames::json(&reply.body).ok())
                .flatten(),
            unavailable,
        ))
    }
    /// `None`: the service refuses to sign up Lumen (or has no such address at all).
    async fn register(self: &Arc<Self>, url: &str, body: Value) -> Result<Option<Value>, ApiError> {
        let mut headers = HeaderMap::new();
        headers.insert("content-type", HeaderValue::from_static("application/json"));
        let reply = self
            .request(
                url,
                Method::POST,
                headers,
                Some(body.to_string().into_bytes()),
            )
            .await?;
        if reply.status.is_server_error() || reply.status == StatusCode::TOO_MANY_REQUESTS {
            return Err(tokens::denied());
        }
        Ok([StatusCode::OK, StatusCode::CREATED]
            .contains(&reply.status)
            .then(|| crate::mcp_frames::json(&reply.body).ok())
            .flatten())
    }
    async fn verify(self: &Arc<Self>, cfg: &Value, token: &str) -> Result<(), ApiError> {
        let mut headers = HeaderMap::new();
        headers.insert(
            "authorization",
            HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| tokens::denied())?,
        );
        let credential = Credential {
            url: cfg["url"].as_str().ok_or_else(invalid)?.to_owned(),
            origin: cfg["origin"].as_str().ok_or_else(invalid)?.to_owned(),
            plaintext: false,
            headers,
            secrets: vec![token.into()],
            scope: crate::mcp_sessions::Scope {
                grant: format!("oauth:{}", self.nonce),
                task: "verification".into(),
            },
            authority: self.clone(),
            program: None,
        };
        let mut client =
            crate::mcp_client::Client::new(credential, Arc::new(Mutex::new(Default::default())));
        client.initialize().await
    }
    /// Her other connections with a client of her own for this sign-in: a name to show, never the client.
    async fn reusable(&self, issuer: &str) -> Result<Vec<Value>, ApiError> {
        let (mut tx, _, _) = self.current().await?;
        let rows: Vec<sqlx::types::Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked AND id<>$1 ORDER BY created LIMIT 50")
            .bind(self.id)
            .fetch_all(tx.connection())
            .await?;
        tx.commit().await?;
        let mut seen = std::collections::HashSet::new();
        let mut found = Vec::new();
        for sqlx::types::Json(row) in rows {
            // An unreadable entry is no offer.
            let Ok(cfg) = crate::service_config::config(&row) else {
                continue;
            };
            let client = &cfg["oauth_data"]["client"];
            if client["own"] == true
                && client["issuer"] == issuer
                && seen.insert(client["client_id"].clone().to_string())
            {
                found.push(json!({"id":row["id"],"title":row["title"]}));
            }
        }
        Ok(found)
    }
    /// The status the flow ends with.
    async fn run(self: &Arc<Self>) -> Result<&'static str, ApiError> {
        let (tx, _, mut cfg) = self.current().await?;
        tx.commit().await?;
        // A different redirect, client or choice of rights needs a fresh sign-in.
        let redirect = redirect_uri(&self.main);
        let redirects = json!([redirect]);
        if self.typed.is_none()
            && self.picked.is_none()
            && cfg["oauth_data"]["tokens"].is_object()
            && cfg["oauth_data"]["client"]["redirect_uris"] == redirects
        {
            if let Ok(token) = tokens::ensure(self.id, || self.current(), self.clone()).await
                && self.verify(&cfg, &token).await.is_ok()
            {
                return Ok("ready");
            }
            let (tx, _, current) = self.current().await?;
            cfg = current;
            tx.commit().await?;
        }
        let url = cfg["url"].as_str().ok_or_else(invalid)?;
        let mut headers = HeaderMap::new();
        headers.insert("content-type", HeaderValue::from_static("application/json"));
        headers.insert(
            "mcp-protocol-version",
            HeaderValue::from_static("2026-07-28"),
        );
        let probe = json!({"jsonrpc":"2.0","id":1,"method":"server/discover","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"Lumen","version":"1.0"},"io.modelcontextprotocol/clientCapabilities":{}}}});
        let mut reply = self
            .request(
                url,
                Method::POST,
                headers.clone(),
                Some(probe.to_string().into_bytes()),
            )
            .await?;
        if [StatusCode::BAD_REQUEST, StatusCode::METHOD_NOT_ALLOWED].contains(&reply.status) {
            headers.remove("mcp-protocol-version");
            let probe = json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"Lumen","version":"1.0"}}});
            reply = self
                .request(
                    url,
                    Method::POST,
                    headers,
                    Some(probe.to_string().into_bytes()),
                )
                .await?;
        }
        // Some services answer the handshake without a login and ask for it only at a tool call.
        let open = reply.status.is_success();
        if !open && ![StatusCode::UNAUTHORIZED, StatusCode::FORBIDDEN].contains(&reply.status) {
            return Err(tokens::denied());
        }
        let challenge = if open {
            Default::default()
        } else {
            protocol::challenge(&reply.headers)?
        };
        if reply.status == StatusCode::FORBIDDEN
            && challenge.get("error").map(String::as_str) != Some("insufficient_scope")
        {
            return Err(tokens::denied());
        }
        let mut resource = Value::Null;
        let mut resource_unavailable = false;
        let mut server = None;
        for candidate in protocol::discovery(
            url,
            challenge.get("resource_metadata").map(String::as_str),
            false,
        )? {
            let (value, unavailable) = self.document(&candidate).await?;
            resource_unavailable |= unavailable;
            if let Some(value) = value {
                let Some(servers) = value["authorization_servers"]
                    .as_array()
                    .filter(|v| !v.is_empty() && v.len() <= 16)
                else {
                    continue;
                };
                if !value["resource"].is_string() {
                    continue;
                }
                protocol::resource(url, &value)?;
                let first = servers[0].as_str().ok_or_else(tokens::denied)?;
                protocol::origin(first)?;
                server = Some(first.to_owned());
                resource = value;
                break;
            }
        }
        // Then only the service's own metadata says that it is protected.
        if resource.is_null() && (resource_unavailable || open) {
            return Err(tokens::denied());
        }
        let expected = server.clone().unwrap_or(protocol::origin(url)?);
        let mut metadata = Value::Null;
        let mut metadata_unavailable = false;
        for candidate in protocol::discovery(url, server.as_deref(), true)? {
            let (value, unavailable) = self.document(&candidate).await?;
            metadata_unavailable |= unavailable;
            if let Some(value) = value {
                protocol::issuer(&value, &expected)?;
                metadata = value;
                break;
            }
        }
        if (server.is_some() || metadata_unavailable) && metadata.is_null() {
            return Err(tokens::denied());
        }
        let named = protocol::scopes(
            challenge.get("scope").map(String::as_str),
            &resource,
            &metadata,
        )?;
        // What the connection says it needs, and of that what she chose, goes before what the service names.
        let needed = protocol::rights(&cfg["scopes"]);
        let offered = protocol::offered(needed.as_deref(), named.as_deref());
        let chosen = self
            .picked
            .clone()
            .or_else(|| protocol::rights(&cfg["oauth_data"]["chosen"]))
            .map(|mut list| {
                list.retain(|name| offered.contains(name));
                list
            });
        // Nothing left of a choice is not „everything“.
        if chosen.as_ref().is_some_and(Vec::is_empty) {
            return Err(tokens::denied());
        }
        let chosen = chosen.filter(|list| offered.iter().any(|name| !list.contains(name)));
        let scope = match chosen.clone().or(needed) {
            None => named,
            Some(mut list) => {
                if named
                    .as_deref()
                    .is_some_and(|v| v.split(' ').any(|s| s == "offline_access"))
                    && !list.iter().any(|s| s == "offline_access")
                {
                    list.push("offline_access".into());
                }
                protocol::scopes(Some(&list.join(" ")), &resource, &metadata)?
            }
        };
        let base = protocol::origin(url)?;
        // A service that describes its sign-in and names no place to sign up has none; only without any
        // description is the usual address tried (MCP 2025-03-26, fallbacks without metadata).
        let registration_url = metadata["registration_endpoint"]
            .as_str()
            .map(str::to_owned)
            .or_else(|| metadata.is_null().then(|| format!("{base}/register")));
        let issuer = metadata["issuer"].as_str().unwrap_or(&expected);
        if self
            .taken_from
            .as_deref()
            .is_some_and(|from| from != issuer)
        {
            return Err(tokens::denied());
        }
        let saved = &cfg["oauth_data"]["client"];
        // Re-register automatic clients. Only the owner can change a manual registration
        // at the service, so keep its credentials and offer the new address to copy.
        let saved = (saved["issuer"] == issuer
            && (saved["own"] == true || saved["redirect_uris"] == redirects))
            .then_some(saved);
        let own = self.typed.is_some() || saved.is_some_and(|client| client["own"] == true);
        {
            let mut phase = lock(&self.phase);
            phase.own = own;
            phase.issuer = Some(issuer.to_owned());
            phase.offered = offered;
            phase.chosen = chosen.clone();
        }
        let client = if let Some((id, secret)) = &self.typed {
            let way = self
                .secret_way
                .as_deref()
                .or_else(|| saved.and_then(|client| client["token_endpoint_auth_method"].as_str()));
            protocol::own_client(id, secret, &metadata, issuer, &redirect, way)?
        } else if let Some(saved) = saved {
            let mut registration = saved.clone();
            if own {
                registration["redirect_uris"] = redirects;
            }
            let mut client = protocol::registration(&registration, issuer, &redirect)?;
            if own {
                client["own"] = json!(true);
            }
            client
        } else {
            let mut request = json!({"client_name":"Lumen","redirect_uris":[redirect],"token_endpoint_auth_method":"none","grant_types":["authorization_code","refresh_token"],"response_types":["code"]});
            if let Some(scope) = &scope {
                request["scope"] = json!(scope);
            }
            let signed_up = match &registration_url {
                Some(address) => self.register(address, request).await?,
                None => None,
            };
            match signed_up {
                Some(value) => protocol::registration(&value, issuer, &redirect)?,
                // A service that describes its sign-in takes a client the person creates there.
                None if !metadata.is_null() => {
                    let reuse = self.reusable(issuer).await?;
                    let mut phase = lock(&self.phase);
                    phase.own = true;
                    phase.reuse = reuse;
                    return Ok("client_required");
                }
                None => return Err(tokens::denied()),
            }
        };
        if self.typed.is_some() {
            let reuse = self.reusable(issuer).await?;
            lock(&self.phase).reuse = reuse;
        }
        let verifier = random()?;
        let challenge_value = base64::engine::general_purpose::URL_SAFE_NO_PAD
            .encode(Sha256::digest(verifier.as_bytes()));
        let auth_url = metadata["authorization_endpoint"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| format!("{base}/authorize"));
        let (mut tx, _, _) = self.current().await?;
        crate::service_config::approved(&mut tx, &protocol::origin(&auth_url)?).await?;
        // A connection that carries her mailbox: the sign-in names its account, so that she does not take another one
        // by mistake. A hint only; a connection that carries a calendar has no stored address.
        let account: Option<String> = sqlx::query_scalar(
            "SELECT address FROM mail_accounts WHERE service_id=$1 AND NOT revoked",
        )
        .bind(self.id)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        let mut auth_url = reqwest::Url::parse(&auth_url).map_err(|_| tokens::denied())?;
        let reserved = [
            "client_id",
            "response_type",
            "redirect_uri",
            "state",
            "code_challenge",
            "code_challenge_method",
            "scope",
            "resource",
            "prompt",
        ];
        if auth_url
            .query_pairs()
            .any(|(key, _)| reserved.contains(&key.as_ref()) || (own && key == "access_type"))
        {
            return Err(tokens::denied());
        }
        let resource_url = protocol::resource(url, &resource)?;
        {
            let mut pairs = auth_url.query_pairs_mut();
            pairs.extend_pairs([
                (
                    "client_id",
                    client["client_id"].as_str().ok_or_else(invalid)?,
                ),
                ("response_type", "code"),
                ("redirect_uri", &redirect),
                ("state", &self.nonce),
                ("code_challenge", &challenge_value),
                ("code_challenge_method", "S256"),
            ]);
            if !resource.is_null() {
                pairs.append_pair("resource", &resource_url);
            }
            if let Some(account) = &account {
                pairs.append_pair("login_hint", account);
            }
            if let Some(scope) = &scope {
                pairs.append_pair("scope", scope);
            }
            // Without a way to renew, the sign-in would end with the first token. A service that
            // does not know a parameter ignores it (RFC 6749 3.1); an unknown scope it may refuse.
            if own {
                pairs.append_pair("access_type", "offline");
            }
            if own
                || scope
                    .iter()
                    .any(|v| v.split_whitespace().any(|v| v == "offline_access"))
            {
                pairs.append_pair("prompt", "consent");
            }
        }
        if auth_url.as_str().len() > 16000 {
            return Err(tokens::denied());
        }
        {
            let mut phase = lock(&self.phase);
            phase.status = "waiting";
            phase.url = Some(auth_url.to_string());
            phase.issuer = metadata["issuer"].as_str().map(str::to_owned);
            phase.require_issuer =
                metadata["authorization_response_iss_parameter_supported"] == true;
        }
        let code = loop {
            let (tx, _, _) = self.current().await?;
            tx.commit().await?;
            let notified = self.wake.notified();
            if let Some(code) = lock(&self.phase).code.take() {
                break code;
            }
            tokio::select! {_ = notified=>{},_ = tokio::time::sleep(Duration::from_millis(500))=>{}}
        };
        let mut pairs = vec![
            ("grant_type".into(), "authorization_code".into()),
            (
                "client_id".into(),
                client["client_id"].as_str().ok_or_else(invalid)?.into(),
            ),
            ("code".into(), code),
            ("redirect_uri".into(), redirect),
            ("code_verifier".into(), verifier),
        ];
        if !resource.is_null() {
            pairs.push(("resource".into(), resource_url));
        }
        let (headers, body) = tokens::token_form(&client, pairs)?;
        let token_url = metadata["token_endpoint"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| format!("{base}/token"));
        let reply = self
            .request(&token_url, Method::POST, headers, Some(body.into_bytes()))
            .await?;
        if ![StatusCode::OK, StatusCode::CREATED].contains(&reply.status) {
            return Err(tokens::denied());
        }
        let mut result = crate::mcp_frames::json(&reply.body).map_err(|_| tokens::denied())?;
        if result["scope"].is_null()
            && let Some(scope) = scope
        {
            result["scope"] = json!(scope);
        }
        let mut fresh = cfg.clone();
        fresh["oauth_data"] = json!({"client":client,"metadata":metadata,"resource":resource,"auth_server_url":server});
        if let Some(chosen) = chosen {
            fresh["oauth_data"]["chosen"] = json!(chosen);
        }
        let data = tokens::rotated(&fresh, &result)?;
        fresh["oauth_data"] = data.clone();
        let token = tokens::access(&fresh, 0)?.ok_or_else(tokens::denied)?;
        self.verify(&cfg, &token).await?;
        tokens::access(&fresh, 0)?.ok_or_else(tokens::denied)?;
        let _rotation = tokens::lock(self.id).await;
        let (mut tx, row, mut cfg) = self.current().await?;
        cfg["oauth_data"] = data;
        let changed=sqlx::query("UPDATE service_access SET config_cipher=$2 WHERE id=$1 AND config_cipher=$3 AND revision=$4 AND NOT revoked")
            .bind(self.id).bind(crate::service_config::encrypt(&cfg)?).bind(row["config_cipher"].as_str().ok_or_else(invalid)?).bind(self.revision as i32).execute(tx.connection()).await?.rows_affected();
        if changed != 1 {
            return Err(tokens::denied());
        }
        tx.commit().await?;
        Ok("ready")
    }
}
impl Authority for Flow {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let (tx, _, _) = self.current().await?;
            tx.commit().await?;
            Ok(())
        })
    }
    fn start(&self, _: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        self.check()
    }
    fn accept(&self, _: Value) -> BoxFuture<'_, Result<bool, ApiError>> {
        Box::pin(async { self.check().await.map(|()| false) })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
}

/// The body may be empty: it names an own client (typed, or that of another connection) and the chosen rights.
#[derive(Default, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    #[serde(default)]
    client_id: Option<String>,
    #[serde(default)]
    client_secret: String,
    #[serde(default)]
    reuse: Option<Uuid>,
    #[serde(default)]
    scopes: Option<Vec<String>>,
    /// The entry's `token_auth`.
    #[serde(default)]
    token_auth: Option<String>,
}

pub async fn start(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    if tx.session.device != Device::Browser {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Anmeldung bitte in den Servereinstellungen im Browser starten.",
        ));
    }
    let user = tx.session.id;
    tx.commit().await?;
    let main = db.main_address().await?;
    if crate::access::single_header(&headers, "origin") != Some(&main)
        || !Database::on_host(&headers, &main)
    {
        return Ok(Json(json!({"status":"main_address","main_address":main})));
    }
    // Read only now, for a proven browser session.
    let bytes = axum::body::to_bytes(request.into_body(), 16384)
        .await
        .map_err(|_| invalid())?;
    let body: Start = if bytes.is_empty() {
        Start::default()
    } else {
        serde_json::from_slice(&bytes).map_err(|_| invalid())?
    };
    if body.reuse.is_some() && body.client_id.is_some() {
        return Err(invalid());
    }
    if let Some(scopes) = &body.scopes {
        protocol::right_names(scopes)?;
        if scopes.is_empty() {
            return Err(invalid());
        }
    }
    if body
        .token_auth
        .as_deref()
        .is_some_and(|way| way != "client_secret_post")
    {
        return Err(invalid());
    }
    let mut typed = body.client_id.map(|client| {
        (
            client.trim().to_owned(),
            body.client_secret.trim().to_owned(),
        )
    });
    if typed.as_ref().is_some_and(|(client, secret)| {
        !crate::mcp_frames::text(client, 4096)
            || (!secret.is_empty() && !crate::mcp_frames::text(secret, 4096))
    }) {
        return Err(invalid());
    }
    let _flow_edit = tokens::lock(id).await;
    let mut flow = Flow {
        main,
        db,
        id,
        user,
        session: crate::access::session_hash(&headers)?,
        revision: 0,
        typed: None,
        taken_from: None,
        picked: body.scopes,
        secret_way: body.token_auth,
        nonce: random()?,
        deadline: Instant::now() + Duration::from_secs(600),
        cancelled: AtomicBool::new(false),
        phase: Mutex::new(Phase {
            status: "starting",
            ..Default::default()
        }),
        wake: tokio::sync::Notify::new(),
    };
    let mut tx = flow.db.grant_session(&flow.session, user).await?;
    let (row, cfg) = crate::mcp_grants::service(&mut tx, id, false).await?;
    if cfg["oauth"] != true || cfg["vault_ref"].is_object() || cfg["enabled"] != true {
        return Err(tokens::denied());
    }
    flow.revision = row["revision"].as_i64().ok_or_else(invalid)?;
    crate::service_config::approved(&mut tx, row["origin"].as_str().ok_or_else(invalid)?).await?;
    if let Some(other) = body.reuse {
        // A copy of her own client, read here and never shown: removing one connection leaves the other.
        let (_, other) = crate::mcp_grants::service(&mut tx, other, false).await?;
        let client = &other["oauth_data"]["client"];
        if client["own"] != true {
            return Err(tokens::denied());
        }
        let text = |key: &str| client[key].as_str().unwrap_or_default().to_owned();
        typed = Some((text("client_id"), text("client_secret")));
        flow.taken_from = Some(text("issuer"));
        if flow.secret_way.is_none() {
            flow.secret_way = Some(text("token_endpoint_auth_method"));
        }
    }
    flow.typed = typed;
    tx.commit().await?;
    let flow = Arc::new(flow);
    {
        let mut values = lock(flows());
        values.retain(|_, v| {
            if v.deadline <= Instant::now() {
                v.cancelled.store(true, Ordering::Release);
                v.wake.notify_waiters();
                false
            } else {
                true
            }
        });
        if values.len() >= 20 && !values.contains_key(&id) {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Zu viele laufende Anmeldungen.",
            ));
        }
        if let Some(old) = values.insert(id, flow.clone()) {
            old.cancelled.store(true, Ordering::Release);
            old.wake.notify_waiters();
        }
    }
    tokio::spawn(async move {
        let outcome = flow.run().await.unwrap_or("failed");
        if outcome == "ready" {
            // The apps that use this connection start again.
            for ended in [
                crate::calendar_google::signed_in(&flow.db, flow.user, flow.id).await,
                crate::mail_google::signed_in(&flow.db, flow.user, flow.id).await,
                crate::inbox_recipients::signed_in(&flow.db, flow.user, flow.id).await,
            ] {
                if let Err(error) = ended {
                    crate::worker::log("sign_in.clear_failed", &error.0.as_u16().to_string());
                }
            }
        }
        let mut phase = lock(&flow.phase);
        phase.status = if flow.cancelled.load(Ordering::Acquire) {
            "cancelled"
        } else {
            outcome
        };
        phase.url = None;
        phase.code = None;
    });
    Ok(Json(json!({"status":"starting"})))
}
pub async fn status(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    let user = tx.session.id;
    let (row, cfg) = crate::mcp_grants::service(&mut tx, id, false).await?;
    if cfg["oauth"] != true || cfg["vault_ref"].is_object() || cfg["enabled"] != true {
        return Err(tokens::denied());
    }
    tx.commit().await?;
    let session = crate::access::session_hash(&headers)?;
    let flow = lock(flows()).get(&id).cloned();
    let Some(flow) = flow.filter(|v| v.user == user && v.session == session) else {
        return Ok(Json(json!({"status":"idle","url":null})));
    };
    if row["revision"] != flow.revision {
        return Err(tokens::denied());
    }
    let phase = lock(&flow.phase);
    let elapsed = flow.deadline <= Instant::now();
    let mut value = json!({"status":if elapsed{"expired"}else{phase.status},"url":if elapsed{None}else{phase.url.as_ref()}});
    // Also while waiting: with a mistyped identifier a service may never send the person back, and
    // the fields have to stay reachable.
    if phase.own {
        value["redirect"] = json!(redirect_uri(&flow.main));
        if !phase.offered.is_empty() {
            value["scopes"] = json!(phase.offered);
            value["chosen"] = json!(phase.chosen);
        }
        if !phase.reuse.is_empty() {
            value["reuse"] = json!(phase.reuse);
            value["issuer"] = json!(phase.issuer);
        }
    }
    Ok(Json(value))
}
/// Where the service sends the person back; an own client has to name it.
pub fn redirect_uri(main: &str) -> String {
    format!("{}/api/services/mcp/oauth/callback", main)
}
pub async fn callback(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    if uri.query().is_some_and(|q| q.len() > 16000) {
        return Err(invalid());
    }
    let fields = form_urlencoded::parse(uri.query().unwrap_or("").as_bytes())
        .into_owned()
        .collect::<Vec<_>>();
    let get = |name: &str| -> Result<Option<String>, ApiError> {
        let values = fields
            .iter()
            .filter(|(key, _)| key == name)
            .collect::<Vec<_>>();
        if values.len() > 1 {
            return Err(invalid());
        }
        Ok(values.first().map(|(_, v)| v.clone()))
    };
    let state = get("state")?
        .filter(|v| crate::mcp_frames::text(v, 256))
        .ok_or_else(invalid)?;
    let flow = lock(flows())
        .values()
        .find(|f| {
            use subtle::ConstantTimeEq;
            f.nonce.as_bytes().ct_eq(state.as_bytes()).into()
        })
        .cloned()
        .ok_or_else(expired)?;
    if !Database::on_host(&headers, &flow.main) {
        return Err(expired());
    }
    let (tx, _, _) = flow.current().await?;
    tx.commit().await?;
    if headers
        .get("cookie")
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| {
            v.split(';')
                .any(|part| part.trim().starts_with("lumen_session="))
        })
    {
        let tx = db
            .begin(&headers, &Method::GET, Scope::Area("services"))
            .await?;
        if tx.session.id != flow.user || crate::access::session_hash(&headers)? != flow.session {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Anmeldung gehört zu einer anderen Sitzung.",
            ));
        }
        tx.commit().await?;
    }
    let code = get("code")?;
    let error = get("error")?;
    let issuer = get("iss")?;
    if code.is_some() == error.is_some()
        || error
            .as_ref()
            .is_some_and(|e| !crate::mcp_frames::text(e, 128))
    {
        return Err(invalid());
    }
    {
        let mut phase = lock(&flow.phase);
        if phase.status != "waiting" || phase.code.is_some() {
            return Err(expired());
        }
        protocol::callback_issuer(
            &json!({"issuer":phase.issuer,"authorization_response_iss_parameter_supported":phase.require_issuer}),
            issuer.as_deref(),
        )?;
        if error.is_some() {
            flow.cancelled.store(true, Ordering::Release);
            phase.status = "cancelled";
            phase.url = None;
        } else {
            phase.code = Some(
                code.filter(|v| crate::mcp_frames::text(v, 4096))
                    .ok_or_else(invalid)?,
            );
            phase.status = "exchanging";
            phase.url = None;
        }
    }
    flow.wake.notify_waiters();
    Ok(([("cache-control","no-store"),("referrer-policy","no-referrer"),("content-security-policy","default-src 'none'; frame-ancestors 'none'")],Html(if crate::inbox_oauth::english(&headers) { "<!doctype html><html lang=\"en\"><title>Lumen sign-in</title><p>The sign-in is being checked. You can close this window.</p><a href=\"/?app=settings&amp;section=connections\">Back to Lumen</a></html>" } else { "<!doctype html><html lang=\"de\"><title>Lumen Anmeldung</title><p>Die Anmeldung wird geprüft. Du kannst dieses Fenster schließen.</p><a href=\"/?app=settings&amp;section=connections\">Zurück zu Lumen</a></html>" })).into_response())
}
