//! Selected Code content is read once, bounded and checked against its saved metadata window.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    code_content::Principal,
    document_source::Error,
    project_code::CodeTask,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn metadata(
    tx: &mut RequestTransaction,
    plan: &Value,
    proof: &CodeTask,
    window: Option<&Value>,
) -> Result<Value, ApiError> {
    let source = crate::code_plan::config(&plan["nodes"][0])?;
    let blocks = source.get("blocks").ok_or_else(invalid)?;
    for block in crate::code_content::validate(blocks)? {
        let empty = block["kind"] == "text"
            && block["text"].as_str().is_none_or(|v| v.trim().is_empty())
            || block["kind"] == "sources" && block["refs"].as_array().is_none_or(Vec::is_empty)
            || block["kind"] == "conversations"
                && block["ids"].as_array().is_none_or(Vec::is_empty)
            || matches!(block["kind"].as_str(), Some("tasks" | "inbox_tasks"))
                && block["scope"] == "selected"
                && block["ids"].as_array().is_none_or(Vec::is_empty);
        if empty {
            return Err(invalid());
        }
    }
    let since = if let Some(window) = window {
        window["since"].clone()
    } else {
        let last:Option<String>=sqlx::query_scalar("SELECT value->'contents'->>'until' FROM code_block_runs WHERE entry_id=$1 AND entry_revision=$2 AND state='completed' AND NOT testing AND value->'contents'->>'until' IS NOT NULL ORDER BY created DESC,id DESC LIMIT 1").bind(proof.entry).bind(proof.revision).fetch_optional(tx.connection()).await?;
        json!(last)
    };
    let until = window
        .map(|w| w["until"].clone())
        .unwrap_or_else(|| json!(jiff::Timestamp::now().to_string()));
    let zone = window
        .and_then(|w| w["zone"].as_str())
        .or_else(|| source["trigger"]["timezone"].as_str())
        .unwrap_or("Europe/Zurich");
    let principal = Principal {
        device: crate::task_read::device(tx),
        bound: proof.device.is_some(),
    };
    let mut result =
        crate::code_content::resolve(tx, principal, blocks, &since, &until, zone).await?;
    result["since"] = since;
    result["until"] = until;
    result["zone"] = json!(zone);
    result["text"] = json!("");
    Ok(result)
}
pub(crate) fn label(contents: &Value) -> Result<String, ApiError> {
    let mut lines = Vec::new();
    for group in contents["groups"].as_array().ok_or_else(invalid)? {
        let names = group["items"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .map(|v| v["title"].as_str().unwrap_or("Eigener Text"))
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!(
            "{}: {names}",
            group["kind"].as_str().ok_or_else(invalid)?
        ));
    }
    Ok(lines.join("\n"))
}
fn ordered(value: &Value, keys: &[&str]) -> Result<String, ApiError> {
    Ok(format!(
        "{{{}}}",
        keys.iter()
            .map(|key| Ok(format!(
                "{}: {}",
                serde_json::to_string(key).map_err(|_| invalid())?,
                crate::file_upload::python_json(&value[*key])
            )))
            .collect::<Result<Vec<_>, ApiError>>()?
            .join(", ")
    ))
}
pub(crate) async fn read(
    db: &Database,
    mut tx: RequestTransaction,
    reopen: crate::project_source::Reopen<'_, '_>,
    contents: &Value,
    source: &Value,
) -> Result<(RequestTransaction, Value), Error> {
    let groups = contents["groups"].as_array().ok_or_else(invalid)?;
    let ids = groups
        .iter()
        .flat_map(|g| g["items"].as_array().into_iter().flatten())
        .filter(|i| i["kind"] == "task")
        .map(|i| {
            i["id"]
                .as_str()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(invalid)
        })
        .collect::<Result<Vec<_>, _>>()?;
    let rows: Vec<(Uuid, String, String)> =
        sqlx::query_as("SELECT id,notes,goal FROM project_items WHERE id=ANY($1)")
            .bind(&ids)
            .fetch_all(tx.connection())
            .await?;
    let task_text = rows
        .into_iter()
        .map(|(id, notes, goal)| (id, (notes, goal)))
        .collect::<HashMap<_, _>>();
    let mut texts = Vec::new();
    let mut size = 0usize;
    // `chosen`: content picked from what is stored. What the person typed for Lumen has no length of its own.
    let mut push = |text: String, chosen: bool| -> Result<(), ApiError> {
        size += if chosen {
            text.chars().count() + if texts.is_empty() { 0 } else { 7 }
        } else {
            0
        };
        if size > 120000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die Auswahl überschreitet 120.000 Zeichen. Bitte weniger Inhalte auswählen.",
            ));
        }
        texts.push(text);
        Ok(())
    };
    for (index, group) in groups.iter().enumerate() {
        let items = group["items"].as_array().ok_or_else(invalid)?;
        if group["kind"] == "inbox_tasks" && items.len() > 20 {
            let instant = contents["until"]
                .as_str()
                .and_then(|v| v.parse::<jiff::Timestamp>().ok())
                .ok_or_else(invalid)?;
            let zone = jiff::tz::TimeZone::get(contents["zone"].as_str().ok_or_else(invalid)?)
                .map_err(|_| invalid())?;
            let summary = json!({"kind":"inbox_tasks","count":items.len(),"on":instant.to_zoned_datetime(zone).date().to_string(),"status":if source["blocks"][index]["scope"]=="due"{"upcoming"}else{"open"},"instruction":"Read the live list with lumen_inbox_tasks and follow next. Read individual content only when needed."});
            push(
                ordered(&summary, &["kind", "count", "on", "status", "instruction"])?,
                true,
            )?;
            continue;
        }
        for item in items {
            match item["kind"].as_str().ok_or_else(invalid)? {
                "text" => push(item["text"].as_str().ok_or_else(invalid)?.to_owned(), false)?,
                "inbox_task" => push(
                    ordered(
                        item,
                        &["kind", "id", "title", "revision", "state", "updated", "due"],
                    )?,
                    true,
                )?,
                "task" => {
                    let id = item["id"]
                        .as_str()
                        .and_then(|v| v.parse::<Uuid>().ok())
                        .ok_or_else(invalid)?;
                    let (notes, goal) = task_text
                        .get(&id)
                        .ok_or_else(crate::code_content::changed)?;
                    push(
                        format!(
                            "{}\nStatus: {}\nFrist: {}\n{notes}\n{goal}",
                            item["title"].as_str().ok_or_else(invalid)?,
                            item["state"].as_str().ok_or_else(invalid)?,
                            item["due"].as_str().unwrap_or("keine")
                        ),
                        true,
                    )?;
                }
                "url" => push(
                    format!(
                        "{}\nGespeicherte Webadresse (Seiteninhalt nicht abgerufen):\n{}",
                        item["title"].as_str().ok_or_else(invalid)?,
                        item["url"].as_str().ok_or_else(invalid)?
                    ),
                    true,
                )?,
                kind @ ("note" | "file" | "conversation") => {
                    let source = crate::project_source::Source {
                        id: item["id"]
                            .as_str()
                            .and_then(|v| v.parse().ok())
                            .ok_or_else(invalid)?,
                        kind: kind.into(),
                        revision: item["revision"].clone(),
                    };
                    let (after, data) =
                        crate::project_source::content(db, tx, reopen, None, &source, false)
                            .await?;
                    tx = after;
                    if data["truncated"] == true || !data["next_offset"].is_null() {
                        return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE,"Die Quelle ist zu groß für einen einzelnen Automation-Kontext. Bitte einen kleineren Inhalt auswählen.").into());
                    }
                    push(
                        format!(
                            "{}\n{}",
                            item["title"].as_str().ok_or_else(invalid)?,
                            data["text"]
                                .as_str()
                                .filter(|v| !v.contains('\0'))
                                .ok_or_else(invalid)?
                        ),
                        true,
                    )?;
                }
                _ => return Err(invalid().into()),
            }
        }
    }
    let mut out = contents.clone();
    out["text"] = json!(texts.join("\n\n---\n\n"));
    Ok((tx, out))
}
