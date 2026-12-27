//! Approval previews belong to a readable task and an explicit receiver capability.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

/// What a decision over a device session without the person's key is told. A program that holds the device token
/// must not confirm a proposal, a draft or a service call for her; her desktop does, with its own key.
pub(crate) const KEY_NEEDED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Eine Erlaubnis gilt nur mit dem Schlüssel der Person. Bitte die Desktop-Anwendung einmal neu verbinden (Einstellungen → Server & Verbindung → Verbindung trennen, dann im Server unter Geräte „Verbindung wiederherstellen“).",
);

/// The same with her key once her confirmation of that desktop is over (`devices.confirmed_until`).
pub(crate) const CONFIRMATION_NEEDED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die Bestätigung dieses Geräts ist abgelaufen, darum kannst du von hier aus gerade nichts erlauben. Bestätige das Gerät im Browser unter Geräte („Für 30 Tage bestätigen“) oder erlaube den Vorgang dort.",
);

/// The person's yes comes from the person. Over a paired device (the bridge) or an app session of her desktop it
/// counts only with her own key (`RequestTransaction::person_key`); her browser and her phone are her. Every route that
/// confirms, releases or sends for her through a session of the desktop asks here first.
pub(crate) async fn needs_key(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    if matches!(
        tx.session.device,
        Device::Paired(_) | Device::Desktop { .. }
    ) && !tx.person_key().await?
    {
        return Err(key_refusal(tx, KEY_NEEDED).await?);
    }
    Ok(())
}

/// Why a transaction that is not the person's own is refused: her confirmation is over, or else `missing`.
pub(crate) async fn key_refusal(
    tx: &mut RequestTransaction,
    missing: ApiError,
) -> Result<ApiError, ApiError> {
    Ok(if tx.seat().await? == "lapsed" {
        CONFIRMATION_NEEDED
    } else {
        missing
    })
}

/// Every task decision uses the same human session check before the stored action is touched.
pub(crate) async fn receiver(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    bridge: bool,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = if bridge {
        let tx = db.begin_seat(headers, "tasks").await?;
        if !tx.session.capabilities.iter().any(|c| c == "approvals") {
            return Err(crate::access::Error::Scope.into());
        }
        tx
    } else {
        crate::proposal_api::begin(db, headers, method).await?
    };
    needs_key(&mut tx).await?;
    Ok(tx)
}

pub(crate) async fn list(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<uuid::Uuid>().map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "tasks").await?;
    crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::Full).await?;
    if !tx.session.capabilities.iter().any(|v| v == "approvals") {
        tx.commit().await?;
        return Ok(Json(json!([])));
    }
    let found:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','proposal','id',id,'title',title,'body',body,'before',before) FROM proposals WHERE task_id=$1 AND state='pending' AND expires>clock_timestamp() ORDER BY created,id").bind(id).fetch_all(tx.connection()).await?;
    let calls:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','call','id',c.id,'operation',c.operation,'body',c.body,'title',s.title,'origin',s.origin) FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.task_id=$1 AND c.user_id=lumen_uid() AND c.state='pending' AND c.expires>clock_timestamp() AND NOT s.revoked ORDER BY c.created,c.id").bind(id).fetch_all(tx.connection()).await?;
    let tools = crate::tool_approval::pending(&mut tx, id, false).await?;
    let mut proposals = vec![];
    for row in found {
        if crate::chat_note::card_open(&mut tx, &row.0["before"]).await? {
            proposals.push(row);
        }
    }
    let values = proposals
        .into_iter()
        .chain(calls)
        .chain(tools)
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(values)))
}
