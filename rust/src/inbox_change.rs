//! One change of a mail in the mailbox itself: read or unread, the Favorit star, a move to another folder.
//! The tool `lumen_inbox_change` of a conversation and the step `mail_change` of a run nobody watches
//! (`acts_mail`) take it the same way: through the Inbox's own receipt (`mail_actions::perform`), which is
//! written before the mailbox is asked and never repeats an outcome that stayed unclear. Nothing is sent or
//! deleted here, and the server decides nothing: the model names the one change.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    mail_actions::{Action, Selection},
    mail_folders::Principal,
};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use uuid::Uuid;

/// The change as the model names it. `folder` is the folder identity of `lumen_inbox_folders`, and only
/// for a move.
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Change {
    pub message_id: Uuid,
    pub revision: i64,
    pub action: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub folder: Option<String>,
    /// Of a Gmail way back only: the folder the move put the mail in, whose label it leaves again.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}

impl Change {
    /// A stored step has its kind next to these fields.
    pub(crate) fn from_step(step: &Value) -> Result<Self, ApiError> {
        let mut fields = step.clone();
        fields.as_object_mut().ok_or_else(invalid)?.remove("kind");
        serde_json::from_value(fields).map_err(|_| invalid())
    }

    /// The change as the Inbox takes it, with the identity of its receipt.
    pub(crate) fn action(&self, operation: Uuid) -> Result<Action, ApiError> {
        let moving = self.action == "move";
        if self.revision < 1
            || !matches!(
                self.action.as_str(),
                "read" | "unread" | "star" | "unstar" | "move"
            )
            || moving != self.folder.is_some()
        {
            return Err(invalid());
        }
        if let Some(folder) = &self.folder {
            crate::mail_transport::mailbox_name(folder)?;
        }
        Ok(Action {
            operation_id: operation,
            messages: vec![Selection {
                id: self.message_id,
                revision: self.revision,
            }],
            action: self.action.clone(),
            destination: self.folder.clone(),
            source: self.source.clone().filter(|_| moving),
        })
    }

    /// What taking this change back is, for a mail that stood as `before` and has `revision` now.
    pub(crate) fn inverse(&self, before: &Value, revision: i64) -> Self {
        let (action, folder) = match self.action.as_str() {
            "read" | "unread" => (
                if before["unread"] == true {
                    "unread"
                } else {
                    "read"
                },
                None,
            ),
            "star" | "unstar" => (
                if before["favorite"] == true {
                    "star"
                } else {
                    "unstar"
                },
                None,
            ),
            _ => ("move", before["folder"].as_str().map(str::to_owned)),
        };
        Self {
            message_id: self.message_id,
            revision,
            action: action.into(),
            folder,
            source: self.folder.clone().filter(|_| before["gmail"] == true),
        }
    }
}

/// The mail as one change left it.
pub(crate) fn mail(receipt: &Value) -> Value {
    let row = &receipt["results"][0];
    json!({"reference_id":row["reference_id"],"reference_revision":row["reference_revision"],
        "folder":row["folder"],"favorite":row["favorite"],"unread":row["unread"]})
}

/// What the model learns of its change: how it ended and the mail as it stands now.
fn told(receipt: &Value) -> Value {
    let note = match receipt["state"].as_str() {
        Some("accepted") => {
            "Die Mail ist im Postfach geändert. Weitere Änderungen nur mit der neuen reference_revision."
        }
        Some("uncertain") => {
            "Ob sich etwas geändert hat, ist unklar. Lumen versucht es nicht noch einmal. Lies die Mail neu, bevor du etwas darüber sagst."
        }
        _ => "Nichts wurde geändert.",
    };
    let mut value = mail(receipt);
    value["state"] = receipt["state"].clone();
    value["detail"] = receipt["detail"].clone();
    value["note"] = json!(note);
    value
}

/// What the Inbox says of a mail that changed since the call was made.
const STALE: &str = "Nachricht inzwischen geändert. Bitte neu laden.";

/// `lumen_inbox_change` in a conversation the person watches, and in a run nobody watches at the level of the area mail
/// (`acts::offered`, `acts::hold`). Held, after foreign content or by her level, it waits as a step and runs here on her
/// yes, as the same tool: then it brings the change that takes it back (`acts::way_back`), and what the mailbox did not
/// do is no step done.
pub(crate) async fn tool(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    crate::acts::staged(
        db,
        call,
        operation,
        |_, call| Box::pin(prepare(call, operation)),
        |call, plan| deliver(db, call, proof, plan),
    )
    .await
}

struct Plan {
    change: Change,
    before: Value,
    action: Action,
    prepared: crate::mail_actions::Prepared,
}
async fn prepare(call: &mut ToolCall, operation: Option<Uuid>) -> Result<Plan, ApiError> {
    let mut change: Change =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let operation = operation.ok_or_else(invalid)?;
    // On her yes: the mail as the steps before it on the card left it, and as it stands before this change.
    let allowed = call.allowed();
    let mut before = Value::Null;
    if allowed {
        change.revision = crate::acts::chain(call, change.message_id, change.revision)
            .await?
            .0;
    }
    let action = change.action(operation)?;
    let prepared = crate::mail_actions::prepare(&mut call.request, &action).await?;
    if allowed {
        // Reuse the selection locked FOR UPDATE. A replay with no remaining selection took no message lock.
        let replay;
        let old = match prepared.selected() {
            Some(row) => row,
            None => {
                replay =
                    crate::inbox_messages::reference(&mut call.request, change.message_id, true)
                        .await?;
                &replay
            }
        };
        let account = old["account_id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or_else(invalid)?;
        before = json!({"unread":old["metadata"]["unread"].as_bool().unwrap_or(false),
            "favorite":old["favorite"].as_bool().unwrap_or(false),"folder":old["folder"],
            "gmail":crate::mail_google::carries(&mut call.request, account).await?});
    }
    Ok(Plan {
        change,
        before,
        action,
        prepared,
    })
}

async fn deliver(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
    plan: Plan,
) -> Result<Value, ApiError> {
    let Plan {
        change,
        before,
        action,
        prepared,
    } = plan;
    let allowed = call.allowed();
    prepared.accounts(&mut call.request).await?;
    call.release().await?;
    let receipt =
        crate::mail_actions::deliver(db, Principal::Call(proof), action, prepared).await?;
    if !allowed {
        return Ok(told(&receipt));
    }
    match receipt["state"].as_str() {
        Some("accepted") => {
            let revision = mail(&receipt)["reference_revision"]
                .as_i64()
                .ok_or_else(invalid)?;
            let mut value = told(&receipt);
            crate::acts::way_back(true, &mut value, |_| {
                json!({"op":"mail_change","change":change.inverse(&before, revision),
                    "target":change.message_id,"from":change.revision,"to":revision})
            });
            Ok(value)
        }
        // Refused before the mailbox changed anything: the step failed.
        Some("rejected") => Err(ApiError(
            StatusCode::CONFLICT,
            [STALE, crate::mail_google::ONLY_HER.1]
                .into_iter()
                .find(|why| receipt["detail"] == *why)
                .unwrap_or("Nichts wurde geändert."),
        )),
        // Unclear whether the mailbox changed anything: never repeated.
        _ => Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Das Postfach hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal.",
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn change(action: &str, folder: Option<&str>) -> Change {
        Change {
            message_id: Uuid::nil(),
            revision: 3,
            action: action.into(),
            folder: folder.map(str::to_owned),
            source: None,
        }
    }

    #[test]
    fn only_a_move_names_a_folder_and_only_the_five_changes_exist() {
        for action in ["read", "unread", "star", "unstar"] {
            assert!(change(action, None).action(Uuid::nil()).is_ok(), "{action}");
            assert!(
                change(action, Some("QXJjaGl2ZQ"))
                    .action(Uuid::nil())
                    .is_err()
            );
        }
        assert!(
            change("move", Some("QXJjaGl2ZQ"))
                .action(Uuid::nil())
                .is_ok()
        );
        assert!(change("move", None).action(Uuid::nil()).is_err());
        assert!(change("move", Some("***")).action(Uuid::nil()).is_err());
        for other in ["delete", "trash", "send", "archive", "flag", ""] {
            assert!(change(other, None).action(Uuid::nil()).is_err(), "{other}");
        }
        let mut stale = change("read", None);
        stale.revision = 0;
        assert!(stale.action(Uuid::nil()).is_err());
    }

    #[test]
    fn the_way_back_restores_what_stood_before_and_nothing_else() {
        let before = json!({"unread":true,"favorite":false,"folder":"SU5CT1g"});
        let back = |action: &str| change(action, None).inverse(&before, 9);
        assert_eq!(back("read").action, "unread");
        assert_eq!(back("unread").action, "unread");
        assert_eq!(back("star").action, "unstar");
        assert_eq!(back("unstar").action, "unstar");
        let moved = change("move", Some("QXJjaGl2ZQ")).inverse(&before, 9);
        assert_eq!(moved.source, None);
        let mut labelled = before.clone();
        labelled["gmail"] = json!(true);
        let back_in_gmail = change("move", Some("QXJjaGl2ZQ")).inverse(&labelled, 9);
        assert_eq!(back_in_gmail.source.as_deref(), Some("QXJjaGl2ZQ"));
        assert_eq!(
            (
                moved.action.as_str(),
                moved.folder.as_deref(),
                moved.revision
            ),
            ("move", Some("SU5CT1g"), 9)
        );
        assert!(moved.action(Uuid::nil()).is_ok());
    }

    #[test]
    fn a_stored_step_reads_without_its_kind() {
        let step =
            json!({"kind":"mail_change","message_id":Uuid::nil(),"revision":2,"action":"star"});
        let change = Change::from_step(&step).ok().unwrap();
        assert_eq!((change.action.as_str(), change.revision), ("star", 2));
        assert!(Change::from_step(&json!({"kind":"mail_change","message_id":Uuid::nil(),"revision":2,"action":"star","why":"x"})).is_err());
    }
}
