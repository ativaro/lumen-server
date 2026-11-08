//! Forgetting is only proposed here; the exact preview still requires approval.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Forget {
    id: Uuid,
    revision: i64,
}

pub(crate) async fn forget(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Forget = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.revision < 1 {
        return Err(invalid());
    }
    let task = call.task_id().ok_or_else(invalid)?;
    crate::memory_retrieval::lock_preferences(&mut call.request).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{task}"))
        .execute(call.request.connection())
        .await?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='memory' AND confirmed AND NOT deleted")
        .bind(args.id).fetch_optional(call.request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Erinnerung nicht für Lumen freigegeben."))?;
    let owner = Owner::row(&row)?;
    let destination = call.destination.clone();
    let row=sqlx::query("SELECT (o).user_id AS owner,(o).project_id AS project FROM (SELECT $1::text::lumen_data_owner o) d").bind(&destination).fetch_one(call.request.connection()).await?;
    let destination_owner = Owner::row(&row)?;
    for key in std::collections::BTreeSet::from([owner.key(), destination_owner.key()]) {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{key}"))
            .execute(call.request.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(call.request.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, "Dieser Bereich ist nicht freigegeben."))?;
    let mut before = crate::memory_retrieval::read_current(call, args.id).await?;
    if before["revision"] != args.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Erinnerung inzwischen geändert. Aktuelle Fassung laden.",
        ));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM proposals WHERE task_id=$1")
        .bind(task)
        .fetch_one(call.request.connection())
        .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Änderungsvorschläge pro Auftrag.",
        ));
    }
    let expanded:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) allowed WHERE allowed.user_id=recipient.user_id))")
        .bind(owner.sql()).bind(&destination).fetch_one(call.request.connection()).await?;
    before
        .as_object_mut()
        .ok_or_else(invalid)?
        .remove("data_owner");
    before
        .as_object_mut()
        .ok_or_else(invalid)?
        .remove("memory_meta");
    before.as_object_mut().ok_or_else(invalid)?.remove("id");
    if expanded {
        before["review"] = json!({"reason":"","manual":true,"targets":[],"audience_expanded":true});
    }
    let id = Uuid::new_v4();
    let actor = call.request.session.id;
    let title = before["title"].as_str().ok_or_else(invalid)?.to_owned();
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,memory_meta,operation) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,'',$8,'{}','forget') RETURNING to_jsonb(proposals)")
        .bind(id).bind(task).bind(destination).bind(actor).bind(args.id).bind(args.revision).bind(title).bind(SqlJson(before)).fetch_one(call.request.connection()).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(destination_owner.key())
        .execute(call.request.connection())
        .await?;
    crate::drive_edit::event(
        &mut call.request,
        &destination_owner,
        "proposal.created",
        json!({"id":id,"task_id":task}),
    )
    .await?;
    Ok(crate::file_read::public(row.0))
}
