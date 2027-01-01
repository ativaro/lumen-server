//! Bounded mailbox status; no provider access or credential material is needed here.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

async fn account(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    id: Uuid,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("inbox")).await?;
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(&tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let present: Option<Uuid> = sqlx::query_scalar("SELECT id FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    if present.is_none() {
        return Err(ApiError(
            axum::http::StatusCode::NOT_FOUND,
            "Mailkonto nicht gefunden.",
        ));
    }
    Ok(tx)
}
pub(crate) async fn public(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let value: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('sign_in_ended',a.moved OR lumen_sign_in_ended(a.id,'mail'),'revision',coalesce(s.revision,0),'folders_total',coalesce(jsonb_array_length(s.folders),0),'folders_done',c.n,'complete',coalesce(s.discovered IS NOT NULL AND c.n=jsonb_array_length(s.folders) AND NOT s.folders_truncated AND s.last_error='' AND NOT a.moved AND NOT lumen_sign_in_ended(a.id,'mail'),false),'limited',coalesce(s.folders_truncated,false),'error',CASE WHEN a.moved THEN $3 WHEN lumen_sign_in_ended(a.id,'mail') THEN $2 ELSE coalesce(s.last_error,'') END,'updated',s.discovered,'requested',coalesce(s.requested,false)) FROM (SELECT $1::uuid id,EXISTS(SELECT 1 FROM mail_accounts m WHERE m.id=$1 AND m.auth_provider='google') moved) a LEFT JOIN inbox_sync_state s ON s.account_id=a.id CROSS JOIN LATERAL (SELECT count(*) n FROM inbox_sync_folders f WHERE f.account_id=s.account_id AND f.complete AND EXISTS(SELECT 1 FROM jsonb_array_elements(s.folders) v WHERE v->>'id'=f.folder)) c")
        .bind(id).bind(crate::account_sign_in::ENDED.1).bind(crate::account_sign_in::MOVED.1).fetch_one(tx.connection()).await?;
    Ok(crate::drive::public_row(value))
}

