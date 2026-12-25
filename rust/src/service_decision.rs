//! Execute one confirmed task-bound service action; reserve before I/O and never retry writes.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use base64::Engine;
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

/// The most a call's answer may hold, in bytes.
const LIMIT: usize = 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    allow: bool,
}
fn missing() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Dienstanfrage nicht gefunden.")
}
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Anfrage ist abgelaufen, geändert oder bereits übernommen.",
    )
}
fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Dieser Dienst ist für den Auftrag nicht freigegeben.",
    )
}
fn identity(v: &Value) -> Result<Uuid, ApiError> {
    v.as_str().and_then(|s| s.parse().ok()).ok_or_else(invalid)
}

async fn receiver(db: &Database, headers: &HeaderMap) -> Result<RequestTransaction, ApiError> {
    let tx = crate::task_approvals::receiver(db, headers, &axum::http::Method::POST, true).await?;
    if !tx.session.capabilities.iter().any(|c| c == "services") {
        return Err(denied());
    }
    Ok(tx)
}
async fn call(tx: &mut RequestTransaction, task: Uuid, id: Uuid) -> Result<Value, ApiError> {
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(c)||jsonb_build_object('valid',expires>clock_timestamp()) FROM service_calls c WHERE id=$1 AND task_id=$2 AND user_id=lumen_uid() FOR UPDATE").bind(id).bind(task).fetch_optional(tx.connection()).await?.ok_or_else(missing)?.0)
}
pub(crate) async fn authorize(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
    call: &Value,
    state: &str,
) -> Result<Value, ApiError> {
    crate::task_read::result_area(tx, task, db.origin(), "tasks").await?;
    if call["state"] != state || call["valid"] != true {
        return Err(changed());
    }
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval' AND generation=$2 FOR SHARE").bind(task).bind(call["task_generation"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(changed)?).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(changed)?.0;
    if let Some(routine) = row["routine_id"].as_str() {
        let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR SHARE)").bind(routine.parse::<Uuid>().map_err(|_|invalid())?).bind(row["manual_run"]==true).bind(row["routine_revision"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(changed)?).fetch_one(tx.connection()).await?;
        if !valid {
            return Err(changed());
        }
    }
    crate::task_control::original(db, tx, task, &row, db.origin(), true).await?;
    let (_, cfg) = delegated(
        tx,
        &row,
        identity(&call["service_id"])?,
        call["service_revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(changed)?,
    )
    .await?;
    crate::task_read::audience(
        tx,
        &crate::photo_publish::owner(call)?.sql(),
        &crate::photo_publish::owner(&row)?.sql(),
    )
    .await?;
    Ok(cfg)
}

pub(crate) async fn delegated(
    tx: &mut RequestTransaction,
    task: &Value,
    service: Uuid,
    revision: i32,
) -> Result<(Value, Value), ApiError> {
    if task["service_refs"].as_array().is_none_or(|values| {
        !values
            .iter()
            .any(|v| v["id"] == json!(service) && v["revision"] == revision)
    }) {
        return Err(denied());
    }
    let (record, cfg) = crate::service_access::owned(tx, service).await?;
    if record["revision"] != revision {
        return Err(changed());
    }
    if cfg["always_on"] != true {
        return Err(denied());
    }
    let source = crate::file_upload::Owner(
        identity(&record["owner_user_id"])?,
        record["owner_project_id"]
            .as_str()
            .map(str::parse::<Uuid>)
            .transpose()
            .map_err(|_| invalid())?,
    );
    crate::task_read::audience(tx, &source.sql(), &crate::photo_publish::owner(task)?.sql())
        .await?;
    crate::service_config::approved(tx, cfg["origin"].as_str().ok_or_else(invalid)?).await?;
    Ok((record, cfg))
}

pub(crate) fn public(mut call: Value) -> Value {
    call.as_object_mut()
        .expect("stored service call")
        .remove("valid");
    let owner = call["data_owner"].clone();
    call["data_owner"] = json!([owner["user_id"], owner["project_id"]]);
    crate::drive::public_row(SqlJson(call))
}

