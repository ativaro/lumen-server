//! Durable Inbox operation receipts fence non-repeatable provider changes.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mail_folders::{Principal, Read},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

// A write retains its authority transaction while transport uses two more pool slots.
static MAIL_CHANGES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    pub id: Uuid,
    pub revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Action {
    pub operation_id: Uuid,
    pub messages: Vec<Selection>,
    pub action: String,
    pub destination: Option<String>,
}
fn public(value: Value) -> Value {
    json!({"id":value["id"],"state":value["state"],"results":value["results"],"detail":value["detail"]})
}
fn fingerprint(body: &Action) -> Result<String, ApiError> {
    if !(1..=200).contains(&body.messages.len())
        || !matches!(
            body.action.as_str(),
            "read" | "unread" | "star" | "unstar" | "move"
        )
        || body.messages.iter().any(|v| v.revision < 1)
    {
        return Err(invalid());
    }
    let ids = body.messages.iter().map(|v| v.id).collect::<BTreeSet<_>>();
    if ids.len() != body.messages.len() {
        return Err(invalid());
    }
    if body.action == "move" {
        crate::mail_transport::mailbox_name(body.destination.as_deref().ok_or_else(invalid)?)?;
    } else if body.destination.is_some() {
        return Err(invalid());
    }
    let mut messages = body
        .messages
        .iter()
        .map(|v| json!({"id":v.id,"revision":v.revision}))
        .collect::<Vec<_>>();
    messages.sort_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
    let request = json!({"messages":messages,"action":body.action,"destination":body.destination});
    let text = crate::file_upload::python_ascii(&crate::file_upload::python_json(&request));
    Ok(Sha256::digest(text.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect())
}
pub(crate) async fn reference(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Originalnachricht nicht gefunden.",
            ))?;
    let account = row.0["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    crate::mail_folders::state(tx, account).await?;
    let current: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    Ok(current.0)
}
pub(crate) async fn cached(
    tx: &mut RequestTransaction,
    body: &Action,
) -> Result<Option<Value>, ApiError> {
    let signature = fingerprint(body)?;
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(o) FROM inbox_mail_operations o WHERE id=$1")
            .bind(body.operation_id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(old) = old else {
        return Ok(None);
    };
    if old.0["request_hash"] != signature {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Aktionskennung wurde bereits anders verwendet.",
        ));
    }
    Ok(Some(public(old.0)))
}

