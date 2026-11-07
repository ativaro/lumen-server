use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid, reject_retired_scope},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

async fn sources(tx: &mut RequestTransaction, project: Uuid) -> Result<Value, ApiError> {
    let links:Vec<(String,Uuid)>=sqlx::query_as("SELECT kind,resource_id FROM project_collection_links WHERE project_id=$1 AND kind IN ('note','file','task','conversation')").bind(project).fetch_all(tx.connection()).await?;
    let mut resources = crate::project_sources::resolve(tx, &links).await?;
    let mut notes = vec![];
    let mut files = vec![];
    let mut tasks = vec![];
    let mut seen = HashSet::new();
    for (kind, id) in links {
        if let Some(mut row) = resources.remove(&(kind.clone(), id)) {
            match kind.as_str() {
                "note" => notes.push(row),
                "file" => {
                    if seen.insert(row["id"].clone().to_string()) {
                        row["name"] = row["title"].clone();
                        files.push(row);
                    }
                }
                _ => tasks.push(row),
            }
        }
    }
    Ok(json!({"notes":notes,"files":files,"tasks":tasks}))
}

pub(crate) async fn overview(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let activity = uri.path().starts_with("/bridge/") && uri.path().ends_with("/activity");
    if activity {
        project_collections::paired_tasks(&tx, &uri)?;
    }
    let id = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let info = project_collections::current(&mut tx, id).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(p) FROM project_items p WHERE project_id=$1 ORDER BY created,id LIMIT 1001").bind(id).fetch_all(tx.connection()).await?;
    if rows.len() > 1000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Dieses Projekt überschreitet das Limit von 1000 Einträgen.",
        ));
    }
    let states: HashMap<Uuid, String> =
        sqlx::query_as("SELECT item_id,state FROM lumen_project_run_states($1)")
            .bind(id)
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .collect();
    let automations:HashMap<Uuid,SqlJson<Value>>=sqlx::query_as("SELECT project_item_id,jsonb_build_object('project_item_id',project_item_id,'enabled',enabled,'next_run',next_run,'revision',revision,'user_id',user_id,'project_error',project_error) FROM routines WHERE project_id=$1 AND project_item_id IS NOT NULL").bind(id).fetch_all(tx.connection()).await?.into_iter().collect();
    let mut rows = crate::project_items::public_many(&mut tx, rows).await?;
    for row in &mut rows {
        let item =
            Uuid::parse_str(row["id"].as_str().ok_or_else(invalid)?).map_err(|_| invalid())?;
        if matches!(
            row["kind"].as_str(),
            Some("automation" | "analysis" | "research")
        ) {
            row["automation"] = automations
                .get(&item)
                .cloned()
                .map(crate::drive::public_row)
                .unwrap_or(Value::Null);
        }
        row["state"] = json!(if row["done"] == true {
            "completed"
        } else {
            states.get(&item).map(String::as_str).unwrap_or("open")
        });
    }
    let project=rows.iter().find(|r|r["kind"]=="project").cloned().unwrap_or_else(||json!({"id":id,"project_id":id,"parent_id":null,"kind":"project","title":info["title"],"notes":info["notes"],"goal":"","attachments":[],"depends":[],"done":false,"archived":info["archived"],"revision":0}));
    let items = rows
        .into_iter()
        .filter(|r| r["kind"] != "project")
        .collect::<Vec<_>>();
    let result = if uri.path().starts_with("/bridge/") && !activity {
        let links:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind',kind,'resource_id',resource_id) FROM project_collection_links WHERE project_id=$1 AND kind IN ('file','note','conversation','task','project_task') ORDER BY kind,resource_id").bind(id).fetch_all(tx.connection()).await?;
        json!({"project_id":id,"role":info["role"],"project":project,"items":items,"links":links.into_iter().map(|r|r.0).collect::<Vec<_>>(),"collection_revision":info["revision"]})
    } else {
        let mut result = sources(&mut tx, id).await?;
        result["project_id"] = json!(id);
        result["role"] = info["role"].clone();
        result["project"] = project;
        result["items"] = json!(items);
        if activity {
            for key in ["notes", "files"] {
                if let Some(rows) = result[key].as_array_mut() {
                    for row in rows {
                        row.as_object_mut().ok_or_else(invalid)?.retain(|key, _| {
                            matches!(key.as_str(), "id" | "title" | "name" | "revision")
                        });
                    }
                }
            }
            result["members"] = json!(tx.project_people(id).await?.1);
        }
        result
    };
    tx.commit().await?;
    Ok(Json(result))
}
