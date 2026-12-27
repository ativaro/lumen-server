//! taskexec: the model context of one running task: selected notes and memories, explicit
//! attachments and quoted earlier turns. Every source is reread under the actor's current grants;
//! a stored snapshot never revives a revoked or changed source.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    conversation_read::{added, excerpt},
    document_source,
    file_upload::Owner,
    task_sources::Source,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::BTreeSet;
use tokio::time::Instant;
use uuid::Uuid;

pub(crate) fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
/// Python `text[:limit]`: code points, never a split character.
pub(crate) fn head(text: &str, limit: usize) -> &str {
    text.char_indices()
        .nth(limit)
        .map_or(text, |(end, _)| &text[..end])
}

/// Documents selected by id: AI-allowed notes, confirmed memories and project texts.
pub(crate) async fn sources(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    destination: &Owner,
) -> Result<Vec<Value>, ApiError> {
    if ids.is_empty() {
        return Ok(vec![]);
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'owner',data_owner::text,'title',title,'body',body,'revision',revision,'kind',kind,'memory_meta',memory_meta) FROM documents WHERE id=ANY($1) AND NOT deleted AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR confirmed)")
        .bind(ids).fetch_all(tx.connection()).await?;
    let mut rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
    if rows.iter().any(|row| row["kind"] == "memory") {
        let settings = crate::memory_preferences::load(tx).await?;
        rows.retain(|row| {
            row["kind"] != "memory"
                || settings["enabled"] == true
                    && (settings["solutions"] == true || row["memory_meta"]["kind"] != "solution")
        });
    }
    if rows.len() != ids.iter().collect::<BTreeSet<_>>().len() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Ein gewählter Kontext ist nicht mehr für Lumen freigegeben.",
        ));
    }
    let owners: BTreeSet<&str> = rows
        .iter()
        .filter_map(|row| row["owner"].as_str())
        .collect();
    for owner in owners {
        crate::task_read::audience(tx, owner, &destination.sql()).await?;
    }
    Ok(rows)
}

/// One source section of the context, bounded to the remaining budget.
pub(crate) fn section(row: &Value) -> String {
    let reader = if row["kind"] == "note" {
        "lumen_notes_read"
    } else {
        "lumen_memory_read"
    };
    let text = row
        .get("excerpt")
        .unwrap_or(&row["body"])
        .as_str()
        .unwrap_or("");
    // A part that does not say so is taken for the whole text and written back as one.
    let cut = if row["cut"] == true {
        format!(" (only a part of it: read all of it with {reader} before you change it)")
    } else {
        String::new()
    };
    format!(
        "Source-ID: {}\nSource-kind: {}; revision: {}; reader: {reader}{cut}\n{}\n{text}",
        row["id"].as_str().unwrap_or(""),
        row["kind"].as_str().unwrap_or(""),
        row["revision"],
        row["title"].as_str().unwrap_or("")
    )
}

struct Portion {
    title: String,
    value: Value,
}

async fn file(
    db: &Database,
    mut tx: RequestTransaction,
    source: &Source,
    destination: &Owner,
    content: bool,
) -> Result<(RequestTransaction, Portion), ApiError> {
    let actor = tx.session.id;
    let row = crate::task_sources::source_file(&mut tx, source, destination, db.origin()).await?;
    let title = row["name"].as_str().unwrap_or("").to_owned();
    if !content {
        return Ok((
            tx,
            Portion {
                title,
                value: json!({"text": ""}),
            },
        ));
    }
    let reading = document_source::capability(&row);
    let prepared = if reading.supported {
        crate::document_index::prepared(&mut tx, &row, reading.format, 0).await?
    } else {
        None
    };
    let (cached, resume) = document_source::cached(&row, reading.format, 0, None);
    let result = if let Some(value) = prepared.or(cached) {
        Ok(value)
    } else if reading.supported || reading.format == "wav" {
        // Extraction runs without a database transaction; the source is proven again afterwards.
        let location = tx.file_storage(source.id).await?;
        tx.commit().await?;
        let result = document_source::extract(
            db,
            location,
            &row,
            &reading,
            0,
            None,
            resume,
            crate::waiting::WAIT,
        )
        .await;
        tx = db.mcp_actor(actor).await?;
        result
    } else {
        Ok(
            json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
        )
    };
    let current =
        crate::task_sources::source_file(&mut tx, source, destination, db.origin()).await?;
    if ["version", "sha256", "size", "data_owner", "purpose"]
        .iter()
        .any(|key| row[*key] != current[*key])
        || document_source::capability(&current).format != reading.format
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontextdatei wurde während des Lesens geändert oder entzogen.",
        ));
    }
    let result = crate::task_sources::metadata_fallback(&row, result, reading.supported);
    let value = match result {
        Ok(value) => value,
        Err(document_source::Error::Access(error)) => return Err(error),
        Err(document_source::Error::Decoder(code)) => {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                crate::document_read::detail(code),
            ));
        }
    };
    let value = document_source::result(&row, value, reading.format, 0)?;
    Ok((tx, Portion { title, value }))
}

