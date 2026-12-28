use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections, project_sources,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{Method, StatusCode},
};
use serde::Deserialize;
use serde_json::Value;
use std::collections::{BTreeSet, HashSet};
use uuid::Uuid;

#[derive(Deserialize)]
struct Reference {
    kind: String,
    resource_id: Uuid,
}
#[derive(Deserialize)]
struct Replacement {
    revision: Value,
    links: Vec<Reference>,
}

pub(crate) async fn replace(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 1024 * 1024, None, "projects").await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let body: Replacement = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    if body.links.len() > 5000
        || body.links.iter().any(|r| {
            !matches!(
                r.kind.as_str(),
                "file" | "note" | "conversation" | "task" | "project_task"
            )
        })
    {
        return Err(invalid());
    }
    let desired: BTreeSet<(String, Uuid)> = body
        .links
        .into_iter()
        .map(|r| (r.kind, r.resource_id))
        .collect();
    crate::telemetry::owned_request(async move {
        let _slot=slot;let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        let current=project_collections::writable(&mut tx,id).await?;
        let rows:Vec<(String,Uuid)>=sqlx::query_as("SELECT kind,resource_id FROM project_collection_links WHERE project_id=$1 AND kind IN ('file','note','conversation','task','project_task')").bind(id).fetch_all(tx.connection()).await?;
        let before:BTreeSet<_>=rows.iter().cloned().collect();
        if before==desired {
            tx.commit().await?;
            return Ok(serde_json::json!({"revision":current["revision"],"links":rows.into_iter().map(|(kind,id)|serde_json::json!({"kind":kind,"resource_id":id})).collect::<Vec<_>>()}));
        }
        if current["revision"].as_i64()!=Some(revision) || current["archived"]==true { return Err(ApiError(StatusCode::CONFLICT,"Projekt inzwischen geändert. Bitte erneut abgleichen.")); }
        let added=desired.difference(&before).cloned().collect::<Vec<_>>();
        let removed=before.difference(&desired).cloned().collect::<Vec<_>>();
        for (kind,query) in [
            ("file","SELECT id FROM files WHERE id=ANY($1) AND purpose='user' AND current AND NOT trashed"),
            ("note","SELECT id FROM documents WHERE id=ANY($1) AND kind='note' AND NOT deleted"),
            ("conversation","SELECT DISTINCT conversation_id FROM tasks WHERE conversation_id=ANY($1) AND kind='assistant' AND NOT dismissed"),
            ("task","SELECT id FROM tasks WHERE id=ANY($1) AND (kind!='assistant' OR jsonb_exists(engine_trace,'audio')) AND NOT dismissed"),
            ("project_task","SELECT id FROM project_items WHERE id=ANY($1) AND kind!='project'"),
        ] {
            let ids=added.iter().filter(|(k,_)|k==kind).map(|(_,id)|*id).collect::<Vec<_>>();
            if ids.is_empty() { continue; }
            let area=project_sources::area(kind)?;
            if !tx.session.capabilities.iter().any(|v|v==area) { return Err(ApiError(StatusCode::FORBIDDEN,"Diese Gerätefähigkeit ist nicht freigegeben.")); }
            let found:HashSet<Uuid>=sqlx::query_scalar(query).bind(&ids).fetch_all(tx.connection()).await?.into_iter().collect();
            if ids.iter().any(|id|!found.contains(id)) { return Err(ApiError(StatusCode::NOT_FOUND,"Projektquelle nicht verfügbar oder nicht mehr freigegeben.")); }
        }
        if !removed.is_empty() {
            sqlx::query("DELETE FROM project_collection_links l USING unnest($2::text[],$3::uuid[]) p(kind,id) WHERE l.project_id=$1 AND l.kind=p.kind AND l.resource_id=p.id")
                .bind(id).bind(removed.iter().map(|(k,_)|k.clone()).collect::<Vec<_>>()).bind(removed.iter().map(|(_,id)|*id).collect::<Vec<_>>()).execute(tx.connection()).await?;
        }
        if !added.is_empty() {
            sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) SELECT $1,p.kind,p.id FROM unnest($2::text[],$3::uuid[]) p(kind,id) ON CONFLICT DO NOTHING")
                .bind(id).bind(added.iter().map(|(k,_)|k.clone()).collect::<Vec<_>>()).bind(added.iter().map(|(_,id)|*id).collect::<Vec<_>>()).execute(tx.connection()).await?;
        }
        let revision:i32=sqlx::query_scalar("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1 RETURNING revision").bind(id).fetch_one(tx.connection()).await?;
        tx.commit().await?;
        Ok(serde_json::json!({"revision":revision,"links":desired.into_iter().map(|(kind,id)|serde_json::json!({"kind":kind,"resource_id":id})).collect::<Vec<_>>()}))
    }).await.map(Json)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    revision: Value,
    kind: String,
    resource_id: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct WebLink {
    id: Uuid,
    revision: Value,
    title: String,
    url: String,
}

