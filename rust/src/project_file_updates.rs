//! File offers are metadata-only and acknowledgements belong to one actor and conversation.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

#[derive(Deserialize)]
struct Reference {
    id: Uuid,
    revision: Value,
}
#[derive(Deserialize)]
struct Choice {
    action: String,
    files: Vec<Reference>,
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path((project, turn)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let project = project.parse().map_err(|_| invalid())?;
    let turn = turn.parse().map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let result = offers(&mut tx, db.origin(), project, turn, None, false).await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn choose(
    State(db): State<Database>,
    Path((project, turn)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        1024 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Choice = serde_json::from_value(value).map_err(|_| invalid())?;
    if !matches!(body.action.as_str(), "later" | "skip")
        || body.files.is_empty()
        || body.files.len() > 5000
    {
        return Err(invalid());
    }
    for source in &body.files {
        if project_collections::revision(&source.revision)? > i64::from(i32::MAX) {
            return Err(invalid());
        }
    }
    let project = project.parse().map_err(|_| invalid())?;
    let turn = turn.parse().map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let result = offers(&mut tx, db.origin(), project, turn, Some(body), false).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) async fn authorize(
    tx: &mut RequestTransaction,
    origin: &str,
    project: Uuid,
    turn: Uuid,
    mutating: bool,
) -> Result<(Value, Option<Vec<String>>), ApiError> {
    let task:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t JOIN project_chat_contexts p ON p.task_id=t.id WHERE t.id=$1 AND p.project_id=$2 AND t.actor_id=lumen_uid()").bind(turn).bind(project).fetch_optional(tx.connection()).await?;
    let task = task
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektgespräch nicht gefunden.",
        ))?
        .0;
    let _collection = if mutating {
        project_collections::editable_or_current(tx, project).await?
    } else {
        project_collections::current(tx, project).await?
    };
    sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
        .bind(turn)
        .bind(origin)
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|a| a == area));
    match tx.session.device {
        Device::Desktop { id, .. } => {
            sqlx::query("SELECT lumen_lock_project_chat_device($1,NULL)")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        Device::Mobile(_) if !allowed("tasks") => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        _ => {}
    }
    for source in task["attachments"].as_array().ok_or_else(invalid)? {
        let area = match source["kind"].as_str().ok_or_else(invalid)? {
            "note" => "notes".to_owned(),
            "conversation" => "tasks".to_owned(),
            "file" if matches!(tx.session.device, Device::Mobile(_)) => {
                let id = source["id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                sqlx::query_scalar::<_,String>("SELECT CASE WHEN purpose!='user' THEN 'artifacts' WHEN lumen_photo_contains(data_owner,folder_id) THEN 'photos' ELSE 'drive' END FROM files WHERE id=$1 AND NOT trashed").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::FORBIDDEN,"Eine Kontextdatei ist nicht mehr freigegeben."))?
            }
            "file" => "drive".to_owned(),
            _ => return Err(invalid()),
        };
        if !allowed(&area) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
    }
    Ok((task, grants))
}

async fn offers(
    tx: &mut RequestTransaction,
    origin: &str,
    project: Uuid,
    turn: Uuid,
    decision: Option<Choice>,
    settled: bool,
) -> Result<Value, ApiError> {
    let (task, grants) = authorize(tx, origin, project, turn, decision.is_some()).await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|a| a == area));
    let actor = tx.session.id;
    let conversation = task["conversation_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    if decision.is_some() {
        let state:Option<String>=sqlx::query_scalar("SELECT state FROM tasks WHERE id=$1 AND actor_id=$2 AND lumen_data_role(data_owner) IN ('manager','editor') FOR UPDATE").bind(turn).bind(actor).fetch_optional(tx.connection()).await?;
        if !state.is_some_and(|s| {
            matches!(
                s.as_str(),
                "completed" | "cancelled" | "failed" | "interrupted"
            )
        }) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte den laufenden Gesprächsbeitrag abwarten.",
            ));
        }
        let child: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE parent_id=$1)")
                .bind(turn)
                .fetch_one(tx.connection())
                .await?;
        if child {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte den letzten Gesprächsbeitrag öffnen.",
            ));
        }
    }
    let root:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('sources',p.sources,'selected',p.selected,'initial_files',p.initial_files,'excluded',p.metadata->'excluded','created',t.created) FROM project_chat_contexts p JOIN tasks t ON t.id=p.task_id WHERE t.id=$1 AND t.actor_id=$2 AND p.project_id=$3").bind(conversation).bind(actor).bind(project).fetch_optional(tx.connection()).await?;
    let Some(root) = root else {
        return Ok(json!({"files":[]}));
    };
    let baseline: HashMap<String, i64> = if let Some(values) = root.0["initial_files"].as_object() {
        values
            .iter()
            .filter_map(|(id, v)| Some((id.clone(), v.as_i64()?)))
            .collect()
    } else {
        root.0["sources"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .filter(|v| v["kind"] == "file" && v["eligible"] == true)
            .filter_map(|v| Some((v["id"].as_str()?.to_owned(), v["revision"].as_i64()?)))
            .collect()
    };
    let historical = root.0["selected"] == true && root.0["initial_files"].is_null();
    // A file the person left out of this conversation is not offered as new, in no version.
    let left: Vec<crate::project_questions::Excluded> =
        serde_json::from_value(root.0["excluded"].clone()).unwrap_or_default();
    let left = crate::project_questions::excluded(tx, &left, true).await?;
    let personal =
        task["data_owner"]["user_id"] == json!(actor) && task["data_owner"]["project_id"].is_null();
    let owner = crate::file_upload::Owner(
        task["data_owner"]["user_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        task["data_owner"]["project_id"]
            .as_str()
            .map(str::parse)
            .transpose()
            .map_err(|_| invalid())?,
    );
    let mobile = matches!(tx.session.device, Device::Mobile(_));
    let drive = allowed("drive");
    let photos = if mobile { allowed("photos") } else { drive };
    let folders:i64=sqlx::query_scalar("SELECT count(*) FROM (SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='folder' LIMIT 5001) bounded").bind(project).fetch_one(tx.connection()).await?;
    if folders > 5000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 5.000 Ordnerzuordnungen pro Projekt.",
        ));
    }
    let rows: Vec<SqlJson<Value>> = if drive || photos {
        sqlx::query_scalar("WITH RECURSIVE source_folders AS(SELECT f.id,f.data_owner,f.id AS root,1 AS depth,l.created>$2::text::timestamptz AS later FROM project_collection_links l JOIN file_folders f ON l.kind='folder' AND l.resource_id=f.id WHERE l.project_id=$1 AND NOT f.trashed UNION SELECT c.id,c.data_owner,p.root,p.depth+1,p.later FROM file_folders c JOIN source_folders p ON c.parent_id=p.id AND c.data_owner=p.data_owner WHERE NOT c.trashed AND p.depth<32), members AS(SELECT f.id,l.created AS joined,false AS later FROM project_collection_links l JOIN files a ON a.id=l.resource_id JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE l.project_id=$1 AND l.kind='file' AND a.purpose='user' AND NOT a.trashed UNION ALL SELECT f.id,NULL,d.later FROM files f JOIN source_folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner WHERE NOT EXISTS(SELECT 1 FROM project_folder_exclusions x WHERE x.project_id=$1 AND x.folder_id=d.root AND x.family=f.family)) SELECT jsonb_build_object('id',f.id,'title',f.name,'revision',f.version,'created',f.created,'joined',max(m.joined),'later',bool_or(m.later),'choice',c.choice) FROM members m JOIN files f ON f.id=m.id LEFT JOIN project_chat_file_choices c ON c.conversation_id=$3 AND c.actor_id=$4 AND c.file_id=f.id AND c.revision=f.version WHERE f.current AND NOT f.trashed AND f.purpose='user' AND ($5 OR NOT EXISTS(SELECT 1 FROM lumen_data_members($6::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(f.data_owner) permitted WHERE permitted.user_id=recipient.user_id))) AND CASE WHEN lumen_photo_contains(f.data_owner,f.folder_id) THEN $7 ELSE $8 END GROUP BY f.id,c.choice ORDER BY f.name,f.id LIMIT 5001")
            .bind(project).bind(root.0["created"].as_str().ok_or_else(invalid)?).bind(conversation).bind(actor).bind(personal).bind(owner.sql()).bind(photos).bind(drive).fetch_all(tx.connection()).await?
    } else {
        vec![]
    };
    if rows.len() > 5000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 5.000 Projektdateien pro Gespräch.",
        ));
    }
    let read:HashSet<(String,String)>=sqlx::query_as::<_,(String,String)>("SELECT DISTINCT c.arguments->>'id',c.arguments->>'revision' FROM tasks t JOIN assistant_tool_calls c ON c.task_id=t.id WHERE t.conversation_id=$1 AND t.actor_id=$2 AND c.state='completed' AND (c.name='lumen_project_source_describe' OR (c.name='lumen_project_source_read' AND c.arguments->>'kind'='file' AND c.result->>'content_status' IS DISTINCT FROM 'metadata_only' AND (coalesce(c.result->>'text','')<>'' OR c.result ? '_image'))) AND c.arguments->>'id' IS NOT NULL AND c.arguments->>'revision' IS NOT NULL").bind(conversation).bind(actor).fetch_all(tx.connection()).await?.into_iter().collect();
    let started = root.0["created"]
        .as_str()
        .ok_or_else(invalid)?
        .parse::<jiff::Timestamp>()
        .map_err(|_| invalid())?;
    let mut files = vec![];
    for row in rows {
        let row = row.0;
        let id = row["id"].as_str().ok_or_else(invalid)?;
        let revision = row["revision"].as_i64().ok_or_else(invalid)?;
        if left.contains(&("file".to_owned(), id.to_owned())) {
            continue;
        }
        if baseline.get(id) == Some(&revision)
            || (!settled
                && (read.contains(&(id.to_owned(), revision.to_string()))
                    || matches!(row["choice"].as_str(), Some("skip" | "include"))))
        {
            continue;
        }
        if historical && row["later"] != true {
            let created = row["created"]
                .as_str()
                .ok_or_else(invalid)?
                .parse::<jiff::Timestamp>()
                .map_err(|_| invalid())?;
            let joined = row["joined"]
                .as_str()
                .map(str::parse::<jiff::Timestamp>)
                .transpose()
                .map_err(|_| invalid())?
                .unwrap_or(created);
            if created.max(joined) <= started {
                continue;
            }
        }
        let mut file = json!({"id":id,"revision":revision,"title":row["title"],"deferred":row["choice"]=="later"});
        if settled {
            file["choice"] = row["choice"].clone();
            file["read"] = json!(read.contains(&(id.to_owned(), revision.to_string())));
        }
        files.push(file);
    }
    if let Some(decision) = decision {
        let wanted: HashSet<(Uuid, i64)> = decision
            .files
            .iter()
            .map(|r| Ok((r.id, project_collections::revision(&r.revision)?)))
            .collect::<Result<_, ApiError>>()?;
        let selected = files
            .iter()
            .filter(|v| {
                v["id"]
                    .as_str()
                    .and_then(|s| s.parse().ok())
                    .zip(v["revision"].as_i64())
                    .is_some_and(|r| wanted.contains(&r))
            })
            .collect::<Vec<_>>();
        if selected.len() != wanted.len() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die angebotenen Dateien haben sich geändert. Bitte erneut prüfen.",
            ));
        }
        let ids = selected
            .iter()
            .map(|v| v["id"].as_str().unwrap().parse::<Uuid>().unwrap())
            .collect::<Vec<_>>();
        let revisions = selected
            .iter()
            .map(|v| v["revision"].as_i64().unwrap() as i32)
            .collect::<Vec<_>>();
        sqlx::query("INSERT INTO project_chat_file_choices(conversation_id,actor_id,file_id,revision,choice) SELECT $1,$2,chosen.id,chosen.revision,$3 FROM unnest($4::uuid[],$5::integer[]) chosen(id,revision) ON CONFLICT(conversation_id,actor_id,file_id,revision) DO UPDATE SET choice=excluded.choice").bind(conversation).bind(actor).bind(&decision.action).bind(&ids).bind(revisions).execute(tx.connection()).await?;
        if decision.action == "skip" {
            files.retain(|v| !ids.iter().any(|id| v["id"] == json!(id)));
        } else {
            for file in &mut files {
                if ids.iter().any(|id| file["id"] == json!(id)) {
                    file["deferred"] = json!(true);
                }
            }
        }
    }
    Ok(json!({"files":files}))
}

pub(crate) async fn versions(
    tx: &mut RequestTransaction,
    origin: &str,
    project: Uuid,
    turn: Uuid,
) -> Result<Vec<Value>, ApiError> {
    let value = offers(tx, origin, project, turn, None, true).await?;
    Ok(value["files"].as_array().ok_or_else(invalid)?.clone())
}
