//! Vault-specific consent never writes a credential to PostgreSQL.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_grants as grants, service_config,
};
use axum::{
    Json,
    body::Body,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use jiff::{Timestamp, fmt::temporal::DateTimePrinter};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::{Duration, Instant};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Action {
    kind: String,
    title: String,
    #[serde(default)]
    path: String,
    connection_id: Uuid,
    revision: i64,
}
impl Action {
    fn parse(value: &Value) -> Result<Self, ApiError> {
        let value: Self = serde_json::from_value(value.clone()).map_err(|_| invalid())?;
        let decoded = percent_encoding::percent_decode_str(&value.path)
            .decode_utf8()
            .map_err(|_| invalid())?;
        if value.kind != "mcp"
            || value.title.is_empty()
            || value.title.chars().count() > 100
            || value.revision < 0
            || value.revision >= i64::from(i32::MAX)
            || value.path.len() > 1000
            || !value.path.is_empty()
                && (!value.path.starts_with('/')
                    || value.path.starts_with("//")
                    || decoded.contains(['#', '\\'])
                    || !decoded.bytes().all(|b| (33..127).contains(&b))
                    || decoded.split('/').any(|p| p == "." || p == ".."))
        {
            return Err(invalid());
        }
        Ok(value)
    }
    fn json(&self) -> Value {
        json!({"kind":"mcp","title":self.title,"path":self.path,"connection_id":self.connection_id,"revision":self.revision})
    }
}

async fn request(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('valid',expires>clock_timestamp()) FROM vault_use_requests r WHERE id=$1 FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(grants::ended)?.0;
    if row["state"] != "pending" || row["valid"] != true {
        return Err(grants::ended());
    }
    Ok(row)
}

pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    body: Body,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("vault_sync"))
        .await?;
    let bytes = axum::body::to_bytes(body, 20000)
        .await
        .map_err(|_| ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Freigabe zu groß."))?;
    let envelope = crate::mcp_frames::json(&bytes).map_err(|_| invalid())?;
    let value = envelope
        .as_object()
        .filter(|v| {
            v.len() == 3
                && ["origin", "url", "token_secret"].iter().all(|k| {
                    v.get(*k)
                        .and_then(Value::as_str)
                        .is_some_and(|s| crate::mcp_frames::text(s, 4096))
                })
        })
        .ok_or_else(invalid)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(tx.session.id.to_string())
        .execute(tx.connection())
        .await?;
    let row = request(&mut tx, id).await?;
    let action = Action::parse(&row["action"])?;
    let origin = row["origin"].as_str().ok_or_else(invalid)?;
    grants::entry(&mut tx, &row, origin).await?;
    let url = value["url"].as_str().ok_or_else(invalid)?;
    if value["origin"] != origin {
        return Err(invalid());
    }
    let (parsed, _) = service_config::target(url, origin, false).await?;
    let path = format!(
        "{}{}",
        parsed.path(),
        parsed.query().map(|q| format!("?{q}")).unwrap_or_default()
    );
    if !action.path.is_empty() && action.path != path {
        return Err(invalid());
    }
    service_config::approved(&mut tx, origin).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE id=$1 FOR UPDATE")
        .bind(action.connection_id).fetch_optional(tx.connection()).await?;
    let previous = if let Some(old) = old {
        let cfg = service_config::config(&old.0)?;
        if old.0["revoked"] == true
            || old.0["revision"] != action.revision
            || old.0["origin"] != origin
            || cfg["vault_ref"]["entry_id"] != row["entry_id"]
        {
            return Err(grants::ended());
        }
        cfg
    } else {
        if action.revision != 0 {
            return Err(grants::ended());
        }
        json!({})
    };
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked AND id!=$1")
        .bind(action.connection_id).fetch_all(tx.connection()).await?;
    let mut enabled = 0;
    for other in &rows {
        let cfg = service_config::config(&other.0)?;
        if cfg["kind"] == "remote_mcp" {
            enabled += usize::from(cfg["enabled"] == true);
            if other.0["id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .is_some_and(|id| {
                    id.simple().to_string()[..12] == action.connection_id.simple().to_string()[..12]
                })
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Bitte die Verbindung mit einer neuen Kennung anlegen.",
                ));
            }
        }
    }
    if rows.len() >= 50 || enabled >= 16 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 16 aktive Remote-MCP-Verbindungen und 50 Dienstzugänge.",
        ));
    }
    let user = tx.session.id;
    let owner = crate::file_upload::Owner(user, None).key();
    let revision = action.revision + 1;
    let cfg = json!({"kind":"remote_mcp","id":action.connection_id,"user_id":user,"data_owner":owner,"revision":revision,
        "origin":origin,"enabled":true,"allow_tools":true,"allow_plaintext":false,"headers":{},"url":"","path":action.path,
        "project_ids":previous.get("project_ids").cloned().unwrap_or_else(||json!([])),
        "code_ids":previous.get("code_ids").cloned().unwrap_or_else(||json!([])),
        "routine_ids":previous.get("routine_ids").cloned().unwrap_or_else(||json!([])),
        "vault_ref":{"scope":"personal","entry_id":row["entry_id"],"version_id":row["version_id"]}});
    sqlx::query("INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7) ON CONFLICT(id) DO UPDATE SET title=excluded.title,config_cipher=excluded.config_cipher,revision=excluded.revision")
        .bind(action.connection_id).bind(user).bind(crate::file_upload::Owner(user,None).sql()).bind(&action.title).bind(origin).bind(service_config::encrypt(&cfg)?).bind(revision as i32).execute(tx.connection()).await?;
    let result = json!({"connection_id":action.connection_id,"credential_source":"vault"});
    let changed=sqlx::query("UPDATE vault_use_requests SET state='completed',started=now(),result=$2 WHERE id=$1 AND state='pending' AND expires>clock_timestamp()")
        .bind(id).bind(SqlJson(&result)).execute(tx.connection()).await?.rows_affected();
    if changed != 1 {
        return Err(grants::ended());
    }
    let expires = DateTimePrinter::new()
        .precision(Some(6))
        .timestamp_to_string(
            &Timestamp::now()
                .checked_add(jiff::SignedDuration::from_secs(3600))
                .map_err(|_| invalid())?,
        );
    let grant = grants::Grant {
        user,
        revision,
        session_hash: crate::access::session_hash(&headers)?,
        deadline: Instant::now() + Duration::from_secs(3600),
        expires,
        url: url.to_owned(),
        token: value["token_secret"]
            .as_str()
            .ok_or_else(invalid)?
            .to_owned(),
        nonce: Uuid::new_v4(),
        catalogue_version: row["version_id"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .ok_or_else(invalid)?,
        entry: row["entry_id"].as_str().ok_or_else(invalid)?.to_owned(),
        origin: origin.to_owned(),
    };
    tx.commit().await?;
    grants::hub().install(action.connection_id, grant)?;
    grants::live(&db, action.connection_id, revision).await?;
    Ok(Json(json!({"state":"completed","result":result})))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    let (row, mut cfg) = grants::service(&mut tx, id, true).await?;
    if !cfg["vault_ref"].is_object() {
        return Err(grants::ended());
    }
    let revision = row["revision"].as_i64().ok_or_else(invalid)?;
    if revision >= i64::from(i32::MAX) {
        return Err(invalid());
    }
    cfg["revision"] = json!(revision + 1);
    sqlx::query("UPDATE service_access SET revision=revision+1,config_cipher=$2 WHERE id=$1")
        .bind(id)
        .bind(service_config::encrypt(&cfg)?)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    grants::hub().discard(id, None, Some(revision));
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn propose(
    tx: &mut RequestTransaction,
    id: Uuid,
    entry_id: &str,
    title: &str,
    path: &str,
    reason: &str,
    connection: Option<Uuid>,
) -> Result<(), ApiError> {
    let mut action = Action::parse(
        &json!({"kind":"mcp","title":title,"path":path,"connection_id":connection.unwrap_or(id),"revision":0}),
    )?;
    if let Some(connection) = connection {
        let (row, cfg) = grants::service(tx, connection, true).await?;
        if cfg["vault_ref"]["entry_id"] != entry_id {
            return Err(grants::ended());
        }
        action.revision = row["revision"].as_i64().ok_or_else(invalid)?;
        action.title = row["title"].as_str().ok_or_else(invalid)?.to_owned();
        action.path = cfg["path"].as_str().ok_or_else(invalid)?.to_owned();
    }
    let action = action.json();
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("vault-use:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(r) FROM vault_use_requests r WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(old) = old {
        if old.0["scope"] != "personal"
            || old.0["entry_id"] != entry_id
            || old.0["action"] != action
            || old.0["reason"] != reason
        {
            return Err(grants::ended());
        }
        return Ok(());
    }
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(c) FROM vault_catalogues c JOIN vault_versions v ON v.id=c.version_id AND v.current WHERE c.scope='personal' FOR SHARE OF c,v")
        .fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(grants::ended)?.0;
    let entry = row["entries"]
        .as_array()
        .and_then(|a| {
            a.iter()
                .find(|e| e["id"] == entry_id && e["kind"] == "token")
        })
        .ok_or_else(grants::ended)?;
    let origin = entry["origin"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(invalid)?;
    let parsed = reqwest::Url::parse(origin).map_err(|_| invalid())?;
    if parsed.scheme() != "https" || parsed.origin().ascii_serialization() != origin {
        return Err(invalid());
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM vault_use_requests WHERE created>now()-interval '1 hour'",
    )
    .fetch_one(tx.connection())
    .await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Tresoranfragen. Bitte später erneut versuchen.",
        ));
    }
    let version = row["version_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    sqlx::query("INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason) VALUES($1,$2,'personal',$3,$4,$5,$6,$7,$8)")
        .bind(id).bind(tx.session.id).bind(version).bind(entry_id).bind(entry["title"].as_str().ok_or_else(invalid)?).bind(origin).bind(SqlJson(action)).bind(reason).execute(tx.connection()).await?;
    sqlx::query("SELECT pg_notify('lumen_vault_use',$1)")
        .bind(id.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) async fn renew(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    let (row, cfg) = grants::service(&mut tx, id, true).await?;
    let identity = Uuid::new_v4();
    propose(
        &mut tx,
        identity,
        cfg["vault_ref"]["entry_id"].as_str().ok_or_else(invalid)?,
        row["title"].as_str().ok_or_else(invalid)?,
        cfg["path"].as_str().ok_or_else(invalid)?,
        "Die bestehende MCP-Verbindung für diese Anmeldung erneut freigeben.",
        Some(id),
    )
    .await?;
    let value = public_request(&mut tx, identity)
        .await?
        .ok_or_else(grants::ended)?;
    tx.commit().await?;
    Ok(Json(value))
}

