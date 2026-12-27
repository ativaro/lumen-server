//! A command's call to a tool of a connected service (`m_…`), made as the engine of the run makes it: over the run's
//! own relays (`tool_host`), so that `mcp_tasks::proxy`, the one place for every call to a service, decides it.

use super::*;
use crate::{mcp_client::Client, mcp_receipts, tool_host, tool_remote};

/// One session for all calls of a run to a service, opened with the first, and the service's names of its tools.
pub(crate) type Session = (Client, Option<Vec<String>>);

fn unknown() -> Value {
    json!({"error":"This tool does not exist. Use a name of the list of lumen_tool_call.","error_code":"unknown_tool"})
}

/// The exchange with the service. A tool is found by the name the engine gives it.
async fn exchange(
    session: &mut Option<Session>,
    relay: &tool_host::Relay,
    tool: &str,
    rpc: Value,
    arguments: &Value,
) -> Result<Value, ApiError> {
    if session.is_none() {
        let mut client = Client::relayed(relay.clone());
        client.initialize().await?;
        *session = Some((client, None));
    }
    let (client, names) = session.as_mut().ok_or(ENDED)?;
    if names.is_none() {
        *names = Some(client.names().await?);
    }
    let Some(name) = names
        .iter()
        .flatten()
        .find(|name| crate::taskexec_resume::sanitized(name) == tool)
    else {
        return Ok(unknown());
    };
    let answer = client
        .invoke_as(rpc, &json!(name), arguments.clone())
        .await?;
    Ok(match answer {
        Ok(result) => result,
        Err(error) => json!({"error":error["message"],"code":error["code"]}),
    })
}

impl Tools {
    /// One call of a command to a service. `None`: the service asks her something first, and the call stays with the
    /// command until it is made again.
    pub(super) async fn service(
        &self,
        job: &str,
        request: &str,
        name: &str,
        arguments: &Value,
    ) -> Result<Option<Value>, ApiError> {
        self.validate().await?;
        let host = tool_host::current();
        let found = host.as_deref().and_then(|host| {
            let (alias, tool) = name.split_at_checked(14)?;
            let mut relays = host.input.remotes.iter();
            let (id, relay) = relays.find(|(id, _)| tool_remote::alias(id) == alias)?;
            Some((host, id.parse().ok()?, relay, tool.strip_prefix('_')?))
        });
        let Some((host, connection, relay, tool)) = found else {
            return Ok(Some(unknown()));
        };
        // The receipt is named by command and call: taken again, after a restart too, nothing goes out twice.
        let mut attempt = 0_u32;
        let (rpc, receipt) = loop {
            let rpc = json!(format!(
                "{}{job}/{request}/{attempt}",
                mcp_receipts::COMMAND
            ));
            let receipt = mcp_receipts::receipt_id(self.task, connection, &rpc, self.generation);
            match self.stored(receipt).await? {
                None => break (rpc, receipt),
                // Nothing happened there (refused, or the service asked first): the relay decides again.
                Some(row) if row["state"] == "failed" && row["result"]["uncertain"] == false => {
                    attempt += 1
                }
                Some(row) => return Ok(Some(self.made_before(&row).await)),
            }
        };
        let answer = {
            let mut sessions = host.sessions.lock().await;
            let session = sessions.entry(connection).or_default();
            let answer = exchange(session, relay, tool, rpc, arguments).await;
            // A session the service or the relay no longer knows is opened anew for the next call; this one is not
            // repeated.
            if answer.as_ref().is_err_and(Client::session_gone) {
                *session = None;
            }
            answer
        };
        let asked = self
            .stored(receipt)
            .await?
            .is_some_and(|row| matches!(row["result"]["status"].as_str(), Some("asked" | "held")));
        // Her card makes the run wait.
        self.asking(name).await?;
        Ok((!asked).then(|| answer.unwrap_or_else(|error| json!({"error":error.1}))))
    }

    async fn stored(&self, receipt: Uuid) -> Result<Option<Value>, ApiError> {
        let mut tx = self.actor().await?;
        let row: Option<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT to_jsonb(c) FROM assistant_tool_calls c WHERE id=$1 AND task_id=$2",
        )
        .bind(receipt)
        .bind(self.task)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        Ok(row.map(|row| row.0))
    }

    /// The answer of a call that went out before: as its receipt keeps it, while the run may still read it.
    async fn made_before(&self, row: &Value) -> Value {
        let shown = match tool_remote::receipt(&self.db, self.remote(), row).await {
            Ok(shown) => shown,
            Err(error) => return json!({"error":error.1}),
        };
        let mut answer = shown["content"].clone();
        if !answer.is_object() {
            return json!({"error":crate::mcp_tasks::UNCLEAR});
        }
        if shown["status"] == "error" {
            answer["isError"] = true.into();
        }
        if shown["truncated"] == true || shown["omitted"].as_u64().is_some_and(|n| n > 0) {
            answer["note"] = "This call was made before; only this shortened copy of its answer is kept. Do not repeat a change.".into();
        }
        answer
    }
}