pub(crate) async fn reply(
    State(db): State<Database>,
    Path((task, id)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let task = task.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    // Only reading the answer takes a work place: the request to the service may take long.
    let (headers, value, _) = crate::notes::seat_input(&db, request, 8192, "tasks").await?;
    let decision: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move{
        let mut tx=receiver(&db,&headers).await?;
        let initial=call(&mut tx,task,id).await?;
        crate::task_read::result_area(&mut tx,task,db.origin(),"tasks").await?;
        let actor=tx.session.id;
        if !decision.allow {
            if initial["state"]=="pending"{
                sqlx::query("UPDATE service_calls SET state='declined' WHERE id=$1 AND task_id=$2 AND user_id=lumen_uid() AND state='pending'").bind(id).bind(task).execute(tx.connection()).await?;
                resume(&mut tx,&initial).await?;
            }
            tx.commit().await?;
            return Ok(Json(json!({"ok":true})));
        }
        let config=authorize(&db,&mut tx,task,&initial,"pending").await?;
        let read=config["operations"].as_array().and_then(|ops|ops.iter().find(|op|op["id"]==initial["operation"])).ok_or_else(denied)?["method"]=="GET";
        sqlx::query("UPDATE service_calls SET state='executing',started=now() WHERE id=$1").bind(id).execute(tx.connection()).await?;
        tx.commit().await?;
        let result=async{
            let mut tx=receiver(&db,&headers).await?;
            let current=call(&mut tx,task,id).await?;
            let cfg=authorize(&db,&mut tx,task,&current,"executing").await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='30s'").execute(tx.connection()).await?;
            let result=send(&cfg,&current).await;
            // Keep source/device grants held through the external operation.
            tx.commit().await?;
            result
        }.await;
        let (state,status,value)=match result{
            Ok((status,value))=>(if (200..300).contains(&status){"completed"}else if read {"failed"}else{"uncertain"},Some(i32::from(status)),value),
            Err(_)=>(if read {"failed"}else{"uncertain"},None,Value::Null),
        };
        let result=db.settle_service_call(actor,id,Some(task),state,status,value).await?;
        receiver(&db,&headers).await?.commit().await?;
        Ok(Json(public(result)))
    }).await
}

