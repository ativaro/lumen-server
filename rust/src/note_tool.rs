//! AI note access is narrower than the human Notes app and checks the whole audience.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// One read hands out this many characters of a note and says where the next part starts (`length`, `next_offset`). A
/// note one read shows completely may be replaced as a whole; a longer one is changed passage by passage or appended to
/// (`memory_proposals::prepare`).
pub(crate) const READ_PAGE: usize = 12_000;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    id: Uuid,
    #[serde(default)]
    offset: usize,
    /// Which earlier versions there are, instead of the text.
    #[serde(default)]
    versions: bool,
}

const TARGET_DENIED: &str =
    "Das Ziel des Vorschlags ist für das ursprüngliche Code-Gerät nicht freigegeben.";
const VERSION_ALONE: &str = "version steht allein: ohne title, body, replace und append.";
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Notiz inzwischen geändert. Aktuelle Fassung laden.",
);
const PICTURES_GONE: &str = "Diese Fassung hat Bilder oder Anhänge, die die Notiz nicht mehr hat. Sie lässt sich nur in der Notiz selbst zurückholen.";
const NOT_ONCE: &str = "Die Stelle steht nicht genau einmal in der Notiz. Lies die Notiz neu und nimm eine längere Stelle, die nur einmal vorkommt.";

pub(crate) async fn read(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    crate::infrastructure_guides::note_read_scope(call, args.id).await?;
    let mut note = read_note(call, args.id).await?;
    if args.versions {
        return versions(call, &note, args.offset).await;
    }
    let body = note["body"].as_str().unwrap_or("");
    let length = body.chars().count();
    let part: String = body.chars().skip(args.offset).take(READ_PAGE).collect();
    note["body"] = json!(part);
    note["length"] = json!(length);
    note["next_offset"] = json!(
        args.offset
            .checked_add(READ_PAGE)
            .filter(|end| *end < length)
    );
    Ok(note)
}
/// The earlier versions of a note that is hers to read: what a chat only lends has none.
async fn versions(call: &mut ToolCall, note: &Value, offset: usize) -> Result<Value, ApiError> {
    let id: Uuid = note["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let readable: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted)")
        .bind(id)
        .fetch_one(call.request.connection())
        .await?;
    if !readable || crate::chat_note::others_read(call).await? {
        return Err(crate::chat_note::NOT_OPEN);
    }
    let offset = i64::try_from(offset).map_err(|_| invalid())?;
    let rows = crate::notes::earlier(&mut call.request, id, offset).await?;
    let rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
    Ok(
        json!({"id": id, "revision": note["revision"], "holds_foreign": note["holds_foreign"], "versions": rows}),
    )
}
async fn read_note(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    if crate::chat_note::others_read(call).await? {
        return crate::chat_note::read_in_run(call, id)
            .await?
            .ok_or(crate::chat_note::NOT_OPEN);
    }
    let result:Option<(SqlJson<Value>,bool)>=sqlx::query_as(r#"
        SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'holds_foreign',lumen_document_foreign(d)),
          NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient
            WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(d.data_owner) allowed WHERE allowed.user_id=recipient.user_id))
        FROM documents d WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted
    "#).bind(id).bind(&call.destination).fetch_optional(call.request.connection()).await?;
    let Some((result, allowed)) = result else {
        // A note a message of the chat she asked in lets be written there is read with that.
        return crate::chat_note::read_in_run(call, id)
            .await?
            .ok_or(crate::chat_note::NOT_OPEN);
    };
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    Ok(result.0)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Replace {
    old: String,
    new: String,
}
/// One of `body` (the whole new text, with `title`), `replace` (one passage) or `append`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    id: Uuid,
    revision: i64,
    title: Option<String>,
    body: Option<String>,
    replace: Option<Replace>,
    append: Option<String>,
    /// Instead of the three above: the title and text of this earlier version.
    version: Option<i64>,
    #[serde(default)]
    reason: String,
    #[serde(default)]
    manual_review: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Connections {
    id: Uuid,
    revision: i64,
    targets: Vec<Uuid>,
    reason: String,
}

