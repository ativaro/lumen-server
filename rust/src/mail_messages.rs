//! Header pages retain the same stable per-account mailbox references.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mail_folders::{self, Read},
    mail_transport::{HeaderPage, HeaderScan},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::HeaderMap,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

#[derive(Deserialize)]
pub struct Page {
    before: Option<u32>,
    #[serde(default = "inbox")]
    folder: String,
    #[serde(default)]
    search: String,
    #[serde(default)]
    include_folders: bool,
    /// The first this many mails (at most five) also come with their readable content, from the same session.
    #[serde(default)]
    ahead: usize,
}
fn inbox() -> String {
    "INBOX".into()
}

pub async fn headers(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(page): Query<Page>,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _, mut result) = mail_folders::request(
        &db,
        &headers,
        id,
        Read::Scan(HeaderScan {
            ahead: page.ahead,
            ..HeaderScan::simple(HeaderPage {
                folder: page.folder,
                before: page.before,
                search: page.search,
                include_folders: page.include_folders,
            })
        }),
    )
    .await?;
    // Content first: it may add the images it names to the stored metadata, and the listed rows then carry the
    // same revision.
    if let Some(Value::Array(ahead)) = result.get_mut("ahead") {
        remember_read(&mut tx, id, ahead).await?;
    }
    remember_read(
        &mut tx,
        id,
        result["messages"].as_array_mut().ok_or_else(invalid)?,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// Reading the mailbox can succeed without a durable reference. Never manufacture one
/// on a failed save. Calls that require a source proof or a mutation still require the write.
pub(crate) async fn remember_read(
    tx: &mut RequestTransaction,
    id: Uuid,
    messages: &mut [Value],
) -> Result<(), ApiError> {
    tx.record_if_possible(async |tx| remember(tx, id, messages).await)
        .await?;
    Ok(())
}

pub async fn remember(
    tx: &mut RequestTransaction,
    id: Uuid,
    messages: &mut [Value],
) -> Result<(), ApiError> {
    remember_in(tx, id, messages, false, false)
        .await
        .map(|_| ())
}

/// `remember` for the background sync: a row that already says the same is left as it is, or every round would write
/// the whole mailbox again. A read for the app writes it: `updated` tells it apart from what the last round saw.
pub(crate) async fn remember_changes(
    tx: &mut RequestTransaction,
    id: Uuid,
    messages: &mut [Value],
) -> Result<(), ApiError> {
    remember_in(tx, id, messages, false, true).await.map(|_| ())
}

pub(crate) async fn remember_source(
    tx: &mut RequestTransaction,
    id: Uuid,
    message: &mut Value,
) -> Result<String, ApiError> {
    let proofs = remember_in(tx, id, std::slice::from_mut(message), true, false).await?;
    let reference = crate::automation_policy::id(message, "reference_id")?;
    proofs.get(&reference).cloned().ok_or_else(invalid)
}

/// The revision counts what can change about a mail: read and starred. The rest is only known more fully once the whole
/// mail was read, and a line drawn before that still means the same mail.
async fn remember_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    messages: &mut [Value],
    source_proof: bool,
    keep: bool,
) -> Result<HashMap<Uuid, String>, ApiError> {
    let values=messages.iter().map(|value| {
        let key=format!("{}:{}:{}",value["folder"].as_str().unwrap_or("INBOX"),value["validity"].as_str().unwrap_or_default(),value["uid"]);
        let metadata=["subject","sender","sent","to","cc","reply_to","message_id","in_reply_to","references","unread","external_images","attachments"].into_iter().filter_map(|k|value.get(k).map(|v|(k.to_owned(),v.clone()))).collect::<serde_json::Map<_,_>>();
        json!({"id":Uuid::new_v5(&id,key.as_bytes()),"folder":value["folder"],"validity":value["validity"],"uid":value["uid"],"favorite":value["favorite"],"metadata":metadata})
    }).collect::<Vec<_>>();
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(r#"WITH incoming AS (
        SELECT (v->>'id')::uuid id,v->>'folder' folder,(v->>'validity')::bigint validity,(v->>'uid')::bigint uid,v->'metadata' metadata,(v->>'favorite')::boolean favorite FROM jsonb_array_elements($2) v
    ), kept AS (
        SELECT s.id,s.account_id,s.folder,s.validity,s.uid,s.metadata,s.favorite,s.snoozed_until,s.followup_at,s.wait_for_reply,s.revision
        FROM incoming i JOIN inbox_message_states s ON s.account_id=$1 AND s.folder=i.folder AND s.validity=i.validity AND s.uid=i.uid
        WHERE $4 AND s.favorite=i.favorite AND s.metadata=s.metadata||i.metadata
    ), saved AS (
        INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
        SELECT id,lumen_uid(),$1,folder,validity,uid,metadata,favorite FROM incoming i
        WHERE NOT EXISTS(SELECT 1 FROM kept k WHERE k.folder=i.folder AND k.validity=i.validity AND k.uid=i.uid)
        ON CONFLICT(account_id,folder,validity,uid) DO UPDATE SET metadata=inbox_message_states.metadata||excluded.metadata,favorite=excluded.favorite,updated=now(),
        revision=inbox_message_states.revision+CASE WHEN inbox_message_states.metadata->'unread' IS DISTINCT FROM (inbox_message_states.metadata||excluded.metadata)->'unread' OR inbox_message_states.favorite<>excluded.favorite THEN 1 ELSE 0 END
        RETURNING id,account_id,folder,validity,uid,metadata,favorite,snoozed_until,followup_at,wait_for_reply,revision)
        SELECT metadata||jsonb_build_object('reference_id',id,'account_id',account_id,'folder',folder,'uid',uid,'validity',validity::text,'favorite',favorite,'snoozed_until',snoozed_until,'followup_at',followup_at,'wait_for_reply',wait_for_reply,'reference_revision',revision,'_source_metadata_sha256',CASE WHEN $3 THEN encode(sha256(convert_to(metadata::text,'UTF8')),'hex') ELSE NULL END) FROM (SELECT * FROM saved UNION ALL SELECT * FROM kept) saved"#)
        .bind(id).bind(SqlJson(json!(values))).bind(source_proof).bind(keep).fetch_all(tx.connection()).await?;
    let mut rows = rows
        .into_iter()
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    let mut proofs = HashMap::new();
    for row in &mut rows {
        if let Some(Value::String(proof)) = row
            .as_object_mut()
            .ok_or_else(invalid)?
            .remove("_source_metadata_sha256")
        {
            proofs.insert(crate::automation_policy::id(row, "reference_id")?, proof);
        }
    }
    for message in messages {
        let saved = rows
            .iter()
            .find(|r| r["uid"] == message["uid"] && r["validity"] == message["validity"])
            .ok_or_else(invalid)?;
        message
            .as_object_mut()
            .ok_or_else(invalid)?
            .extend(saved.as_object().ok_or_else(invalid)?.clone());
    }
    Ok(proofs)
}

#[derive(Deserialize)]
pub struct MessageQuery {
    validity: u32,
    #[serde(default = "inbox")]
    folder: String,
}
pub async fn body(
    State(db): State<Database>,
    Path((id, uid)): Path<(Uuid, u32)>,
    headers: HeaderMap,
    Query(page): Query<MessageQuery>,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _, mut result) = mail_folders::request(
        &db,
        &headers,
        id,
        Read::Message(crate::mail_transport::MessagePage {
            folder: page.folder,
            uid,
            validity: page.validity,
        }),
    )
    .await?;
    remember_read(&mut tx, id, std::slice::from_mut(&mut result)).await?;
    tx.commit().await?;
    Ok(Json(result))
}
