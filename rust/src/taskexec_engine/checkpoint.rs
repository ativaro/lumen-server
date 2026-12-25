//! The task is the sole publication point. Only a committed reference can be
//! imported. The worker never discovers or selects a version by listing files.
pub(crate) mod sealed;
use super::{ApiError, Slot, SqlJson, StatusCode, Uuid, Value, json};
use crate::{engine_process::run_folder, tool_dispatch::Tools};
use lumen_engine::SessionSnapshot;
use sealed::Version;
use sha2::{Digest, Sha256};
use std::{
    path::PathBuf,
    sync::{Arc, OnceLock, Weak},
};
use tokio::sync::Mutex;

const STOP: ApiError = ApiError(StatusCode::CONFLICT, crate::taskexec_resume::NO_SESSION);

/// The saved session with `rules` as its permissions, never the ones it was saved with: an update of the server may have
/// changed what a session is allowed, and ends no waiting run for that.
fn ruled(sid: &str, saved: &SessionSnapshot, rules: Value) -> Result<SessionSnapshot, ApiError> {
    let bytes = saved.encode().map_err(|_| STOP)?;
    let mut data: Value = serde_json::from_slice(&bytes).map_err(|_| STOP)?;
    data["info"]["permissions"] = rules;
    let bytes = serde_json::to_vec(&data).map_err(|_| STOP)?;
    SessionSnapshot::decode(sid, &bytes).map_err(|_| STOP)
}

pub(crate) struct Journal {
    tools: Arc<Tools>,
    binding: [u8; 32],
    /// The engine, its session and the model ("provider/model") of this exchange.
    active: OnceLock<(Weak<Slot>, String, String)>,
    run_lock: Arc<OnceLock<std::fs::File>>,
    previous: Mutex<Option<Value>>,
}

impl Journal {
    pub(crate) fn new(
        tools: Arc<Tools>,
        task: &Value,
        run_lock: Arc<OnceLock<std::fs::File>>,
    ) -> Result<Self, ApiError> {
        // Include only stable inputs. In particular the per-process token, listening
        // port and notice on continuation are not the identity of a connection. The model and its
        // connection are not part of it: the person may choose another while the run waits. Nor is
        // what a session may do: `restore` sets what this version of the server allows.
        let mut hash = Sha256::new();
        for value in [
            &task["prompt"],
            &task["model"],
            &task["persona_choice"],
            &task["attachments"],
            &task["context_ids"],
            &task["routine_id"],
            &task["tool_device_id"],
            &task["parent_id"],
        ] {
            hash.update(serde_json::to_vec(value).map_err(|_| STOP)?);
            hash.update([0]);
        }
        // The offered connections are not part of it: every exchange with a service is proven by itself, so a change
        // ends no waiting run. Their empty place stays, or an update of the server would end every waiting run.
        hash.update(
            serde_json::to_vec(&(
                [(); 0],
                &tools.policy,
                tools.mobile,
                tools.watched,
                tools.member,
            ))
            .map_err(|_| STOP)?,
        );
        Ok(Self {
            tools,
            binding: hash.finalize().into(),
            active: OnceLock::new(),
            run_lock,
            previous: Mutex::new(None),
        })
    }

    /// The run waits for her or for its subtasks: its exchange ends with this step.
    pub(crate) fn pausing(&self) -> bool {
        self.tools.waiting()
    }

    fn folder(&self) -> Result<PathBuf, ApiError> {
        run_folder(self.tools.actor, self.tools.task)
            .map(|p| p.with_file_name(format!("sealed-{}", self.tools.task)))
            .ok_or(STOP)
    }