/// `body` with the one passage replaced, or with `append` on a new line after its end. The line ends of the note stay.
fn changed(
    body: &str,
    replace: Option<Replace>,
    append: Option<String>,
) -> Result<String, ApiError> {
    let windows = body.contains("\r\n");
    let as_stored = |text: String| {
        if windows && !text.contains('\r') {
            text.replace('\n', "\r\n")
        } else {
            text
        }
    };
    if let Some(Replace { old, new }) = replace {
        if old.is_empty() {
            return Err(invalid());
        }
        let old = as_stored(old);
        let at = body
            .find(&old)
            .filter(|at| body.rfind(&old) == Some(*at))
            .ok_or(ApiError(StatusCode::CONFLICT, NOT_ONCE))?;
        return Ok(format!(
            "{}{}{}",
            &body[..at],
            as_stored(new),
            &body[at + old.len()..]
        ));
    }
    let text = as_stored(append.filter(|text| !text.is_empty()).ok_or_else(invalid)?);
    let end = body.trim_end_matches(['\r', '\n']);
    Ok(if end.is_empty() {
        text
    } else {
        format!("{end}{}{text}", if windows { "\r\n" } else { "\n" })
    })
}

/// The revision of `note` as it stands, for a change built from it: `read` is one it has had.
fn current(note: &Value, read: i64) -> Result<i64, ApiError> {
    note["revision"]
        .as_i64()
        .filter(|now| (1..=*now).contains(&read))
        .ok_or(CHANGED)
}

/// What a call asks of one note: the text it is to have afterwards.
struct Wanted {
    id: Uuid,
    revision: i64,
    title: String,
    body: String,
    /// Built here from the whole current note, not sent as a whole by the model.
    composed: bool,
    reason: String,
    manual_review: bool,
}

