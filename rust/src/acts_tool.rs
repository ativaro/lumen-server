//! The step `tool` of „Lumen handelt“: any other change of a run she watches, held after foreign content (`acts::hold`)
//! and made on her yes as the tool itself, in the call's own way (`tool::execute_with`, with the step as its proof).
//! Like the house and the mailbox it reaches outside the transaction of her yes, so the receipt commits first (state
//! `executing`): refused before the tool changed anything, it failed; unclear afterwards, it is never repeated. The step's
//! id is the call's receipt, so a tool that finds its retry key finds what it made. A tool with a way back hands it over
//! with its answer (`acts::way_back`, the key `_undo`): it is kept with the step and never part of what the step shows.
use crate::{
    access::Database,
    acts_house::Principal as Who,
    api::{ApiError, invalid},
};
use serde_json::{Value, json};
use std::{future::Future, pin::Pin, time::Duration};
use uuid::Uuid;

/// The longest any tool waits (`tool_dispatch::mode`: the PDF export).
const WAIT: Duration = Duration::from_secs(420);
/// What stays of the tool's answer in the step: enough to show, never the whole of a large one.
const KEPT: usize = 32 * 1024;

/// Makes a stored `tool` step whose state is already `executing` and committed, and records the outcome. The tools reach
/// this function (`acts::hold`) and it reaches them: it states its future, which ends the circle.
pub(crate) fn run(
    db: &Database,
    who: Who,
    id: Uuid,
) -> Pin<Box<dyn Future<Output = Result<Value, ApiError>> + Send + '_>> {
    Box::pin(async move {
        let proof = serde_json::to_vec(&json!({"act":id})).map_err(|_| invalid())?;
        let (state, result, undo, error) =
            match tokio::time::timeout(WAIT, crate::tool::execute_with(db, &proof, false)).await {
                Ok(Ok((mut value, _))) => {
                    // Taken out before the size is judged: a large answer keeps its way back, and no answer shows it.
                    let undo = value
                        .as_object_mut()
                        .and_then(|answer| answer.remove("_undo"))
                        .filter(|undo| {
                            undo["op"]
                                .as_str()
                                .is_some_and(|way| crate::acts::WAYS.contains(&way))
                        });
                    if serde_json::to_vec(&value).is_ok_and(|v| v.len() <= KEPT) {
                        ("done", value, undo, String::new())
                    } else {
                        ("done", json!({}), undo, String::new())
                    }
                }
                // Refused before the tool changed anything: its transaction ended with the refusal.
                Ok(Err(error)) if error.0.is_client_error() => {
                    ("failed", json!({}), None, error.1.to_owned())
                }
                // Unclear whether the tool changed something: never repeated.
                _ => ("uncertain", json!({}), None, String::new()),
            };
        let mut tx = crate::acts_house::begin(db, &who).await?;
        let row = crate::acts::settle(&mut tx, id, state, &result, undo.as_ref(), &error).await?;
        // What it made leads back to the message the run is about.
        if state == "done"
            && let Some(made) = undo.as_ref().map(|undo| &undo["made"])
        {
            crate::chat_links::made_by_step(&mut tx, id, made).await?;
        }
        tx.commit().await?;
        Ok(row)
    })
}
