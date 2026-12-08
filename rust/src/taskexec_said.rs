//! taskexec: Dazwischenreden. What the person writes while a run works (`tasks.said`,
//! `task_control::say`) goes to the run's engine session as a further user message: the engine reads
//! it before its next model step and answers under it, and nothing is broken off. The same for every
//! stored run; the model decides what a message means.
//!
//! Delivery happens at the run's message polls. A message gets its id in the session before it is
//! sent, and the same ids a second time are one message, so a lost answer or a restart repeats
//! nothing. While the newest message has no finished reply the exchange does not end. What a run did
//! not read stays at its task and shows as such; nothing here starts another run.
use crate::{access::Database, taskexec_engine::Failure, taskexec_resume::message_id};
use lumen_engine::Client;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// One entry of `tasks.said`.
#[derive(Deserialize, Serialize, Clone, PartialEq, Debug)]
pub(crate) struct Said {
    pub key: String,
    pub text: String,
    pub at: String,
    /// Its message in the engine session.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
    /// The model has answered after it.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub read: bool,
}

/// Where the entries of a run are kept: its task, or a test.
pub(crate) trait Kept {
    async fn load(&self) -> Result<Vec<Said>, Failure>;
    /// Keeps message ids and what was read; entries that arrived meanwhile stay.
    async fn store(&self, said: &[Said]) -> Result<(), Failure>;
}

/// The entries of a stored run, at its task.
pub(crate) struct Row<'a> {
    pub db: &'a Database,
    pub actor: Uuid,
    pub task: Uuid,
    pub generation: i32,
}

impl Kept for Row<'_> {
    async fn load(&self) -> Result<Vec<Said>, Failure> {
        let mut tx = self.db.mcp_actor(self.actor).await?;
        let said: Option<SqlJson<Vec<Said>>> = sqlx::query_scalar(
            "SELECT said FROM tasks WHERE id=$1 AND generation=$2 AND state='running'",
        )
        .bind(self.task)
        .bind(self.generation)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        Ok(said.map(|said| said.0).unwrap_or_default())
    }
    async fn store(&self, said: &[Said]) -> Result<(), Failure> {
        let mut tx = self.db.mcp_actor(self.actor).await?;
        // Under the row's lock, so that a message the person adds right now is not lost.
        let kept: Option<SqlJson<Vec<Said>>> = sqlx::query_scalar(
            "SELECT said FROM tasks WHERE id=$1 AND generation=$2 AND state='running' FOR UPDATE",
        )
        .bind(self.task)
        .bind(self.generation)
        .fetch_optional(tx.connection())
        .await?;
        let Some(SqlJson(mut kept)) = kept else {
            return Ok(());
        };
        let mut read = false;
        for entry in &mut kept {
            if let Some(now) = said.iter().find(|now| now.key == entry.key) {
                read |= now.read && !entry.read;
                entry.message.clone_from(&now.message);
                entry.read = now.read;
            }
        }
        sqlx::query("UPDATE tasks SET said=$2 WHERE id=$1")
            .bind(self.task)
            .bind(SqlJson(kept))
            .execute(tx.connection())
            .await?;
        // The app shows what was read; the message ids are nothing it shows.
        if read {
            sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT data_owner,'task.changed',$2 FROM tasks WHERE id=$1 AND actor_id=lumen_uid()")
                .bind(self.task)
                .bind(SqlJson(json!({"id":self.task})))
                .execute(tx.connection())
                .await?;
        }
        tx.commit().await?;
        Ok(())
    }
}

/// What one look at the engine session means for the entries.
struct Step {
    said: Vec<Said>,
    /// Prompts the session does not hold yet.
    send: Vec<Value>,
    /// The newest message without a finished reply, as it is sent.
    open: Option<Value>,
}