async fn scalar(
    db: &Database,
    tx: &mut RequestTransaction,
    source: &Source,
    destination: &Owner,
    content: bool,
) -> Result<Portion, ApiError> {
    crate::task_sources::validate(
        tx,
        std::slice::from_ref(source),
        &[],
        destination,
        db.origin(),
    )
    .await?;
    let query = if source.kind == "note" {
        "SELECT jsonb_build_object('title',title,'text',CASE WHEN $2 THEN left(body,60000) ELSE '' END,'next_offset',CASE WHEN $2 AND length(body)>60000 THEN 60000 END) FROM documents WHERE id=$1"
    } else {
        "SELECT jsonb_build_object('title',title,'text',CASE WHEN $2 THEN left(value,60000) ELSE '' END,'next_offset',CASE WHEN $2 AND length(value)>60000 THEN 60000 END,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT *, 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1) source"
    };
    let row: SqlJson<Value> = sqlx::query_scalar(query)
        .bind(source.id)
        .bind(content)
        .fetch_one(tx.connection())
        .await?;
    Ok(Portion {
        title: row.0["title"].as_str().unwrap_or("").to_owned(),
        value: row.0,
    })
}

/// The explicit attachments as one text block. References are read now, or only named when the
/// run has source tools; confirmed copies keep the text the user approved.
pub(crate) async fn attachments(
    db: &Database,
    actor: Uuid,
    refs: &[Value],
    destination: &Owner,
    tool_references: bool,
    closed: bool,
) -> Result<String, ApiError> {
    let mut parts = vec![];
    let mut total = 0;
    let deadline = Instant::now() + std::time::Duration::from_secs(14);
    let mut tx = db.mcp_actor(actor).await?;
    for reference in refs {
        if Instant::now() > deadline {
            return Err(ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.",
            ));
        }
        let referenced = reference["mode"] == "reference";
        let deferred = !closed && tool_references && referenced;
        let (kind, id, revision) = (
            reference["kind"].as_str().unwrap_or(""),
            reference["id"].as_str().unwrap_or(""),
            &reference["revision"],
        );
        let portion = if referenced {
            if !matches!(kind, "note" | "file" | "conversation") {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Unbekannte Kontextart. Bitte die Quelle erneut auswählen.",
                ));
            }
            let mut source: Source =
                serde_json::from_value(reference.clone()).map_err(|_| invalid())?;
            source.normalize()?;
            if kind == "file" {
                let read = file(db, tx, &source, destination, !deferred).await?;
                tx = read.0;
                read.1
            } else {
                scalar(db, &mut tx, &source, destination, !deferred).await?
            }
        } else {
            Portion {
                title: reference["title"].as_str().ok_or_else(invalid)?.to_owned(),
                value: reference.clone(),
            }
        };
        let text = portion.value["text"].as_str().ok_or_else(invalid)?;
        total += text.chars().count();
        if total > 60000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die gewählten Inhalte überschreiten 60.000 Zeichen.",
            ));
        }
        if closed
            && (text.trim().is_empty()
                || !portion.value["next_offset"].is_null()
                || portion.value["truncated"] == true
                || portion.value["coverage"]["content_read"] == false
                || referenced
                    && kind == "file"
                    && (portion.value["coverage"]["text_extraction_performed"] != true
                        || ["pages_without_text", "pages_unreadable"]
                            .iter()
                            .any(|key| {
                                portion.value["coverage"][key]
                                    .as_array()
                                    .is_some_and(|pages| !pages.is_empty())
                            })))
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Die gewählte Quelle konnte nicht vollständig gelesen werden.",
            ));
        }
        let mut header = portion.title.clone();
        if tool_references && matches!(kind, "note" | "file" | "conversation") {
            header += &format!(
                "\nSource key {}",
                json!({"kind":kind,"id":id,"revision":revision})
            );
        }
        if deferred {
            parts.push(format!("{header}\nExplicit {kind} source, id {id}, revision {revision}. Content has not been read. Read it with the applicable source tool before answering; follow next_offset until null for complete coverage. Use lumen_project_source_read in a project, lumen_files_read for Drive files, or the matching Notes/conversation source tool."));
            continue;
        }
        let evidence = &portion.value["evidence"];
        if evidence["previous_ai_analysis"] == true {
            header += &format!(
                "\nEarlier AI analysis; task {}, conversation {}, roles user/assistant, revision {}, SHA-256 {}",
                evidence["task_id"].as_str().unwrap_or(""),
                evidence["conversation_id"].as_str().unwrap_or(""),
                evidence["revision"],
                evidence["sha256"].as_str().unwrap_or("")
            );
        } else if evidence.as_object().is_some_and(|value| !value.is_empty()) {
            header += &format!(
                "\nFile {}, version {}, SHA-256 {}",
                evidence["file_id"].as_str().unwrap_or(""),
                evidence["version"],
                evidence["sha256"].as_str().unwrap_or("")
            );
        }
        if !portion.value["next_offset"].is_null() && portion.value.get("next_offset").is_some() {
            header += &format!(
                "\nPartial source ({kind}). Continue with the appropriate source tool (lumen_project_source_read in a project; lumen_files_read for Drive files), id {id}, revision {revision}, offset {}. Do not claim a full summary before reading the remaining portions.",
                portion.value["next_offset"]
            );
        }
        parts.push(format!("{header}\n{text}"));
    }
    tx.commit().await?;
    Ok(parts.join("\n\n"))
}

