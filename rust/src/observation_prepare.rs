//! One live native transaction owns a preparation's source checks and durable effect.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    note_watch::Watch,
};
use axum::http::StatusCode;
use serde_json::Value;
use uuid::Uuid;

async fn permit(call: &mut ToolCall, watch: &Watch, feedback: &str) -> Result<(), ApiError> {
    let allowed = match call.name.as_str() {
        "lumen_notes_create" => {
            watch.preparation["note_collection"]
                .as_str()
                .is_some_and(|collection| {
                    call.arguments
                        .get("collection")
                        .is_none_or(|v| v.as_str() == Some(collection))
                })
        }
        "lumen_inbox_draft" => watch.permits_mail(&call.arguments),
        _ => false,
    };
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Werkzeug oder Ausgabeziel ist für die Beobachtung nicht freigegeben.",
        ));
    }
    if crate::observation_context::feedback_guard(&mut call.request, watch.routine).await?
        != feedback
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Deine Rückmeldung hat sich während der Vorbereitung geändert. Es wurde nichts neu gespeichert.",
        ));
    }
    Ok(())
}

pub(crate) async fn prepare(
    db: &Database,
    id: Uuid,
    generation: i32,
    receipt: Uuid,
    feedback: &str,
    name: &str,
    arguments: &Value,
) -> Result<Value, ApiError> {
    let seed = crate::observation_context::running(db, id, generation).await?;
    let mut call = db.tool_call(id, receipt, generation, false).await?;
    if call.name != name || call.arguments != *arguments {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Werkzeugquittung passt nicht zur angefragten Vorbereitung.",
        ));
    }
    let watch = Watch::load(&mut call).await?.ok_or_else(invalid)?;
    permit(&mut call, &watch, feedback).await?;
    call.finish().await?;
    // Cancellation and revocation remain possible throughout external source reads.
    let (snapshot, sources) =
        crate::project_watch::capture_background(db, &seed["routine"]).await?;
    if snapshot != seed["task"]["watch_snapshot"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die beobachteten Quellen wurden inzwischen geändert.",
        ));
    }
    let mut call = db.tool_call(id, receipt, generation, true).await?;
    if call.name != name || call.arguments != *arguments {
        return Err(invalid());
    }
    let watch = Watch::load(&mut call).await?.ok_or_else(invalid)?;
    if watch.snapshot != snapshot {
        return Err(invalid());
    }
    if call.name == "lumen_notes_create" {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("note-receipts:{}", call.request.session.id))
            .execute(call.request.connection())
            .await?;
    }
    watch.lock(&mut call).await?;
    watch.validate(db, &mut call).await?;
    crate::mail_watch::validate_references(&mut call.request, &sources).await?;
    permit(&mut call, &watch, feedback).await?;
    let operation = watch.operation(&mut call).await?;
    let result = match call.name.as_str() {
        "lumen_notes_create" => {
            crate::note_create::create(
                &mut call,
                operation,
                watch.preparation["note_collection"].as_str(),
            )
            .await?
        }
        "lumen_inbox_draft" => crate::inbox_draft_tool::create(&mut call, operation).await?,
        _ => return Err(invalid()),
    };
    call.finish().await?;
    Ok(result)
}