/// A further user message sent as the exchange's own prompt was: the same agent and model, and the
/// system text where the engine keeps it on the message. The fixed part id makes a second sending
/// the same message.
fn prompt(asked: &Value, id: &str, text: &str) -> Value {
    let part = format!("prt_{}", id.trim_start_matches("msg_"));
    let mut prompt = json!({"messageID":id,"parts":[{"id":part,"type":"text","text":text}]});
    for key in ["agent", "system"] {
        if asked[key].is_string() {
            prompt[key] = asked[key].clone();
        }
    }
    let model = &asked["model"];
    if model.is_object() {
        prompt["model"] = json!({"providerID":model["providerID"],"modelID":model["modelID"]});
    }
    prompt
}

/// `turn` is the prompt of this exchange in a session that continues; in a new session it is the
/// first message.
fn step(said: &[Said], rows: &[Value], turn: Option<&str>) -> Step {
    let mut step = Step {
        said: said.to_vec(),
        send: vec![],
        open: None,
    };
    // Nothing goes out before the exchange's own prompt stands: it would come first.
    let Some(asked) = rows
        .iter()
        .map(|row| &row["info"])
        .find(|info| info["role"] == "user" && turn.is_none_or(|turn| info["id"] == turn))
    else {
        return step;
    };
    let from = asked["id"].as_str().unwrap_or_default();
    let mut last = String::new();
    for entry in &mut step.said {
        let held = entry
            .message
            .as_deref()
            .is_some_and(|id| rows.iter().any(|row| row["info"]["id"] == id));
        // A kept id that follows this exchange's prompt is the same message again; one from an
        // earlier session of the run would come before it.
        if !held && entry.message.as_deref().is_none_or(|id| id <= from) {
            let mut id = message_id(rows);
            if id <= last {
                id = message_id(&[json!({"info":{"id":last}})]);
            }
            entry.message = Some(id);
        }
        let Some(id) = entry.message.clone() else {
            continue;
        };
        // The engine answers under the newest user message: that one or a later one.
        let answered = |finished: bool| {
            rows.iter().map(|row| &row["info"]).any(|info| {
                info["role"] == "assistant"
                    && info["parentID"]
                        .as_str()
                        .is_some_and(|parent| parent >= id.as_str())
                    && (!finished || info["time"]["completed"].is_number())
            })
        };
        entry.read |= held && answered(false);
        if !held {
            step.send.push(prompt(asked, &id, &entry.text));
        }
        if !held || !answered(true) {
            step.open = Some(prompt(asked, &id, &entry.text));
        }
        last = id;
    }
    step
}

/// The delivery of one exchange.
#[derive(Default)]
pub(crate) struct Delivery {
    pub turn: Option<String>,
    open: Option<Value>,
    /// Looks in a row that found the engine idle with the open message unanswered.
    idle: u8,
}

impl Delivery {
    /// At a message poll: hands the session what it does not hold yet and notes what was read.
    pub(crate) async fn look(
        &mut self,
        kept: &impl Kept,
        engine: &Client,
        session: &str,
        rows: &[Value],
    ) -> Result<(), Failure> {
        let said = kept.load().await?;
        let step = step(&said, rows, self.turn.as_deref());
        // The ids are kept before anything goes out.
        if step.said != said {
            kept.store(&step.said).await?;
        }
        for prompt in step.send {
            // A message the engine does not take now goes out again at the next poll.
            if engine
                .prompt(session, prompt)
                .await
                .and_then(|a| a.json())
                .is_err()
            {
                crate::worker::log("engine.said.failed", "");
            }
        }
        if self.open != step.open {
            self.idle = 0;
        }
        self.open = step.open;
        Ok(())
    }