pub(crate) async fn web_link(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        64 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut body: WebLink = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    if body.title.chars().count() > 200
        || body.title.contains('\0')
        || body.url.chars().count() > 4096
        || body.url.chars().any(|c| c <= ' ' || c == '\u{7f}')
    {
        return Err(invalid());
    }
    body.title = body
        .title
        .trim_matches(lumen_memory::unicode::whitespace)
        .to_owned();
    if body.title.is_empty() {
        return Err(invalid());
    }
    let url = reqwest::Url::parse(&body.url).map_err(|_| invalid())?;
    let (_, rest) = body.url.split_once("://").ok_or_else(invalid)?;
    let authority = rest.split(['/', '?', '#']).next().ok_or_else(invalid)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || authority.is_empty()
        || authority.contains('@')
    {
        return Err(invalid());
    }
    body.url = format!(
        "{}:{}",
        url.scheme(),
        body.url.split_once(':').ok_or_else(invalid)?.1
    );
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let result = save_web_link(&mut tx, id, body.id, revision, &body.title, &body.url).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) async fn save_web_link(
    tx: &mut RequestTransaction,
    id: Uuid,
    link: Uuid,
    revision: i64,
    title: &str,
    url: &str,
) -> Result<Value, ApiError> {
    let current = project_collections::writable(tx, id).await?;
    let saved: Option<(Uuid, String, String)> =
        sqlx::query_as("SELECT owner_id,title,url FROM project_web_links WHERE id=$1")
            .bind(link)
            .fetch_optional(tx.connection())
            .await?;
    if let Some((owner, saved_title, saved_url)) = saved {
        let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='url' AND resource_id=$2)").bind(id).bind(link).fetch_one(tx.connection()).await?;
        if owner != tx.session.id || saved_title != title || saved_url != url || !linked {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Linkkennung bereits verwendet.",
            ));
        }
        return Ok(current);
    }
    if current["revision"].as_i64() != Some(revision) || current["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Projekt inzwischen geändert. Bitte neu laden.",
        ));
    }
    let inserted:Option<Uuid>=sqlx::query_scalar("INSERT INTO project_web_links(id,data_owner,owner_id,title,url) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING id")
            .bind(link).bind(crate::file_upload::Owner(tx.session.id,None).sql()).bind(tx.session.id).bind(title).bind(url).fetch_optional(tx.connection()).await?;
    if inserted.is_none() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Linkkennung nicht verfügbar.",
        ));
    }
    sqlx::query(
        "INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,'url',$2)",
    )
    .bind(id)
    .bind(link)
    .execute(tx.connection())
    .await?;
    sqlx::query("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    project_collections::changed(tx, id, id).await?;
    let result = project_collections::current(tx, id).await?;
    Ok(result)
}

/// The project's web links the public reader can open: HTTPS, default port, no credentials.
/// `chosen` narrows them to an explicit selection.
pub(crate) async fn readable(
    tx: &mut RequestTransaction,
    project: Uuid,
    chosen: Option<&[Uuid]>,
) -> Result<Vec<Value>, ApiError> {
    // a conversation gets at most 50 links; page them once projects outgrow that.
    let rows: Vec<(Uuid, String, String)> = sqlx::query_as("SELECT w.id,w.title,w.url FROM project_collection_links l JOIN project_web_links w ON w.id=l.resource_id WHERE l.project_id=$1 AND l.kind='url' AND ($2::uuid[] IS NULL OR w.id=ANY($2)) ORDER BY l.created,w.id LIMIT 50")
        .bind(project)
        .bind(chosen)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows
        .into_iter()
        .filter(|(_, _, url)| crate::mail_html::image_url(url).is_some())
        .map(|(id, title, url)| serde_json::json!({"id":id,"title":title,"url":url}))
        .collect())
}

