//! Project source selection retains independent project and source permissions.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

pub(crate) async fn guard(
    tx: &mut RequestTransaction,
    project: Uuid,
    area: &str,
) -> Result<(), ApiError> {
    let row = crate::project_collections::current(tx, project).await?;
    if row["archived"] == true || !matches!(row["role"].as_str(), Some("manager" | "editor")) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Beobachtung benötigt ein bearbeitbares Projekt.",
        ));
    }
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|v| !v.iter().any(|a| a == area))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Quelle ist für das Gerät nicht freigegeben.",
        ));
    }
    Ok(())
}

#[derive(Deserialize)]
pub(crate) struct Options {
    kind: String,
    account_id: Option<Uuid>,
    #[serde(default)]
    offset: i64,
}
pub(crate) async fn options(
    State(db): State<Database>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Query(query): Query<Options>,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    if !(0..=500).contains(&query.offset)
        || !["accounts", "folders", "calendars", "tasks", "services"].contains(&query.kind.as_str())
    {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("projects"))
        .await?;
    guard(
        &mut tx,
        project,
        if query.kind == "services" {
            "services"
        } else {
            "inbox"
        },
    )
    .await?;
    let result = match query.kind.as_str() {
        "accounts" => json!(crate::inbox_metadata::account_values(&mut tx).await?),
        "calendars" => json!(crate::calendar_read::calendars(&mut tx, false).await?),
        "tasks" => {
            let mut page = crate::inbox_metadata::TasksQuery::default();
            page.offset = query.offset;
            crate::inbox_metadata::task_values(&mut tx, page).await?
        }
        "services" => json!(
            crate::mcp_connections::values(&db, &mut tx)
                .await?
                .into_iter()
                .filter(|v| v["project_ids"]
                    .as_array()
                    .is_some_and(|ids| ids.contains(&json!(project))))
                .collect::<Vec<_>>()
        ),
        "folders" => {
            let id = query.account_id.ok_or_else(invalid)?;
            tx.commit().await?;
            let (tx, _, value) = crate::mail_folders::request_as(
                &db,
                crate::mail_folders::Principal::Project(&headers, project),
                id,
                crate::mail_folders::Read::Folders,
            )
            .await?;
            tx.commit().await?;
            return Ok(Json(value));
        }
        _ => return Err(invalid()),
    };
    tx.commit().await?;
    Ok(Json(result))
}