/// The task and its ancestors, oldest first, at most ten turns including a stored snapshot.
pub(crate) async fn history(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("WITH RECURSIVE chain AS (SELECT id,parent_id,prompt,result,state,history_snapshot,said,1 AS depth FROM tasks WHERE id=$1 UNION ALL SELECT t.id,t.parent_id,t.prompt,t.result,t.state,t.history_snapshot,t.said,c.depth+1 FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10) SELECT jsonb_build_object('id',id,'parent_id',parent_id,'prompt',prompt,'result',result,'state',state,'history_snapshot',history_snapshot,'said',said) FROM chain ORDER BY depth DESC")
        .bind(task).fetch_all(tx.connection()).await?;
    let mut rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
    let mut turns = rows
        .first()
        .and_then(|row| row["history_snapshot"].as_array().cloned())
        .unwrap_or_default();
    for row in &mut rows {
        if let Some(fields) = row.as_object_mut() {
            fields.remove("history_snapshot");
        }
    }
    turns.extend(rows);
    let skip = turns.len().saturating_sub(10);
    Ok(turns.split_off(skip))
}

/// Sources of earlier turns stay part of this execution without rewriting any stored request.
pub(crate) async fn inherit(
    tx: &mut RequestTransaction,
    task: &mut Value,
    previous: &[Value],
) -> Result<(), ApiError> {
    if previous.is_empty() {
        return Ok(());
    }
    let ids = previous
        .iter()
        .map(|row| uuid(&row["id"]))
        .collect::<Result<Vec<_>, _>>()?;
    let owner = crate::photo_publish::owner(task)?;
    let rows: Vec<(SqlJson<Value>, SqlJson<Value>)> = sqlx::query_as("SELECT attachments,context_ids FROM tasks WHERE id=ANY($1) AND data_owner=$2::text::lumen_data_owner ORDER BY array_position($1,id)")
        .bind(&ids).bind(owner.sql()).fetch_all(tx.connection()).await?;
    if rows.len() != ids.len() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine frühere Gesprächsquelle ist nicht mehr zugänglich.",
        ));
    }
    // Insertion order of the first occurrence; a later turn replaces the stored reference.
    let mut attachments: Vec<((String, String), Value)> = vec![];
    let mut context_ids: Vec<Value> = vec![];
    let own = (
        SqlJson(task["attachments"].clone()),
        SqlJson(task["context_ids"].clone()),
    );
    for (refs, ids) in rows.iter().chain([&own]) {
        for reference in refs.0.as_array().into_iter().flatten() {
            let key = (
                reference["kind"].as_str().unwrap_or("").to_owned(),
                reference["id"].as_str().unwrap_or("").to_owned(),
            );
            match attachments.iter_mut().find(|(old, _)| *old == key) {
                Some(existing) => existing.1 = reference.clone(),
                None => attachments.push((key, reference.clone())),
            }
        }
        for id in ids.0.as_array().into_iter().flatten() {
            if !context_ids.contains(id) {
                context_ids.push(id.clone());
            }
        }
    }
    let mut attachments: Vec<Value> = attachments.into_iter().map(|(_, value)| value).collect();
    crate::proposal_sources::still_there(
        tx,
        uuid(&task["id"])?,
        &mut attachments,
        &mut context_ids,
    )
    .await?;
    task["attachments"] = json!(attachments);
    task["context_ids"] = json!(context_ids);
    Ok(())
}

