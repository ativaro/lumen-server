//! Approval previews belong to a readable task and an explicit receiver capability.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

/// What a decision over a device session without the person's key is told. A program that holds the device token
/// must not confirm a proposal or a service call for her; her desktop does, with its own key.
pub(crate) const KEY_NEEDED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Eine Bestätigung gilt nur mit dem Schlüssel der Person. Bitte die Desktop-Anwendung einmal neu verbinden (Einstellungen → Server & Verbindung → Verbindung trennen, dann im Server unter Geräte „Verbindung wiederherstellen“).",
);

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
    let proposals:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','proposal','id',id,'title',title,'body',body,'before',before) FROM proposals WHERE task_id=$1 AND state='pending' AND expires>clock_timestamp() ORDER BY created,id").bind(id).fetch_all(tx.connection()).await?;
    let calls:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','call','id',c.id,'operation',c.operation,'body',c.body,'title',s.title,'origin',s.origin) FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.task_id=$1 AND c.user_id=lumen_uid() AND c.state='pending' AND c.expires>clock_timestamp() AND NOT s.revoked ORDER BY c.created,c.id").bind(id).fetch_all(tx.connection()).await?;
    let values = proposals
        .into_iter()
        .chain(calls)
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(values)))
}