    /// Asked after every message poll: whether the exchange may not end yet.
    pub(crate) async fn hold(&mut self, engine: &Client, session: &str) -> bool {
        let Some(open) = &self.open else {
            return false;
        };
        let busy = match engine.session_status().await.and_then(|a| a.json()) {
            Ok(status) => status[session]["type"]
                .as_str()
                .is_some_and(|kind| kind != "idle"),
            // Says nothing; an engine that is gone fails the next message poll.
            Err(_) => true,
        };
        if busy {
            self.idle = 0;
            return true;
        }
        self.idle = self.idle.saturating_add(1);
        // The message arrived just as the engine left its loop: once more, with the same ids.
        if self.idle == 3 && engine.prompt(session, open.clone()).await.is_err() {
            crate::worker::log("engine.said.failed", "");
        }
        // Still no reply: the run ends with what it has, and the message shows as not read.
        self.idle < 8
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(key: &str) -> Said {
        Said {
            key: key.into(),
            text: format!("text {key}"),
            at: "2026-12-08T10:00:00+00:00".into(),
            message: None,
            read: false,
        }
    }

    fn user(id: &str) -> Value {
        json!({"info":{"id":id,"role":"user","agent":"lumen-native","system":"Be Lumen.",
            "model":{"providerID":"p","modelID":"m","variant":"x"},"time":{"created":1}}})
    }

    fn reply(id: &str, parent: &str, done: bool) -> Value {
        let mut row =
            json!({"info":{"id":id,"role":"assistant","parentID":parent,"time":{"created":2}}});
        if done {
            row["info"]["time"]["completed"] = json!(3);
        }
        row
    }

    #[test]
    fn messages_go_out_in_order_after_the_prompt_and_count_as_read_once_answered() {
        let said = [entry("a"), entry("b")];
        // The prompt is not in the session yet: nothing goes out.
        let early = step(&said, &[], None);
        assert!(early.send.is_empty() && early.open.is_none() && early.said == said);
        let asked = "msg_000000000001aaaaaaaaaaaaaa";
        let rows = [
            user(asked),
            reply("msg_000000000002aaaaaaaaaaaaaa", asked, false),
        ];
        let first = step(&said, &rows, None);
        let ids: Vec<String> = first
            .said
            .iter()
            .filter_map(|s| s.message.clone())
            .collect();
        assert!(
            ids.len() == 2 && ids[0] < ids[1] && ids[0].as_str() > asked,
            "{ids:?}"
        );
        assert_eq!(first.send.len(), 2);
        assert_eq!(
            first.send[0],
            json!({"messageID":ids[0],"agent":"lumen-native","system":"Be Lumen.",
                "model":{"providerID":"p","modelID":"m"},
                "parts":[{"id":format!("prt_{}",&ids[0][4..]),"type":"text","text":"text a"}]})
        );
        assert_eq!(first.open.as_ref(), Some(&first.send[1]));
        // Not seen in the session yet: the same ids again, never a second message.
        let again = step(&first.said, &rows, None);
        assert_eq!(
            (again.send, again.said.clone()),
            (first.send.clone(), first.said.clone())
        );
        // In the session, and a step began under the newer one: both are read, the end still waits.
        let mut rows = rows.to_vec();
        rows.extend([
            user(&ids[0]),
            user(&ids[1]),
            reply("msg_ffffffffffffaaaaaaaaaaaaaa", &ids[1], false),
        ]);
        let reading = step(&first.said, &rows, None);
        assert!(reading.send.is_empty() && reading.open.is_some());
        assert!(reading.said.iter().all(|s| s.read));
        *rows.last_mut().unwrap() = reply("msg_ffffffffffffaaaaaaaaaaaaaa", &ids[1], true);
        let done = step(&reading.said, &rows, None);
        assert!(done.send.is_empty() && done.open.is_none());
    }

    #[test]
    fn a_session_that_continues_takes_them_after_its_own_prompt_only() {
        let (old, turn) = (
            "msg_000000000001aaaaaaaaaaaaaa",
            "msg_000000000005aaaaaaaaaaaaaa",
        );
        // Kept from a session the run no longer has: its id would come before this exchange's prompt.
        let mut lost = entry("a");
        lost.message = Some("msg_000000000003aaaaaaaaaaaaaa".into());
        let said = [lost];
        let rows = [
            user(old),
            reply("msg_000000000002aaaaaaaaaaaaaa", old, true),
        ];
        assert!(step(&said, &rows, Some(turn)).send.is_empty());
        let mut rows = rows.to_vec();
        rows.push(user(turn));
        let next = step(&said, &rows, Some(turn));
        assert!(next.said[0].message.as_deref().is_some_and(|id| id > turn));
        assert_eq!(next.send.len(), 1);
    }
}