pub(crate) async fn propose(call: &mut ToolCall) -> Result<Value, ApiError> {
    let (edit, targets) = if call.name == "lumen_notes_propose_connections" {
        let args: Connections =
            serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
        if args.targets.is_empty()
            || args.targets.len() > 8
            || args.reason.is_empty()
            || args.reason.chars().count() > 2000
        {
            return Err(invalid());
        }
        let source = read_note(call, args.id).await?;
        let mut links = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for target in &args.targets {
            if !seen.insert(*target) {
                continue;
            }
            let target = read_note(call, *target).await?;
            let url = format!("/?document={}", target["id"].as_str().ok_or_else(invalid)?);
            if !source["body"].as_str().unwrap_or("").contains(&url) {
                let title = target["title"]
                    .as_str()
                    .unwrap_or("")
                    .replace('\\', "\\\\")
                    .replace('[', "\\[")
                    .replace(']', "\\]")
                    .replace('\n', " ");
                links.push(format!("- [{title}]({url})"));
            }
        }
        if links.is_empty() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Verknüpfungen bestehen bereits.",
            ));
        }
        crate::infrastructure_guides::note_scope(call, None, Some(args.id)).await?;
        (
            Wanted {
                id: args.id,
                revision: current(&source, args.revision)?,
                title: source["title"].as_str().unwrap_or("").into(),
                body: format!(
                    "{}\n\n{}",
                    source["body"]
                        .as_str()
                        .unwrap_or("")
                        .trim_end_matches(lumen_memory::unicode::whitespace),
                    links.join("\n")
                ),
                composed: true,
                reason: args.reason,
                manual_review: true,
            },
            args.targets,
        )
    } else {
        let args: Edit = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
        // Beside other words one of the two would be dropped without a word.
        if args.version.is_some()
            && (args.title.is_some()
                || args.body.is_some()
                || args.replace.is_some()
                || args.append.is_some())
        {
            return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, VERSION_ALONE));
        }
        // Before the note's text is looked at: whether a passage stands in it is its content.
        crate::infrastructure_guides::note_scope(call, None, Some(args.id)).await?;
        // A note only the chat lets her change: the text alone, proposed to her and saved there.
        if let Some(note) = crate::chat_note::only_in_run(call, args.id).await? {
            let now = note["body"].as_str().unwrap_or("");
            let revision = current(&note, args.revision)?;
            let body = match (args.body, args.replace, args.append) {
                // As a whole only what has been read as it stands now.
                (Some(body), None, None)
                    if revision == args.revision && now.chars().count() <= READ_PAGE =>
                {
                    body
                }
                (None, replace, append) if replace.is_some() != append.is_some() => {
                    changed(now, replace, append)?
                }
                _ => return Err(invalid()),
            };
            if args
                .title
                .is_some_and(|title| Some(title.as_str()) != note["title"].as_str())
            {
                return Err(crate::chat_note::NOT_HERS);
            }
            return crate::chat_note::propose(call, &note, body, &args.reason).await;
        }
        let (revision, title, body, composed) = match (args.body, args.replace, args.append) {
            // An earlier version again. Nobody typed its text, so its length asks no read of the whole.
            (None, None, None) if args.version.is_some() => {
                let note = read_note(call, args.id).await?;
                if note["revision"] != args.revision {
                    return Err(CHANGED);
                }
                let (title, body, whole): (String, String, bool) = sqlx::query_as(
                    "SELECT v.title,v.body,d.note_assets@>v.note_assets FROM note_versions v JOIN documents d ON d.id=v.document_id WHERE v.document_id=$1 AND v.revision=$2",
                )
                .bind(args.id)
                .bind(args.version)
                .fetch_optional(call.request.connection())
                .await?
                .ok_or(ApiError(StatusCode::NOT_FOUND, "Version nicht gefunden."))?;
                // A proposal carries title and text; pictures the note no longer has would stay missing.
                if !whole {
                    return Err(ApiError(StatusCode::CONFLICT, PICTURES_GONE));
                }
                (args.revision, title, body, true)
            }
            (Some(body), None, None) => {
                (args.revision, args.title.ok_or_else(invalid)?, body, false)
            }
            // A passage or an appendix holds on the note as it stands now: what was changed meanwhile stays.
            (None, replace, append) if replace.is_some() != append.is_some() => {
                let note = read_note(call, args.id).await?;
                let body = changed(note["body"].as_str().unwrap_or(""), replace, append)?;
                let title = args
                    .title
                    .unwrap_or_else(|| note["title"].as_str().unwrap_or("").into());
                (current(&note, args.revision)?, title, body, true)
            }
            _ => return Err(invalid()),
        };
        (
            Wanted {
                id: args.id,
                revision,
                title,
                body,
                composed,
                reason: args.reason,
                manual_review: args.manual_review,
            },
            vec![],
        )
    };
    if edit.revision < 1 {
        return Err(invalid());
    }
    let task = call.task_id().ok_or_else(invalid)?;
    // A saved Code tool proposes a note change only while its original device still holds
    // both the memory and the notes area.
    let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
        .bind(task)
        .fetch_one(call.request.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    if tool {
        let device: Option<Uuid> =
            sqlx::query_scalar("SELECT tool_device_id FROM tasks WHERE id=$1")
                .bind(task)
                .fetch_one(call.request.connection())
                .await?;
        for area in ["memory", "notes"] {
            sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
                .bind(device.ok_or_else(invalid)?)
                .bind(area)
                .execute(call.request.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, TARGET_DENIED))?;
        }
    }
    crate::memory_proposals::create(
        &mut call.request,
        task,
        crate::memory_proposals::Proposal {
            operation: "remember".into(),
            memory_meta: None,
            document_id: Some(edit.id),
            document_revision: edit.revision,
            title: edit.title,
            body: edit.body,
            reason: edit.reason,
            manual_review: edit.manual_review,
            related_notes: targets,
            composed: edit.composed,
        },
    )
    .await
}
