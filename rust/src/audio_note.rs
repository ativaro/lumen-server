//! Audio Studio and its neighbours: a recording's text (or the model's summary of it) becomes a new
//! note in Lumen Notes below a link back to the recording, and a recording names the notes and
//! projects it is part of. The note is a copy; the recording and its text stay where they are.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    audio_media::{APP, authorize, begin},
    audio_records::{load, row},
    document_write::{Write, create_in},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

/// Notes and projects are outside the Audio Studio's own app session: browser, or Mobile with these areas.
const AREAS: &[&str] = &["tasks", "media", "notes", "projects"];

async fn open(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = begin(db, headers, method, Some(AREAS)).await?;
    if matches!(tx.session.device, Device::Desktop { .. }) {
        return Err(APP);
    }
    authorize(&mut tx, db.origin()).await?;
    Ok(tx)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Note {
    revision: i64,
    request_id: Uuid,
    /// A completed summary of this person (Audio Studio „Zusammenfassen“); without it the text.
    #[serde(default)]
    summary: Option<Uuid>,
    #[serde(default)]
    marks: bool,
    #[serde(default)]
    collection: String,
}

/// `?app=media&record=…`: the link that opens the recording, also how a note names its recording.
fn link(record: Uuid) -> String {
    format!("?app=media&record={record}")
}

/// Markdown link text: brackets and backslashes stay literal.
fn literal(text: &str) -> String {
    text.chars()
        .flat_map(|c| match c {
            '[' | ']' | '\\' => vec!['\\', c],
            _ => vec![c],
        })
        .collect()
}

/// Each `[mm:ss]` that is not already a link becomes a link to that place in the recording, or,
/// without `marks`, disappears together with the space after it.
fn places(content: &str, record: Uuid, marks: bool) -> String {
    let mut out = String::with_capacity(content.len());
    let mut rest = content;
    while let Some(at) = rest.find('[') {
        out.push_str(&rest[..at]);
        let tail = &rest[at..];
        let mark = tail.find(']').and_then(|end| {
            let (minutes, seconds) = tail[1..end].split_once(':')?;
            let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
            if !(digits(minutes) && minutes.len() <= 3 && seconds.len() == 2 && digits(seconds)) {
                return None;
            }
            Some((
                end + 1,
                minutes.parse::<u64>().ok()? * 60 + seconds.parse::<u64>().ok()?,
            ))
        });
        match mark {
            Some((length, _)) if tail[length..].starts_with('(') => {
                out.push_str(&tail[..length]);
                rest = &tail[length..];
            }
            Some((length, second)) if marks => {
                out.push_str(&format!("{}({}&t={second})", &tail[..length], link(record)));
                rest = &tail[length..];
            }
            Some((length, _)) => rest = tail[length..].strip_prefix(' ').unwrap_or(&tail[length..]),
            None => {
                out.push('[');
                rest = &tail[1..];
            }
        }
    }
    out.push_str(rest);
    out
}

/// The note: where it comes from, then the content.
fn compose(record: Uuid, title: &str, created: &str, content: &str, marks: bool) -> String {
    let day = created
        .get(..10)
        .and_then(|d| {
            Some(format!(
                "{}.{}.{}",
                d.get(8..10)?,
                d.get(5..7)?,
                d.get(..4)?
            ))
        })
        .unwrap_or_default();
    format!(
        "Aus der Aufnahme [„{}“]({}) vom {day}\n\n{}\n",
        literal(title),
        link(record),
        places(content.trim(), record, marks)
    )
}

pub(crate) async fn note(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    open(&db, request.headers(), request.method())
        .await?
        .commit()
        .await?;
    let (headers, value, _slot) = crate::notes::body(request, 16 * 1024).await?;
    let body: Note = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = open(&db, &headers, &Method::POST).await?;
    let stored = row(&mut tx, id, false).await?;
    let record = load(&mut tx, &stored, db.origin()).await?;
    if record["revision"].as_i64() != Some(body.revision) || record["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Aufnahme wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    let title = record["title"].as_str().unwrap_or_default();
    // The note may be named after the summary; its first line always names the recording.
    let (name, content) = match body.summary {
        Some(task) => {
            let result: Option<String> = sqlx::query_scalar("SELECT result FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND (kind IN ('radio_script','meeting_summary') OR jsonb_exists(engine_trace,'audio')) AND state='completed' AND NOT dismissed")
                .bind(task).fetch_optional(tx.connection()).await?.flatten();
            let result = result.filter(|r| !r.trim().is_empty()).ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Die Zusammenfassung wurde nicht gefunden.",
            ))?;
            (
                format!(
                    "{} – Zusammenfassung",
                    title.chars().take(180).collect::<String>()
                ),
                result,
            )
        }
        None => (
            title.to_owned(),
            record["text"].as_str().unwrap_or_default().to_owned(),
        ),
    };
    if content.trim().is_empty() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zu dieser Aufnahme gibt es noch keinen Text.",
        ));
    }
    let marks = body.marks && !record["recording"].is_null();
    let created = record["created"].as_str().unwrap_or_default();
    let mut text = compose(id, title, created, &content, marks);
    // A very long text with a link at every place would not fit a note: then it goes without them.
    if marks && text.chars().count() > crate::audio_records::TEXT {
        text = compose(id, title, created, &content, false);
    }
    let english = crate::english::chosen(&mut tx).await?;
    let (name, text) = (
        crate::english::say(english, &name),
        crate::english::say(english, &text),
    );
    // The note is a copy the server makes of a transcript or of a summary of it: the request names the recording, not
    // the words, so they do not pass her eyes (what stands in a recording is not hers).
    crate::outflow::stamp_foreign(tx.connection(), true).await?;
    let write = Write::parse(
        json!({"operation_id":Uuid::new_v5(&id, body.request_id.as_bytes()),"kind":"note","title":name,"body":text,"collection":body.collection}),
        true,
    )?;
    let (note, _) = create_in(&mut tx, write).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"id":note["id"],"title":note["title"],"revision":note["revision"],"collection":note["collection"]}),
    ))
}