pub(crate) async fn valid_reference(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let state:(bool,bool,bool)=sqlx::query_as("SELECT EXISTS(SELECT 1 FROM inbox_sync_state s WHERE s.account_id=m.account_id AND s.discovered IS NOT NULL AND NOT s.folders_truncated AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(s.folders) f WHERE f->>'id'=m.folder)),EXISTS(SELECT 1 FROM inbox_sync_folders s WHERE s.account_id=m.account_id AND s.folder=m.folder AND (s.validity IS NOT NULL OR s.checked_at IS NOT NULL) AND NOT coalesce(m.updated>s.checked_at,false) AND s.validity IS DISTINCT FROM m.validity),EXISTS(SELECT 1 FROM inbox_sync_folders s WHERE s.account_id=m.account_id AND s.folder=m.folder AND (s.validity IS NOT NULL OR s.checked_at IS NOT NULL) AND NOT coalesce(m.updated>s.checked_at,false) AND s.uids IS NOT NULL AND NOT(s.uids ? m.uid::text)) OR m.updated=to_timestamp(0) FROM inbox_message_states m WHERE id=$1")
        .bind(id).fetch_one(tx.connection()).await?;
    if state.0 {
        return Err(ApiError(
            axum::http::StatusCode::NOT_FOUND,
            "Dieser Mailordner ist nicht mehr vorhanden.",
        ));
    }
    if state.1 {
        return Err(ApiError(
            axum::http::StatusCode::CONFLICT,
            "Der Mailordner wurde erneuert. Bitte die Nachrichtenliste aktualisieren.",
        ));
    }
    if state.2 {
        return Err(ApiError(
            axum::http::StatusCode::NOT_FOUND,
            "Diese Nachricht ist nicht mehr im Postfach vorhanden.",
        ));
    }
    Ok(())
}
#[derive(Deserialize)]
pub struct Page {
    #[serde(default = "inbox")]
    folder: String,
    #[serde(default)]
    visible: String,
}
fn inbox() -> String {
    "INBOX".into()
}
pub async fn status(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(page): Query<Page>,
) -> Result<Json<Value>, ApiError> {
    if page.folder.chars().count() > 1400 || page.visible.chars().count() > 8000 {
        return Err(invalid());
    }
    let visible = page
        .visible
        .split(',')
        .filter(|v| !v.is_empty())
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .collect::<Result<Vec<_>, _>>()?;
    if visible.len() > 200 {
        return Err(invalid());
    }
    let mut tx = account(&db, &headers, &Method::GET, id).await?;
    let mut result = public(&mut tx, id).await?;
    result.as_object_mut().ok_or_else(invalid)?.extend(
        json!({"messages":[],"gone":[],"validity":null,"stale":false,"checked_at":null})
            .as_object()
            .ok_or_else(invalid)?
            .clone(),
    );
    let snapshot: Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM inbox_sync_folders f WHERE account_id=$1 AND folder=$2 AND uids IS NOT NULL").bind(id).bind(&page.folder).fetch_optional(tx.connection()).await?;
    if let Some(snapshot) = snapshot {
        let snapshot = snapshot.0;
        // When the mailbox was last looked at: the page names it next to rows it shows before it has read anew.
        result["checked_at"] = snapshot["checked_at"].clone();
        result["validity"] = json!(
            snapshot["validity"]
                .as_i64()
                .map(|n| n.to_string())
                .unwrap_or_else(|| "None".into())
        );
        let stale: bool=sqlx::query_scalar("SELECT coalesce((SELECT validity IS DISTINCT FROM $3::bigint AND updated>$4::text::timestamptz FROM inbox_message_states WHERE account_id=$1 AND folder=$2 ORDER BY updated DESC LIMIT 1),false)")
            .bind(id).bind(&page.folder).bind(snapshot["validity"].as_i64()).bind(snapshot["checked_at"].as_str()).fetch_one(tx.connection()).await?;
        result["stale"] = json!(stale);
        if !stale {
            let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT metadata||jsonb_build_object('reference_id',id,'account_id',account_id,'folder',folder,'uid',uid,'validity',validity::text,'favorite',favorite,'snoozed_until',snoozed_until,'followup_at',followup_at,'wait_for_reply',wait_for_reply,'reference_revision',revision) FROM inbox_message_states WHERE account_id=$1 AND folder=$2 AND validity=$3 AND ($4 ? uid::text OR updated>$5::text::timestamptz) ORDER BY uid DESC LIMIT 30")
                .bind(id).bind(&page.folder).bind(snapshot["validity"].as_i64()).bind(SqlJson(snapshot["uids"].clone())).bind(snapshot["checked_at"].as_str()).fetch_all(tx.connection()).await?;
            result["messages"] = json!(
                rows.into_iter()
                    .map(crate::drive::public_row)
                    .collect::<Vec<_>>()
            );
            let gone:Vec<Uuid>=sqlx::query_scalar("SELECT id FROM inbox_message_states WHERE account_id=$1 AND id=ANY($2) AND (folder<>$3 OR ((NOT ($4 ? uid::text) OR validity IS DISTINCT FROM $5::bigint) AND updated<=$6::text::timestamptz))")
                .bind(id).bind(visible).bind(&page.folder).bind(SqlJson(snapshot["uids"].clone())).bind(snapshot["validity"].as_i64()).bind(snapshot["checked_at"].as_str()).fetch_all(tx.connection()).await?;
            result["gone"] = json!(gone);
        }
    }
    tx.commit().await?;
    Ok(Json(result))
}
pub async fn request(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = account(&db, &headers, &Method::POST, id).await?;
    sqlx::query("INSERT INTO inbox_sync_state(account_id,user_id,requested) VALUES($1,lumen_uid(),true) ON CONFLICT(account_id) DO UPDATE SET requested=true,discovered=NULL,next_due=now(),last_error='',revision=inbox_sync_state.revision+1")
        .bind(id).execute(tx.connection()).await?;
    let result = public(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(result))
}
