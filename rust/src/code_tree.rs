//! Validate the saved flat order of bounded branches and loops before execution.
use crate::api::{ApiError, invalid};
use axum::http::StatusCode;
use serde_json::Value;
use std::collections::{HashMap, HashSet};

pub(crate) fn children(node: &Value) -> Result<Vec<String>, ApiError> {
    let config = || crate::code_plan::config(node);
    let ids = |v: &Value| -> Result<Vec<String>, ApiError> {
        v.as_array()
            .ok_or_else(invalid)?
            .iter()
            .map(|v| v.as_str().map(str::to_owned).ok_or_else(invalid))
            .collect()
    };
    match node["kind"].as_str() {
        Some("choose") => {
            let v = config()?;
            if v.as_object().is_none_or(|o| o.len() != 2) {
                return Err(invalid());
            }
            let cases = v["cases"]
                .as_array()
                .filter(|v| (1..=12).contains(&v.len()))
                .ok_or_else(invalid)?;
            let mut result = Vec::new();
            for case in cases {
                if case.as_object().is_none_or(|o| o.len() != 2) {
                    return Err(invalid());
                }
                crate::code_condition::validate(&case["when"], None)?;
                result.extend(ids(&case["nodes"])?);
            }
            result.extend(ids(&v["otherwise"])?);
            Ok(result)
        }
        Some("for_each") => {
            let v = config()?;
            if v.as_object().is_none_or(|o| o.len() != 2) {
                return Err(invalid());
            }
            let mut result = ids(&v["nodes"])?;
            result.push(v["end"].as_str().ok_or_else(invalid)?.to_owned());
            Ok(result)
        }
        _ => Ok(Vec::new()),
    }
}
fn available(nodes: &[Value], index: usize) -> Result<HashSet<String>, ApiError> {
    let mut fields = HashSet::from(["weekday".into(), "hour".into(), "success".into()]);
    for (position, node) in nodes[..index].iter().enumerate() {
        let added: &[&str] = match node["kind"].as_str() {
            Some("manual") => match crate::code_plan::config(node)?["kind"].as_str() {
                Some("text") => &["text"],
                Some("file") => &["text", "filename", "extension", "size"],
                Some("message") => &[
                    "text",
                    "sender",
                    "recipient",
                    "subject",
                    "attachment_names",
                    "has_attachment",
                ],
                Some("calendar") => &["text", "subject"],
                Some("project") => &["text", "project_id", "project_status"],
                _ => return Err(invalid()),
            },
            Some("read_file") => &["text", "filename", "extension", "size"],
            Some("ai_check") => &["text", "result", "matched"],
            Some("ai" | "agent" | "tool") => &["text", "result"],
            Some("for_each") => {
                let config = crate::code_plan::config(node)?;
                let end = nodes
                    .iter()
                    .position(|n| n["id"] == config["end"])
                    .ok_or_else(invalid)?;
                if position < index && index < end {
                    &["item", "item_index"]
                } else {
                    &[]
                }
            }
            _ => &[],
        };
        fields.extend(added.iter().map(|v| (*v).to_owned()));
    }
    Ok(fields)
}
pub(crate) fn validate(nodes: &[Value]) -> Result<(), ApiError> {
    let by_id = nodes
        .iter()
        .enumerate()
        .map(|(i, n)| (n["id"].as_str().unwrap_or(""), i))
        .collect::<HashMap<_, _>>();
    let mut owned = HashSet::new();
    let mut edges = HashMap::new();
    let mut ends = HashSet::new();
    for (i, node) in nodes.iter().enumerate() {
        let children = children(node)?;
        for child in &children {
            if !by_id.contains_key(child.as_str()) || !owned.insert(child.clone()) {
                return Err(invalid());
            }
        }
        if node["kind"] == "for_each" {
            let end = children.last().ok_or_else(invalid)?;
            let target = &nodes[by_id[end.as_str()]];
            if target["kind"] != "end_each" || target["config"] != node["id"] {
                return Err(invalid());
            }
            ends.insert(end.clone());
        }
        let fields = available(nodes, i)?;
        if node["kind"] == "condition" {
            crate::code_condition::validate(&crate::code_plan::config(node)?, Some(&fields))?;
        }
        if node["kind"] == "choose" {
            for case in crate::code_plan::config(node)?["cases"]
                .as_array()
                .ok_or_else(invalid)?
            {
                crate::code_condition::validate(&case["when"], Some(&fields))?;
            }
        }
        edges.insert(
            node["id"].as_str().ok_or_else(invalid)?.to_owned(),
            children,
        );
    }
    if nodes
        .iter()
        .any(|n| n["kind"] == "end_each" && !ends.contains(n["id"].as_str().unwrap_or("")))
    {
        return Err(invalid());
    }
    fn visit(
        id: &str,
        edges: &HashMap<String, Vec<String>>,
        seen: &mut HashSet<String>,
        order: &mut Vec<String>,
        depth: usize,
    ) -> Result<(), ApiError> {
        if depth > 3 || !seen.insert(id.into()) {
            return Err(invalid());
        }
        order.push(id.into());
        for child in edges.get(id).ok_or_else(invalid)? {
            visit(child, edges, seen, order, depth + 1)?;
        }
        Ok(())
    }
    let mut order = Vec::new();
    let mut seen = HashSet::new();
    for node in nodes {
        let id = node["id"].as_str().ok_or_else(invalid)?;
        if !owned.contains(id) {
            visit(id, &edges, &mut seen, &mut order, 0)?;
        }
    }
    if order.len() != nodes.len() || !order.iter().zip(nodes).all(|(id, n)| n["id"] == *id) {
        return Err(invalid());
    }
    Ok(())
}