/// Outside a research task a project conversation reads only its own, still linked web links:
/// a source cannot make the reader carry project content to another address.
pub(crate) async fn permit_read(call: &mut crate::access::ToolCall) -> Result<(), ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(());
    };
    let context: Option<(Uuid, sqlx::types::Json<Value>)> =
        sqlx::query_as("SELECT project_id,metadata FROM project_chat_contexts WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?;
    let Some((project, metadata)) = context else {
        return Ok(());
    };
    if metadata.0["purpose"] == "research" {
        return Ok(());
    }
    let url = call.arguments["url"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    let listed = metadata.0["web_links"]
        .as_array()
        .is_some_and(|links| links.iter().any(|link| link["url"] == url.as_str()));
    let linked: bool = listed
        && sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links l JOIN project_web_links w ON w.id=l.resource_id WHERE l.project_id=$1 AND l.kind='url' AND w.url=$2)")
            .bind(project)
            .bind(&url)
            .fetch_one(call.request.connection())
            .await?;
    if linked {
        Ok(())
    } else {
        Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Adresse gehört nicht zu den Weblinks dieses Projekts. Verwende genau eine url aus project.web_links.",
        ))
    }
}

/// Outside a research task a project conversation searches the web for nothing: a query could
/// carry project content to the search provider.
pub(crate) async fn permit_search(call: &mut crate::access::ToolCall) -> Result<(), ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(());
    };
    let context: Option<sqlx::types::Json<Value>> =
        sqlx::query_scalar("SELECT metadata FROM project_chat_contexts WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?;
    match context {
        Some(metadata) if metadata.0["purpose"] != "research" => Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt sucht nur in einem Rechercheauftrag im Web. Lies stattdessen einen der Weblinks aus project.web_links.",
        )),
        _ => Ok(()),
    }
}

pub(crate) async fn anchored(
    tx: &mut RequestTransaction,
    project: Uuid,
    file: Uuid,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE l.project_id=$1 AND l.kind='file' AND f.id=$2 AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND NOT f.trashed AND f.current)").bind(project).bind(file).fetch_one(tx.connection()).await?)
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Profile);
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16 * 1024, scope, "projects").await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let body: Link = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    project_sources::area(&body.kind)?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        if matches!(&tx.session.device, crate::access::Device::Desktop { app, .. } if app == "photos") {
            if body.kind != "file" { return Err(crate::access::Error::Scope.into()); }
            crate::file_read::authorize(&mut tx, body.resource_id, false).await?;
        }
        let row = apply(
            &mut tx,
            id,
            &body.kind,
            body.resource_id,
            revision,
            method == Method::DELETE,
        )
        .await?;
        tx.commit().await?;
        Ok(crate::file_read::public(row))
    })
    .await
    .map(Json)
}

pub(crate) async fn apply(
    tx: &mut RequestTransaction,
    id: Uuid,
    kind: &str,
    resource: Uuid,
    revision: i64,
    remove: bool,
) -> Result<Value, ApiError> {
    if revision < 1 {
        return Err(invalid());
    }
    project_sources::area(kind)?;
    let mut row = project_collections::editing(tx, id, revision).await?;
    if row["archived"] == true {
        return Err(ApiError(StatusCode::CONFLICT, "Projekt ist archiviert."));
    }
    if remove {
        sqlx::query("DELETE FROM project_collection_links WHERE project_id=$1 AND kind=$2 AND resource_id=$3")
                .bind(id).bind(kind).bind(resource).execute(tx.connection()).await?;
    } else {
        project_sources::require(tx, kind, resource).await?;
        project_sources::resolve(tx, &[(kind.to_owned(), resource)])
            .await?
            .remove(&(kind.to_owned(), resource))
            .filter(|v| kind != "file" || v["id"].as_str() == Some(&resource.to_string()))
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Inhalt nicht verfügbar oder nicht freigegeben.",
            ))?;
        let duplicate = kind == "file" && anchored(tx, id, resource).await?;
        // The referenced resource is checked independently; membership never moves it.
        if !duplicate {
            sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING")
                    .bind(id).bind(kind).bind(resource).execute(tx.connection()).await?;
        }
    }
    let (version,updated): (i32,sqlx::types::Json<Value>)=sqlx::query_as("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1 RETURNING revision,to_jsonb(updated)")
            .bind(id).fetch_one(tx.connection()).await?;
    row["revision"] = version.into();
    row["updated"] = updated.0;
    Ok(crate::file_read::public(row))
}

