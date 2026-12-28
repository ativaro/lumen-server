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
use serde_json::{Value, json};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Schritt ist inzwischen anders entschieden worden.",
);

pub(crate) const UNCLEAR: &str = "Das Postfach hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal.";
/// The mailbox did not let us in: the steps of the same mailbox need not be tried (`acts::undo_card`).
pub(crate) const UNREACHED: &str = "Das Postfach war nicht erreichbar; nichts wurde geändert.";

/// A refused try is over. The next one needs its own receipt and the revision left by later reversals.
pub(crate) async fn inverse(
    tx: &mut crate::access::RequestTransaction,
    row: &Value,
    id: Uuid,
) -> Result<crate::mail_actions::Action, ApiError> {
    let refused = row["undo"]["refused"].as_u64().unwrap_or(0);
    let mut change = Change::from_step(&row["undo"]["change"])?;
    change.revision = crate::acts::chain_back(tx, row, change.revision).await?;
    change.action(Uuid::new_v5(&id, format!("back{refused}").as_bytes()))
}

/// Takes a done change of a mail back. The state is already `undoing` and committed.
pub(crate) async fn undo(db: &Database, who: Who, id: Uuid) -> Result<Value, ApiError> {
    let mut tx = crate::acts_house::begin(db, &who).await?;
    let row = crate::acts::act(&mut tx, id, false)
        .await?
        .ok_or_else(invalid)?;
    if row["state"] != "undoing" {
        return Err(CHANGED);
    }
    let prepared = inverse(&mut tx, &row, id).await;
    tx.commit().await?;
    let mailbox = match &who {
        Who::Session(headers) => Principal::Inbox(headers),
        Who::Actor(actor) => Principal::Actor(*actor),
    };
    let outcome = async { crate::mail_actions::perform(db, mailbox, prepared?).await }.await;
    settle(db, &who, id, &row, outcome).await
}

pub(crate) async fn settle(
    db: &Database,
    who: &Who,
    id: Uuid,
    row: &Value,
    outcome: Result<Value, ApiError>,
) -> Result<Value, ApiError> {
    let unreached = matches!(&outcome, Ok(receipt) if receipt["unreached"] == true);
    // What she is told of a refusal (`acts::refused`); the words of the mailbox stay with the step.
    let mut why = "Zurücknehmen ist nicht gelungen; nichts wurde geändert.";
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
        Ok(receipt) if receipt["state"] == "rejected" => {
            let mut undo = row["undo"].clone();
            undo["refused"] = json!(undo["refused"].as_u64().unwrap_or(0) + 1);
            (
                "done",
                Some(undo),
                receipt["detail"].as_str().unwrap_or("").to_owned(),
            )
        }
        Err(error) if error.0.is_client_error() || error.0 == StatusCode::SERVICE_UNAVAILABLE => {
            why = crate::acts::refused(error.1);
            ("done", None, why.to_owned())
        }
        _ => ("undo_failed", None, UNCLEAR.to_owned()),
    };
    let value =
        crate::acts::settle_outside(db, who, id, state, &row["result"], undo.as_ref(), &error)
            .await?;
    if state == "done" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            if unreached { UNREACHED } else { why },
        ));
    }
    Ok(value)
}
