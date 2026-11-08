//! Revision-bound explicit context; copies retain evidence, references defer content reading.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    task_read,
};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize, Serialize)]
pub(crate) struct Source {
    pub id: Uuid,
    pub kind: String,
    pub revision: Value,
    #[serde(default = "reference")]
    pub mode: String,
}
fn reference() -> String {
    "reference".into()
}
impl Source {
    pub(crate) fn normalize(&mut self) -> Result<(), ApiError> {
        let revision = crate::project_collections::revision(&self.revision)?;
        if revision > i64::from(i32::MAX)
            || !matches!(self.kind.as_str(), "note" | "conversation" | "file")
            || !matches!(self.mode.as_str(), "reference" | "copy")
        {
            return Err(invalid());
        }
        self.revision = json!(revision);
        Ok(())
    }
}

async fn area(tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,$2)")
            .bind(device)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    Ok(())
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    refs: &[Source],
    ids: &[Uuid],
    destination: &Owner,
    origin: &str,
) -> Result<Value, ApiError> {
    if !ids.is_empty() {
        let kinds: Vec<String> =
            sqlx::query_scalar("SELECT DISTINCT kind FROM documents WHERE id=ANY($1)")
                .bind(ids)
                .fetch_all(tx.connection())
                .await?;
        for kind in kinds {
            area(
                tx,
                match kind.as_str() {
                    "note" => "notes",
                    "memory" => "memory_sync",
                    _ => "projects",
                },
            )
            .await?;
        }
    }
    let mut result = Vec::new();
    let mut total = 0;
    for source in refs {
        let query = match source.kind.as_str() {
            "note" => {
                "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'revision',revision,'allowed',ai_allowed,'text',CASE WHEN $2 THEN left(body,60001) ELSE '' END) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
            }
            "conversation" => {
                "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'revision',context_revision,'allowed',true,'text',CASE WHEN $2 THEN left(value,60001) ELSE '' END,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT *, 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed') source"
            }
            _ => return Err(invalid()),
        };
        area(
            tx,
            if source.kind == "note" {
                "notes"
            } else {
                "tasks"
            },
        )
        .await?;
        let row: SqlJson<Value> = sqlx::query_scalar(query)
            .bind(source.id)
            .bind(source.mode == "copy")
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                if source.kind == "note" {
                    "Die Kontextnotiz ist nicht mehr freigegeben."
                } else {
                    "Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben."
                },
            ))?;
        if row.0["allowed"] != true {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
            ));
        }
        if row.0["revision"] != source.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                if source.kind == "note" {
                    "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen."
                } else {
                    "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen."
                },
            ));
        }
        tx.lock_project_material(&source.kind, source.id).await?;
        if source.kind == "conversation" {
            task_read::result_area(tx, source.id, origin, "tasks").await?;
        }
        task_read::audience(
            tx,
            row.0["owner"].as_str().ok_or_else(invalid)?,
            &destination.sql(),
        )
        .await?;
        let current: Option<SqlJson<Value>> = sqlx::query_scalar(query)
            .bind(source.id)
            .bind(source.mode == "copy")
            .fetch_optional(tx.connection())
            .await?;
        if current.is_none_or(|v| v.0 != row.0) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Quelle wurde geändert oder entzogen.",
            ));
        }
        let text = row.0["text"].as_str().ok_or_else(invalid)?;
        if text.chars().count() > 60000 {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Diese Quelle wird abschnittsweise gelesen. Bitte als Verweis hinzufügen, damit weitere Abschnitte erreichbar bleiben.",
            ));
        }
        total += text.chars().count();
        if total > 60000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die gewählten Inhalte überschreiten 60.000 Zeichen.",
            ));
        }
        let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
        value["title"] = row.0["title"].clone();
        if source.mode == "copy" {
            value["text"] = json!(text);
        }
        if let Some(evidence) = row.0.get("evidence") {
            value["evidence"] = evidence.clone();
        }
        result.push(value);
    }
    Ok(json!(result))
}
