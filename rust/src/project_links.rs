use crate::{
    access::{Database, Scope},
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
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    revision: Value,
    kind: String,
    resource_id: Uuid,
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16 * 1024, scope, "projects").await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let body: Link = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    project_sources::area(&body.kind)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        let mut row=project_collections::editing(&mut tx,id,revision).await?;
        if row["archived"]==true { return Err(ApiError(StatusCode::CONFLICT,"Projekt ist archiviert.")); }
        if method==Method::DELETE {
            sqlx::query("DELETE FROM project_collection_links WHERE project_id=$1 AND kind=$2 AND resource_id=$3")
                .bind(id).bind(&body.kind).bind(body.resource_id).execute(tx.connection()).await?;
        } else {
            project_sources::require(&mut tx,&body.kind,body.resource_id).await?;
            project_sources::resolve(&mut tx,&[(body.kind.clone(),body.resource_id)]).await?.remove(&(body.kind.clone(),body.resource_id))
                .filter(|v|body.kind!="file" || v["id"].as_str()==Some(&body.resource_id.to_string()))
                .ok_or(ApiError(StatusCode::NOT_FOUND,"Inhalt nicht verfügbar oder nicht freigegeben."))?;
            let duplicate=if body.kind=="file" {
                sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE l.project_id=$1 AND l.kind='file' AND f.id=$2 AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND NOT f.trashed AND f.current)")
                    .bind(id).bind(body.resource_id).fetch_one(tx.connection()).await?
            } else { false };
            // The referenced resource is checked independently; membership never moves it.
            if !duplicate {
                sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING")
                    .bind(id).bind(&body.kind).bind(body.resource_id).execute(tx.connection()).await?;
            }
        }
        let (version,updated): (i32,sqlx::types::Json<Value>)=sqlx::query_as("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1 RETURNING revision,to_jsonb(updated)")
            .bind(id).fetch_one(tx.connection()).await?;
        row["revision"]=version.into();
        row["updated"]=updated.0;
        tx.commit().await?;
        Ok(crate::file_read::public(row))
    }).await.map(Json)
}
