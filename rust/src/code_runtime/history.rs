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
use std::{
    collections::{HashMap, HashSet},
    path::PathBuf,
};
use uuid::Uuid;
pub(crate) const INVALID: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der letzte bestätigte Stand dieses Gesprächs fehlt oder ist nicht eindeutig. Bitte kein bereits ausgeführtes Werkzeug erneut starten.",
);
type Result<T> = std::result::Result<T, ApiError>;

fn policy(entry: Uuid, contract: &[u8]) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(b"lumen-code-history-v1");
    hash.update(entry.as_bytes());
    hash.update(contract);
    hash.finalize().into()
}

/// The turn comes from the selected dump. Consume the archived file on stdin
/// with the same binding as a resumed conversation, without opening live data.
pub(crate) fn archived() -> bool {
    use std::io::BufRead;
    #[derive(serde::Deserialize)]
    struct Archived {
        account: Uuid,
        project: Option<Uuid>,
        task: Uuid,
        generation: i32,
        write: Uuid,
        session: String,
        entry: Uuid,
        contract: [u8; 32],
        length: u64,
    }
    let mut input = std::io::stdin().lock();
    let mut line = String::new();
    if input.read_line(&mut line).is_err() {
        return false;
    }
    let Ok(a) = serde_json::from_str::<Archived>(&line) else {
        return false;
    };
    let version = Version {
        account: a.account,
        owner: a.account,
        project: a.project,
        task: a.task,
        generation: a.generation,
        write: a.write,
        session: &a.session,
        policy: policy(a.entry, &a.contract),
    };
    version.read_stream(input, a.length, &mut [0; 16]).is_ok()
}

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
    lock_existing(tx, entry).await?.then_some(()).ok_or(INVALID)
}

/// Missing or archived projects cannot be woken. A competing lock remains a
/// transient database error and must not cause the clock to pause the wake.
pub(crate) async fn lock_existing(
    tx: &mut RequestTransaction,
    entry: Uuid,
) -> std::result::Result<bool, sqlx::Error> {
    let held:Option<Uuid>=sqlx::query_scalar("SELECT id FROM code_library WHERE id=$1 AND owner_id=lumen_uid() AND kind='code' AND NOT archived FOR UPDATE NOWAIT")
        .bind(entry).fetch_optional(tx.connection()).await?;
    Ok(held.is_some())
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

pub(crate) fn prompt_id(task: Uuid, generation: i32) -> String {
    let id = if generation == 1 {
        task
    } else {
        Uuid::new_v5(&task, &generation.to_be_bytes())
    };
    format!("msg_{}", id.simple())
}

/// Only for presenting already authorized rows. The immutable Code record, not
/// a prompt or a routine that can expire, identifies the automatic turn.
async fn wake_ids(tx: &mut RequestTransaction, ids: &[Uuid]) -> Result<HashSet<Uuid>> {
    if ids.is_empty() {
        return Ok(HashSet::new());
    }
    let rows: Vec<(Uuid, bool)> = sqlx::query_as(
        "SELECT n.task_id, coalesce(n.owner_id=lumen_uid() AND n.owner_id=t.actor_id
           AND n.wake_origin->>'occurrence'=t.idempotency_key AND EXISTS (
             SELECT FROM code_native_turns s WHERE s.task_id=(n.wake_origin->>'source')::uuid
               AND (s.owner_id,s.entry_id,s.session_id)=(n.owner_id,n.entry_id,n.session_id)),false)
         FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
         WHERE n.task_id=ANY($1) AND n.wake_origin IS NOT NULL",
    )
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    rows.into_iter()
        .map(|(id, valid)| valid.then_some(id).ok_or(INVALID))
        .collect()
}

/// Project a whole page, including any embedded history, in one batch. Never
/// persist the display form or pass it back into a model session.
pub(crate) async fn present_turns(
    tx: &mut RequestTransaction,
    rows: Vec<&mut serde_json::Value>,
) -> Result<()> {
    let mut prompts = Vec::new();
    for row in rows {
        let Some(fields) = row.as_object_mut() else {
            continue;
        };
        fields.remove("woken");
        if let Some(id) = fields
            .get("id")
            .and_then(|x| x.as_str())
            .and_then(|id| id.parse().ok())
        {
            prompts.push((id, fields));
        }
    }
    let ids: Vec<Uuid> = prompts.iter().map(|(id, _)| *id).collect();
    let wakes = wake_ids(tx, &ids).await?;
    for (id, fields) in prompts {
        if wakes.contains(&id) {
            fields.insert("woken".into(), serde_json::json!(true));
            fields.insert("prompt".into(), serde_json::json!(""));
        }
    }
    Ok(())
}

impl History {
    pub(super) async fn wake_messages(
        &self,
        tx: &mut RequestTransaction,
    ) -> Result<HashSet<String>> {
        let ids: Vec<_> = self.published.values().map(|t| t.id).collect();
        Ok(wake_ids(tx, &ids)
            .await?
            .into_iter()
            .map(|id| prompt_id(id, 1))
            .collect())
    }

