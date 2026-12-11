//! The step `mail_change` of „Lumen handelt“: one change of a mail in the mailbox itself (read, star, move).
//! Like the house it reaches outside the database, so the receipt commits first (state `executing` or
//! `undoing`): refused before the mailbox is asked, nothing changed; unclear afterwards, it is never repeated.
//! The mailbox's own receipt (`mail_actions`) carries the identity of the step, so a retry finds it.
use crate::{
    access::Database,
    acts_house::Principal as Who,
    api::{ApiError, invalid},
    inbox_change::Change,
    mail_folders::Principal,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Schritt ist inzwischen anders entschieden worden.",
);

/// Takes a stored `mail_change` step (`back` false) or takes it back. The state is already `executing` or
/// `undoing` and committed.
pub(crate) async fn run(db: &Database, who: Who, id: Uuid, back: bool) -> Result<Value, ApiError> {
    let mut tx = crate::acts_house::begin(db, &who).await?;
    let row = crate::acts::act(&mut tx, id, false)
        .await?
        .ok_or_else(invalid)?;
    if row["state"] != if back { "undoing" } else { "executing" } {
        return Err(CHANGED);
    }
    // What the mail looks like before the change is what taking it back restores.
    let prepared = async {
        if back {
            let change = Change::from_step(&row["undo"]["change"])?;
            Ok::<_, ApiError>((change, Uuid::new_v5(&id, b"back"), Value::Null))
        } else {
            let change = Change::from_step(&row["step"])?;
            let old = crate::inbox_messages::reference(&mut tx, change.message_id, false).await?;
            let before = json!({"unread":old["metadata"]["unread"].as_bool().unwrap_or(false),
                "favorite":old["favorite"].as_bool().unwrap_or(false),"folder":old["folder"]});
            Ok((change, id, before))
        }
    }
    .await;
    tx.commit().await?;
    let mailbox = match &who {
        Who::Session(headers) => Principal::Inbox(headers),
        Who::Actor(actor) => Principal::Actor(*actor),
    };
    let mut asked = None;
    let outcome = async {
        let (change, operation, before) = prepared?;
        let action = change.action(operation)?;
        asked = Some((change, before));
        crate::mail_actions::perform(db, mailbox, action).await
    }
    .await;
    let (state, result, undo, error) = match (outcome, asked) {
        (Ok(receipt), Some((change, before))) if receipt["state"] == "accepted" => {
            let mail = crate::inbox_change::mail(&receipt);
            if back {
                ("undone", row["result"].clone(), None, String::new())
            } else {
                let revision = mail["reference_revision"].as_i64().ok_or_else(invalid)?;
                let inverse = change.inverse(&before, revision);
                ("done", mail, Some(json!({"change":inverse})), String::new())
            }
        }
        // Refused before the mailbox changed anything: a step failed, a way back is still open.
        (Ok(receipt), _) if receipt["state"] == "rejected" => (
            if back { "done" } else { "failed" },
            row["result"].clone(),
            None,
            receipt["detail"].as_str().unwrap_or("").to_owned(),
        ),
        (Err(error), _)
            if error.0.is_client_error() || error.0 == StatusCode::SERVICE_UNAVAILABLE =>
        {
            let text = if back && error.0 == StatusCode::CONFLICT {
                "Inzwischen geändert. Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so."
            } else {
                error.1
            };
            (
                if back { "done" } else { "failed" },
                row["result"].clone(),
                None,
                text.to_owned(),
            )
        }
        _ => (
            if back { "undo_failed" } else { "uncertain" },
            row["result"].clone(),
            None,
            "Das Postfach hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal."
                .to_owned(),
        ),
    };
    let mut tx = crate::acts_house::begin(db, &who).await?;
    let value = crate::acts::settle(&mut tx, id, state, &result, undo.as_ref(), &error).await?;
    tx.commit().await?;
    if back && state == "done" {
        return Err(ApiError(StatusCode::CONFLICT, error_text(&error)));
    }
    Ok(value)
}

/// The answer of a refused „Zurücknehmen“: the reason, as `acts::undo` words it for a step that stays.
fn error_text(error: &str) -> &'static str {
    if error.starts_with("Inzwischen geändert") {
        "Inzwischen geändert. Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so."
    } else {
        "Zurücknehmen ist nicht gelungen; nichts wurde geändert."
    }
}
