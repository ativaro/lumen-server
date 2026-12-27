//! Validate and lock a document change before applying it or storing a review.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    file_upload::Owner,
    memory_sync::Metadata,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
pub(crate) struct Proposal {
    #[serde(default = "remember")]
    pub operation: String,
    pub memory_meta: Option<Metadata>,
    pub document_id: Option<Uuid>,
    #[serde(default)]
    pub document_revision: i64,
    pub title: String,
    pub body: String,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub manual_review: bool,
    #[serde(default)]
    pub related_notes: Vec<Uuid>,
    /// The server built this note text from the whole current note (`note_tool`), so it is as long as Notes allows. A
    /// text sent as a whole is bounded by what one read showed.
    #[serde(skip)]
    pub composed: bool,
}
const TOO_LONG: &str = "Diese Notiz ist zu lang, um sie als Ganzes zu ersetzen: Ein Teil würde fehlen. Ändere eine Stelle mit „replace“ oder hänge mit „append“ an.";
fn remember() -> String {
    "remember".into()
}

pub(crate) struct Prepared {
    pub target: Owner,
    destination: Owner,
    pub before: Value,
    pub metadata: Value,
    pub shown_foreign: bool,
}

/// Checks and locks one change. A note saved since `document_revision` keeps a whole new text only where the places it
/// changes are still as they were: `body` then holds the merged title and text on the current revision.
pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    task: Uuid,
    body: &mut Proposal,
) -> Result<Prepared, ApiError> {
    if !matches!(body.operation.as_str(), "remember" | "forget")
        || body.title.is_empty()
        || body.title.chars().count() > 200
        || body.body.chars().count() > if body.composed { 200000 } else { 16000 }
        || body.reason.chars().count() > 2000
        || body.title.contains('\0')
        || body.body.contains('\0')
        || body.document_revision < 0
        || body.related_notes.len() > 8
        || body.memory_meta.as_ref().is_some_and(|m| !m.valid())
    {
        return Err(invalid());
    }
    let task_row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
    let destination = crate::photo_publish::owner(&task_row.0)?;
    let target = if let Some(id) = body.document_id {
        let row: SqlJson<Value> =
            sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND NOT deleted")
                .bind(id)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(ApiError(
                    StatusCode::NOT_FOUND,
                    "Freigegebener Eintrag nicht gefunden.",
                ))?;
        crate::photo_publish::owner(&row.0)?
    } else {
        Owner(tx.session.id, None)
    };
    if body.document_id.is_some() {
        crate::task_read::audience(tx, &target.sql(), &destination.sql()).await?;
    }
    let expanded = match crate::task_read::audience(tx, &destination.sql(), &target.sql()).await {
        Ok(()) => false,
        Err(error) if error.0 == StatusCode::FORBIDDEN => true,
        Err(error) => return Err(error),
    };
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{task}"))
        .execute(tx.connection())
        .await?;
    for key in std::collections::BTreeSet::from([target.key(), destination.key()]) {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{key}"))
            .execute(tx.connection())
            .await?;
    }
    for owner in [&destination, &target] {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, "Dieser Bereich ist nicht freigegeben."))?;
    }
    let metadata = body
        .memory_meta
        .as_ref()
        .map(|m| serde_json::to_value(m).map_err(|_| invalid()))
        .transpose()?
        .unwrap_or_else(|| json!({}));
    if metadata["automatic"] == true {
        let digests = [
            body.title.as_str(),
            body.body.as_str(),
            metadata["evidence"].as_str().unwrap_or(""),
        ]
        .map(lumen_memory::fingerprint);
        let forgotten: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM memory_forgotten WHERE digest=ANY($1))",
        )
        .bind(digests.as_slice())
        .fetch_one(tx.connection())
        .await?;
        if forgotten {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Gedächtnis-Eintrag wurde vergessen.",
            ));
        }
        if body.document_id.is_none() {
            let duplicate:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND NOT deleted AND (lower(btrim(title))=lower(btrim($1)) OR body=$2))").bind(&body.title).bind(&body.body).fetch_one(tx.connection()).await?;
            if duplicate {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Gedächtnis-Eintrag bereits vorhanden.",
                ));
            }
        }
    }
    if body.operation == "forget" && body.document_id.is_none() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Gedächtnis-Eintrag zuerst lesen.",
        ));
    }
    // The answer shows the entry the change is for as it is now (`before`) and the titles of the notes it links: it holds
    // content that is not the person's if one of them does (`holds_foreign`, as a tool with `reads_foreign: "content"` says).
    let mut shown_foreign = false;
    let mut before = if let Some(id) = body.document_id {
        let (row, foreign):(SqlJson<Value>,bool)=sqlx::query_as("SELECT jsonb_build_object('title',title,'body',body,'revision',revision,'kind',kind,'source_task',source_task,'ai_allowed',ai_allowed,'confirmed',confirmed)||CASE WHEN kind='memory' THEN jsonb_build_object('memory_kind',coalesce(memory_meta->>'kind','fact')) ELSE '{}'::jsonb END,lumen_document_foreign(documents) FROM documents WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND NOT deleted AND kind IN ('note','memory')")
            .bind(id).bind(target.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Freigegebener Eintrag nicht gefunden."))?;
        shown_foreign |= foreign;
        let row = row.0;
        if if row["kind"] == "note" {
            row["ai_allowed"] != true
        } else {
            row["confirmed"] != true
        } {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Eintrag ist nicht für Lumen freigegeben.",
            ));
        }
        let behind = || {
            ApiError(
                StatusCode::CONFLICT,
                "Notiz inzwischen geändert. Aktuelle Fassung laden.",
            )
        };
        let base = if row["revision"] == body.document_revision {
            None
        } else if row["kind"] == "note" && body.operation == "remember" {
            let version = crate::document_write::version(tx, id, body.document_revision).await?;
            Some(version.ok_or_else(behind)?)
        } else {
            return Err(behind());
        };
        // Who sends the whole text must have been able to read the whole of the one it replaces.
        let read = match &base {
            Some((_, text)) => Some(text.as_str()),
            None => row["body"].as_str(),
        };
        if row["kind"] == "note"
            && !body.composed
            && read.is_some_and(|text| text.chars().count() > crate::note_tool::READ_PAGE)
        {
            return Err(ApiError(StatusCode::CONFLICT, TOO_LONG));
        }
        if let Some((title, text)) = base {
            [body.title, body.body] = crate::document_write::merge(
                [&title, &text],
                [
                    row["title"].as_str().unwrap_or(""),
                    row["body"].as_str().unwrap_or(""),
                ],
                [&body.title, &body.body],
                true,
            )
            .ok_or_else(behind)?;
            body.document_revision = row["revision"].as_i64().ok_or_else(invalid)?;
        }
        if body.operation == "forget" && row["kind"] != "memory" {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Nur Gedächtnis-Einträge können hier vergessen werden.",
            ));
        }
        row
    } else {
        if body.document_revision != 0 {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Ein neuer Gedächtnis-Eintrag hat noch keine Revision.",
            ));
        }
        json!({})
    };
    if body.manual_review || !body.related_notes.is_empty() || !body.reason.is_empty() || expanded {
        let mut targets = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for &id in &body.related_notes {
            if !seen.insert(id) {
                continue;
            }
            if Some(id) == body.document_id {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Verknüpfungsziel fehlt oder ist nicht freigegeben.",
                ));
            }
            let (row,foreign):(SqlJson<Value>,bool)=sqlx::query_as("SELECT jsonb_build_object('id',id,'data_owner',to_jsonb(data_owner),'title',title,'revision',revision),lumen_document_foreign(documents) FROM documents WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted")
                .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Verknüpfungsziel fehlt oder ist nicht freigegeben."))?;
            shown_foreign |= foreign;
            let owner = crate::photo_publish::owner(&row.0)?;
            crate::task_read::audience(tx, &owner.sql(), &destination.sql()).await?;
            crate::task_read::audience(tx, &owner.sql(), &target.sql()).await?;
            targets.push(json!({"id":id,"title":row.0["title"],"revision":row.0["revision"]}));
        }
        before["review"] = json!({"reason":body.reason,"manual":body.manual_review || !targets.is_empty() || expanded,"targets":targets,"audience_expanded":expanded});
    }
    Ok(Prepared {
        target,
        destination,
        before,
        metadata,
        shown_foreign,
    })
}

pub(crate) async fn create(
    tx: &mut RequestTransaction,
    task: Uuid,
    mut body: Proposal,
) -> Result<Value, ApiError> {
    let Prepared {
        destination,
        before,
        metadata,
        shown_foreign,
        ..
    } = prepare(tx, task, &mut body).await?;
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM proposals WHERE task_id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Änderungsvorschläge pro Auftrag.",
        ));
    }
    let actor = tx.session.id;
    let id = Uuid::new_v4();
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,memory_meta,operation) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING to_jsonb(proposals)")
        .bind(id).bind(task).bind(destination.sql()).bind(actor).bind(body.document_id).bind(body.document_revision).bind(body.title).bind(body.body).bind(SqlJson(before)).bind(SqlJson(metadata)).bind(body.operation).fetch_one(tx.connection()).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(destination.key())
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        tx,
        &destination,
        "proposal.created",
        json!({"id":id,"task_id":task}),
    )
    .await?;
    let mut shown = crate::file_read::public(row.0);
    shown["holds_foreign"] = json!(shown_foreign);
    Ok(shown)
}
