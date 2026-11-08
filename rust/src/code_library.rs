//! Shared Code entries remain private; creating a definition never activates its trigger.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

macro_rules! selection { ($value:literal) => { concat!("SELECT ", $value, "||jsonb_build_object('editor',CASE WHEN e.kind='automation' AND (coalesce(e.definition->>'editor','')='routine' OR (coalesce(nullif(e.definition->>'flow','')::jsonb->>'version','') NOT IN ('2','3') AND (nullif(e.definition->>'flow','') IS NOT NULL OR nullif(e.definition->>'routine_id','') IS NOT NULL))) THEN 'routine' ELSE NULL END,'task_state',t.state,'routine_enabled',r.enabled,'manual_blocks',coalesce((nullif(e.definition->>'flow','')::jsonb)->>'version','') IN ('2','3'),'block_state',(SELECT b.state FROM code_block_runs b WHERE b.entry_id=e.id ORDER BY b.created DESC LIMIT 1),'block_trigger_enabled',CASE WHEN (nullif(e.definition->>'flow','')::jsonb)->>'version'='3' AND ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb ? 'trigger' THEN bt.enabled ELSE NULL END,'has_content',(coalesce(e.definition->>'runtime'='native',false) OR (e.kind='code' AND EXISTS(SELECT 1 FROM code_native_projects np WHERE np.entry_id=e.id)) OR (length(coalesce(e.definition->>'prompt',''))+length(coalesce(e.definition->>'flow','')))>0)) FROM code_library e LEFT JOIN tasks t ON t.id=e.last_task LEFT JOIN routines r ON r.id::text=e.definition->>'routine_id' AND r.user_id=e.owner_id LEFT JOIN code_block_triggers bt ON bt.entry_id=e.id") }; }

pub(crate) async fn authority(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    match tx.session.device {
        Device::Desktop { id, .. } => {
            sqlx::query_scalar::<_, i32>("SELECT lumen_lock_code_workflow_device($1,NULL)")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        Device::Mobile(_) | Device::Paired(_) => {
            if tx
                .project_resource_grants()
                .await?
                .is_none_or(|areas| !areas.iter().any(|a| a == "code"))
            {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Code ist für dieses Gerät nicht freigegeben.",
                ));
            }
        }
        Device::Browser | Device::Worker => {}
    }
    Ok(())
}

pub(crate) async fn inbox_list(
    tx: &mut RequestTransaction,
    offset: i64,
    archived: bool,
) -> Result<Value, ApiError> {
    if offset < 0 {
        return Err(invalid());
    }
    let query = concat!(
        selection!(
            "jsonb_build_object('id',e.id,'kind',e.kind,'title',e.title,'description',e.description,'project_id',e.project_id,'favorite',e.favorite,'archived',e.archived,'revision',e.revision,'created',e.created,'updated',e.updated,'last_used',e.last_used,'last_task',e.last_task,'definition','{}'::jsonb)"
        ),
        " WHERE e.archived=$1 AND e.kind='automation' AND CASE WHEN (nullif(e.definition->>'flow','')::jsonb)->>'version'='3' THEN (((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb)->'trigger'->>'kind' IN ('message','calendar') ELSE false END ORDER BY e.last_used DESC NULLS LAST,e.updated DESC,e.id LIMIT 101 OFFSET $2"
    );
    let mut rows: Vec<Json<Value>> = sqlx::query_scalar(query)
        .bind(archived)
        .bind(offset)
        .fetch_all(tx.connection())
        .await?;
    let next = if rows.len() > 100 {
        Some(offset.checked_add(100).ok_or_else(invalid)?)
    } else {
        None
    };
    rows.truncate(100);
    let items = rows
        .into_iter()
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    Ok(json!({"items":items,"next":next}))
}

pub(crate) async fn entry(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Json<Value> = sqlx::query_scalar(concat!(
        selection!("(to_jsonb(e)-'owner_id')"),
        " WHERE e.id=$1"
    ))
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Sammlungseintrag nicht gefunden.",
    ))?;
    Ok(crate::drive::public_row(row))
}

pub(crate) async fn insert_automation(
    tx: &mut RequestTransaction,
    operation: Uuid,
    title: &str,
    description: &str,
    plan: &Value,
    policy: &str,
) -> Result<Value, ApiError> {
    authority(tx).await?;
    if title.trim().is_empty()
        || title.chars().count() > 160
        || title.contains('\0')
        || description.chars().count() > 2000
        || description.contains('\0')
        || !matches!(policy, "" | "read" | "inbox_tasks")
    {
        return Err(invalid());
    }
    if !policy.is_empty()
        && plan["nodes"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .any(|n| {
                matches!(
                    n["kind"].as_str(),
                    Some(
                        "save_file" | "save_note" | "create_task" | "project_note" | "mail_action"
                    )
                )
            })
    {
        return Err(invalid());
    }
    let id = Uuid::new_v5(
        &tx.session.id,
        format!("code-create:{operation}").as_bytes(),
    );
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("code-draft:{id}"))
        .execute(tx.connection())
        .await?;
    let old: Option<Json<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(e)-'owner_id' FROM code_library e WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(old) = old {
        let flow = old.0["definition"]["flow"]
            .as_str()
            .and_then(|s| serde_json::from_str::<Value>(s).ok());
        if old.0["kind"] != "automation"
            || old.0["title"] != title.trim()
            || old.0["description"] != description.trim()
            || !old.0["project_id"].is_null()
            || flow.as_ref() != Some(plan)
            || old.0["definition"]["assistant_policy"]
                .as_str()
                .unwrap_or("")
                != policy
            || old.0["definition"].as_object().is_none_or(|v| {
                v.keys()
                    .any(|k| !matches!(k.as_str(), "flow" | "assistant_policy"))
            })
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Entwurf-ID wurde bereits anders verwendet.",
            ));
        }
        return Ok(crate::drive::public_row(old));
    }
    let mut definition =
        json!({"flow":crate::file_upload::python_ascii(&crate::file_upload::python_json(plan))});
    if !policy.is_empty() {
        definition["assistant_policy"] = json!(policy);
    }
    let row: Json<Value> = sqlx::query_scalar("INSERT INTO code_library(id,owner_id,kind,title,description,definition) VALUES($1,lumen_uid(),'automation',$2,$3,$4) RETURNING to_jsonb(code_library)-'owner_id'")
        .bind(id).bind(title.trim()).bind(description.trim()).bind(Json(definition)).fetch_one(tx.connection()).await?;
    sqlx::query("INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision) VALUES($1,lumen_uid(),1)").bind(id).execute(tx.connection()).await?;
    Ok(crate::drive::public_row(row))
}
