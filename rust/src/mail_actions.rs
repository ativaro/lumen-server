//! Durable Inbox operation receipts fence non-repeatable provider changes.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

// A change keeps its authority transaction while the server carries it out: few at a time, from the moment the
// session is signed in.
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
    /// The folder a move takes the mails out of, where a mail lies in several (Gmail's labels).
    #[serde(default)]
    pub source: Option<String>,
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
    if let Some(source) = &body.source {
        if body.action != "move" {
            return Err(invalid());
        }
        crate::mail_transport::mailbox_name(source)?;
    }
    let mut messages = body
        .messages
        .iter()
        .map(|v| json!({"id":v.id,"revision":v.revision}))
        .collect::<Vec<_>>();
    messages.sort_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
    let mut request =
        json!({"messages":messages,"action":body.action,"destination":body.destination});
    // Only where it says more: the receipts written before keep their mark.
    if let Some(source) = &body.source {
        request["source"] = json!(source);
    }
    let text = crate::file_upload::python_ascii(&crate::file_upload::python_json(&request));
    Ok(Sha256::digest(text.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect())
}
pub(crate) async fn reference(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row = crate::inbox_messages::reference(tx, id, true).await?;
    let account = row["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    crate::mail_folders::state(tx, account).await?;
    Ok(row)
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
    let mut tx = principal.begin(db).await?;
    let prepared = prepare(&mut tx, &body).await?;
    prepared.accounts(&mut tx).await?;
    tx.commit().await?;
    deliver(db, principal, body, prepared).await
}

type Groups = BTreeMap<(Uuid, String, u32, Option<Uuid>), Vec<Value>>;
pub(crate) enum Prepared {
    Cached(Value),
    Change(Groups, Vec<Value>),
}

impl Prepared {
    /// The original row for a single-message change, before contacting the mailbox.
    pub(crate) fn selected(&self) -> Option<&Value> {
        match self {
            Self::Change(groups, _) => groups.values().flatten().next(),
            Self::Cached(_) => None,
        }
    }

    // Opening an account reads the service key. Keep that outside the local selection.
    pub(crate) async fn accounts(&self, tx: &mut RequestTransaction) -> Result<(), ApiError> {
        if let Self::Change(groups, _) = self {
            for (account, ..) in groups.keys() {
                crate::mail_folders::state(tx, *account).await?;
            }
        }
        Ok(())
    }
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    body: &Action,
) -> Result<Prepared, ApiError> {
    let signature = fingerprint(body)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail-action:{}", body.operation_id))
        .execute(tx.connection())
        .await?;
    // `pending`: Google asked her in the middle of it. With her answer the same request goes on where it stopped.
    let (results, resumed) = match cached(tx, body).await? {
        Some(old) if old["state"] == "pending" => (
            old["results"].as_array().cloned().ok_or_else(invalid)?,
            true,
        ),
        Some(old) => return Ok(Prepared::Cached(old)),
        None => (Vec::new(), false),
    };
    let done = results
        .iter()
        .filter_map(|row| row["reference_id"].as_str()?.parse::<Uuid>().ok())
        .collect::<BTreeSet<_>>();
    let mut selection = body
        .messages
        .iter()
        .filter(|v| !done.contains(&v.id))
        .collect::<Vec<_>>();
    selection.sort_by_key(|v| v.id);
    // The last part of the key: Google takes one mail per call, so each of a Gmail mailbox goes by itself.
    let mut groups = Groups::new();
    for selected in selection {
        let row = crate::inbox_messages::reference(tx, selected.id, true).await?;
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
        let gmail = crate::mail_google::carries(tx, account).await?;
        // A mail of Gmail may already lie where it goes and still leave the label it is listed under.
        let leaves = gmail
            && body
                .source
                .as_ref()
                .is_some_and(|source| Some(source) != body.destination.as_ref());
        if body.action == "move" && body.destination.as_deref() == Some(&folder) && !leaves {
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
            .entry((account, folder, validity, gmail.then_some(selected.id)))
            .or_default()
            .push(row);
    }
    if resumed {
        sqlx::query("UPDATE inbox_mail_operations SET state='sending',updated=now() WHERE id=$1")
            .bind(body.operation_id)
            .execute(tx.connection())
            .await?;
    } else {
        sqlx::query("INSERT INTO inbox_mail_operations(id,owner_id,request_hash,state) VALUES($1,lumen_uid(),$2,'sending')").bind(body.operation_id).bind(signature).execute(tx.connection()).await?;
    }
    Ok(Prepared::Change(groups, results))
}

pub(crate) async fn deliver(
    db: &Database,
    principal: Principal<'_>,
    body: Action,
    prepared: Prepared,
) -> Result<Value, ApiError> {
    let (groups, mut results) = match prepared {
        Prepared::Cached(old) => return Ok(old),
        Prepared::Change(groups, results) => (groups, results),
    };
    let click = matches!(principal, Principal::Inbox(_) | Principal::InboxProject(..));
    let asked = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    // One connection for all the mails of a Gmail mailbox.
    let mut google = None;
    // Whether the mailbox did not let us in: told to a caller that has more to do with it (`acts_mail::undo`).
    let mut unreached = false;
    let outcome:Result<(),ApiError>=async{
        for ((account,folder,validity,_),selected) in groups {
            // The mailbox's turn comes first: waiting for it holds no transaction and none of the mails, in the order
            // the background sync takes them.
            let turn=crate::mail_folders::turn(db,principal,account,"mail").await?;
            // Signed in with nothing held: a server that never answers takes no place below and no transaction. A
            // mailbox a connection carries has no session of its own.
            let connected=turn.connected();
            let session=match connected{None=>Some(crate::mail_folders::sign_in(db,principal,account,&turn).await.inspect_err(|_|unreached=true)?),Some(_)=>None};
            let _place=match &session{Some(_)=>Some(tokio::time::timeout(std::time::Duration::from_secs(5),MAIL_CHANGES.acquire()).await.map_err(|_|ApiError(StatusCode::SERVICE_UNAVAILABLE,"Die Postfachaktionen sind gerade ausgelastet. Bitte erneut versuchen."))?.map_err(|_|invalid())?),None=>None};
            let mut tx=principal.begin(db).await?;
            let mut ids=Vec::new();
            for old in &selected {
                let id=old["id"].as_str().and_then(|v|v.parse::<Uuid>().ok()).ok_or_else(invalid)?;
                let row=reference(&mut tx,id).await?;
                if row["revision"]!=old["revision"]{return Err(ApiError(StatusCode::CONFLICT,"Nachricht inzwischen geändert. Bitte neu laden."));}
                ids.push(row["uid"].as_u64().and_then(|v|u32::try_from(v).ok()).ok_or_else(invalid)?);
            }
            let change=crate::mail_transport::Change {folder,validity,uids:ids,action:body.action.clone(),destination:body.destination.clone(),asked:asked.clone()};
            let (mut tx,response)=match session{
                Some(session)=>{
                    let (checked,response)=crate::mail_folders::change_in(db,principal,account,&turn,session,change).await?;
                    checked.commit().await?;
                    (tx,response)
                }
                None=>{
                    // No transaction is open while Google answers.
                    tx.commit().await?;
                    let (actor,service)=connected.ok_or_else(invalid)?;
                    if google.as_ref().is_none_or(|(known,_)|*known!=account){
                        google=Some((account,crate::mail_google::open(db,actor,service).await.inspect_err(|_|unreached=true)?));
                    }
                    let (_,google)=google.as_mut().ok_or_else(invalid)?;
                    let response=crate::mail_google::change(db,principal,google,account,change,body.source.as_deref()).await?;
                    (principal.begin(db).await?,response)
                }
            };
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
        // Google asks her first: nothing of this mail was done, and the same request goes on after her answer.
        Err(error) if click && error.0 == crate::service_questions::ASKED.0 => ("pending", error.1),
        // Nothing was asked of the mailbox yet: whatever failed, nothing changed.
        Err(error) if results.is_empty() && !asked.load(std::sync::atomic::Ordering::SeqCst) => {
            ("rejected", error.1)
        }
        Err(_) => (
            "uncertain",
            "Ausführung unklar. Bitte das Postfach neu laden; die Aktion wird nicht automatisch wiederholt.",
        ),
    };
    // The mailbox is not asked again: only the call's proof and the receipt, where the database is short a moment.
    let (principal, operation) = (&principal, body.operation_id);
    let row = crate::acts::again(|| async move {
        let mut tx = principal.begin(db).await?;
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_mail_operations SET state=$2,detail=$3,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_mail_operations)").bind(operation).bind(state).bind(detail).fetch_one(tx.connection()).await?;
        tx.commit().await?;
        Ok(row)
    })
    .await?;
    if state == "pending" {
        return Err(crate::service_questions::ASKED);
    }
    let mut receipt = public(row.0);
    if unreached {
        receipt["unreached"] = json!(true);
    }
    Ok(receipt)
}
pub async fn action(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) =
        crate::notes::input(&db, request, 65536, Some(Scope::Area("inbox")), "inbox").await?;
    let body = serde_json::from_value(value).map_err(|_| invalid())?;
    // No task of its own: the write already runs to its end (`telemetry::owned_writes`), and the card of a question
    // of Google stays with it (`service_questions::carry`).
    perform(&db, Principal::Inbox(&headers), body)
        .await
        .map(Json)
}
pub async fn receipt(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = Principal::Inbox(&headers).begin(&db).await?;
    let (SqlJson(mut value), overdue): (SqlJson<Value>, bool) = sqlx::query_as(
        "SELECT to_jsonb(o),state='sending' AND updated<now()-interval '2 minutes'
         FROM inbox_mail_operations o WHERE id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Nachrichtenaktion nicht gefunden.",
    ))?;
    if overdue {
        const DETAIL: &str = "Ausführung unklar. Bitte das Postfach neu laden.";
        value["state"] = json!("uncertain");
        value["detail"] = json!(DETAIL);
        tx.record_if_possible(async |tx| {
            sqlx::query(
                "UPDATE inbox_mail_operations SET state='uncertain',detail=$2,updated=now()
                 WHERE id=$1 AND state='sending' AND updated<now()-interval '2 minutes'",
            )
            .bind(id)
            .bind(DETAIL)
            .execute(tx.connection())
            .await?;
            Ok(())
        })
        .await?;
    }
    tx.commit().await?;
    Ok(Json(public(value)))
}