    fn version<'a>(&self, session: &'a str, write: Uuid, generation: i32) -> Version<'a> {
        Version {
            account: self.tools.actor,
            owner: self.tools.owner.0,
            project: self.tools.owner.1,
            task: self.tools.task,
            generation,
            session,
            write,
            policy: self.binding,
        }
    }

    /// An answer of this session that broke off, as the relay saw it (`torn_answer`).
    pub(crate) async fn torn(&self, lost: &Value) {
        let Some((_, sid, model)) = self.active.get() else {
            return;
        };
        let t = &self.tools;
        if crate::token_usage::torn(&t.db, t.actor, t.task, sid, model, lost)
            .await
            .is_err()
        {
            crate::worker::log("engine.usage.failed", "");
        }
    }

    pub(super) fn attach(&self, slot: &Arc<Slot>, sid: &str, model: &str) -> Result<(), ApiError> {
        if let Some(lock) = slot.engine.retain_run_lock() {
            self.run_lock.set(lock).map_err(|_| STOP)?;
        }
        self.active
            .set((Arc::downgrade(slot), sid.to_owned(), model.to_owned()))
            .map_err(|_| STOP)
    }

    async fn reference(&self, sid: &str) -> Result<Value, ApiError> {
        let t = &self.tools;
        let mut tx = t.db.mcp_actor(t.actor).await?;
        let SqlJson(pointer): SqlJson<Value> = sqlx::query_scalar(
            "SELECT engine_trace->'checkpoint' FROM tasks WHERE id=$1 AND actor_id=lumen_uid()
             AND data_owner=$2::text::lumen_data_owner AND generation=$3 AND engine_session=$4
             AND state='running' AND lease_until>clock_timestamp()",
        )
        .bind(t.task)
        .bind(t.owner.sql())
        .bind(t.generation)
        .bind(sid)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(STOP)?;
        tx.commit().await?;
        Ok(pointer)
    }

    // The engine is the fresh, exclusively locked process for this task. Recheck
    // source consent on both sides of the potentially long disk/crypto operation.
    pub(super) async fn restore(
        &self,
        slot: &Slot,
        sid: &str,
        body: &Value,
        remote: &serde_json::Map<String, Value>,
    ) -> Result<(), ApiError> {
        let mut previous = self.previous.lock().await;
        self.tools.validate().await?;
        let pointer = self.reference(sid).await?;
        let write = serde_json::from_value(pointer["write"].clone()).map_err(|_| STOP)?;
        let generation: i32 =
            serde_json::from_value(pointer["generation"].clone()).map_err(|_| STOP)?;
        if generation < 1 || generation >= self.tools.generation || previous.is_some() {
            return Err(STOP);
        }
        let dir = self.folder()?;
        let profile = run_folder(self.tools.actor, self.tools.task).ok_or(STOP)?;
        let id = sid.to_owned();
        let v = self.version("", write, generation);
        let snapshot =
            tokio::task::spawn_blocking(move || Version { session: &id, ..v }.read(&dir))
                .await
                .map_err(|_| STOP)?
                .map_err(|_| STOP)?;
        let info = snapshot.info();
        let selected = crate::engine_session::selected_skills()?;
        let names = remote.keys().cloned().collect::<Vec<_>>();
        let rules = crate::engine_session::rules(&selected, &names)
            .iter()
            .map(|rule| json!({"action":rule["permission"],"effect":rule["action"],"resource":rule["pattern"]}))
            .collect::<Vec<_>>();
        if info["agent"] != body["agent"]
            || info["location"]["directory"] != profile.to_str().ok_or(STOP)?
            || self.reference(sid).await? != pointer
        {
            return Err(STOP);
        }
        self.tools.validate().await?;
        let ruled = ruled(sid, &snapshot, rules.into())?;
        slot.engine
            .import_session(sid, &ruled)
            .await
            .map_err(|_| STOP)?;
        let (provider, model) = (&body["model"]["providerID"], &body["model"]["modelID"]);
        if info["model"]["providerID"] != *provider || info["model"]["id"] != *model {
            let chosen = json!({"model":{"providerID":provider,"id":model}});
            crate::engine_process::untranslated(&slot.engine)
                .ok_or(STOP)?
                .setup_call(
                    axum::http::Method::POST,
                    &format!("/api/session/{sid}/model"),
                    Some(chosen),
                )
                .await
                .ok()
                .filter(|answer| answer.status.is_success())
                .ok_or(STOP)?;
        }
        *previous = Some(pointer);
        Ok(())
    }

    pub(crate) async fn save(&self) -> Result<(), ApiError> {
        let mut previous = self.previous.lock().await;
        let (weak, sid, _) = self.active.get().ok_or(STOP)?;
        let slot = weak.upgrade().ok_or(STOP)?;
        let t = &self.tools;
        let snapshot = slot.engine.export_session(sid).await.map_err(|_| STOP)?;
        let dir = self.folder()?;
        let write = Uuid::new_v4();
        let id = sid.clone();
        let v = self.version("", write, t.generation);
        tokio::task::spawn_blocking(move || {
            crate::engine_process::private_dir(&dir)?;
            Version { session: &id, ..v }
                .stage(&dir, &snapshot)
                .map_err(|_| STOP)
        })
        .await
        .map_err(|_| STOP)??;
        t.validate().await?;
        let mut tx = t.db.mcp_actor(t.actor).await?;
        // Check the lease after acquiring the row, even if another writer held it.
        sqlx::query("SELECT id FROM tasks WHERE id=$1 AND actor_id=lumen_uid() FOR UPDATE")
            .bind(t.task)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(STOP)?;
        let mut next = json!({"write":write,"generation":t.generation});
        if let Some(id) = self
            .run_lock
            .get()
            .and_then(crate::engine_process::folder_id)
        {
            next["folder"] = json!(id);
        }
        let changed=sqlx::query(
            "UPDATE tasks SET engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{checkpoint}',$5)
             WHERE id=$1 AND actor_id=lumen_uid() AND data_owner=$2::text::lumen_data_owner
             AND generation=$3 AND engine_session=$4 AND state='running' AND lease_until>clock_timestamp()
             AND (engine_trace->'checkpoint') IS NOT DISTINCT FROM $6::jsonb")
            .bind(t.task).bind(t.owner.sql()).bind(t.generation).bind(sid).bind(SqlJson(&next))
            .bind(previous.as_ref().map(SqlJson)).execute(tx.connection()).await?;
        if changed.rows_affected() != 1 {
            return Err(STOP);
        }
        tx.commit().await?;
        // Never unlink a possibly committed file on an uncertain transaction result.
        if let Some(old) = previous.replace(next)
            && let Ok(old_id) = serde_json::from_value::<Uuid>(old["write"].clone())
        {
            let _ = tokio::fs::remove_file(self.folder()?.join(old_id.to_string())).await;
        }
        Ok(())
    }
}
