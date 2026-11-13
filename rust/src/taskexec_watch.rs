//! taskexec: an opt-in observation run. Its sources, fences, preparations and completion
//! belong to the API process (which also holds live Vault grants); this body reaches them
//! through the signed routine operation and only orchestrates the model exchanges.
use crate::{
    access::Database,
    api::ApiError,
    file_upload::python_json,
    taskexec_engine::{self as engine, Failure, Guard, Run},
    worker::clock::routine_call,
};
use serde_json::{Value, json};
use uuid::Uuid;

#[derive(Clone, Copy)]
pub(crate) struct Watch {
    pub task: Uuid,
    pub generation: i32,
}

/// Refusals of the observation owner are fixed, bounded user texts.
pub(crate) fn told(error: ApiError) -> Failure {
    Failure::Shown(error.1.to_owned())
}

impl Watch {
    async fn call(
        &self,
        operation: &str,
        extra: Value,
        payload: Option<&Value>,
    ) -> Result<Value, ApiError> {
        let mut request =
            json!({"operation":operation,"task":self.task,"generation":self.generation});
        if let (Some(request), Some(extra)) = (request.as_object_mut(), extra.as_object()) {
            request.extend(extra.clone());
        }
        routine_call(request, payload, 275).await
    }

    pub(crate) async fn check(&self) -> Result<(), Failure> {
        self.call("check", json!({}), None)
            .await
            .map(|_| ())
            .map_err(told)
    }

    /// The observed facts and the guard that binds later preparations to this exact view.
    pub(crate) async fn context(&self) -> Result<(Value, String), Failure> {
        let watched = self.call("context", json!({}), None).await.map_err(told)?;
        let guard = watched["feedback_guard"].as_str().ok_or(Failure::Other)?;
        Ok((watched["context"].clone(), guard.to_owned()))
    }

    /// The preparations this topic may create, and the tools that create them.
    pub(crate) async fn permissions(&self) -> Result<Value, ApiError> {
        self.call("permissions", json!({}), None).await
    }

    /// One permitted preparation (a note or a mail draft), bound to the observed view.
    pub(crate) async fn prepare(
        &self,
        call: Uuid,
        guard: &str,
        name: &str,
        arguments: &Value,
    ) -> Result<Value, ApiError> {
        self.call(
            "prepare",
            json!({"call":call,"feedback_guard":guard}),
            Some(&json!({"name":name,"arguments":arguments})),
        )
        .await
    }

    pub(crate) async fn complete(&self, evaluation: &str) -> Result<bool, ApiError> {
        let done = self
            .call(
                "complete",
                json!({}),
                Some(&json!({ "result": evaluation })),
            )
            .await?;
        Ok(done["completed"] == true)
    }

    pub(crate) async fn fail(&self, message: &str) -> Result<(), ApiError> {
        let text: String = message
            .chars()
            .take(300)
            .collect::<String>()
            .replace('\0', "\u{fffd}");
        self.call("fail", json!({}), Some(&json!({ "error": text })))
            .await
            .map(|_| ())
    }
}

/// The citable sources of an observation, as the result check expects them.
fn cited(sources: &Value) -> Vec<Value> {
    sources
        .as_array()
        .into_iter()
        .flatten()
        .map(|row| {
            json!({"id":row["id"],"kind":row.get("kind").cloned().unwrap_or(json!("note")),
                "revision":row["revision"],"body":row["body"],
                "anchor_id":row.get("anchor_id").filter(|v| !v.is_null()),
                "connection_id":row.get("connection_id").filter(|v| !v.is_null())})
        })
        .collect()
}

/// The evaluation of a finished exchange, with every finding backed by exact current evidence.
pub(crate) fn parse(text: &str, sources: &Value) -> Result<Value, Failure> {
    crate::observation_result::checked(
        json!({"operation":"evaluate","raw":text,"sources":cited(sources)}),
    )
    .map_err(told)
}

/// Sources changed since the last view: let the model compare, keep only what is still
/// supported, and learn whether new private preparation is warranted.
pub(crate) async fn review(
    db: &Database,
    run: &Run<'_>,
    observed: &Value,
    guard: &impl Guard,
) -> Result<(String, Option<String>), Failure> {
    let contract = engine::contract();
    let mut prompt = format!(
        "{}{}\nCompare the current facts with the previously seen sources and feedback, relative to the user's goal. Source revisions alone do not make something actionable. Preserve still relevant existing findings under their stable keys. For a new finding identify what changed for the user. note_changes highlights additions from the currently authorized note; a removed-word count is not evidence of what was removed. Only request new preparation when the user's objective requires additional work. If nothing actionable remains, return empty findings and a null preparation reason.",
        run.prompt,
        contract["watch_instruction"].as_str().unwrap_or("")
    );
    let context = python_json(observed);
    let feedback: Vec<Value> = observed["previous_feedback"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|item| json!({"key":item["key"],"active":item["active"]}))
        .collect();
    for attempt in 0..2 {
        guard.check().await?;
        let asked = Run {
            task: run.task,
            actor: run.actor,
            generation: run.generation,
            title: run.title,
            prompt: &prompt,
            model: run.model,
            persona_choice: run.persona_choice,
            structured_schema: Some(&contract["watch_review_schema"]),
            routine: run.routine,
            watch: run.watch,
            ..Default::default()
        };
        let reviewed = match engine::respond(db, &asked, &context, guard).await {
            Ok(raw) => crate::observation_result::checked(json!({"operation":"review","raw":raw,
                "sources":cited(&observed["sources"]),"feedback":feedback}))
            .map_err(told),
            Err(Failure::Structured(text)) => Err(Failure::Structured(text)),
            Err(failure) => return Err(failure),
        };
        match reviewed {
            Ok(decision) => {
                return Ok((
                    decision["evaluation"].to_string(),
                    decision["new_preparation_reason"]
                        .as_str()
                        .map(str::to_owned),
                ));
            }
            Err(failure) if attempt == 1 => return Err(failure),
            Err(_) => prompt += " Use the required schema and cite only exact current evidence.",
        }
    }
    Err(Failure::Other)
}

/// The retry prompt after an answer whose evidence did not hold.
pub(crate) fn retry(prompt: &str) -> String {
    format!(
        "{prompt}\nYour previous answer failed evidence validation. Generate a fresh result using only the exact kind, id, revision and verbatim body quotes of entries in sources. Project rows are context, not citable sources. Return findings:[] if no valid finding remains."
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cited_sources_default_to_notes_and_keep_only_real_anchors() {
        let sources = json!([{"id":"a","revision":2,"body":"Text","anchor_id":null},
            {"id":"b","kind":"file","revision":1,"body":"B","anchor_id":"x","connection_id":"c"}]);
        assert_eq!(
            cited(&sources),
            vec![
                json!({"id":"a","kind":"note","revision":2,"body":"Text","anchor_id":null,"connection_id":null}),
                json!({"id":"b","kind":"file","revision":1,"body":"B","anchor_id":"x","connection_id":"c"}),
            ]
        );
        assert!(
            retry("Goal").starts_with("Goal\nYour previous answer failed evidence validation.")
        );
    }
}
