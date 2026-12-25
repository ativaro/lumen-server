//! taskexec: Dazwischenreden. What the person writes while a run works (`tasks.said`,
//! `task_control::say`) goes to the run's engine session as a further user message: the engine reads
//! it before its next model step and answers under it, and nothing is broken off. The same for every
//! stored run; the model decides what a message means.
//!
//! Delivery happens at the run's message polls. A message gets its id in the session before it is
//! sent. On a missing receipt we read the session back instead of submitting the text again.
//! Only a confirmed, unanswered message can reawaken an idle session with its original id. While the newest message has no finished reply the exchange does not end. What a run did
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
    pub session: &'a str,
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
            "SELECT said FROM tasks WHERE id=$1 AND generation=$2 AND state='running' AND actor_id=$3 AND engine_session=$4 FOR UPDATE",
        )
        .bind(self.task)
        .bind(self.generation)
        .bind(self.actor)
        .bind(self.session)
        .fetch_optional(tx.connection())
        .await?;
        let Some(SqlJson(mut kept)) = kept else {
            return Err(Failure::Denied);
        };
        if !said
            .iter()
            .all(|now| kept.iter().any(|e| e.key == now.key && e.text == now.text))
        {
            return Err(Failure::Denied);
        }
        let mut read = false;
        for entry in &mut kept {
            if let Some(now) = said.iter().find(|now| now.key == entry.key) {
                if now.read && now.message != entry.message {
                    return Err(Failure::Denied);
                }
                read |= now.read && !entry.read;
                entry.message.clone_from(&now.message);
                entry.read |= now.read;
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
    /// The latest amendment that still lacks a finished reply.
    open: Option<Said>,
}

/// Bind only the metadata of this exchange. OpenCode's history deliberately
/// omits the instructions, agent and model from user messages.
struct Turn {
    session: String,
    id: String,
    metadata: Value,
}

impl Turn {
    fn new(session: &str, request: &Value) -> Option<Self> {
        let model = &request["model"];
        Some(Self {
            session: session.to_owned(),
            id: request["messageID"].as_str()?.to_owned(),
            metadata: json!({
                "agent":request["agent"].as_str()?,
                "system":request["system"].as_str()?,
                "model":{"providerID":model["providerID"].as_str()?,"modelID":model["modelID"].as_str()?}
            }),
        })
    }
    fn prompt(&self, id: &str, text: &str) -> Value {
        let mut prompt = self.metadata.clone();
        prompt["messageID"] = json!(id);
        prompt["parts"] = json!([{"id":format!("prt_{}",id.trim_start_matches("msg_")), "type":"text","text":text}]);
        prompt
    }
}

fn unconfirmed() -> Failure {
    Failure::Shown(
        "Die Übergabe deines Hinweises ist unbestätigt. Bitte prüfe die bisherigen Änderungen."
            .into(),
    )
}

fn message_matches(row: &Value, session: &str, id: &str, text: &str) -> bool {
    let info = &row["info"];
    info["role"] == "user"
        && info["id"] == id
        && info["sessionID"] == session
        && row["parts"]
            .as_array()
            .is_some_and(|p| p.len() == 1 && p[0]["type"] == "text" && p[0]["text"] == text)
}

/// Every message with which the server itself lets a run go on begins so (`taskexec_later::NOTICE`,
/// `taskexec_resume::notice`).
const CONTINUED: &str = "Lumen server notice";

fn replied(rows: &[Value], session: &str, since: usize, said: &[Said]) -> (bool, bool) {
    // A response to the last of several consecutive messages acknowledges
    // them together. An unrelated later id or a provider error is no proof.
    let mut answered = false;
    let mut parent = None;
    for row in &rows[since..] {
        let info = &row["info"];
        if info["sessionID"] != session {
            continue;
        }
        if info["role"] == "user" {
            // What the run goes on with after a wait or a restart belongs to the group: the model
            // has the whole session then, the hints included.
            let goes_on = row["parts"].as_array().is_some_and(|parts| {
                parts
                    .iter()
                    .any(|p| p["text"].as_str().is_some_and(|s| s.starts_with(CONTINUED)))
            });
            parent = info["id"].as_str().filter(|id| {
                goes_on
                    || said.iter().any(|e| {
                        e.message.as_deref() == Some(*id)
                            && message_matches(row, session, id, &e.text)
                    })
            });
            // Another user's message ends this group. A reply further down
            // cannot acknowledge older hints.
            if parent.is_none() {
                break;
            }
        } else if info["role"] == "assistant"
            && parent.is_some()
            && info["parentID"].as_str() == parent
            && info["error"].is_null()
            && info["summary"] != true
            && row["parts"].as_array().is_some_and(|parts| {
                parts.iter().any(|p| match p["type"].as_str() {
                    Some("text") => p["text"].as_str().is_some_and(|s| !s.trim().is_empty()),
                    Some("tool") => p["tool"].is_string(),
                    _ => false,
                })
            })
        {
            answered = true;
            if info["time"]["completed"].is_number() {
                return (true, true);
            }
        }
    }
    (answered, false)
}

/// A poll may see an accepted message only after the current tool has finished.
/// Lack of visibility does not authorize another submission.
fn step(said: &[Said], rows: &[Value], turn: &Turn) -> Result<Step, Failure> {
    let mut step = Step {
        said: said.to_vec(),
        send: vec![],
        open: None,
    };
    let Some(start) = rows.iter().position(|r| r["info"]["id"] == turn.id) else {
        return Ok(step);
    };
    if rows[start]["info"]["role"] != "user" || rows[start]["info"]["sessionID"] != turn.session {
        return Err(unconfirmed());
    }
    let mut last = turn.id.clone();
    for entry in &mut step.said {
        let index = entry
            .message
            .as_deref()
            .and_then(|id| rows.iter().position(|r| r["info"]["id"] == id));
        if let Some(i) = index {
            let id = entry.message.as_deref().ok_or_else(unconfirmed)?;
            if !message_matches(&rows[i], &turn.session, id, &entry.text) {
                return Err(unconfirmed());
            }
            let (read, finished) = replied(rows, &turn.session, i, said);
            entry.read |= read;
            if !finished && i > start {
                step.open = Some(entry.clone());
            }
            if id > last.as_str() {
                last = id.to_owned();
            }
            continue;
        }
        if entry.read {
            continue;
        }
        if entry
            .message
            .as_deref()
            .is_none_or(|id| id <= turn.id.as_str())
        {
            let mut id = message_id(rows);
            if id <= last {
                id = message_id(&[json!({"info":{"id":last}})]);
                if id <= last {
                    return Err(unconfirmed());
                }
            }
            step.send.push(turn.prompt(&id, &entry.text));
            entry.message = Some(id);
        }
        last = entry.message.clone().ok_or_else(unconfirmed)?;
        step.open = Some(entry.clone());
    }
    Ok(step)
}

#[derive(Default)]
pub(crate) struct Delivery {
    turn: Option<Turn>,
    open: Option<Said>,
    idle: u8,
    nudged: bool,
}

impl Delivery {
    pub(crate) fn bind(&mut self, session: &str, request: &Value) {
        *self = Self {
            turn: Turn::new(session, request),
            ..Self::default()
        };
    }

    /// The model may have asked for a decision in its very first reply
    /// to a hint. Record just those receipts before entering the wait.
    pub(crate) async fn acknowledge(
        &self,
        kept: &impl Kept,
        session: &str,
        rows: &[Value],
    ) -> Result<(), Failure> {
        let Some(turn) = self.turn.as_ref().filter(|t| t.session == session) else {
            return Ok(());
        };
        if !rows.iter().any(|r| {
            r["info"]["role"] == "user"
                && r["info"]["id"] == turn.id
                && r["info"]["sessionID"] == session
        }) {
            return Ok(());
        }
        let said = kept.load().await?;
        let mut read = Vec::new();
        for hint in said.iter().filter(|s| !s.read) {
            if let Some(id) = hint.message.as_deref()
                && let Some(i) = rows
                    .iter()
                    .position(|r| message_matches(r, session, id, &hint.text))
                && replied(rows, session, i, &said).0
            {
                read.push(Said {
                    read: true,
                    ..hint.clone()
                });
            }
        }
        if !read.is_empty() {
            kept.store(&read).await?;
        }
        Ok(())
    }

    pub(crate) async fn look(
        &mut self,
        kept: &impl Kept,
        engine: &Client,
        session: &str,
        rows: &[Value],
    ) -> Result<(), Failure> {
        let said = kept.load().await?;
        if said.is_empty() {
            return Ok(());
        }
        let turn = self
            .turn
            .as_ref()
            .filter(|t| t.session == session)
            .ok_or_else(unconfirmed)?;
        let step = step(&said, rows, turn)?;
        if step.said != said {
            kept.store(&step.said).await?;
        }
        for prompt in step.send {
            submit(engine, session, prompt).await?;
        }
        if self.open != step.open {
            self.idle = 0;
            self.nudged = false;
        }
        self.open = step.open;
        Ok(())
    }

    pub(crate) async fn hold(&mut self, engine: &Client, session: &str) -> Result<bool, Failure> {
        let Some(open) = &self.open else {
            return Ok(false);
        };
        let status = engine
            .session_status()
            .await
            .and_then(|a| a.json())
            .map_err(|_| unconfirmed())?;
        if status[session]["type"]
            .as_str()
            .is_some_and(|kind| kind != "idle")
        {
            self.idle = 0;
            return Ok(true);
        }
        self.idle += 1;
        // A positive receipt plus the exact stored, unanswered last user message:
        // the engine accepted the message while its loop was leaving. Only in
        // this case may we wake that loop with the same id and identical part.
        if self.idle == 3 && !self.nudged {
            let turn = self
                .turn
                .as_ref()
                .filter(|t| t.session == session)
                .ok_or_else(unconfirmed)?;
            let id = open.message.as_deref().ok_or_else(unconfirmed)?;
            let rows = engine
                .messages(session, None)
                .await
                .and_then(|a| a.json())
                .map_err(|_| unconfirmed())?;
            if rows
                .as_array()
                .and_then(|rows| rows.last())
                .is_some_and(|row| message_matches(row, session, id, &open.text))
            {
                self.nudged = true;
                submit(engine, session, turn.prompt(id, &open.text)).await?;
            }
        }
        if self.idle >= 8 {
            return Err(unconfirmed());
        }
        Ok(true)
    }
}
fn confirms(row: &Value, session: &str, prompt: &Value) -> bool {
    match (
        prompt["messageID"].as_str(),
        prompt["parts"][0]["text"].as_str(),
    ) {
        (Some(id), Some(text)) => message_matches(row, session, id, text),
        _ => false,
    }
}

async fn submit(engine: &Client, session: &str, prompt: Value) -> Result<(), Failure> {
    if engine
        .prompt(session, prompt.clone())
        .await
        .and_then(|a| a.json())
        .is_ok()
    {
        return Ok(());
    }
    // On a lost or malformed receipt only read back. Never reissue a write
    // based on a transport failure.
    let history = engine
        .messages(session, None)
        .await
        .and_then(|a| a.json())
        .map_err(|_| unconfirmed())?;
    if history
        .as_array()
        .is_some_and(|rows| rows.iter().any(|row| confirms(row, session, &prompt)))
    {
        Ok(())
    } else {
        Err(unconfirmed())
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

    fn bound(id: &str) -> Turn {
        Turn::new(
            "turn_1",
            &json!({
                "messageID":id,"agent":"lumen-native","system":"Be Lumen.",
                "model":{"providerID":"p","modelID":"m","variant":"x"},
                "parts":[{"type":"text","text":"Do not copy."},{"type":"file","filename":"a.txt"}]
            }),
        )
        .unwrap()
    }

    fn user(id: &str) -> Value {
        json!({"info":{"id":id,"role":"user","sessionID":"turn_1","time":{"created":1}}})
    }
    fn held(s: &Said) -> Value {
        let mut row = user(s.message.as_ref().unwrap());
        row["parts"] = json!([{"type":"text","text":s.text}]);
        row
    }

    fn reply(id: &str, parent: &str, done: bool) -> Value {
        let mut row = json!({"info":{"id":id,"role":"assistant","parentID":parent,"sessionID":"turn_1","time":{"created":2}},"parts":[{"type":"text","text":"answer"}]});
        if done {
            row["info"]["time"]["completed"] = json!(3);
        }
        row
    }

    #[test]
    fn messages_go_out_in_order_after_the_prompt_and_count_as_read_once_answered() {
        let said = [entry("a"), entry("b")];
        // The prompt is not in the session yet: nothing goes out.
        let early = step(&said, &[], &bound("new")).unwrap();
        assert!(early.send.is_empty() && early.open.is_none() && early.said == said);
        let asked = "msg_000000000001aaaaaaaaaaaaaa";
        let rows = [
            user(asked),
            reply("msg_000000000002aaaaaaaaaaaaaa", asked, false),
        ];
        let first = step(&said, &rows, &bound(asked)).unwrap();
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
        assert_eq!(first.open.as_ref(), Some(&first.said[1]));
        // Pending in the engine, not yet visible. Neither lose nor retry it.
        let again = step(&first.said, &rows, &bound(asked)).unwrap();
        assert!(again.send.is_empty());
        assert_eq!(again.said, first.said);
        assert_eq!(again.open, first.open);
        // In the session, and a step began under the newer one: both are read, the end still waits.
        let mut rows = rows.to_vec();
        rows.extend([
            held(&first.said[0]),
            held(&first.said[1]),
            reply("msg_ffffffffffffaaaaaaaaaaaaaa", &ids[1], false),
        ]);
        let reading = step(&first.said, &rows, &bound(asked)).unwrap();
        assert!(reading.send.is_empty() && reading.open.is_some());
        assert!(reading.said.iter().all(|s| s.read));
        *rows.last_mut().unwrap() = reply("msg_ffffffffffffaaaaaaaaaaaaaa", &ids[1], true);
        let done = step(&reading.said, &rows, &bound(asked)).unwrap();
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
        assert!(step(&said, &rows, &bound(turn)).unwrap().send.is_empty());
        let mut rows = rows.to_vec();
        rows.push(user(turn));
        let next = step(&said, &rows, &bound(turn)).unwrap();
        assert!(next.said[0].message.as_deref().is_some_and(|id| id > turn));
        assert_eq!(next.send.len(), 1);
    }

    #[test]
    fn a_continuation_of_the_server_keeps_the_hints_and_another_message_does_not() {
        let t = bound("continuation");
        let mut a = entry("a");
        let mut b = entry("b");
        a.message = Some("msg_a".into());
        b.message = Some("msg_b".into());
        let rows = [
            held(&a),
            user(&t.id),
            held(&b),
            reply("answer", "msg_b", true),
        ];
        let check = step(&[a.clone(), b.clone()], &rows, &t).unwrap();
        assert!(check.send.is_empty() && !check.said[0].read && check.said[1].read);
        // The model answers what the run goes on with: it has had the hint before it.
        for notice in [
            crate::taskexec_later::NOTICE,
            "Lumen server notice, not a message from the person: the server restarted.",
        ] {
            let mut goes_on = user(&t.id);
            goes_on["parts"] = json!([{"type":"text","text":notice}]);
            let rows = [held(&a), goes_on, reply("answer", &t.id, true)];
            assert!(step(std::slice::from_ref(&a), &rows, &t).unwrap().said[0].read);
        }
    }

    #[tokio::test]
    async fn entering_a_wait_can_only_acknowledge_confirmed_hints() {
        struct Pending(Vec<Said>, std::sync::Mutex<Vec<Said>>);
        impl Kept for Pending {
            async fn load(&self) -> Result<Vec<Said>, Failure> {
                Ok(self.0.clone())
            }
            async fn store(&self, read: &[Said]) -> Result<(), Failure> {
                self.1.lock().unwrap().extend_from_slice(read);
                Ok(())
            }
        }
        let t = bound("prompt");
        let mut hint = entry("issued");
        hint.message = Some("msg_a".into());
        let pending = Pending(vec![hint.clone(), entry("new")], Default::default());
        let delivery = Delivery {
            turn: Some(t),
            ..Default::default()
        };
        let mut rows = [user("prompt"), held(&hint), reply("answer", "msg_a", true)];
        let check = async |rows: &[Value]| {
            delivery
                .acknowledge(&pending, "turn_1", rows)
                .await
                .unwrap();
        };
        check(&rows[..2]).await;
        check(&rows[1..]).await;
        rows[2]["info"]["sessionID"] = json!("another");
        check(&rows).await;
        rows[2] = reply("answer", "other", true);
        check(&rows).await;
        rows[2] = reply("answer", "msg_a", true);
        rows[2]["info"]["error"] = json!({"name":"ProviderError"});
        check(&rows).await;
        rows[2] = reply("answer", "msg_a", false);
        rows[2]["parts"] = json!([{"type":"tool","tool":"example"}]);
        rows[1]["parts"][0]["text"] = json!("not the issued hint");
        check(&rows).await;
        assert!(pending.1.lock().unwrap().is_empty());
        rows[1] = held(&hint);
        check(&rows).await;
        hint.read = true;
        assert_eq!(*pending.1.lock().unwrap(), [hint]);
        assert!(delivery.open.is_none() && pending.0[1].message.is_none());
    }

    #[test]
    fn only_a_matching_reply_proves_reading_the_amendment() {
        let t = bound("msg_000000000001aaaaaaaaaaaaaa");
        let pending = step(&[entry("a")], &[user(&t.id)], &t).unwrap();
        let e = &pending.said[0];
        let id = e.message.as_deref().unwrap();
        let mut error = reply("error", id, true);
        error["info"]["error"] = json!({"name":"ProviderError"});
        let mut rows = vec![
            user(&t.id),
            reply("earlier", &t.id, true),
            held(e),
            error,
            reply("xx", "unrelated", true),
        ];
        let check = step(&pending.said, &rows, &t).unwrap();
        assert!(!check.said[0].read && check.send.is_empty() && check.open.is_some());
        rows[2]["parts"][0]["text"] = json!("different");
        assert!(step(&pending.said, &rows, &t).is_err());
        rows[2] = held(e);
        rows[0]["info"]["sessionID"] = json!("foreign");
        assert!(step(&pending.said, &rows, &t).is_err());
    }
}
