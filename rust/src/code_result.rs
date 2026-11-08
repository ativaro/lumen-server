//! Read saved results against both current and originating source permissions.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    code_content::{self, Principal},
};
use serde_json::{Value, json};
use uuid::Uuid;

pub(crate) async fn check(
    db: &Database,
    tx: &mut RequestTransaction,
    run: &Value,
) -> Result<(), ApiError> {
    crate::code_flow::original(tx, run).await?;
    let current = Principal {
        device: crate::task_read::device(tx),
        bound: matches!(
            tx.session.device,
            Device::Desktop { .. } | Device::Mobile(_)
        ),
    };
    let original = Principal {
        device: run["value"]
            .get("device_id")
            .map(|v| {
                v.as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)
            })
            .transpose()?,
        bound: run["value"].get("desktop_code_revision").is_some(),
    };
    sources(db, tx, run, current).await?;
    if original.device != current.device || original.bound != current.bound {
        sources(db, tx, run, original).await?;
    }
    Ok(())
}

async fn sources(
    db: &Database,
    tx: &mut RequestTransaction,
    run: &Value,
    principal: Principal,
) -> Result<(), ApiError> {
    let value = &run["value"];
    let plan = &value["plan"];
    if !matches!(plan["version"].as_i64(), Some(2 | 3)) {
        return Err(invalid());
    }
    let nodes = plan["nodes"]
        .as_array()
        .filter(|v| !v.is_empty() && v.len() <= 200)
        .ok_or_else(invalid)?;
    principal.area(tx, "tasks").await?;
    for node in nodes {
        if node["kind"] == "read_file" {
            crate::code_plan::source_label(
                tx,
                &crate::code_plan::config(node)?,
                principal,
                plan["version"] == 3,
            )
            .await?;
        }
    }
    if plan["version"] != 3 {
        return Ok(());
    }
    let source = crate::code_plan::config(&nodes[0])?;
    if source["kind"] == "file" && !source["ref"].is_null() {
        crate::code_plan::source_label(tx, &source["ref"], principal, true).await?;
    }
    if source["kind"] == "project" {
        principal.area(tx, "projects").await?;
        let id = source["project_id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let project = crate::project_collections::current(tx, id).await?;
        if project["archived"] == true {
            return Err(code_content::changed());
        }
        if let Some(expected) = value["project_metadata"].get(id.to_string())
            && expected != &crate::code_workflow::project_snapshot(tx, id).await?["signature"]
        {
            return Err(code_content::changed());
        }
        if let Some(expected) = value["project_events"].get(id.to_string()) {
            let latest:i64=sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events WHERE project_id=$1 AND kind='project.changed'")
                .bind(id).fetch_one(tx.connection()).await?;
            if *expected != json!(latest) {
                return Err(code_content::changed());
            }
        }
    }
    if let Some(blocks) = source.get("blocks") {
        let contents = value
            .get("contents")
            .filter(|v| v.is_object())
            .ok_or_else(code_content::changed)?;
        let resolved = code_content::resolve(
            tx,
            principal,
            blocks,
            &contents["since"],
            &contents["until"],
            contents["zone"].as_str().ok_or_else(invalid)?,
        )
        .await?;
        if resolved["signature"] != contents["signature"] {
            return Err(code_content::changed());
        }
    }
    crate::code_workflow::local_source(tx, &source, principal).await?;
    if !value["remote_proof"].is_null()
        || matches!(
            source["trigger"]["kind"].as_str(),
            Some("message" | "calendar" | "service")
        )
    {
        let snapshot = crate::code_workflow::event_snapshot(
            db,
            tx,
            &source,
            &value["remote_proof"],
            principal,
        )
        .await?;
        if !value["remote_proof"].is_null() && snapshot["proof"] != value["remote_proof"] {
            return Err(code_content::changed());
        }
    }
    Ok(())
}
