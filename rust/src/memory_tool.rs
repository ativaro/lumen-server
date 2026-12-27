//! Write a memory in the tool transaction using the same checks and writer as reviewed changes.
use crate::{
    access::{Database, ToolCall},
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
                "Gedächtnis-Eintrag nicht für Lumen freigegeben.",
            ))?,
    ))
}

async fn apply(db: &Database, call: &mut ToolCall, mut body: Proposal) -> Result<Value, ApiError> {
    let (task, generation) = call.run().ok_or_else(invalid)?;
    let watched = call.watched();
    let spec = crate::tool_contract::for_call(&call.name, true)?;
    let tx = &mut call.request;
    // Recheck the current area level in the transaction that will store the proposal.
    crate::acts::offered(tx, &call.name, watched, Some(task)).await?;
    match crate::tool_contract::effect(spec, watched) {
        Some("proposes") => return crate::memory_proposals::create(tx, task, body).await,
        Some("changes") if watched => {}
        _ => return Err(invalid()),
    }
    let change = crate::memory_proposals::prepare(tx, task, &mut body).await?;
    let saved = json!({
        "task_id": task, "author_id": tx.session.id,
        "operation": body.operation, "document_revision": body.document_revision,
        "title": body.title, "body": body.body, "memory_meta": change.metadata, "before": change.before,
    });
    crate::proposal_decision::authorize(db, tx, task, &saved, true, false).await?;
    if change.before["review"]["audience_expanded"] == true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Der Gedächtnis-Eintrag hätte einen größeren Leserkreis.",
        ));
    }
    // An edit needs its previous version for Undo. Record it only in the existing
    // change history, in the write transaction. Forgetting erases that history.
    if let Some(id) = body.document_id.filter(|_| body.operation == "remember") {
        let actor = tx.session.id;
        sqlx::query(
            "INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,operation,state,applied_by)
             SELECT $1,$2,d.data_owner,$3,d.id,d.revision,'','',
                    $4::jsonb || jsonb_build_object('direct_memory',d.memory_meta),
                    'remember','applied',$3
             FROM documents d WHERE d.id=$5 AND d.revision=$6 AND d.kind='memory' AND NOT d.deleted")
            .bind(Uuid::new_v4()).bind(task).bind(actor).bind(SqlJson(&change.before))
            .bind(id).bind(body.document_revision).execute(tx.connection()).await?;
    }
    let row =
        crate::proposal_decision::write(tx, task, &change.target, body.document_id, &saved).await?;
    let mut result = json!({
        "status": if body.operation == "forget" { "vergessen" } else { "gemerkt" },
        "id": row["id"], "revision": row["revision"], "title": body.title,
        "holds_foreign": change.shown_foreign,
    });
    if body.operation == "forget" {
        result["generation"] = json!(generation);
    }
    Ok(result)
}

pub(crate) async fn forget(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Forget = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.revision < 1 {
        return Err(invalid());
    }
    let row = target(call, Some(args.id)).await?.ok_or_else(invalid)?;
    apply(
        db,
        call,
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
            composed: false,
        },
    )
    .await
}

pub(crate) async fn propose(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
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
            "Lumen hat fremde Inhalte gelesen und kann daraus keinen persönlichen Gedächtnis-Eintrag speichern.",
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
            // A changed entry no longer carries verification of an earlier text.
            let mut meta = old.map_or_else(|| json!({}), |row| row["memory_meta"].clone());
            meta["kind"] = json!(kind);
            meta["automatic"] = json!(false);
            meta["verification"] = json!("");
            Some(serde_json::from_value(meta).map_err(|_| invalid())?)
        }
    };
    apply(
        db,
        call,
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
            composed: false,
        },
    )
    .await
}
