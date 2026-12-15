//! The immutable native-turn rows are the index. Only a completed task's
//! committed opaque reference can make a private object visible.
use crate::{
    access::RequestTransaction, api::ApiError, engine_process,
    taskexec_engine::checkpoint::sealed::Version,
};
use axum::http::StatusCode;
use lumen_engine::SessionSnapshot;
use sha2::{Digest, Sha256};
use sqlx::Row;
use std::{collections::HashMap, path::PathBuf};
use uuid::Uuid;
pub(crate) const INVALID: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der letzte bestätigte Stand dieses Gesprächs fehlt oder ist nicht eindeutig. Bitte kein bereits ausgeführtes Werkzeug erneut starten.",
);
type Result<T> = std::result::Result<T, ApiError>;

#[derive(Clone, PartialEq, Eq)]
struct Turn {
    id: Uuid,
    project: Option<Uuid>,
    generation: i32,
    policy: [u8; 32],
}
#[derive(PartialEq, Eq)]
pub(crate) struct History {
    account: Uuid,
    session: String,
    current: Option<Turn>,
    published: HashMap<Uuid, Turn>,
    material_prompts: HashMap<String, String>,
}

pub(crate) async fn lock(tx: &mut RequestTransaction, entry: Uuid) -> Result<()> {
    let held:Option<Uuid>=sqlx::query_scalar("SELECT id FROM code_library WHERE id=$1 AND owner_id=lumen_uid() AND kind='code' AND NOT archived FOR UPDATE NOWAIT")
        .bind(entry).fetch_optional(tx.connection()).await?;
    held.ok_or(INVALID)?;
    Ok(())
}

pub(super) async fn count(tx: &mut RequestTransaction, entry: Uuid, session: &str) -> Result<i64> {
    Ok(sqlx::query_scalar("SELECT count(*) FROM code_native_turns n JOIN tasks t ON t.id=n.task_id AND t.actor_id=n.owner_id WHERE n.owner_id=lumen_uid() AND n.entry_id=$1 AND n.session_id=$2 AND t.state='completed' AND t.engine_trace->>'code_snapshot' IS NOT NULL")
        .bind(entry).bind(session).fetch_one(tx.connection()).await?)
}
// OpenCode 2 stores the text parts of a prompt as a single string. Split only at
// the authenticated turn's exact original prompt, never at words in user input.
// The database text is used for comparison only. Return the committed snapshot.
fn project_materials(row: &mut serde_json::Value, prompts: &HashMap<String, String>) -> Result<()> {
    if row["info"]["role"] != "user" {
        return Ok(());
    }
    let Some(prompt) = row["info"]["id"].as_str().and_then(|id| prompts.get(id)) else {
        return Ok(());
    };
    let parts = row["parts"].as_array_mut().ok_or(INVALID)?;
    let text = parts
        .first_mut()
        .filter(|p| p["type"] == "text")
        .ok_or(INVALID)?;
    let combined = text["text"].as_str().ok_or(INVALID)?;
    let refs = combined
        .strip_prefix(prompt.as_str())
        .and_then(|rest| rest.strip_prefix("\n\n"))
        .filter(|rest| !rest.is_empty())
        .ok_or(INVALID)?;
    let reference = serde_json::json!({
        "type":"text","messageID":text["messageID"],"sessionID":text["sessionID"],
        "text":refs,"synthetic":true
    });
    text["text"] = serde_json::json!(&combined[..prompt.len()]);
    parts.insert(1, reference);
    Ok(())
}

