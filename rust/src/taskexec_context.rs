//! taskexec: the model context of one running task: selected notes and memories, explicit
//! attachments and quoted earlier turns. Every source is reread under the actor's current grants;
//! a stored snapshot never revives a revoked or changed source.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    conversation_read::{CLOSED, added, excerpt},
    document_source,
    file_upload::Owner,
    outflow::{handed, put_together},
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

/// One source section of the context.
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

/// A referenced file the run cannot read in parts itself: the whole of it.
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
    let languages = crate::text_languages::of_file(tx.connection(), &row).await?;
    let mut held = document_source::held(&mut tx, &row, reading.format, &languages).await?;
    let result = if let Some(value) = held.take() {
        Ok(value)
    } else if reading.supported || reading.format == "wav" {
        // Extraction runs without a database transaction; the source is proven again afterwards.
        let location = tx.file_storage(source.id).await?;
        tx.commit().await?;
        let result = document_source::extract_whole(
            db,
            location,
            &row,
            &reading,
            held,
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
    if !value["next_offset"].is_null() {
        return Err(crate::code_context::TOO_HEAVY);
    }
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
        "SELECT jsonb_build_object('title',title,'text',CASE WHEN $2 THEN body ELSE '' END) FROM documents WHERE id=$1"
    } else {
        "SELECT jsonb_build_object('title',title,'text',CASE WHEN $2 THEN value ELSE '' END,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT *, 'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1) source"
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
                "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger auswählen.",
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
        total += text.len();
        crate::task_sources::weigh(total).map_err(|_| crate::code_context::TOO_HEAVY)?;
        if closed
            && (text.trim().is_empty()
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
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("WITH RECURSIVE chain AS (SELECT id,parent_id,prompt,result,state,history_snapshot,said,asked,engine_trace->'model' AS model,CASE WHEN jsonb_exists_any(engine_trace,ARRAY['words','event_from']) THEN true END AS composed,CASE WHEN jsonb_exists(engine_trace,'waited') THEN true END AS waited,1 AS depth FROM tasks WHERE id=$1 UNION ALL SELECT t.id,t.parent_id,t.prompt,t.result,t.state,t.history_snapshot,t.said,t.asked,t.engine_trace->'model',CASE WHEN jsonb_exists_any(t.engine_trace,ARRAY['words','event_from']) THEN true END,CASE WHEN jsonb_exists(t.engine_trace,'waited') THEN true END,c.depth+1 FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10) SELECT jsonb_build_object('id',id,'parent_id',parent_id,'prompt',prompt,'result',result,'state',state,'history_snapshot',history_snapshot,'said',said,'asked',asked,'engine_trace',jsonb_build_object('model',model,'composed',composed,'waited',waited)) FROM chain ORDER BY depth DESC")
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

/// Whether a turn holds an answer of the model: words, and not closed since.
fn answered(row: &Value) -> bool {
    row["result"]
        .as_str()
        .is_some_and(|said| !said.is_empty() && said != CLOSED)
}

/// Whether the earlier words of a conversation are quoted cut after this turn: it failed, so its words, or what its
/// run added to them, may be what did not fit, whatever its error says (an engine does not know every refusal); or she
/// stopped it after it had waited for its provider, which may have been for the same (a limit per minute, a
/// replacement too small). Words it wrote by then say nothing: after a sentence before a tool call the next request
/// may still not fit. Or it stands for such a turn that is tried again (`task_rerun`).
pub fn unfit(row: &Value) -> bool {
    let trace = &row["engine_trace"];
    trace["unfit"] == true
        || row["state"] == "failed"
        || row["state"] == "cancelled" && !trace["waited"].is_null()
}

/// Whether `model` has read the words of a turn before, with all before them, so that they fit again: a turn it
/// finished or answered. Not one that broke off without an answer (its words may be what did not fit), that another
/// model ran, or of which the model was not kept.
fn accepted(row: &Value, model: &str) -> bool {
    !model.is_empty()
        && row["engine_trace"]["model"] == model
        && row["state"] != "running"
        && (row["state"] == "completed" || answered(row))
}

/// Quoted words of earlier turns, not a generated summary that could overwrite corrections or uncertainty. What the
/// person wrote stands whole where `model`, the one this run asks, has read it (`accepted`), else it is cut. Of turns
/// before the three newest only such words stand, without the answer. A text that is not wholly hers is cut as ever,
/// the first order too: what Lumen wrote itself (`asked` false; a routine that began the conversation wrote hers) and
/// what the server put together around other content (`outflow::put_together`).
/// After a turn that did not get through (`unfit`), everything up to it is cut: the
/// model had read those words one by one or beside cut ones, never all of them whole. `original` is cut as well where it
/// says `cut`: such a turn of its conversation may no longer be among `previous`.
pub(crate) fn projection(previous: &[Value], original: &Value, model: &str) -> String {
    let newest = previous.len().saturating_sub(3);
    let turn = |row: &Value| row["id"].as_str().unwrap_or("").to_owned();
    let state = |row: &Value| row["state"].as_str().unwrap_or("").to_owned();
    let unfit = previous.iter().rposition(unfit);
    let read = |row: &Value| {
        row["cut"] != true
            && accepted(row, model)
            && unfit.is_none_or(|unfit| {
                previous
                    .iter()
                    .position(|turn| turn["id"] == row["id"])
                    .is_some_and(|at| at > unfit)
            })
    };
    let hers = |row: &Value| {
        !put_together(row)
            && (row["asked"] != false
                || (row["id"] == original["id"]
                    && !original["routine_id"].is_null()
                    && original["engine_trace"]["woken"].is_null()))
    };
    // What she wrote while a run worked is hers in every turn, unless it is a handed mail or notice.
    let said = |row: &Value| {
        let hers = !row["said"]
            .as_array()
            .is_some_and(|said| said.iter().any(|one| handed(&one["text"])));
        added(row, if read(row) && hers { usize::MAX } else { 600 })
    };
    let words = |row: &Value, cut: usize| {
        let whole = read(row) && hers(row);
        excerpt(&row["prompt"], if whole { usize::MAX } else { cut }) + &said(row)
    };
    let mut sections = vec!["Previous conversation (quoted context; earlier AI answers are not execution proof). What the person wrote themselves is quoted whole except where a cut is marked; a text under User may also be one that Lumen put together. Only the three newest answers are quoted; an older turn stands with its words or not at all. Terminal failures and partial answers remain uncertain. Use lumen_conversation_read to page older turns and actual execution receipts; use view=turn/call with the returned id and next_offset for omitted content.".to_owned()];
    if !previous[newest..]
        .iter()
        .any(|row| row["id"] == original["id"])
    {
        sections.push(format!(
            "Original user request; turn {}:\n{}",
            turn(original),
            words(original, 1800)
        ));
    }
    for (index, row) in previous.iter().enumerate() {
        if index >= newest {
            sections.push(format!(
                "Turn {}; state={}\nUser: {}\nAssistant: {}",
                turn(row),
                state(row),
                words(row, 1200),
                excerpt(&row["result"], 2400)
            ));
        } else if row["id"] != original["id"] && read(row) {
            // Only what is hers: not the text of a wake or of an event that her words came to.
            let text = if hers(row) {
                format!("\nUser: {}", words(row, 1200))
            } else {
                said(row)
            };
            if !text.is_empty() {
                sections.push(format!("Turn {}; state={}{text}", turn(row), state(row)));
            }
        }
    }
    sections.join("\n\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projection_keeps_her_words_whole_where_the_model_has_read_them() {
        let long = |mark: &str| format!("{}{mark}{}", "x".repeat(1000), "y".repeat(1000));
        let turn = |id: &str, prompt: &str| json!({"id":id,"state":"completed","prompt":prompt,"result":"A","asked":true,"engine_trace":{"model":"m"}});
        let previous = [
            turn("1", &long("FIRST")),
            turn("2", "two"),
            turn("3", "three"),
            turn("4", "four"),
            turn("5", "five"),
        ];
        let text = projection(&previous, &previous[0], "m");
        assert!(text.contains("Original user request; turn 1:\n") && text.contains("FIRST"));
        assert!(!text.contains("omitted;"), "{text}");
        // Older turns than the three newest: her words only.
        assert!(text.contains("Turn 2; state=completed\nUser: two\n\nTurn 3; state=completed\nUser: three\nAssistant: A"));
        // Another model, or none known: cut as ever, and no older turn beside the first order.
        for model in ["other", ""] {
            let text = projection(&previous, &previous[0], model);
            assert!(
                !text.contains("FIRST")
                    && text.contains("[... omitted; read the original turn ...]")
            );
            assert!(!text.contains("User: two"), "{text}");
        }
        // A turn she stopped while it ran is read where it had answered. An answer closed since is no answer.
        for (result, whole) in [("", false), (CLOSED, false), ("A part", true)] {
            let mut stopped = turn("1", &long("FIRST"));
            stopped["state"] = json!("cancelled");
            stopped["result"] = json!(result);
            let text = projection(std::slice::from_ref(&stopped), &stopped, "m");
            assert_eq!(text.contains("FIRST"), whole, "{result}");
        }
        // A turn that failed is not, with or without words: what it wrote before a tool call says nothing about the
        // request after it.
        for result in ["", "A part"] {
            let mut failed = turn("1", &long("FIRST"));
            failed["state"] = json!("failed");
            failed["result"] = json!(result);
            let text = projection(std::slice::from_ref(&failed), &failed, "m");
            assert!(!text.contains("FIRST"), "{result}");
        }
        // What Lumen wrote itself is cut, and an older one is left out; her words while it ran are kept.
        let mut woken = turn("2", &long("WAKE"));
        woken["asked"] = json!(false);
        let mut rows = previous.clone();
        rows[1] = woken;
        assert!(!projection(&rows, &rows[0], "m").contains("Turn 2;"));
        rows[1]["said"] =
            json!([{"text":long("SAID"),"read":true},{"text":"never read","read":false}]);
        let text = projection(&rows, &rows[0], "m");
        assert!(text.contains("SAID") && !text.contains("WAKE") && !text.contains("never read"));
        assert!(
            text.contains("Turn 2; state=completed\nUser, while the assistant was working: "),
            "{text}"
        );
        assert!(!projection(&rows[..2], &rows[0], "m").contains("WAKE"));
        // After a turn that failed, everything up to it is cut; what came after it stands whole.
        let mut rows = previous.clone();
        (rows[1]["state"], rows[1]["result"]) = (json!("failed"), json!(""));
        rows[2]["prompt"] = json!(long("LATER"));
        let text = projection(&rows, &rows[0], "m");
        assert!(!text.contains("FIRST") && !text.contains("User: two") && text.contains("LATER"));
        // A turn she stopped counts only where it had waited for its provider, also with words written by then.
        for (waited, result) in [(false, ""), (true, ""), (true, "A part")] {
            let mut rows = previous.clone();
            (rows[1]["state"], rows[1]["result"]) = (json!("cancelled"), json!(result));
            if waited {
                rows[1]["engine_trace"]["waited"] = json!(true);
            }
            assert_eq!(!projection(&rows, &rows[0], "m").contains("FIRST"), waited);
        }
        // A first order that says `cut` stays cut, also with no failed turn left among the others.
        let mut first = previous[0].clone();
        first["cut"] = json!(true);
        assert!(!projection(&previous[2..], &first, "m").contains("FIRST"));
        assert!(projection(&previous[2..], &previous[0], "m").contains("FIRST"));
        // A text the server put together is cut, the first order too, and an older one is left out.
        let mut rows = previous.clone();
        rows[0]["engine_trace"]["words"] = json!("mine");
        rows[1]["engine_trace"]["composed"] = json!(true);
        let text = projection(&rows, &rows[0], "m");
        assert!(
            !text.contains("FIRST") && !text.contains("Turn 2;"),
            "{text}"
        );
        // The text of a routine that began the conversation is hers; what Lumen began without one is not.
        let mut first = previous[0].clone();
        first["asked"] = json!(false);
        assert!(!projection(&previous[2..], &first, "m").contains("FIRST"));
        first["routine_id"] = json!("r");
        assert!(projection(&previous[2..], &first, "m").contains("FIRST"));
        // Not the text of a wake that stands first after a changed source.
        first["engine_trace"]["woken"] = json!(true);
        assert!(!projection(&previous[2..], &first, "m").contains("FIRST"));
        // A handed mail or notice that she sent while a run worked stays cut.
        let mut mailed = turn("5", "five");
        mailed["said"] = json!([{"text":format!("{}{}", crate::outflow::HANDED_MAIL, long("MAIL")),"read":true}]);
        assert!(!projection(std::slice::from_ref(&mailed), &mailed, "m").contains("MAIL"));
        // What the person wrote while Lumen worked follows their request, as far as Lumen read it.
        let mut corrected = turn("5", "five");
        corrected["said"] =
            json!([{"text":"the other folder","read":true},{"text":"never read","read":false}]);
        let text = projection(std::slice::from_ref(&corrected), &corrected, "m");
        assert!(text.contains(
            "User: five\nUser, while the assistant was working: the other folder\nAssistant: A"
        ));
        assert!(!text.contains("never read") && !text.contains("Original user request"));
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
