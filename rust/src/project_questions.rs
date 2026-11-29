//! Selecting sources exposes metadata and current consent, never their contents.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

pub(crate) async fn sources(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let offset = project_collections::offset(params.get("offset"))?;
    let result = page(&mut tx, project, offset, 50).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn page(
    tx: &mut RequestTransaction,
    project: Uuid,
    offset: i64,
    limit: i64,
) -> Result<Value, ApiError> {
    let current = project_collections::current(tx, project).await?;
    let folders:Vec<Uuid>=sqlx::query_scalar("SELECT resource_id FROM project_collection_links WHERE project_id=$1 AND kind='folder' LIMIT 5001").bind(project).fetch_all(tx.connection()).await?;
    if folders.len() > 5000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 5.000 Ordnerzuordnungen pro Projekt.",
        ));
    }
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
    let files = allowed("drive")
        || matches!(tx.session.device, crate::access::Device::Mobile(_)) && allowed("photos");
    // Each source names the assignment it comes from: a direct link wins over a folder, so removing a row
    // detaches exactly that assignment. A folder file the project excluded stays out in all its versions.
    let mut refs:Vec<(String,Uuid,String,Uuid)>=sqlx::query_as("WITH RECURSIVE source_folders AS(SELECT id,data_owner,id AS root,1 AS depth FROM file_folders WHERE id=ANY($1) AND NOT trashed UNION SELECT c.id,c.data_owner,p.root,p.depth+1 FROM file_folders c JOIN source_folders p ON c.parent_id=p.id AND c.data_owner=p.data_owner WHERE NOT c.trashed AND p.depth<32), refs AS(SELECT l.kind,coalesce(f.id,l.resource_id) AS id,l.kind AS via,l.resource_id AS via_id,0 AS rank FROM project_collection_links l LEFT JOIN files a ON $2 AND l.kind='file' AND a.id=l.resource_id AND a.purpose='user' AND NOT a.trashed LEFT JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND f.purpose='user' AND f.current AND NOT f.trashed WHERE l.project_id=$3 AND l.kind IN ('note','file') UNION ALL SELECT 'conversation',t.id,'conversation',l.resource_id,0 FROM project_collection_links l JOIN tasks t ON t.conversation_id=l.resource_id WHERE l.project_id=$3 AND l.kind='conversation' AND t.kind='assistant' AND t.state='completed' AND NOT t.dismissed UNION ALL SELECT 'file',f.id,'folder',d.root,1 FROM files f JOIN source_folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner WHERE $2 AND f.purpose='user' AND f.current AND NOT f.trashed AND NOT EXISTS(SELECT 1 FROM project_folder_exclusions x WHERE x.project_id=$3 AND x.folder_id=d.root AND x.family=f.family)), chosen AS(SELECT DISTINCT ON (kind,id) kind,id,via,via_id FROM refs ORDER BY kind,id,rank,via_id) SELECT kind,id,via,via_id FROM chosen ORDER BY kind,id LIMIT $5 OFFSET $4")
        .bind(folders).bind(files).bind(project).bind(offset).bind(limit+1).fetch_all(tx.connection()).await?;
    let next = (refs.len() > limit as usize).then_some(offset + limit);
    refs.truncate(limit as usize);
    let regular = refs
        .iter()
        .filter(|(kind, ..)| kind != "conversation")
        .map(|(kind, id, ..)| (kind.clone(), *id))
        .collect::<Vec<_>>();
    let mut metadata = crate::project_sources::resolve(tx, &regular).await?;
    if allowed("tasks") {
        let ids = refs
            .iter()
            .filter(|(kind, ..)| kind == "conversation")
            .map(|(_, id, ..)| *id)
            .collect::<Vec<_>>();
        if !ids.is_empty() {
            let rows:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT id,jsonb_build_object('title',title,'revision',context_revision) FROM tasks WHERE id=ANY($1) AND kind='assistant' AND state='completed' AND NOT dismissed").bind(ids).fetch_all(tx.connection()).await?;
            metadata.extend(
                rows.into_iter()
                    .map(|(id, row)| (("conversation".into(), id), row.0)),
            );
        }
    }
    let items=refs.into_iter().map(|(kind,id,via,via_id)| {
        let row=metadata.remove(&(kind.clone(),id));
        let reason=match row.as_ref() {
            None=>"Inhalt nicht mehr verfügbar",
            Some(row) if kind=="note" && row["ai_allowed"]!=true=>"Diese Notiz ist für Lumen gesperrt.",
            Some(_)=>"",
        };
        json!({"id":id,"kind":kind,"title":row.as_ref().map(|r|r["title"].clone()),"revision":row.as_ref().map(|r|r["revision"].clone()),"eligible":reason.is_empty(),"reason":reason,"link":{"kind":via,"resource_id":via_id}})
    }).collect::<Vec<_>>();
    Ok(json!({"project":current,"items":items,"next_offset":next}))
}

/// A source as a conversation keeps it: the model reads sources, not the assignment they came from.
pub(crate) fn kept(source: &Value) -> Value {
    let mut source = source.clone();
    if let Some(fields) = source.as_object_mut() {
        fields.remove("link");
    }
    source
}

/// A source (or web link) left out of "all" sources.
#[derive(serde::Deserialize, serde::Serialize, PartialEq, Eq, Hash)]
#[serde(deny_unknown_fields)]
pub(crate) struct Excluded {
    kind: String,
    id: Uuid,
}
impl Excluded {
    pub(crate) fn valid(&self) -> bool {
        matches!(self.kind.as_str(), "note" | "file" | "conversation" | "url")
    }
}

/// The left-out sources as (kind, id). With `versions`, a left-out file also covers its other versions,
/// so a follow-up keeps it out after a new upload.
pub(crate) async fn excluded(
    tx: &mut RequestTransaction,
    list: &[Excluded],
    versions: bool,
) -> Result<HashSet<(String, String)>, ApiError> {
    let mut out: HashSet<(String, String)> = list
        .iter()
        .map(|e| (e.kind.clone(), e.id.to_string()))
        .collect();
    let files = list
        .iter()
        .filter(|e| e.kind == "file")
        .map(|e| e.id)
        .collect::<Vec<_>>();
    if versions && !files.is_empty() {
        let ids: Vec<Uuid> = sqlx::query_scalar("SELECT f.id FROM files x JOIN files f ON f.family=x.family AND f.data_owner=x.data_owner WHERE x.id=ANY($1)")
            .bind(files)
            .fetch_all(tx.connection())
            .await?;
        out.extend(
            ids.into_iter()
                .map(|id| ("file".to_owned(), id.to_string())),
        );
    }
    Ok(out)
}

pub(crate) fn left_out(excluded: &HashSet<(String, String)>, source: &Value) -> bool {
    match (source["kind"].as_str(), source["id"].as_str()) {
        (Some(kind), Some(id)) => excluded.contains(&(kind.to_owned(), id.to_owned())),
        _ => false,
    }
}
