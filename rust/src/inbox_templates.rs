//! One editable template catalog for Inbox, Code and native tool discovery.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::sync::OnceLock;
use uuid::Uuid;

fn data() -> &'static Value {
    static DATA: OnceLock<Value> = OnceLock::new();
    DATA.get_or_init(|| {
        serde_json::from_str(include_str!("../../server/inbox_templates.json"))
            .expect("checked Inbox template catalog")
    })
}
#[derive(Deserialize)]
#[serde(default)]
pub(crate) struct Selection {
    pub identity: String,
    pub mode: String,
    pub area: String,
}
impl Default for Selection {
    fn default() -> Self {
        Self {
            identity: String::new(),
            mode: "suggest".into(),
            area: "rules".into(),
        }
    }
}

async fn selected(tx: &mut RequestTransaction, selection: &Selection) -> Result<Value, ApiError> {
    if !matches!(selection.mode.as_str(), "suggest" | "tasks")
        || !matches!(selection.area.as_str(), "rules" | "tasks")
    {
        return Err(invalid());
    }
    let catalog = &data()[&selection.area];
    if selection.identity.is_empty() {
        return Ok(catalog.clone());
    }
    let item = catalog
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .find(|item| item["id"] == selection.identity)
        .ok_or(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Verfügbare Vorlage und Berechtigung wählen.",
        ))?;
    let mode = if selection.area == "tasks" {
        "suggest"
    } else {
        selection.mode.as_str()
    };
    if !item["modes"]
        .as_array()
        .is_some_and(|m| m.iter().any(|v| v == mode))
    {
        return Err(invalid());
    }
    let mut result = data()["templates"][&selection.identity].clone();
    result["policy"] = json!(if mode == "tasks" {
        "inbox_tasks"
    } else {
        "read"
    });
    for node in result["plan"]["nodes"].as_array_mut().ok_or_else(invalid)? {
        node["id"] = json!(Uuid::new_v4().simple().to_string());
    }
    let raw = result["plan"]["nodes"][0]["config"]
        .as_str()
        .ok_or_else(invalid)?;
    let mut source: Value = serde_json::from_str(raw).map_err(|_| invalid())?;
    if matches!(
        source["trigger"]["kind"].as_str(),
        Some("calendar" | "clock")
    ) {
        let (zone, today) = crate::code_workflow::account_today(tx).await?;
        source["trigger"]["timezone"] = json!(zone);
        if source["trigger"]["kind"] == "clock" {
            source["trigger"]["clock"]["date"] = json!(today.to_string());
        }
        result["plan"]["nodes"][0]["config"] = json!(crate::file_upload::python_json(&source));
    }
    Ok(result)
}

pub(crate) async fn tool(tx: &mut RequestTransaction, arguments: Value) -> Result<Value, ApiError> {
    if arguments.as_object().is_none_or(|o| {
        o.keys()
            .any(|k| !matches!(k.as_str(), "identity" | "mode" | "area"))
    }) {
        return Err(invalid());
    }
    crate::code_library::authority(tx).await?;
    selected(
        tx,
        &serde_json::from_value(arguments).map_err(|_| invalid())?,
    )
    .await
}
pub(crate) async fn rules(
    State(db): State<Database>,
    Query(mut query): Query<Selection>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    query.area = "rules".into();
    let mut tx = crate::inbox_rules::begin(&db, &headers, &Method::GET).await?;
    let value = selected(&mut tx, &query).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn tasks(
    State(db): State<Database>,
    Query(mut query): Query<Selection>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    query.area = "tasks".into();
    let mut tx = crate::inbox_rules::begin(&db, &headers, &Method::GET).await?;
    let value = selected(&mut tx, &query).await?;
    tx.commit().await?;
    Ok(Json(value))
}