/// What `lumen_project_link` and the step `project_link` add or take away. A mail is filed as a web link to it in
/// the Inbox: its subject and address, never its text, and the same mail in the same project is the same link.
pub(crate) async fn link(
    tx: &mut RequestTransaction,
    id: Uuid,
    kind: &str,
    resource: Uuid,
    revision: i64,
    remove: bool,
    origin: &str,
) -> Result<Value, ApiError> {
    if kind != "mail" {
        return apply(tx, id, kind, resource, revision, remove).await;
    }
    let link = Uuid::new_v5(&resource, id.as_bytes());
    if remove {
        return apply(tx, id, "url", link, revision, true).await;
    }
    let row = crate::inbox_messages::reference(tx, resource, false).await?;
    let subject: String = row["metadata"]["subject"]
        .as_str()
        .unwrap_or("")
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    let title = match subject.trim() {
        "" => "Mail aus Lumen Inbox",
        subject => subject,
    }
    .chars()
    .take(200)
    .collect::<String>();
    let url = format!(
        "{}/?app=inbox&mail={resource}",
        crate::access::Database::main_on(tx.connection(), origin).await?
    );
    save_web_link(tx, id, link, revision, &title, &url).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FolderFile {
    revision: Value,
    folder_id: Uuid,
    file_id: Uuid,
}

/// POST leaves one file (all its versions) of a linked folder out of the project, DELETE takes it back.
/// The folder link and the file stay as they are.
pub(crate) async fn folder_exclusion(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16 * 1024, Some(Scope::Profile), "projects").await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let body: FolderFile = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let mut row = project_collections::editing(&mut tx, id, revision).await?;
        if row["archived"] == true {
            return Err(ApiError(StatusCode::CONFLICT, "Projekt ist archiviert."));
        }
        if method == Method::DELETE {
            sqlx::query("DELETE FROM project_folder_exclusions WHERE project_id=$1 AND folder_id=$2 AND family=(SELECT family FROM files WHERE id=$3)")
                .bind(id).bind(body.folder_id).bind(body.file_id).execute(tx.connection()).await?;
        } else {
            let inside:bool=sqlx::query_scalar("WITH RECURSIVE up AS(SELECT d.id,d.parent_id,1 AS depth FROM files f JOIN file_folders d ON d.id=f.folder_id AND d.data_owner=f.data_owner WHERE f.id=$2 AND f.purpose='user' UNION SELECT p.id,p.parent_id,u.depth+1 FROM file_folders p JOIN up u ON p.id=u.parent_id WHERE u.depth<32) SELECT EXISTS(SELECT 1 FROM up WHERE id=$1) AND EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$3 AND kind='folder' AND resource_id=$1)")
                .bind(body.folder_id).bind(body.file_id).bind(id).fetch_one(tx.connection()).await?;
            if !inside {
                return Err(ApiError(StatusCode::NOT_FOUND, "Die Datei liegt nicht in einem Ordner dieses Projekts."));
            }
            sqlx::query("INSERT INTO project_folder_exclusions(project_id,folder_id,family) SELECT $1,$2,family FROM files WHERE id=$3 ON CONFLICT DO NOTHING")
                .bind(id).bind(body.folder_id).bind(body.file_id).execute(tx.connection()).await?;
        }
        let (version,updated): (i32,sqlx::types::Json<Value>)=sqlx::query_as("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1 RETURNING revision,to_jsonb(updated)")
            .bind(id).fetch_one(tx.connection()).await?;
        row["revision"] = version.into();
        row["updated"] = updated.0;
        tx.commit().await?;
        Ok(crate::file_read::public(row))
    })
    .await
    .map(Json)
}