/// The answer to a request brings the task back, once no request of it is open: one that is still
/// open belongs to this generation and could not be decided in the next.
pub(crate) async fn resume(tx: &mut RequestTransaction, call: &Value) -> Result<(), ApiError> {
    if call["task_id"].is_null() {
        return Ok(());
    }
    let task = identity(&call["task_id"])?;
    // THE ORDER OF LOCKS of every answer to a request: the request row first, then the task row, never
    // the other way round. Every caller holds the request row already (`reply`, `decline_action`,
    // `lapse` and the overdue ones of `list` have updated it; `settle_service_call` locks it first),
    // and the task row is held here, before the look for another open request, so that two answers at
    // the same moment do not each see the other's request still open. A settlement that took the task
    // first deadlocked with a second answer that held the request and wanted the task.
    sqlx::query("SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval' AND generation=$2 FOR UPDATE")
        .bind(task)
        .bind(call["task_generation"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(changed)?)
        .execute(tx.connection())
        .await?;
    let updated:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE tasks SET state='queued',generation=generation+1,revision=revision+1,lease_until=NULL,updated=now() WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval' AND generation=$2 AND NOT lumen_run_blocked(tasks.id) RETURNING to_jsonb(tasks)").bind(task).bind(call["task_generation"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(changed)?).fetch_optional(tx.connection()).await?;
    if let Some(SqlJson(row)) = updated {
        crate::notification_delivery::settle_approval(tx, task).await?;
        sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
            .bind(task)
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(
            tx,
            &crate::photo_publish::owner(&row)?,
            "task.changed",
            json!({"id":task}),
        )
        .await?;
    }
    Ok(())
}

pub(crate) fn secrets(cfg: &Value) -> Result<Vec<String>, ApiError> {
    let token = cfg["token_secret"].as_str().ok_or_else(invalid)?;
    let id = cfg["token_id"].as_str().ok_or_else(invalid)?;
    let combined = format!("{id}:{token}");
    let prefix = cfg["prefix"].as_str().unwrap_or("Token");
    let mut result = Vec::new();
    for secret in [
        token.to_owned(),
        id.to_owned(),
        combined.clone(),
        format!("Bearer {token}"),
        format!("{prefix} {combined}"),
        format!("{}{token}", cfg["lead"].as_str().unwrap_or_default()),
    ] {
        if secret.is_empty() {
            continue;
        }
        const QUOTE: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
            .remove(b'-')
            .remove(b'_')
            .remove(b'.')
            .remove(b'~');
        result.extend([
            secret.clone(),
            base64::engine::general_purpose::STANDARD.encode(&secret),
            percent_encoding::utf8_percent_encode(&secret, QUOTE).to_string(),
        ]);
    }
    result.sort_by_key(|s| std::cmp::Reverse(s.len()));
    result.dedup();
    Ok(result)
}
fn redact(text: &str, secrets: &[String]) -> String {
    let mut result = String::new();
    let mut offset = 0;
    while offset < text.len() {
        let rest = &text[offset..];
        if let Some(secret) = secrets.iter().find(|s| rest.starts_with(s.as_str())) {
            result.push_str("[redacted]");
            offset += secret.len();
        } else {
            let c = rest.chars().next().expect("remaining text");
            result.push(c);
            offset += c.len_utf8();
        }
    }
    result
}
pub(crate) fn clean(value: Value, secrets: &[String]) -> Value {
    match value {
        Value::String(s) => json!(redact(&s, secrets)),
        Value::Array(items) => Value::Array(items.into_iter().map(|v| clean(v, secrets)).collect()),
        Value::Object(items) => Value::Object(
            items
                .into_iter()
                .map(|(k, v)| (redact(&k, secrets), clean(v, secrets)))
                .collect(),
        ),
        other => other,
    }
}
pub(crate) async fn send(cfg: &Value, call: &Value) -> Result<(u16, Value), ApiError> {
    send_held(cfg, call, None).await
}

/// A read follows at most three redirects, each to the origin it was sent to (scheme, host and
/// port), so the stored credential never leaves the service's address; any other it stops at.
fn within(first: reqwest::Url) -> reqwest::redirect::Policy {
    reqwest::redirect::Policy::custom(move |attempt| {
        // The first of `previous` is the call itself.
        if attempt.previous().len() <= 3 && attempt.url().origin() == first.origin() {
            attempt.follow()
        } else {
            attempt.stop()
        }
    })
}

/// A header of a foreign answer as plain text, short.
fn told(headers: &reqwest::header::HeaderMap, name: &str) -> Option<String> {
    let value = headers.get(name)?.to_str().ok()?;
    let plain: String = value
        .chars()
        .filter(|c| !c.is_control())
        .take(300)
        .collect();
    (!plain.is_empty()).then_some(plain)
}

/// `send` for a system of the Infrastructure app whose certificate the owner held fast: with a
/// `pin` exactly the certificate with this fingerprint is accepted, and no other.
pub(crate) async fn send_held(
    cfg: &Value,
    call: &Value,
    pin: Option<&str>,
) -> Result<(u16, Value), ApiError> {
    let op = cfg["operations"]
        .as_array()
        .and_then(|ops| ops.iter().find(|op| op["id"] == call["operation"]))
        .ok_or_else(denied)?;
    let method = op["method"]
        .as_str()
        .filter(|v| matches!(*v, "GET" | "HEAD" | "POST" | "PATCH" | "PUT" | "DELETE"))
        .ok_or_else(invalid)?;
    let path = op["path"].as_str().ok_or_else(invalid)?;
    if path.len() > 500 || !crate::service_access::valid_path(path) {
        return Err(invalid());
    }
    // A read carries no body. HEAD comes only from an approved guide of the Infrastructure app;
    // a saved operation cannot name it.
    let read = matches!(method, "GET" | "HEAD");
    if read && call["body"] != json!({}) {
        return Err(invalid());
    }
    let origin = cfg["origin"].as_str().ok_or_else(invalid)?;
    let (url, addresses) =
        crate::service_config::target(&format!("{origin}{path}"), origin, false).await?;
    let token = cfg["token_secret"].as_str().ok_or_else(invalid)?;
    let auth = match cfg["auth"].as_str() {
        Some("bearer") => format!("Bearer {token}"),
        Some("api_key") => format!("{}{token}", cfg["lead"].as_str().unwrap_or_default()),
        Some("token_pair") => format!(
            "{} {}:{token}",
            cfg["prefix"].as_str().ok_or_else(invalid)?,
            cfg["token_id"].as_str().ok_or_else(invalid)?
        ),
        _ => return Err(invalid()),
    };
    let header = cfg["header"].as_str().ok_or_else(invalid)?;
    let mut client = reqwest::Client::builder()
        .no_proxy()
        .redirect(if read {
            within(url.clone())
        } else {
            reqwest::redirect::Policy::none()
        })
        // The token may travel in `Referer`: the client would otherwise set its own over it on a redirect.
        .referer(false)
        .retry(reqwest::retry::never())
        .http1_only()
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(15))
        .resolve_to_addrs(url.host_str().ok_or_else(invalid)?, &addresses);
    if let Some(pin) = pin {
        client = client.tls_backend_preconfigured(crate::tls_pin::pinned(pin).ok_or_else(invalid)?);
    }
    let client = client.build().map_err(|_| denied())?;
    let sent = url.clone();
    tokio::time::timeout(Duration::from_secs(15), async {
        let mut request = client
            .request(
                method.parse::<reqwest::Method>().map_err(|_| invalid())?,
                url,
            )
            .header(header, auth)
            .header("Accept", "application/json");
        if !read {
            request = request
                .header("Content-Type", "application/json")
                .body(call["body"].to_string());
        }
        let response = request.send().await.map_err(|_| denied())?;
        let status = response.status().as_u16();
        let moved = (300..400).contains(&status);
        if moved && !read {
            return Err(denied());
        }
        let headers = response.headers().clone();
        let kind = told(&headers, "content-type").unwrap_or_default();
        let json_type = kind.to_ascii_lowercase().contains("json");
        // A read answered with anything but JSON (a start or sign-in page, text) or with a
        // redirect it may not follow comes back as a page: what it shows, to recognise the system.
        let page = read && (moved || !json_type);
        let ended = response.url().clone();
        let mut stream = response.bytes_stream();
        let mut body = Vec::new();
        let mut cut = false;
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| denied())?;
            let room = LIMIT - body.len();
            if chunk.len() > room {
                if !page {
                    return Err(denied());
                }
                // A page is read up to the limit and no further.
                body.extend_from_slice(&chunk[..room]);
                cut = true;
                break;
            }
            body.extend_from_slice(&chunk);
        }
        let value = if page && (moved || !body.is_empty()) {
            let mut page = crate::web_tools::page(&kind, &body);
            for name in ["server", "location"] {
                if let Some(value) = told(&headers, name) {
                    page[name] = json!(value);
                }
            }
            if ended != sent {
                let path = ended.path();
                page["redirected_to"] = json!(match ended.query() {
                    Some(query) => format!("{path}?{query}"),
                    None => path.to_owned(),
                });
            }
            if cut {
                page["cut"] = json!(true);
            }
            json!({ "page": page })
        } else if body.is_empty() {
            json!({})
        } else if !json_type {
            return Err(denied());
        } else {
            crate::mcp_frames::json(&body)?
        };
        Ok((status, clean(value, &secrets(cfg)?)))
    })
    .await
    .map_err(|_| denied())?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn response_redaction_preserves_json_values_and_encoded_credentials() {
        let cfg = json!({"token_secret":"private:secret","token_id":"r","prefix":"Token"});
        let patterns = secrets(&cfg).unwrap_or_else(|e| panic!("{}", e.1));
        assert_eq!(
            clean(
                json!({"number":12,"r":"r private:secret private%3Asecret","ok":true}),
                &patterns
            ),
            json!({"numbe[redacted]":12,"[redacted]":"[redacted] [redacted] [redacted]","ok":true})
        );
    }
}
