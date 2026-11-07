//! Selecting sources exposes metadata and current consent, never their contents.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid, reject_retired_scope},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn sources(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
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
    let mut refs:Vec<(String,Uuid)>=sqlx::query_as("WITH RECURSIVE source_folders AS(SELECT id,data_owner,1 AS depth FROM file_folders WHERE id=ANY($1) AND NOT trashed UNION SELECT c.id,c.data_owner,p.depth+1 FROM file_folders c JOIN source_folders p ON c.parent_id=p.id AND c.data_owner=p.data_owner WHERE NOT c.trashed AND p.depth<32), refs AS(SELECT l.kind,coalesce(f.id,l.resource_id) AS id FROM project_collection_links l LEFT JOIN files a ON $2 AND l.kind='file' AND a.id=l.resource_id AND a.purpose='user' AND NOT a.trashed LEFT JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND f.purpose='user' AND f.current AND NOT f.trashed WHERE l.project_id=$3 AND l.kind IN ('note','file') UNION SELECT 'conversation',t.id FROM project_collection_links l JOIN tasks t ON t.conversation_id=l.resource_id WHERE l.project_id=$3 AND l.kind='conversation' AND t.kind='assistant' AND t.state='completed' AND NOT t.dismissed UNION SELECT 'file',f.id FROM files f JOIN source_folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner WHERE $2 AND f.purpose='user' AND f.current AND NOT f.trashed) SELECT kind,id FROM refs ORDER BY kind,id LIMIT $5 OFFSET $4")
        .bind(folders).bind(files).bind(project).bind(offset).bind(limit+1).fetch_all(tx.connection()).await?;
    let next = (refs.len() > limit as usize).then_some(offset + limit);
    refs.truncate(limit as usize);
    let regular = refs
        .iter()
        .filter(|(kind, _)| kind != "conversation")
        .cloned()
        .collect::<Vec<_>>();
    let mut metadata = crate::project_sources::resolve(tx, &regular).await?;
    if allowed("tasks") {
        let ids = refs
            .iter()
            .filter(|(kind, _)| kind == "conversation")
            .map(|(_, id)| *id)
            .collect::<Vec<_>>();
        if !ids.is_empty() {
            let rows:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT id,jsonb_build_object('title',title,'revision',context_revision) FROM tasks WHERE id=ANY($1) AND kind='assistant' AND state='completed' AND NOT dismissed").bind(ids).fetch_all(tx.connection()).await?;
            metadata.extend(
                rows.into_iter()
                    .map(|(id, row)| (("conversation".into(), id), row.0)),
            );
        }
    }
    let items=refs.into_iter().map(|(kind,id)| {
        let row=metadata.remove(&(kind.clone(),id));
        let reason=match row.as_ref() {
            None=>"Inhalt nicht mehr verfügbar",
            Some(row) if kind=="note" && row["ai_allowed"]!=true=>"Diese Notiz ist für Lumen gesperrt.",
            Some(_)=>"",
        };
        json!({"id":id,"kind":kind,"title":row.as_ref().map(|r|r["title"].clone()),"revision":row.as_ref().map(|r|r["revision"].clone()),"eligible":reason.is_empty(),"reason":reason})
    }).collect::<Vec<_>>();
    Ok(json!({"project":current,"items":items,"next_offset":next}))
}
