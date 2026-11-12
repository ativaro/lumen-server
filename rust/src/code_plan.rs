//! Saved flat plans are validated before any source is read or action is admitted.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    code_content::Principal,
    project_code::CodeTask,
};
use serde_json::{Value, json};
use std::collections::HashSet;
use uuid::Uuid;

pub(crate) fn parse(raw: &str) -> Result<Value, ApiError> {
    if raw.chars().count() > 30000 {
        return Err(invalid());
    }
    let plan: Value = serde_json::from_str(raw).map_err(|_| invalid())?;
    let object = plan.as_object().ok_or_else(invalid)?;
    let typed = plan["version"] == 3;
    if object.len() != 2 || !matches!(plan["version"].as_i64(), Some(2 | 3)) {
        return Err(invalid());
    }
    let nodes = plan["nodes"]
        .as_array()
        .filter(|v| (2..=if typed { 60 } else { 14 }).contains(&v.len()))
        .ok_or_else(invalid)?;
    let mut ids = HashSet::new();
    let mut read = false;
    for (index, node) in nodes.iter().enumerate() {
        if node.as_object().is_none_or(|v| v.len() != 4) {
            return Err(invalid());
        }
        let kind = node["kind"].as_str().ok_or_else(invalid)?;
        if !matches!(
            kind,
            "manual"
                | "read_file"
                | "if_pdf"
                | "ai"
                | "approval"
                | "save_file"
                | "save_note"
                | "create_task"
                | "notify"
        ) && !(typed
            && matches!(
                kind,
                "condition"
                    | "choose"
                    | "ai_check"
                    | "for_each"
                    | "end_each"
                    | "delay"
                    | "filter_text"
                    | "project_note"
                    | "mail_action"
                    | "agent"
                    | "tool"
            ))
            || (index == 0) != (kind == "manual")
        {
            return Err(invalid());
        }
        for (key, limit) in [
            ("id", 32),
            ("title", 160),
            ("config", if typed { 12000 } else { 4096 }),
        ] {
            let value = node[key].as_str().ok_or_else(invalid)?;
            if value.chars().count() > limit
                || value.contains('\0')
                || key == "title" && value.trim().is_empty()
            {
                return Err(invalid());
            }
        }
        let id = node["id"].as_str().ok_or_else(invalid)?;
        if id.len() != 32
            || !id
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            || !ids.insert(id)
        {
            return Err(invalid());
        }
        read |= kind == "read_file";
        if !typed
            && kind == "if_pdf"
            && (!read || !nodes[index + 1..].iter().any(|v| v["kind"] == "notify"))
        {
            return Err(invalid());
        }
    }
    if typed {
        crate::code_tree::validate(nodes)?;
        if serde_json::to_vec(&plan).map_err(|_| invalid())?.len() > 30000 {
            return Err(invalid());
        }
    }
    if !typed
        && crate::file_upload::python_ascii(&crate::file_upload::python_json(&plan))
            .chars()
            .count()
            > 30000
    {
        return Err(invalid());
    }
    Ok(plan)
}
pub(crate) fn config(node: &Value) -> Result<Value, ApiError> {
    serde_json::from_str(node["config"].as_str().ok_or_else(invalid)?).map_err(|_| invalid())
}
/// The complete typed shape a saved or suggested v3 plan must have; unbound drafts pass.
pub(crate) fn validate(plan: &Value) -> Result<(), ApiError> {
    if plan["version"] != 3 {
        return Err(invalid());
    }
    let plan = parse(&serde_json::to_string(plan).map_err(|_| invalid())?)?;
    let nodes = plan["nodes"].as_array().ok_or_else(invalid)?;
    let source = config(&nodes[0])?;
    for node in nodes {
        let text = node["config"].as_str().ok_or_else(invalid)?;
        match node["kind"].as_str().ok_or_else(invalid)? {
            "manual" => crate::code_source::validate(&config(node)?)?,
            "mail_action" => {
                crate::code_mail::validate(&config(node)?)?;
                if source["trigger"]["kind"] != "message" {
                    return Err(invalid());
                }
            }
            "tool" if !text.is_empty() => {
                let reference = config(node)?;
                crate::code_source::fields(&reference, &["id", "revision"])?;
                reference["id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                if reference["revision"].as_i64().is_none_or(|v| v < 1) {
                    return Err(invalid());
                }
            }
            "read_file" if !text.is_empty() => crate::code_source::reference(&config(node)?)?,
            "project_note" if !text.is_empty() => crate::code_source::project(&config(node)?)?,
            "save_file" if !text.is_empty() => {
                if text.chars().count() > 200
                    || text.contains(['/', '\\'])
                    || crate::file_upload::filename(text)? != text.trim()
                {
                    return Err(invalid());
                }
            }
            "delay"
                if text.is_empty()
                    || !text.bytes().all(|b| b.is_ascii_digit())
                    || text.parse::<u64>().map_or(true, |v| v > 3600) =>
            {
                return Err(invalid());
            }
            _ => {}
        }
    }
    Ok(())
}
pub(crate) async fn labels(
    tx: &mut RequestTransaction,
    plan: &Value,
    proof: &CodeTask,
) -> Result<Vec<Value>, ApiError> {
    labels_with_contents(tx, plan, proof, None).await
}
pub(crate) async fn labels_with_contents(
    tx: &mut RequestTransaction,
    plan: &Value,
    proof: &CodeTask,
    contents: Option<&Value>,
) -> Result<Vec<Value>, ApiError> {
    let principal = Principal {
        device: crate::task_read::device(tx),
        bound: proof.device.is_some(),
    };
    let mut labels = vec![];
    for node in plan["nodes"].as_array().ok_or_else(invalid)? {
        let text = node["config"].as_str().ok_or_else(invalid)?;
        let label = match node["kind"].as_str().ok_or_else(invalid)? {
            "manual" if plan["version"] == 3 && config(node)?.get("blocks").is_some() => {
                let source = config(node)?;
                if source["kind"] == "project" {
                    project_label(tx, &source, principal, false).await?;
                }
                if source["kind"] == "file" {
                    source_label(tx, &source["ref"], principal, true).await?;
                }
                let current;
                let contents = if let Some(contents) = contents {
                    contents
                } else {
                    current = crate::code_context::metadata(tx, plan, proof, None).await?;
                    &current
                };
                crate::code_context::label(contents)?
            }
            "manual" if plan["version"] == 3 && config(node)?["trigger"]["kind"] == "message" => {
                let source = config(node)?;
                principal.area(tx, "inbox").await?;
                let id = source["trigger"]["account_id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                let (row, _, _) = crate::mail_folders::state(tx, id).await?;
                let folder = crate::code_mail::folder_label(
                    source["trigger"]["mailbox"].as_str().ok_or_else(invalid)?,
                )?;
                format!(
                    "{} · {} · {}",
                    row["title"].as_str().ok_or_else(invalid)?,
                    folder,
                    source["trigger"]["sample"]["uid"]
                )
            }
            "manual" if plan["version"] == 3 && config(node)?["kind"] == "project" => {
                project_label(tx, &config(node)?, principal, false).await?
            }
            "project_note" => project_label(tx, &config(node)?, principal, true).await?,
            "manual" if plan["version"] == 3 && config(node)?["kind"] == "file" => {
                source_label(tx, &config(node)?["ref"], principal, true).await?
            }
            "read_file" => {
                source_label(tx, &config(node)?, principal, plan["version"] == 3).await?
            }
            "mail_action" => {
                let value = config(node)?;
                principal.area(tx, "inbox").await?;
                let action = crate::code_mail::validate(&value)?;
                if config(&plan["nodes"][0])?["trigger"]["kind"] != "message" {
                    return Err(invalid());
                }
                if action == "attachments" {
                    principal.area(tx, "drive").await?;
                }
                let name = match action {
                    "move" => "In Ordner verschieben",
                    "label" => "Label hinzufügen",
                    "important" => "Wichtig markieren",
                    "read" => "Als gelesen markieren",
                    "unread" => "Als ungelesen markieren",
                    "snooze" => "Später vorlegen",
                    "reply" => "Antwortentwurf vorbereiten",
                    "attachments" => "Anhänge in Drive ablegen",
                    "project" => "Im Projekt verknüpfen",
                    _ => return Err(invalid()),
                };
                match action {
                    "label" => format!("{name} · {}", value["label"].as_str().ok_or_else(invalid)?),
                    "snooze" => format!("{name} · {} min", value["minutes"]),
                    "move" => format!(
                        "{name} · {}",
                        crate::code_mail::folder_label(
                            value["folder"].as_str().ok_or_else(invalid)?
                        )?
                    ),
                    "project" => {
                        principal.area(tx, "projects").await?;
                        let id = value["project_id"]
                            .as_str()
                            .and_then(|v| v.parse::<Uuid>().ok())
                            .ok_or_else(invalid)?;
                        let row = crate::project_collections::current(tx, id).await?;
                        if row["revision"] != value["revision"]
                            || !matches!(row["role"].as_str(), Some("manager" | "editor"))
                            || row["archived"] == true
                        {
                            return Err(invalid());
                        }
                        format!("{name} · {}", row["title"].as_str().ok_or_else(invalid)?)
                    }
                    _ => name.into(),
                }
            }
            "tool" => {
                let row = tool(tx, &config(node)?).await?;
                format!(
                    "{} · v{}",
                    row["title"].as_str().ok_or_else(invalid)?,
                    row["revision"]
                )
            }
            "ai" | "ai_check" | "agent" if text.trim().is_empty() => return Err(invalid()),
            "create_task" => {
                let value = config(node)?;
                if value.as_object().is_none_or(|v| v.len() != 2) {
                    return Err(invalid());
                }
                let project = value["project_id"]
                    .as_str()
                    .and_then(|s| s.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                let parent = value["parent_id"]
                    .as_str()
                    .and_then(|s| s.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                principal.area(tx, "projects").await?;
                let p = crate::project_collections::current(tx, project).await?;
                if p["archived"] == true
                    || !matches!(p["role"].as_str(), Some("manager" | "editor"))
                {
                    return Err(invalid());
                }
                let title:Option<String>=sqlx::query_scalar("SELECT title FROM project_items WHERE project_id=$1 AND id=$2 AND kind='initiative' AND NOT archived").bind(project).bind(parent).fetch_optional(tx.connection()).await?;
                if plan["version"] == 3 {
                    p["title"].as_str().ok_or_else(invalid)?.to_owned()
                } else {
                    format!(
                        "{} · {}",
                        p["title"].as_str().ok_or_else(invalid)?,
                        title.ok_or_else(invalid)?
                    )
                }
            }
            "save_file" => {
                if text.contains(['/', '\\'])
                    || crate::file_upload::filename(text)? != text
                    || !text.to_lowercase().ends_with(".txt")
                {
                    return Err(invalid());
                }
                principal.area(tx, "artifacts").await?;
                format!("Persönliche Dateien · {text}")
            }
            "save_note" => {
                principal.area(tx, "notes").await?;
                format!(
                    "Lumen Notes · {}",
                    if text.is_empty() {
                        node["title"].as_str().ok_or_else(invalid)?
                    } else {
                        text
                    }
                )
            }
            "notify" => {
                if principal.bound {
                    principal.area(tx, "notifications").await?;
                }
                "Persönliche Lumen-Benachrichtigungen".into()
            }
            _ => text.into(),
        };
        labels.push(json!(label));
    }
    Ok(labels)
}

pub(crate) async fn tool(
    tx: &mut RequestTransaction,
    reference: &Value,
) -> Result<Value, ApiError> {
    if reference.as_object().is_none_or(|v| v.len() != 2) {
        return Err(invalid());
    }
    let id = reference["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let revision = reference["revision"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    let row:Option<sqlx::types::Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(c) FROM code_library c WHERE id=$1 AND kind='tool' AND NOT archived FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(crate::code_content::changed)?.0;
    if row["revision"] != revision {
        return Err(crate::code_content::changed());
    }
    Ok(row)
}
async fn project_label(
    tx: &mut RequestTransaction,
    value: &Value,
    principal: Principal,
    write: bool,
) -> Result<String, ApiError> {
    let id = value["project_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let revision = value["revision"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    principal.area(tx, "projects").await?;
    let row = crate::project_collections::current(tx, id).await?;
    if row["archived"] == true || row["revision"] != revision {
        return Err(crate::code_content::changed());
    }
    if write && !matches!(row["role"].as_str(), Some("manager" | "editor")) {
        return Err(crate::code_content::changed());
    }
    Ok(format!(
        "{} · v{revision}",
        row["title"].as_str().ok_or_else(invalid)?
    ))
}
pub(crate) async fn source_label(
    tx: &mut RequestTransaction,
    value: &Value,
    principal: Principal,
    typed: bool,
) -> Result<String, ApiError> {
    if value.as_object().is_none_or(|v| {
        v.keys()
            .any(|k| !["id", "kind", "revision", "mode"].contains(&k.as_str()))
    }) {
        return Err(invalid());
    }
    let kind = value["kind"]
        .as_str()
        .filter(|v| matches!(*v, "file" | "note") || typed && *v == "conversation")
        .ok_or_else(invalid)?;
    if value
        .get("mode")
        .is_some_and(|v| v != "copy" && v != "reference")
    {
        return Err(invalid());
    }
    let revision = value["revision"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    let id = value["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    principal.source(tx, kind, id).await?;
    let row = crate::project_source::check(
        tx,
        None,
        &crate::project_source::Source {
            id,
            kind: kind.into(),
            revision: json!(revision),
        },
        revision,
    )
    .await?;
    Ok(format!(
        "{} · v{revision}",
        row[if kind == "file" { "name" } else { "title" }]
            .as_str()
            .ok_or_else(invalid)?
    ))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_duplicate_ids_and_a_pdf_branch_without_source() {
        let raw = json!({"version":2,"nodes":[{"id":"0".repeat(32),"kind":"manual","title":"Start","config":""},{"id":"1".repeat(32),"kind":"notify","title":"Notify","config":""}]});
        assert!(parse(&raw.to_string()).is_ok());
        let mut bad = raw.clone();
        bad["nodes"][1]["id"] = bad["nodes"][0]["id"].clone();
        assert!(parse(&bad.to_string()).is_err());
        bad = raw;
        bad["nodes"][1]["kind"] = json!("if_pdf");
        assert!(parse(&bad.to_string()).is_err());
    }
}
