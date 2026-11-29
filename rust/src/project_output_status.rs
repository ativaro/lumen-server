//! Compare the immutable turn boundary to today's authorized source metadata; never read contents.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

pub(crate) async fn read(
    State(db): State<Database>,
    Path((project, turn)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let turn = turn.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    // The same live device, actor, source and project fences as the existing file-update offer.
    crate::project_file_updates::authorize(&mut tx, db.origin(), project, turn, false).await?;
    let scope = crate::project_chat::lookup(&mut tx, turn)
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektgespräch nicht gefunden.",
        ))?;
    let page = crate::project_questions::page(&mut tx, project, 0, 5000).await?;
    if !page["next_offset"].is_null() {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 5.000 Projektquellen pro Gespräch.",
        ));
    }
    let candidates = page["items"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter(|s| s["kind"] == "conversation")
        .filter_map(|s| s["id"].as_str()?.parse::<Uuid>().ok())
        .collect::<Vec<_>>();
    let own: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM tasks WHERE id=ANY($2) AND conversation_id=(SELECT conversation_id FROM tasks WHERE id=$1)")
        .bind(turn).bind(candidates).fetch_all(tx.connection()).await?;
    let mut own = own;
    if scope["metadata"]["format"] == "living" {
        let root = scope["metadata"]["living_root"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .unwrap_or(turn);
        own.extend(living_turns(&mut tx, project, root).await?);
    }
    let own = own
        .into_iter()
        .map(|id| id.to_string())
        .collect::<HashSet<_>>();
    // What the person left out of this answer is not new: it stays out, in every version.
    let left: Vec<crate::project_questions::Excluded> =
        serde_json::from_value(scope["metadata"]["excluded"].clone()).unwrap_or_default();
    let left = crate::project_questions::excluded(&mut tx, &left, true).await?;
    let current = page["items"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter(|s| s["kind"] != "conversation" || !own.contains(s["id"].as_str().unwrap_or("")))
        .filter(|s| !crate::project_questions::left_out(&left, s))
        .cloned()
        .collect::<Vec<_>>();
    let previous = scope["sources"].as_array().ok_or_else(invalid)?;
    let mut result = compare(previous, &current);
    let available = current
        .iter()
        .filter(|s| s["eligible"] == true)
        .filter_map(|s| Some((s["kind"].as_str()?, s["id"].as_str()?)))
        .collect::<HashSet<_>>();
    result["sources"] = json!(
        previous
            .iter()
            .filter(|s| s["eligible"] == true
                && s["request_only"] != true
                && available.contains(&(
                    s["kind"].as_str().unwrap_or(""),
                    s["id"].as_str().unwrap_or("")
                )))
            .map(|s| json!({"id":s["id"],"kind":s["kind"],"revision":s["revision"]}))
            .collect::<Vec<_>>()
    );
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn living_turns(
    tx: &mut crate::access::RequestTransaction,
    project: Uuid,
    root: Uuid,
) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar("SELECT task_id FROM project_chat_contexts WHERE project_id=$1 AND metadata->>'format'='living' AND (task_id=$2 OR metadata->>'living_root'=$2::uuid::text)").bind(project).bind(root).fetch_all(tx.connection()).await?)
}

fn compare(previous: &[Value], current: &[Value]) -> Value {
    let key = |s: &Value| {
        (
            s["kind"].as_str().unwrap_or("").to_owned(),
            s["id"].as_str().unwrap_or("").to_owned(),
        )
    };
    let now: HashMap<_, _> = current.iter().map(|s| (key(s), s)).collect();
    let old: HashMap<_, _> = previous
        .iter()
        .filter(|s| s["eligible"] == true && s["request_only"] != true)
        .map(|s| (key(s), s))
        .collect();
    let mut changed = 0;
    let mut unavailable = 0;
    for (id, source) in &old {
        match now.get(id) {
            Some(next) if next["eligible"] == true => {
                if next["revision"] != source["revision"] {
                    changed += 1;
                }
            }
            _ => unavailable += 1,
        }
    }
    let added = now
        .iter()
        .filter(|(id, s)| s["eligible"] == true && !old.contains_key(*id))
        .count();
    json!({"changed":changed,"unavailable":unavailable,"added":added,"outdated":changed>0||unavailable>0})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn status_counts_changes_without_leaking_titles_or_contents() {
        let note = |id, revision, eligible| json!({"id":id,"kind":"note","revision":revision,"eligible":eligible,"title":"private"});
        let old = vec![
            note("a", 1, true),
            note("b", 1, true),
            note("ignored", 1, false),
        ];
        let result = compare(
            &old,
            &[note("a", 2, true), note("b", 1, false), note("c", 1, true)],
        );
        assert_eq!(
            result,
            json!({"changed":1,"unavailable":1,"added":1,"outdated":true})
        );
        assert!(!result.to_string().contains("private"));
        assert_eq!(compare(&old, &old)["outdated"], false);
    }
}