pub(crate) fn effect_key(node: &Value, context: &Value) -> Result<String, ApiError> {
    use sha2::{Digest, Sha256};
    let id = node["id"].as_str().ok_or_else(invalid)?;
    let iteration = context["iteration_key"].as_str().unwrap_or("");
    Ok(if iteration.is_empty() {
        id.into()
    } else {
        let hash = Sha256::digest(iteration.as_bytes())
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect::<String>();
        format!("{id}-{}", &hash[..16])
    })
}
fn closure(plan: &Value, roots: &[Value]) -> Result<HashSet<String>, ApiError> {
    fn append(nodes: &[Value], id: &str, found: &mut HashSet<String>) -> Result<(), ApiError> {
        if !found.insert(id.into()) {
            return Ok(());
        }
        let node = nodes.iter().find(|n| n["id"] == id).ok_or_else(invalid)?;
        for child in children(node)? {
            append(nodes, &child, found)?;
        }
        Ok(())
    }
    let mut found = HashSet::new();
    let nodes = plan["nodes"].as_array().ok_or_else(invalid)?;
    for id in roots {
        append(nodes, id.as_str().ok_or_else(invalid)?, &mut found)?;
    }
    Ok(found)
}
pub(crate) fn route(run: &mut Value, node: &Value, previous: &Value) -> Result<Value, ApiError> {
    let config = crate::code_plan::config(node)?;
    let mut output = previous.clone();
    let (skip, reason) = if node["kind"] == "condition" {
        let matched = crate::code_condition::evaluate(&config, previous)?;
        output["condition"] = Value::Bool(matched);
        let cursor = run["cursor"].as_u64().ok_or_else(invalid)? as usize;
        let ids = if matched {
            HashSet::new()
        } else {
            run["value"]["plan"]["nodes"]
                .as_array()
                .ok_or_else(invalid)?[cursor + 1..]
                .iter()
                .map(|v| v["id"].as_str().unwrap_or("").to_owned())
                .collect()
        };
        (ids, "Startbedingung nicht erfüllt")
    } else {
        let cases = config["cases"].as_array().ok_or_else(invalid)?;
        let mut selected = None;
        for (index, case) in cases.iter().enumerate() {
            if crate::code_condition::evaluate(&case["when"], previous)? {
                selected = Some(index);
                break;
            }
        }
        let mut skip = HashSet::new();
        for (index, case) in cases.iter().enumerate() {
            if selected != Some(index) {
                skip.extend(closure(
                    &run["value"]["plan"],
                    case["nodes"].as_array().ok_or_else(invalid)?,
                )?);
            }
        }
        if selected.is_some() {
            skip.extend(closure(
                &run["value"]["plan"],
                config["otherwise"].as_array().ok_or_else(invalid)?,
            )?);
        }
        output["branch"] = serde_json::json!(match selected {
            Some(index) => crate::code_condition::describe(&cases[index]["when"])?,
            None => "Sonst".into(),
        });
        (skip, "Anderer Weg gewählt")
    };
    let nodes = run["value"]["plan"]["nodes"]
        .as_array()
        .ok_or_else(invalid)?
        .clone();
    for (i, node) in nodes.iter().enumerate() {
        if skip.contains(node["id"].as_str().ok_or_else(invalid)?) {
            run["value"]["steps"][i]["state"] = serde_json::json!("skipped");
            run["value"]["steps"][i]["error"] = serde_json::json!(reason);
        }
    }
    Ok(output)
}
pub(crate) fn lines(text: &str) -> Vec<&str> {
    let mut result = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        if matches!(
            c,
            '\n' | '\r'
                | '\u{b}'
                | '\u{c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        ) {
            result.push(&text[start..i]);
            start = i + c.len_utf8();
            if c == '\r' && chars.peek().is_some_and(|(_, c)| *c == '\n') {
                let (i, c) = chars.next().unwrap_or((i, c));
                start = i + c.len_utf8();
            }
        }
    }
    if start < text.len() {
        result.push(&text[start..]);
    }
    result
}
fn item_input(state: &Value, id: &str) -> Result<Value, ApiError> {
    let mut result = state["input"].clone();
    let index = state["index"].as_u64().ok_or_else(invalid)? as usize;
    let item = state["items"].get(index).ok_or_else(invalid)?.clone();
    result["text"] = item.clone();
    result["item"] = item;
    result["item_index"] = serde_json::json!(index + 1);
    result["iteration_key"] = serde_json::json!(format!(
        "{}/{id}:{index}",
        state["input"]["iteration_key"].as_str().unwrap_or("")
    ));
    Ok(result)
}
pub(crate) fn enter(run: &mut Value, node: &Value, previous: &Value) -> Result<Value, ApiError> {
    use serde_json::json;
    let items = lines(previous["text"].as_str().unwrap_or(""))
        .into_iter()
        .filter(|v| !v.trim_matches(lumen_memory::unicode::whitespace).is_empty())
        .collect::<Vec<_>>();
    // A repetition is a number of steps; what a line holds is the model's business.
    if items.len() > 20 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Eine Wiederholung nimmt höchstens 20 Textzeilen. Bitte vorher filtern oder zusammenfassen.",
        ));
    }
    let config = crate::code_plan::config(node)?;
    let end = run["value"]["plan"]["nodes"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .position(|v| v["id"] == config["end"])
        .ok_or_else(invalid)?;
    let cursor = run["cursor"].as_u64().ok_or_else(invalid)? as usize;
    let id = node["id"].as_str().ok_or_else(invalid)?;
    let state =
        json!({"index":0,"items":items,"input":previous,"history":[],"start":cursor,"end":end});
    if run["value"]["loops"].is_null() {
        run["value"]["loops"] = json!({});
    }
    run["value"]["loops"][id] = state.clone();
    if items.is_empty() {
        for i in cursor + 1..end {
            run["value"]["steps"][i]["state"] = json!("skipped");
            run["value"]["steps"][i]["error"] = json!("Keine Elemente");
        }
        let mut result = previous.clone();
        result["items_count"] = json!(0);
        Ok(result)
    } else {
        item_input(&state, id)
    }
}
pub(crate) fn leave(run: &mut Value, node: &Value, previous: &Value) -> Result<Value, ApiError> {
    use serde_json::json;
    let id = node["config"].as_str().ok_or_else(invalid)?;
    let mut state = run["value"]["loops"][id].clone();
    let items = state["items"].as_array().ok_or_else(invalid)?;
    if items.is_empty() {
        let mut out = state["input"].clone();
        out["text"] = json!("");
        out["items_count"] = json!(0);
        return Ok(out);
    }
    let count = items.len();
    let start = state["start"].as_u64().ok_or_else(invalid)? as usize;
    let end = state["end"].as_u64().ok_or_else(invalid)? as usize;
    let mut steps = Vec::new();
    for i in start + 1..end {
        let step = &run["value"]["steps"][i];
        steps.push(json!({"id":run["value"]["plan"]["nodes"][i]["id"],"state":step["state"],"attempt":step["attempt"],"task_id":step["task_id"],"effect":step["context"]["effect"],"error":step["error"]}));
    }
    let index = state["index"].as_u64().ok_or_else(invalid)? as usize + 1;
    state["history"]
        .as_array_mut()
        .ok_or_else(invalid)?
        .push(json!({"index":index,"text":previous["text"].as_str().unwrap_or(""),"steps":steps}));
    let joined = state["history"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .map(|v| v["text"].as_str().unwrap_or(""))
        .collect::<Vec<_>>()
        .join("\n");
    state["index"] = json!(index);
    let result = if index < count {
        for i in start + 1..end {
            run["value"]["steps"][i] = json!({"state":"pending","attempt":0,"input":"","output":"","error":"","task_id":null,"context":{}});
        }
        let mut out = item_input(&state, id)?;
        run["value"]["steps"][start]["context"] = out.clone();
        run["value"]["steps"][start]["output"] = out["text"].clone();
        out["_next_cursor"] = json!(start + 1);
        out
    } else {
        let mut out = state["input"].clone();
        out["text"] = json!(joined);
        out["result"] = out["text"].clone();
        out["items_count"] = json!(count);
        out
    };
    run["value"]["loops"][id] = state;
    Ok(result)
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn node(id: &str, kind: &str, config: Value) -> Value {
        json!({"id":id,"kind":kind,"title":kind,"config":config.to_string()})
    }
    #[test]
    fn graph_order_rejects_cycles_duplicate_ownership_and_unavailable_conditions() {
        let mut nodes = vec![
            node("a", "manual", json!({"kind":"text","text":"a"})),
            node(
                "b",
                "choose",
                json!({"cases":[{"when":{"field":"text","op":"contains","value":"a"},"nodes":["c"]}],"otherwise":["d"]}),
            ),
            node("c", "notify", json!({})),
            node("d", "notify", json!({})),
        ];
        assert!(validate(&nodes).is_ok());
        nodes.swap(2, 3);
        assert!(validate(&nodes).is_err());
        nodes.swap(2, 3);
        nodes[1] = node(
            "b",
            "choose",
            json!({"cases":[{"when":{"field":"matched","op":"equals","value":true},"nodes":["c"]}],"otherwise":["d"]}),
        );
        assert!(validate(&nodes).is_err());
        nodes[1] = node("b", "for_each", json!({"nodes":["c"],"end":"d"}));
        nodes[3] = json!({"id":"d","kind":"end_each","title":"End","config":"b"});
        assert!(validate(&nodes).is_ok());
        nodes[1] = node("b", "for_each", json!({"nodes":["b"],"end":"d"}));
        assert!(validate(&nodes).is_err());
    }
}
