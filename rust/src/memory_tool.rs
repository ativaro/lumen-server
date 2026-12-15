//! Memory tools only prepare explicit previews through the shared proposal writer.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    memory_proposals::Proposal,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Forget {
    id: Uuid,
    revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    title: String,
    body: String,
    id: Option<Uuid>,
    #[serde(default)]
    revision: i64,
    /// `fact`, `preference`, `decision` or `solution` (a guide); a change without it keeps what the entry is.
    kind: Option<String>,
}

async fn target(call: &mut ToolCall, id: Option<Uuid>) -> Result<Option<Value>, ApiError> {
    crate::memory_retrieval::lock_preferences(&mut call.request).await?;
    let settings = crate::memory_preferences::load(&mut call.request).await?;
    if settings["enabled"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Gedächtnis ist ausgeschaltet.",
        ));
    }
    let Some(id) = id else {
        return Ok(None);
    };
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'memory_meta',memory_meta) FROM documents WHERE id=$1 AND kind='memory' AND confirmed AND NOT deleted")
        .bind(id).fetch_optional(call.request.connection()).await?;
    Ok(Some(
        row.map(|r| r.0)
            .filter(|r| settings["solutions"] == true || r["memory_meta"]["kind"] != "solution")
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Erinnerung nicht für Lumen freigegeben.",
            ))?,
    ))
}

pub(crate) async fn forget(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Forget = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.revision < 1 {
        return Err(invalid());
    }
    let row = target(call, Some(args.id)).await?.ok_or_else(invalid)?;
    let task = call.task_id().ok_or_else(invalid)?;
    crate::memory_proposals::create(
        &mut call.request,
        task,
        Proposal {
            operation: "forget".into(),
            memory_meta: None,
            document_id: Some(args.id),
            document_revision: args.revision,
            title: row["title"].as_str().ok_or_else(invalid)?.into(),
            body: String::new(),
            reason: String::new(),
            manual_review: false,
            related_notes: vec![],
        },
    )
    .await
}

pub(crate) async fn propose(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Change = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let old = target(call, args.id).await?;
    let task = call.task_id().ok_or_else(invalid)?;
    // Check at the call, not just when composing the prompt. A source may have been read since.
    let kind = args
        .kind
        .as_deref()
        .or_else(|| old.as_ref()?["memory_meta"]["kind"].as_str());
    if kind != Some("solution") && crate::outflow::foreign(&mut call.request, task).await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Lumen hat fremde Inhalte gelesen und kann daraus keine persönliche Erinnerung vorschlagen.",
        ));
    }
    let memory_meta = match args.kind {
        None => None,
        Some(kind) => {
            if kind == "solution"
                && crate::memory_preferences::load(&mut call.request).await?["solutions"] != true
            {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Anleitungen sind ausgeschaltet.",
                ));
            }
            // What else the entry says about itself stays; the person approves this version, so it is
            // no automatic or confirmed one of an earlier text any more.
            let mut meta = old.map_or_else(|| json!({}), |row| row["memory_meta"].clone());
            meta["kind"] = json!(kind);
            meta["automatic"] = json!(false);
            meta["verification"] = json!("");
            Some(serde_json::from_value(meta).map_err(|_| invalid())?)
        }
    };
    crate::memory_proposals::create(
        &mut call.request,
        task,
        Proposal {
            operation: "remember".into(),
            memory_meta,
            document_id: args.id,
            document_revision: args.revision,
            title: args.title,
            body: args.body,
            reason: String::new(),
            manual_review: false,
            related_notes: vec![],
        },
    )
    .await
}