impl History {
    pub(super) fn page(
        &self,
        one: Option<&str>,
        before: Option<&str>,
        limit: usize,
    ) -> Result<serde_json::Value> {
        let (_, saved) = self.restore()?;
        let rows = match saved {
            Some(s) => s.messages().map_err(|_| INVALID)?,
            None => serde_json::json!([]),
        };
        let serde_json::Value::Array(mut items) = rows else {
            return Err(INVALID);
        };
        let locate = |id: &str| {
            items
                .iter()
                .position(|r| r["info"]["id"] == id)
                .ok_or(ApiError(
                    StatusCode::NOT_FOUND,
                    "Gesprächsbeitrag nicht gefunden.",
                ))
        };
        if let Some(id) = one {
            let mut item = items.remove(locate(id)?);
            project_materials(&mut item, &self.material_prompts)?;
            return Ok(item);
        }
        if let Some(id) = before {
            items.truncate(locate(id)?);
        }
        let mut page = items.split_off(items.len().saturating_sub(limit));
        for item in &mut page {
            project_materials(item, &self.material_prompts)?;
        }
        Ok(serde_json::Value::Array(page))
    }
    pub(crate) async fn load(
        tx: &mut RequestTransaction,
        entry: Uuid,
        session: &str,
        own: Option<(Uuid, i32)>,
    ) -> Result<Self> {
        let mut result = Self {
            account: tx.session.id,
            session: session.to_owned(),
            current: None,
            published: HashMap::new(),
            material_prompts: HashMap::new(),
        };
        let rows = sqlx::query(
            "SELECT n.task_id,n.entry_project_id,n.contract_hash,t.state,t.generation,
            CASE WHEN $3::uuid IS NULL AND jsonb_array_length(t.attachments)>0
                 THEN t.prompt END AS material_prompt,
            t.engine_trace->>'code_snapshot' AS reference,t.lease_until>clock_timestamp() AS live,
            t.revision=2 AND t.lease_until IS NULL AND t.engine_session IS NULL
              AND EXISTS(SELECT 1 FROM outbox o WHERE o.task_id=t.id AND NOT o.queued) AS never_sent,
            EXISTS(SELECT 1 FROM outbox o JOIN tasks current_task ON current_task.id=$3
                   WHERE o.task_id=t.id AND NOT o.queued AND t.state='queued'
                   AND t.generation=1 AND t.lease_until IS NULL
                   AND (t.created,t.id)>(current_task.created,current_task.id)) AS successor
            FROM code_native_turns n LEFT JOIN tasks t ON t.id=n.task_id AND t.actor_id=n.owner_id
            WHERE n.owner_id=lumen_uid() AND n.entry_id=$1 AND n.session_id=$2",
        )
        .bind(entry)
        .bind(session)
        .bind(own.map(|(id, _)| id))
        .fetch_all(tx.connection())
        .await?;
        for row in rows {
            let id: Uuid = row.try_get("task_id")?;
            let generation: i32 = row
                .try_get::<Option<i32>, _>("generation")?
                .ok_or(INVALID)?;
            let mut hash = Sha256::new();
            hash.update(b"lumen-code-history-v1");
            hash.update(entry.as_bytes());
            hash.update(row.try_get::<Vec<u8>, _>("contract_hash")?);
            let turn = Turn {
                id,
                generation,
                project: row.try_get("entry_project_id")?,
                policy: hash.finalize().into(),
            };
            let state: Option<&str> = row.try_get("state")?;
            let key: Option<&str> = row.try_get("reference")?;
            if own == Some((id, generation)) {
                if state != Some("running")
                    || key.is_some()
                    || row.try_get::<Option<bool>, _>("live")? != Some(true)
                {
                    return Err(INVALID);
                }
                result.current = Some(turn);
            } else {
                // Match worker/clock.rs ordering only for still-undispatched follow-ups.
                // A timestamp never establishes a committed predecessor.
                if own.is_none()
                    && key.is_none()
                    && generation == 1
                    && (state == Some("queued")
                        // Cancellation was the first transition and dispatch never committed.
                        // Only a reader may omit this turn. Never resume a cancelled predecessor.
                        || (state == Some("cancelled") && row.try_get::<bool, _>("never_sent")?)
                        || (state == Some("running")
                            && row.try_get::<Option<bool>, _>("live")? == Some(true)))
                {
                    // Readers see only committed turns. A writer must account for its exact predecessor.
                    continue;
                }
                if key.is_none() && row.try_get::<bool, _>("successor")? {
                    continue;
                }
                if state != Some("completed") {
                    return Err(INVALID);
                }
                if let Some(prompt) = row.try_get::<Option<String>, _>("material_prompt")? {
                    result
                        .material_prompts
                        .insert(format!("msg_{}", id.simple()), prompt);
                }
                let write = Uuid::parse_str(key.ok_or(INVALID)?).map_err(|_| INVALID)?;
                if write.is_nil() || result.published.insert(write, turn).is_some() {
                    return Err(INVALID);
                }
            }
        }
        if result.current.is_some() != own.is_some() {
            return Err(INVALID);
        }
        Ok(result)
    }