/// Quoted excerpts, not a generated summary that could overwrite corrections or uncertainty.
pub(crate) fn projection(previous: &[Value], original: &Value) -> String {
    let rows = &previous[previous.len().saturating_sub(3)..];
    let mut sections = vec!["Previous conversation (quoted context; earlier AI answers are not execution proof). Terminal failures and partial answers remain uncertain. Use lumen_conversation_read to page older turns and actual execution receipts; use view=turn/call with the returned id and next_offset for omitted content.".to_owned()];
    if !rows.iter().any(|row| row["id"] == original["id"]) {
        sections.push(format!(
            "Original user request; turn {}:\n{}{}",
            original["id"].as_str().unwrap_or(""),
            excerpt(&original["prompt"], 1800),
            added(original, 600)
        ));
    }
    for row in rows {
        sections.push(format!(
            "Turn {}; state={}\nUser: {}{}\nAssistant: {}",
            row["id"].as_str().unwrap_or(""),
            row["state"].as_str().unwrap_or(""),
            excerpt(&row["prompt"], 1200),
            added(row, 600),
            excerpt(&row["result"], 2400)
        ));
    }
    sections.join("\n\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projection_quotes_the_last_three_turns_and_the_original_request() {
        let turn = |id: &str, prompt: &str| json!({"id":id,"state":"completed","prompt":prompt,"result":"A"});
        let previous = [
            turn("1", "one"),
            turn("2", "two"),
            turn("3", "three"),
            turn("4", "four"),
        ];
        let text = projection(&previous, &turn("1", &"x".repeat(2000)));
        assert!(text.contains("Original user request; turn 1:\n"));
        assert!(text.contains("[... omitted; read the original turn ...]"));
        assert!(
            !text.contains("User: one")
                && text.contains("Turn 2; state=completed\nUser: two\nAssistant: A")
        );
        let text = projection(&previous[2..], &previous[3]);
        assert!(!text.contains("Original user request"));
        // What the person wrote while Lumen worked follows their request, as far as Lumen read it.
        let mut corrected = turn("5", "five");
        corrected["said"] =
            json!([{"text":"the other folder","read":true},{"text":"never read","read":false}]);
        let text = projection(std::slice::from_ref(&corrected), &corrected);
        assert!(text.contains(
            "User: five\nUser, while the assistant was working: the other folder\nAssistant: A"
        ));
        assert!(!text.contains("never read"));
    }

    #[test]
    fn sections_name_the_reader_and_prefer_a_recalled_excerpt() {
        let row = json!({"id":"n","kind":"note","revision":3,"title":"T","body":"Body"});
        assert_eq!(
            section(&row),
            "Source-ID: n\nSource-kind: note; revision: 3; reader: lumen_notes_read\nT\nBody"
        );
        let row =
            json!({"id":"m","kind":"memory","revision":1,"title":"T","body":"Body","excerpt":"Ex"});
        assert!(section(&row).ends_with("reader: lumen_memory_read\nT\nEx"));
        assert_eq!(head("äöü", 2), "äö");
    }
}
