//! The way back of a change of a mail in the mailbox itself (read, star, move) that `lumen_inbox_change` made as a held
//! step (`acts::way_back`, the operation `mail_change`). It reaches outside the database, so the receipt commits first
//! (state `undoing`): refused before the mailbox is asked, nothing changed; unclear afterwards, it is never repeated.
//! The mailbox's own receipt (`mail_actions`) carries the identity of the step, so a retry finds it.
use crate::{
    access::Database,
    acts_house::Principal as Who,
    api::{ApiError, invalid},
    inbox_change::Change,
    mail_folders::Principal,
};
use axum::http::StatusCode;
use serde_json::Value;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Schritt ist inzwischen anders entschieden worden.",
);

/// Takes a done change of a mail back. The state is already `undoing` and committed.
pub(crate) async fn undo(db: &Database, who: Who, id: Uuid) -> Result<Value, ApiError> {
    let mut tx = crate::acts_house::begin(db, &who).await?;
    let row = crate::acts::act(&mut tx, id, false)
        .await?
        .ok_or_else(invalid)?;
    if row["state"] != "undoing" {
        return Err(CHANGED);
    }
    // What the mail looks like before the change is what taking it back restores. Where the steps made after it on the
    // same card were taken back again, the mail stands at what they left.
    let prepared = async {
        let mut change = Change::from_step(&row["undo"]["change"])?;
        change.revision = crate::acts::chain_back(&mut tx, &row, change.revision).await?;
        let action = change.action(Uuid::new_v5(&id, b"back"))?;
        Ok::<_, ApiError>(action)
    }
    .await;
    tx.commit().await?;
    let mailbox = match &who {
        Who::Session(headers) => Principal::Inbox(headers),
        Who::Actor(actor) => Principal::Actor(*actor),
    };
    let outcome = async { crate::mail_actions::perform(db, mailbox, prepared?).await }.await;
    let (state, undo, error) = match outcome {
        Ok(receipt) if receipt["state"] == "accepted" => {
            // A step of a tool passes on where the mail stands now to the steps before it (`chain_back`).
            let mut kept = None;
            if row["undo"]["target"].is_string() {
                let mail = crate::inbox_change::mail(&receipt);
                let mut undo = row["undo"].clone();
                undo["after"] = mail["reference_revision"].clone();
                kept = Some(undo);
            }
            ("undone", kept, String::new())
        }
        // Refused before the mailbox changed anything: the step is done still, a way back is still open.
        Ok(receipt) if receipt["state"] == "rejected" => (
            "done",
            None,
            receipt["detail"].as_str().unwrap_or("").to_owned(),
        ),
        Err(error) if error.0.is_client_error() || error.0 == StatusCode::SERVICE_UNAVAILABLE => (
            "done",
            None,
            if error.0 == StatusCode::CONFLICT {
                "Inzwischen geändert. Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so.".to_owned()
            } else {
                error.1.to_owned()
            },
        ),
        _ => (
            "undo_failed",
            None,
            "Das Postfach hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal."
                .to_owned(),
        ),
    };
    let mut tx = crate::acts_house::begin(db, &who).await?;
    let value =
        crate::acts::settle(&mut tx, id, state, &row["result"], undo.as_ref(), &error).await?;
    tx.commit().await?;
    if state == "done" {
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