async fn visible(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    sqlx::query("UPDATE vault_use_requests SET state='uncertain' WHERE state='executing' AND started<now()-interval '2 minutes'")
        .execute(tx.connection()).await?;
    let values:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('expired',r.expires<=clock_timestamp()) FROM vault_use_requests r JOIN vault_catalogues c ON c.user_id=r.user_id AND c.scope=r.scope AND c.version_id=r.version_id WHERE EXISTS(SELECT 1 FROM jsonb_array_elements(c.entries) e WHERE e->>'id'=r.entry_id) AND ((r.scope='personal' AND EXISTS(SELECT 1 FROM vault_versions v WHERE v.id=r.version_id AND v.current)) OR (r.scope LIKE 'shared/%' AND EXISTS(SELECT 1 FROM shared_vault_versions v WHERE 'shared/'||v.vault_id::text=r.scope AND v.id=r.version_id AND v.current))) ORDER BY r.created DESC LIMIT 50")
        .fetch_all(tx.connection()).await?;
    let can_approve =
        tx.session.admin && matches!(tx.session.device, crate::access::Device::Browser);
    let mut result = Vec::new();
    let allowed = service_config::allowed(tx).await?;
    for value in values {
        let mut value = value.0;
        let origin = value["origin"].as_str().ok_or_else(invalid)?;
        let approved = allowed.contains(origin);
        value["target_approval_required"] = json!(!approved);
        value["can_approve_target"] = json!(can_approve);
        result.push(value);
    }
    Ok(result)
}
async fn public_request(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<Value>, ApiError> {
    Ok(visible(tx)
        .await?
        .into_iter()
        .find(|v| v["id"] == json!(id)))
}
pub(crate) async fn requests(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("vault_sync"))
        .await?;
    let mut values = visible(&mut tx).await?;
    tx.commit().await?;
    for value in &mut values {
        if value["action"]["kind"] == "mcp" {
            value["grant_expires"] = Value::Null;
            if value["state"] == "completed" {
                let id = value["action"]["connection_id"]
                    .as_str()
                    .and_then(|s| s.parse().ok());
                let revision = value["action"]["revision"]
                    .as_i64()
                    .and_then(|v| v.checked_add(1));
                if let (Some(id), Some(revision)) = (id, revision) {
                    match grants::live(&db, id, revision).await {
                        Ok(grant) => value["grant_expires"] = json!(grant.expires),
                        Err(error) if [401, 403, 404, 409].contains(&error.0.as_u16()) => {}
                        Err(error) => return Err(error),
                    }
                }
            }
        }
    }
    Ok(Json(json!(values)))
}

pub(crate) async fn status(
    state: State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let values = requests(state, headers, uri).await?.0;
    values
        .as_array()
        .and_then(|values| values.iter().find(|v| v["id"] == json!(id)))
        .cloned()
        .map(Json)
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Tresoranfrage nicht gefunden.",
        ))
}
