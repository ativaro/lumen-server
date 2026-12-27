//! Read saved results against both current and originating source permissions.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
    code_content::{self, Principal},
    code_workflow::Lookup,
};
use serde_json::{Value, json};
use uuid::Uuid;

/// What the database says about the run's sources. What a mailbox or calendar still has to be asked comes back:
/// the caller asks with nothing held, then `holds` compares the answer.
pub(crate) async fn check(
    tx: &mut RequestTransaction,
    run: &Value,
) -> Result<Option<Lookup>, ApiError> {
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
    let mut ask = sources(tx, run, current).await?;
    if original.device != current.device || original.bound != current.bound {
        // Both ask the same mailbox or calendar the same question: once is enough.
        ask = sources(tx, run, original).await?.or(ask);
    }
    Ok(ask)
}

/// The source still shows what the run was given.
pub(crate) fn holds(run: &Value, snapshot: &Value) -> Result<(), ApiError> {
    let proof = &run["value"]["remote_proof"];
    if !proof.is_null() && snapshot["proof"] != *proof {
        return Err(code_content::changed());
    }
    Ok(())
}

async fn sources(
    tx: &mut RequestTransaction,
    run: &Value,
    principal: Principal,
) -> Result<Option<Lookup>, ApiError> {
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
        return Ok(None);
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
        let proof = &value["remote_proof"];
        match crate::code_workflow::event_lookup(tx, &source, proof, principal).await? {
            Lookup::Here(snapshot) => holds(run, &snapshot)?,
            seen => return Ok(Some(seen)),
        }
    }
    Ok(None)
}