    fn version(&self, t: &Turn, write: Uuid) -> Result<(PathBuf, Version<'_>)> {
        let dir = engine_process::run_folder(self.account, t.id)
            .ok_or(INVALID)?
            .with_file_name(format!("history-{}", t.id));
        Ok((
            dir,
            Version {
                account: self.account,
                owner: self.account,
                project: t.project,
                session: &self.session,
                generation: t.generation,
                write,
                task: t.id,
                policy: t.policy,
            },
        ))
    }
    fn read(&self, write: Uuid) -> Result<(Uuid, SessionSnapshot)> {
        let (dir, v) = self.version(self.published.get(&write).ok_or(INVALID)?, write)?;
        if !std::fs::symlink_metadata(&dir).is_ok_and(|m| m.is_dir()) {
            return Err(INVALID);
        }
        let mut previous = [0_u8; 16];
        let snapshot = v.read_bound(&dir, &mut previous).map_err(|_| INVALID)?;
        Ok((Uuid::from_bytes(previous), snapshot))
    }
    pub(crate) fn restore(&self) -> Result<(Uuid, Option<SessionSnapshot>)> {
        let mut links = HashMap::new();
        for &id in self.published.keys() {
            let (previous, _) = self.read(id)?;
            if links.insert(previous, id).is_some() {
                return Err(INVALID);
            }
        }
        let last = tip(links)?;
        Ok((
            last,
            if last.is_nil() {
                None
            } else {
                Some(self.read(last)?.1)
            },
        ))
    }
    pub(crate) fn stage(&self, previous: Uuid, snapshot: &SessionSnapshot) -> Result<Uuid> {
        if previous.is_nil() != self.published.is_empty()
            || (!previous.is_nil() && !self.published.contains_key(&previous))
        {
            return Err(INVALID);
        }
        let id = Uuid::new_v4();
        let (dir, v) = self.version(self.current.as_ref().ok_or(INVALID)?, id)?;
        engine_process::private_dir(&dir)?;
        v.stage_bound(&dir, snapshot, previous.as_bytes())
            .map_err(|_| INVALID)?;
        Ok(id)
    }
}