/// The notes that link back to this recording and the projects that hold its sound file, as far as
/// this person may see them.
pub(crate) async fn links(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = open(&db, &headers, &Method::GET).await?;
    let stored = row(&mut tx, id, false).await?;
    let record = load(&mut tx, &stored, db.origin()).await?;
    // a substring scan of the person's notes; an index or a link table once notes run into thousands.
    let notes: Vec<sqlx::types::Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title) FROM documents WHERE kind='note' AND NOT deleted AND strpos(body,$1)>0 ORDER BY updated DESC,id LIMIT 20")
        .bind(format!("({})", link(id))).fetch_all(tx.connection()).await?;
    let projects: Vec<sqlx::types::Json<Value>> = match record["recording"].as_str().and_then(|r| Uuid::parse_str(r).ok()) {
        None => vec![],
        Some(file) => sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'title',c.title,'revision',c.revision) FROM project_collections c WHERE NOT c.archived AND EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE l.project_id=c.id AND l.kind='file' AND f.id=$1) ORDER BY c.title,c.id LIMIT 20")
            .bind(file).fetch_all(tx.connection()).await?,
    };
    tx.commit().await?;
    Ok(Json(json!({
        "notes": notes.into_iter().map(|n| n.0).collect::<Vec<_>>(),
        "projects": projects.into_iter().map(|p| p.0).collect::<Vec<_>>(),
    })))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places_link_back_or_disappear() {
        let id = Uuid::nil();
        let text = "[00:05] Hallo\n\n[01:01] Weiter mit [x] und [12:3] und [02:30](schon) [1:02]";
        assert_eq!(
            places(text, id, true),
            format!(
                "[00:05]({0}&t=5) Hallo\n\n[01:01]({0}&t=61) Weiter mit [x] und [12:3] und [02:30](schon) [1:02]({0}&t=62)",
                link(id)
            )
        );
        assert_eq!(
            places(text, id, false),
            "Hallo\n\nWeiter mit [x] und [12:3] und [02:30](schon) "
        );
        assert_eq!(places("[", id, true), "[");
        assert_eq!(places("ohne [Klammer", id, false), "ohne [Klammer");
    }

    #[test]
    fn the_note_names_its_recording() {
        let id = Uuid::nil();
        assert_eq!(
            compose(
                id,
                "Plan [neu]",
                "2026-11-30T05:12:00Z",
                "  [00:01] Ja ",
                true
            ),
            format!(
                "Aus der Aufnahme [„Plan \\[neu\\]“]({0}) vom 30.11.2026\n\n[00:01]({0}&t=1) Ja\n",
                link(id)
            )
        );
    }
}