    pub(super) fn page(
        &self,
        one: Option<&str>,
        before: Option<&str>,
        limit: usize,
        wakes: HashSet<String>,
    ) -> Result<serde_json::Value> {
        let (_, saved) = self.restore()?;
        let rows = match saved {
            Some(s) => s.messages().map_err(|_| INVALID)?,
            None => serde_json::json!([]),
        };
        let serde_json::Value::Array(mut items) = rows else {
            return Err(INVALID);
        };
        // Keep internal exchanges in the sealed session for the engine only. Apply
        // the projection before pagination and before resolving individual ids.
        let mut parents = HashMap::new();
        for turn in self.published.values().filter(|t| t.generation > 1) {
            let first = prompt_id(turn.id, 1);
            for n in 1..=turn.generation {
                parents.insert(prompt_id(turn.id, n), (first.clone(), n == turn.generation));
            }
        }
        items.retain_mut(|row| {
            let info = &mut row["info"];
            if let Some(fields) = info.as_object_mut() {
                fields.remove("woken");
            }
            if info["role"] == "user" {
                if info["id"].as_str().is_some_and(|id| wakes.contains(id)) {
                    info["woken"] = serde_json::json!(true);
                    row["parts"] = serde_json::json!([]);
                    return true;
                }
                return info["id"]
                    .as_str()
                    .and_then(|id| parents.get(id))
                    .is_none_or(|(first, _)| info["id"] == *first);
            }
            if let Some((first, last)) = info["parentID"].as_str().and_then(|id| parents.get(id)) {
                info["parentID"] = serde_json::json!(first);
                if !last {
                    // Keep the original tool receipts at their original ids; only the
                    // private wait text and the subsequent internal prompt disappear.
                    return row["parts"].as_array_mut().is_some_and(|parts| {
                        parts.retain(|part| part["type"] == "tool");
                        !parts.is_empty()
                    });
                }
            }
            true
        });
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
            crate::tool_contract::label_parts(&mut item);
            return Ok(item);
        }
        if let Some(id) = before {
            items.truncate(locate(id)?);
        }
        let mut page = items.split_off(items.len().saturating_sub(limit));
        for item in &mut page {
            project_materials(item, &self.material_prompts)?;
        }
        let mut page = serde_json::Value::Array(page);
        // Each tool part says what the person calls its tool (`tool_contract::label`).
        crate::tool_contract::label_parts(&mut page);
        Ok(page)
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
            t.engine_trace->>'code_snapshot' AS reference,t.engine_trace->'code_wait' IS NOT NULL OR t.engine_trace->'waited' IS NOT NULL AS paused,t.lease_until>clock_timestamp() AS live,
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
            let turn = Turn {
                id,
                generation,
                project: row.try_get("entry_project_id")?,
                policy: policy(entry, &row.try_get::<Vec<u8>, _>("contract_hash")?),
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
                // A turn that ended without publishing left no state: the conversation goes on from the
                // turn before it. What it did stays done, and the next turn is told (`taskexec/code.rs`).
                if key.is_none() && matches!(state, Some("failed" | "cancelled" | "interrupted")) {
                    continue;
                }
                // Match worker/clock.rs ordering only for still-undispatched follow-ups.
                // A timestamp never establishes a committed predecessor.
                if own.is_none()
                    && key.is_none()
                    && (generation == 1 || row.try_get::<bool, _>("paused")?)
                    && (state == Some("queued")
                        || (state == Some("waiting_approval")
                            && row.try_get::<bool, _>("paused")?)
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
        self.read_turn(self.published.get(&write).ok_or(INVALID)?, write)
    }
    fn read_turn(&self, turn: &Turn, write: Uuid) -> Result<(Uuid, SessionSnapshot)> {
        let (dir, v) = self.version(turn, write)?;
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
    // Domain separation keeps a private wait from ever serving as a published turn.
    fn paused(&self, binding: &serde_json::Value, offset: i32) -> Result<Turn> {
        let mut turn = self.current.clone().ok_or(INVALID)?;
        turn.generation -= offset;
        if binding["generation"] != turn.generation || turn.generation < 1 {
            return Err(INVALID);
        }
        let fields = (&binding["head"], &binding["model"], &binding["parts"]);
        turn.policy = Sha256::new()
            .chain_update(b"lumen-code-wait-v1")
            .chain_update(turn.policy)
            .chain_update(serde_json::to_vec(&fields).map_err(|_| INVALID)?)
            .finalize()
            .into();
        Ok(turn)
    }
    pub(crate) fn resume(
        &self,
        previous: Uuid,
        binding: &serde_json::Value,
    ) -> Result<SessionSnapshot> {
        let write =
            Uuid::parse_str(binding["write"].as_str().ok_or(INVALID)?).map_err(|_| INVALID)?;
        let (parent, snapshot) = self.read_turn(&self.paused(binding, 1)?, write)?;
        if parent != previous {
            return Err(INVALID);
        }
        Ok(snapshot)
    }
    pub(crate) fn stage(
        &self,
        previous: Uuid,
        snapshot: &SessionSnapshot,
        wait: Option<&serde_json::Value>,
    ) -> Result<Uuid> {
        if previous.is_nil() != self.published.is_empty()
            || (!previous.is_nil() && !self.published.contains_key(&previous))
        {
            return Err(INVALID);
        }
        let id = Uuid::new_v4();
        let paused = wait.map(|binding| self.paused(binding, 0)).transpose()?;
        let (dir, v) = self.version(
            paused.as_ref().or(self.current.as_ref()).ok_or(INVALID)?,
            id,
        )?;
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
        let first = h.stage(Uuid::nil(), &save("first"), None).ok().unwrap();
        // No commit. A staged object cannot promote itself.
        assert!(matches!(h.restore(),Ok((u,None)) if u.is_nil()));
        h.published.insert(first, h.current.take().unwrap());
        h.current = Some(make_turn());
        let second = h.stage(first, &save("second"), None).ok().unwrap();
        let fork = h.stage(first, &save("sibling"), None).ok().unwrap();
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