fn tip(mut links: HashMap<Uuid, Uuid>) -> Result<Uuid> {
    let mut last = Uuid::nil();
    while let Some(next) = links.remove(&last) {
        if next.is_nil() {
            return Err(INVALID);
        }
        last = next;
    }
    if !links.is_empty() {
        return Err(INVALID);
    }
    Ok(last)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn projected_materials_follow_only_the_bound_user_text() {
        let prompt = "Frage 🪴\n\nSelected Lumen material references.\n\nNoch eine Frage";
        let prompts = HashMap::from([("msg_a".into(), prompt.into())]);
        let row = serde_json::json!({"info":{"role":"user","id":"msg_a"},
            "parts":[{"type":"text","text":format!("{prompt}\n\nsource"),"messageID":"msg_a","sessionID":"ses_a"}]});
        let mut shown = row.clone();
        assert!(project_materials(&mut shown, &prompts).is_ok());
        assert_eq!(shown["parts"][0]["text"], prompt);
        assert_eq!(shown["parts"][1]["text"], "source");
        assert_eq!(shown["parts"][1]["synthetic"], true);
        assert_eq!(shown["parts"][1]["messageID"], "msg_a");
        let mut normal = row.clone();
        assert!(project_materials(&mut normal, &HashMap::new()).is_ok());
        assert_eq!(normal, row);
        normal["parts"][0]["text"] = serde_json::json!("other\n\nsource");
        assert!(project_materials(&mut normal, &prompts).is_err());
    }

    #[test]
    fn publication_requires_one_unbroken_chain() {
        let (root, a, b, c) = (Uuid::nil(), Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
        assert_eq!(
            tip(HashMap::from([(a, b), (root, a), (b, c)])).ok(),
            Some(c)
        );
        for chain in [
            vec![(a, b)],
            vec![(root, a), (b, c)],
            vec![(root, a), (b, c), (c, b)],
            vec![(root, a), (a, root)],
        ] {
            assert!(tip(chain.into_iter().collect()).is_err());
        }
    }
}

#[cfg(test)]
mod storage_tests {
    use super::*;
    use serde_json::json;
    use std::io::Write;

    // Isolate both the account root and the encryption key, including in a parallel suite.
    #[test]
    fn only_the_complete_authenticated_chain_is_readable() {
        if std::env::var_os("LUMEN_HISTORY_ISOLATED").is_none() {
            let temp = tempfile::tempdir().unwrap();
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", "code_runtime::history::storage_tests::only_the_complete_authenticated_chain_is_readable", "--nocapture"])
                .env_clear()
                .env("LUMEN_HISTORY_ISOLATED", "1")
                .env("LUMEN_DATA", temp.path())
                .env("LUMEN_SECRET_KEY", Uuid::new_v4().simple().to_string())
                .status().unwrap();
            assert!(status.success());
            assert!(temp.path().join("engines").is_dir());
            return;
        }
        let sid = "ses_Example";
        let save = |title: &str| {
            SessionSnapshot::decode(
                sid,
                &serde_json::to_vec(&json!({
                    "info":{"id":sid,"agent":"lumen-code","projectID":"project",
                            "model":{"id":"example","providerID":"synthetic"},"permissions":[],
                            "location":{"directory":"/synthetic"},"title":title},
                    "messages":[]
                }))
                .unwrap(),
            )
            .unwrap()
        };
        let make_turn = || Turn {
            id: Uuid::new_v4(),
            generation: 1,
            policy: [7; 32],
            project: Some(Uuid::new_v4()),
        };
        let mut h = History {
            account: Uuid::new_v4(),
            session: sid.into(),
            current: Some(make_turn()),
            published: HashMap::new(),
            material_prompts: HashMap::new(),
        };
        let first = h.stage(Uuid::nil(), &save("first")).ok().unwrap();
        // No commit. A staged object cannot promote itself.
        assert!(matches!(h.restore(),Ok((u,None)) if u.is_nil()));
        h.published.insert(first, h.current.take().unwrap());
        h.current = Some(make_turn());
        let second = h.stage(first, &save("second")).ok().unwrap();
        let fork = h.stage(first, &save("sibling")).ok().unwrap();
        assert!(matches!(h.restore(),Ok((u,Some(s))) if u==first && s.info()["title"]=="first"));
        let turn = h.current.take().unwrap();
        h.published.insert(second, turn.clone());
        let complete = |h: &History| matches!(h.restore(),Ok((u,Some(s))) if u==second && s.info()["title"]=="second");
        assert!(complete(&h));
        h.published.insert(fork, turn.clone());
        assert!(h.restore().is_err());
        h.published.remove(&fork);
        let start = h.published.remove(&first).unwrap();
        assert!(h.restore().is_err());
        h.published.insert(first, start);
        let account = h.account;
        h.account = Uuid::new_v4();
        assert!(h.restore().is_err());
        h.account = account;
        for changed in [
            Turn {
                generation: 2,
                ..turn.clone()
            },
            Turn {
                policy: [9; 32],
                ..turn.clone()
            },
            Turn {
                project: Some(Uuid::new_v4()),
                ..turn.clone()
            },
        ] {
            h.published.insert(second, changed);
            assert!(h.restore().is_err());
        }
        h.published.insert(second, turn.clone());
        let (dir, version) = h.version(&turn, second).ok().unwrap();
        let path = version.path(&dir);
        let bytes = std::fs::read(&path).unwrap();
        assert!(!bytes.windows(sid.len()).any(|w| w == sid.as_bytes()));
        assert_eq!(&bytes[..16], first.as_bytes());
        let mut wrong = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
        wrong.write_all(Uuid::nil().as_bytes()).unwrap();
        // Even with the predecessor removed this is not an authentic root.
        let start = h.published.remove(&first).unwrap();
        assert!(h.restore().is_err());
        h.published.insert(first, start);
        std::fs::write(&path, bytes).unwrap();
        assert!(complete(&h));
        engine_process::discard(account, turn.id);
        assert!(complete(&h));
        std::fs::remove_file(&path).unwrap();
        assert!(h.restore().is_err());
    }
}
