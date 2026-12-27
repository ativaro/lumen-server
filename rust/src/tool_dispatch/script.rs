//! The calls a command of this run makes (`lumen-tool`, `own_computer`). While the call that started the
//! command, or asks after it, waits, each of them is made like one of the model's own, under a receipt named by
//! the command and the call, and its whole result handed back. None of them is a step of the run.

use super::*;
use futures_util::future::BoxFuture;
use std::time::Instant;

pub(crate) const DIRECT: &str = "Not executed: make this call yourself, not from a command. A command runs its own commands, and what lies on one of the person's computers reaches only the one who asked her.";
const WITHHELD: &str = "This command was stopped and the result of its last call withheld: the run now holds private and foreign content, and the command has network. That call was made. Start the command again; it then runs offline, and its calls work. A change answered with already_written was made before: count it as done.";
const GOES_ON: &str = "The command still runs. Its tool calls are made only while you wait for it: call lumen_computer_status with this id and wait.";
const ASKS: &str = "A call of this command was not carried out yet: the connected service asks the person something first. Her card is there and this run waits. End this step. After her answer call lumen_computer_status with this id and wait: the command makes that call again by itself.";
const LOST: &str = "Your computer did not answer while this command was waited for. The calls it had made were carried out, except any that still waits for the person's answer. Look at it with lumen_computer_status before you start anything again.";

impl Tools {
    /// Serves the command of `first`, the answer of a computer tool that says a call waits, until the command
    /// ends, a request waits for the person's answer, or the time the call `outer` waits is over. Then that
    /// call's answer as the command stands now.
    pub(super) async fn script(
        &self,
        arguments: &Value,
        outer: Uuid,
        first: Value,
    ) -> Result<Value, ApiError> {
        let job = first["id"].as_str().ok_or(ENDED)?;
        let wait = arguments["wait"].as_u64().filter(|wait| *wait > 0);
        let until = Instant::now() + Duration::from_secs(wait.unwrap_or(30).min(150));
        let mut tx = self.actor().await?;
        let conversation: Uuid = sqlx::query_scalar(
            "SELECT r.conversation_id FROM tasks t JOIN tasks r ON r.id=lumen_root(t.id) WHERE t.id=$1",
        )
        .bind(self.task)
        .fetch_one(tx.connection())
        .await?;
        tx.commit().await?;
        let mut body = json!({"owner":self.actor,"conversation":conversation,"task":self.task,"id":job,"offset":arguments["offset"]});
        // A service asked her about a call, which stays with the command (`service`).
        let mut held = false;
        // A computer that does not answer ends this call and not the run, as with any other command.
        let lost = |error: ApiError| json!({"id":job,"error":error.1,"calls":LOST});
        let mut last = loop {
            let left = until.saturating_duration_since(Instant::now()).as_secs();
            let take = left > 0 && !self.waiting();
            body["take"] = json!(take);
            body["wait"] = json!(if take { left } else { 0 });
            let mut answer = match crate::own_computer::ask("call", &body, left + 25).await {
                Ok(answer) => answer,
                Err(error) => break lost(error),
            };
            let fields = answer.as_object_mut().ok_or(ENDED)?;
            let network = fields.remove("online") == Some(json!(true));
            let Some(call) = fields.remove("call") else {
                break answer;
            };
            let request = call["request"].as_str().ok_or(ENDED)?;
            // The time of the listener is each call's own.
            crate::tool_host::renew();
            let Some(made) = self.made(job, request, &call).await? else {
                held = true;
                if let Some(fields) = body.as_object_mut() {
                    fields.remove("request");
                    fields.remove("result");
                }
                continue;
            };
            // The rule of a command's network (`own_computer::tool`), for one that runs already: what this call
            // read does not reach it.
            if network && !self.watched {
                let mut tx = self.actor().await?;
                let exposed = crate::acts::exposed(&mut tx, self.task).await?;
                tx.commit().await?;
                if exposed {
                    if let Err(error) = crate::own_computer::ask("stop", &body, 25).await {
                        break lost(error);
                    }
                    // How the stopped command stands now; no further call is taken.
                    let fields = body.as_object_mut().ok_or(ENDED)?;
                    fields.remove("request");
                    fields.remove("result");
                    body["take"] = json!(false);
                    body["wait"] = json!(10);
                    let mut stopped = match crate::own_computer::ask("call", &body, 35).await {
                        Ok(stopped) => stopped,
                        Err(error) => break lost(error),
                    };
                    if let Some(fields) = stopped.as_object_mut() {
                        fields.remove("online");
                    }
                    stopped["calls"] = json!(WITHHELD);
                    break stopped;
                }
            }
            body["request"] = json!(request);
            body["result"] = made;
        };
        if let Some(network) = first.get("network") {
            last["network"] = network.clone();
        }
        if last["running"] == true && held {
            last["calls"] = json!(ASKS);
        } else if last["running"] == true && last.get("calls").is_none_or(|calls| calls == true) {
            last["calls"] = json!(GOES_ON);
        }
        // The receipt says what the call was answered with.
        let mut tx = self.actor().await?;
        sqlx::query("UPDATE assistant_tool_calls SET result=$1 WHERE id=$2 AND task_id=$3 AND state='completed'")
            .bind(SqlJson(kept(last.clone())))
            .bind(outer)
            .bind(self.task)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        Ok(last)
    }

    /// One call of a command as a call of the run. Its receipt is named by the command and the call, so that
    /// whoever takes the same call again reads back what was done and does nothing twice.
    fn made<'a>(
        &'a self,
        job: &'a str,
        request: &'a str,
        call: &'a Value,
    ) -> BoxFuture<'a, Result<Option<Value>, ApiError>> {
        Box::pin(async move {
            let name = call["name"].as_str().ok_or(ENDED)?;
            let arguments = &call["arguments"];
            // A tool of a connected service, under the name the engine knows it by.
            if name.starts_with("m_") {
                return self.service(job, request, name, arguments).await;
            }
            let elsewhere = |result: &Value| {
                tool_contract::computers(name, arguments, result)
                    .map_or(true, |computers| !computers.is_empty())
            };
            if name.starts_with("lumen_computer_") || elsewhere(&json!({})) {
                return Ok(Some(json!({"error":DIRECT})));
            }
            // What a restart cut off before it did anything is closed as interrupted: it is made again.
            let mut tx = self.actor().await?;
            let mut attempt = 0_u32;
            let id = loop {
                let id = Uuid::new_v5(&self.task, format!("{job}/{request}/{attempt}").as_bytes());
                let interrupted: Option<bool> = sqlx::query_scalar(
                    "SELECT coalesce(result->>'interrupted'='true',false) FROM assistant_tool_calls WHERE id=$1 AND task_id=$2",
                )
                .bind(id)
                .bind(self.task)
                .fetch_optional(tx.connection())
                .await?;
                if interrupted != Some(true) {
                    break id;
                }
                attempt += 1;
            };
            tx.commit().await?;
            let data = json!({"name":name,"arguments":arguments});
            let (mut result, _) = self.call(&data, true, Some((id, job))).await?;
            if elsewhere(&result) {
                return Ok(Some(json!({"error":DIRECT})));
            }
            if let Some(fields) = result.as_object_mut() {
                fields.remove("_confirm_computers");
            }
            Ok(Some(result))
        })
    }
}