pub(crate) async fn perform(
    db: &Database,
    principal: Principal<'_>,
    body: Action,
) -> Result<Value, ApiError> {
    let signature = fingerprint(&body)?;
    let _slot = tokio::time::timeout(std::time::Duration::from_secs(5), MAIL_CHANGES.acquire())
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Postfachaktionen sind gerade ausgelastet. Bitte erneut versuchen.",
            )
        })?
        .map_err(|_| invalid())?;
    let mut tx = principal.begin(db).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail-action:{}", body.operation_id))
        .execute(tx.connection())
        .await?;
    if let Some(old) = cached(&mut tx, &body).await? {
        tx.commit().await?;
        return Ok(old);
    }
    let mut selection = body.messages.iter().collect::<Vec<_>>();
    selection.sort_by_key(|v| v.id);
    let mut groups = BTreeMap::<(Uuid, String, u32), Vec<Value>>::new();
    for selected in selection {
        let row = reference(&mut tx, selected.id).await?;
        if row["revision"] != selected.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Nachricht inzwischen geändert. Bitte neu laden.",
            ));
        }
        let account = row["account_id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let folder = row["folder"].as_str().ok_or_else(invalid)?.to_owned();
        if body.action == "move" && body.destination.as_deref() == Some(&folder) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Quell- und Zielordner sind gleich.",
            ));
        }
        let validity = row["validity"]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .ok_or_else(invalid)?;
        groups
            .entry((account, folder, validity))
            .or_default()
            .push(row);
    }
    sqlx::query("INSERT INTO inbox_mail_operations(id,owner_id,request_hash,state) VALUES($1,lumen_uid(),$2,'sending')").bind(body.operation_id).bind(signature).execute(tx.connection()).await?;
    tx.commit().await?;
    let mut results = Vec::new();
    let mut external_done = false;
    let outcome:Result<(),ApiError>=async{
        for ((account,folder,validity),selected) in groups {
            let mut tx=principal.begin(db).await?;
            let mut ids=Vec::new();
            for old in &selected {
                let id=old["id"].as_str().and_then(|v|v.parse::<Uuid>().ok()).ok_or_else(invalid)?;
                let row=reference(&mut tx,id).await?;
                if row["revision"]!=old["revision"]{return Err(ApiError(StatusCode::CONFLICT,"Nachricht inzwischen geändert. Bitte neu laden."));}
                ids.push(row["uid"].as_u64().and_then(|v|u32::try_from(v).ok()).ok_or_else(invalid)?);
            }
            let (checked,_,response)=crate::mail_folders::request_as(db,principal,account,Read::Change(crate::mail_transport::Change {folder,validity,uids:ids,action:body.action.clone(),destination:body.destination.clone()})).await?;
            external_done=true;
            checked.commit().await?;
            let mut added=Vec::new();
            for old in selected {
                let id=old["id"].as_str().and_then(|v|v.parse::<Uuid>().ok()).ok_or_else(invalid)?;
                let mut headers=old["metadata"].clone();if matches!(body.action.as_str(),"read"|"unread"){headers["unread"]=json!(body.action=="unread");}
                let favorite=match body.action.as_str(){"star"=>true,"unstar"=>false,_=>old["favorite"].as_bool().ok_or_else(invalid)?};
                let uid=response["uids"][old["uid"].to_string()].as_i64().filter(|v|*v>0).ok_or_else(invalid)?;
                let saved:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_message_states SET folder=$2,validity=$3,uid=$4,metadata=$5,favorite=$6,revision=revision+1,updated=now() WHERE id=$1 RETURNING metadata||jsonb_build_object('reference_id',id,'account_id',account_id,'folder',folder,'uid',uid,'validity',validity::text,'favorite',favorite,'snoozed_until',snoozed_until,'followup_at',followup_at,'wait_for_reply',wait_for_reply,'reference_revision',revision)").bind(id).bind(response["folder"].as_str().ok_or_else(invalid)?).bind(response["validity"].as_i64().ok_or_else(invalid)?).bind(uid).bind(SqlJson(headers)).bind(favorite).fetch_one(tx.connection()).await?;
                added.push(crate::drive::public_row(saved));
            }
            let mut next=results.clone();next.extend(added);
            sqlx::query("UPDATE inbox_mail_operations SET results=$2,updated=now() WHERE id=$1").bind(body.operation_id).bind(SqlJson(json!(next))).execute(tx.connection()).await?;
            tx.commit().await?;results=next;
        }
        Ok(())
    }.await;
    let (state, detail) = match outcome {
        Ok(()) => ("accepted", ""),
        Err(error) if error.0.is_client_error() && results.is_empty() && !external_done => {
            ("rejected", error.1)
        }
        Err(_) => (
            "uncertain",
            "Ausführung unklar. Bitte das Postfach neu laden; die Aktion wird nicht automatisch wiederholt.",
        ),
    };
    let mut tx = principal.begin(db).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_mail_operations SET state=$2,detail=$3,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_mail_operations)").bind(body.operation_id).bind(state).bind(detail).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(public(row.0))
}
pub(crate) async fn action(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 65536, Some(Scope::Area("inbox")), "inbox").await?;
    let body = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = _slot;
        perform(&db, Principal::Inbox(&headers), body).await
    })
    .await
    .map(Json)
}
pub(crate) async fn receipt(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = Principal::Inbox(&headers).begin(&db).await?;
    let row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(o) FROM inbox_mail_operations o WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Nachrichtenaktion nicht gefunden.",
            ))?;
    let value = if row.0["state"] == "sending" {
        let updated:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE inbox_mail_operations SET state='uncertain',detail='Ausführung unklar. Bitte das Postfach neu laden.',updated=now() WHERE id=$1 AND updated<now()-interval '2 minutes' RETURNING to_jsonb(inbox_mail_operations)").bind(id).fetch_optional(tx.connection()).await?;
        updated.unwrap_or(row).0
    } else {
        row.0
    };
    tx.commit().await?;
    Ok(Json(public(value)))
}
