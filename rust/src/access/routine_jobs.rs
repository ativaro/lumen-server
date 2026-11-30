//! Global scheduler coordination exposes no arbitrary cross-account query path.
use super::{Database, Device, Error, Postgres, RequestTransaction, Transaction};
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    pub(crate) async fn fail_inactive_observation(
        &self,
        id: Uuid,
        generation: i32,
        message: &str,
    ) -> Result<Option<bool>, Error> {
        let mut tx = self.transaction().await?;
        let state:Option<(bool,String)>=sqlx::query_as("SELECT u.active,t.state FROM tasks t JOIN users u ON u.id=t.actor_id WHERE t.id=$1 AND t.generation=$2 AND t.kind='assistant' AND t.target='server' AND jsonb_typeof(t.watch_snapshot)='object' AND t.watch_snapshot!='{}'::jsonb FOR SHARE OF u")
            .bind(id).bind(generation).fetch_optional(&mut *tx).await?;
        let Some((false, state)) = state else {
            return Ok(None);
        };
        let changed=sqlx::query("UPDATE tasks SET state='failed',error=$3,updated=now() WHERE id=$1 AND generation=$2 AND state='running'")
            .bind(id).bind(generation).bind(message).execute(&mut *tx).await?;
        tx.commit().await?;
        Ok(Some(changed.rows_affected() > 0 || state == "failed"))
    }

    pub(crate) async fn observation_completion_seed(
        &self,
        id: Uuid,
        generation: i32,
    ) -> Result<Option<Value>, Error> {
        let row: Option<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('task',to_jsonb(t)||jsonb_build_object('lease_current',t.lease_until>clock_timestamp()),'routine',to_jsonb(r)) FROM tasks t JOIN routines r ON r.id=t.routine_id JOIN users u ON u.id=t.actor_id AND u.active WHERE t.id=$1 AND t.generation=$2 AND t.actor_id=r.user_id AND t.data_owner=r.data_owner AND t.kind='assistant' AND t.target='server' AND jsonb_typeof(t.watch_snapshot)='object' AND t.watch_snapshot!='{}'::jsonb AND r.watch_project AND lumen_data_actor_role(t.data_owner,t.actor_id) IN ('manager','editor')")
            .bind(id).bind(generation).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }

    pub(crate) async fn routine_seed(
        &self,
        id: Uuid,
        revision: i32,
    ) -> Result<Option<Value>, Error> {
        let row: Option<Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r JOIN users u ON u.id=r.user_id WHERE r.id=$1 AND r.revision=$2 AND r.enabled AND (r.watch_project OR r.project_item_id IS NOT NULL) AND u.active AND lumen_data_actor_role(r.data_owner,u.id) IN ('manager','editor')")
            .bind(id).bind(revision).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }

    pub(crate) async fn routine_gate(&self) -> Result<Transaction<'static, Postgres>, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SELECT pg_advisory_xact_lock(86249003)")
            .execute(&mut *tx)
            .await?;
        Ok(tx)
    }

    /// The schedules of the Infrastructure app whose time has come, with their owners.
    pub(crate) async fn infrastructure_due(&self, now: &str) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT s.id,s.user_id FROM infrastructure_schedules s JOIN users u ON u.id=s.user_id WHERE u.active AND s.next_run<=$1::text::timestamptz ORDER BY s.next_run,s.id LIMIT 20")
            .bind(now)
            .fetch_all(&self.pool)
            .await?)
    }

    /// The Messwerte of the Infrastructure app whose time has come, claimed: their next time is set
    /// before they are read, so that a slow line is never read twice. At most 50 per tick.
    pub(crate) async fn infrastructure_metrics_due(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("UPDATE infrastructure_metrics SET next_run=now()+make_interval(mins=>every) WHERE id IN (SELECT m.id FROM infrastructure_metrics m JOIN users u ON u.id=m.user_id WHERE u.active AND m.next_run<=now() ORDER BY m.next_run,m.id LIMIT 50 FOR UPDATE OF m SKIP LOCKED) RETURNING id,user_id")
            .fetch_all(&self.pool)
            .await?)
    }

    /// Rounds of the Infrastructure app over several systems that go on, across accounts, oldest first.
    pub(crate) async fn infrastructure_rounds_open(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT r.id,r.user_id FROM infrastructure_rounds r JOIN users u ON u.id=r.user_id WHERE u.active AND r.ended IS NULL ORDER BY r.created,r.id LIMIT 50")
            .fetch_all(&self.pool)
            .await?)
    }

    /// Dauerfreigaben whose next window has come, across accounts.
    pub(crate) async fn infrastructure_standing_due(
        &self,
        now: &str,
    ) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT s.id,s.user_id FROM infrastructure_standing s JOIN users u ON u.id=s.user_id WHERE u.active AND s.revoked IS NULL AND s.resting IS NULL AND NOT s.incident AND s.until>now() AND s.next_start<=$1::text::timestamptz ORDER BY s.next_start,s.id LIMIT 50")
            .bind(now)
            .fetch_all(&self.pool)
            .await?)
    }

    /// Open Störfälle older than 15 minutes that have not woken their owner yet, at a system or a
    /// group set to „Weckt dich“, across accounts.
    pub(crate) async fn infrastructure_wake_due(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT i.id,i.user_id FROM infrastructure_incidents i JOIN users u ON u.id=i.user_id WHERE u.active AND i.state='open' AND i.woken IS NULL AND i.opened<=now()-interval '15 minutes' AND EXISTS(SELECT 1 FROM infrastructure_systems s WHERE s.id=ANY(i.systems) AND (s.wake OR EXISTS(SELECT 1 FROM infrastructure_wake_groups g WHERE g.user_id=i.user_id AND g.name=ANY(s.groups)))) ORDER BY i.opened,i.id LIMIT 50")
            .fetch_all(&self.pool)
            .await?)
    }

    /// Proposals taken without asking that wait to be sent, across accounts, oldest first.
    pub(crate) async fn infrastructure_unasked(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT p.id,p.user_id FROM infrastructure_proposals p JOIN users u ON u.id=p.user_id WHERE u.active AND p.unasked AND p.state='executing' AND p.started IS NULL ORDER BY p.created,p.id LIMIT 20")
            .fetch_all(&self.pool)
            .await?)
    }

    pub(crate) async fn routine_schedule(
        &self,
        now: &str,
    ) -> Result<Option<RoutineSchedule>, Error> {
        let mut guard = self.transaction().await?;
        let acquired: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249003)")
            .fetch_one(&mut *guard)
            .await?;
        if !acquired {
            return Ok(None);
        }
        let rows:Vec<Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r JOIN users u ON u.id=r.user_id WHERE r.enabled AND u.active AND lumen_data_actor_role(r.data_owner,u.id) IN ('manager','editor') AND r.next_run<=$1::text::timestamptz ORDER BY r.next_run,r.id LIMIT 20")
            .bind(now).fetch_all(&mut *guard).await?;
        Ok(Some(RoutineSchedule {
            _guard: guard,
            rows: rows.into_iter().map(|v| v.0).collect(),
        }))
    }
}

pub(crate) struct RoutineSchedule {
    _guard: Transaction<'static, Postgres>,
    pub(crate) rows: Vec<Value>,
}

impl RequestTransaction {
    pub(crate) async fn inherit_observation_origin(
        &mut self,
        id: Uuid,
        generation: i32,
    ) -> Result<(), Error> {
        if self.session.device != Device::Worker {
            return Err(Error::Scope);
        }
        let value: Option<Json<Value>> = sqlx::query_scalar("SELECT coalesce(engine_trace->'automation_origin','[]'::jsonb) FROM tasks WHERE id=$1 AND generation=$2 AND actor_id=$3 AND jsonb_typeof(watch_snapshot)='object' AND watch_snapshot!='{}'::jsonb")
            .bind(id).bind(generation).bind(self.session.id).fetch_optional(self.connection()).await?;
        let origin: Vec<String> =
            serde_json::from_value(value.ok_or(Error::Scope)?.0).map_err(|_| Error::Scope)?;
        if origin.len() > 32
            || origin.iter().any(|v| {
                v.len() != 24
                    || !v
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
        {
            return Err(Error::Scope);
        }
        self.automation_origin = origin;
        Ok(())
    }

    pub(crate) async fn pause_revoked_project_routine(
        &mut self,
        id: Uuid,
        revision: i32,
    ) -> Result<bool, Error> {
        if self.session.device != Device::Worker {
            return Err(Error::Scope);
        }
        let actor = self.session.id;
        // Revocation hides the routine from RLS; the worker may only disable its own exact revision.
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let result = sqlx::query("UPDATE routines r SET enabled=false,revision=revision+1,next_review_at=NULL,project_error='Thema oder Quellen nicht mehr verfügbar. Auswahl prüfen und erneut aktivieren.' WHERE r.id=$1 AND r.revision=$2 AND r.user_id=$3 AND r.enabled AND r.project_id IS NOT NULL AND (r.watch_project OR r.project_item_id IS NOT NULL) AND NOT EXISTS(SELECT 1 FROM project_collections p LEFT JOIN project_collection_members m ON m.project_id=p.id AND m.user_id=$3 WHERE p.id=r.project_id AND (p.owner_id=$3 OR m.role IN ('manager','editor')))")
            .bind(id).bind(revision).bind(actor).execute(self.connection()).await;
        let restored = sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await;
        let result = result?;
        restored?;
        Ok(result.rows_affected() > 0)
    }

    pub(crate) async fn enqueue_routine_capture(
        &mut self,
        id: Uuid,
        revision: i32,
        occurrence: Option<String>,
    ) -> Result<bool, Error> {
        if self.session.device != Device::Worker {
            return Err(Error::Scope);
        }
        let actor = self.session.id;
        let mut arguments = json!({"routine_id":id,"revision":revision});
        if let Some(occurrence) = occurrence {
            arguments["occurrence"] = json!(occurrence);
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let result=sqlx::query("INSERT INTO procrastinate_jobs(queue_name,task_name,priority,lock,queueing_lock,args) SELECT 'watch-sources','lumen.watch.capture',0,'watch:'||r.id::text,'watch:'||r.id::text||':'||r.revision::text,$4 FROM routines r WHERE r.id=$1 AND r.revision=$2 AND r.user_id=$3 AND r.enabled AND (r.watch_project OR r.project_item_id IS NOT NULL) AND lumen_data_actor_role(r.data_owner,$3) IN ('manager','editor') ON CONFLICT DO NOTHING")
            .bind(id).bind(revision).bind(actor).bind(Json(arguments)).execute(self.connection()).await;
        let restored = sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await;
        let result = result?;
        restored?;
        Ok(result.rows_affected() > 0)
    }
}

impl Database {
    /// One clock owner: due block triggers and running typed runs, under the global trigger lock.
    pub(crate) async fn block_trigger_schedule(
        &self,
        now: &str,
    ) -> Result<Option<RoutineSchedule>, Error> {
        let mut guard = self.transaction().await?;
        let acquired: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249008)")
            .fetch_one(&mut *guard)
            .await?;
        if !acquired {
            return Ok(None);
        }
        let rows:Vec<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('trigger',true,'entry_id',t.entry_id,'owner_id',t.owner_id,'revision',t.revision,'entry_revision',t.entry_revision) FROM code_block_triggers t JOIN users u ON u.id=t.owner_id WHERE t.enabled AND u.active AND t.next_run<=$1::text::timestamptz ORDER BY t.updated LIMIT 20")
            .bind(now).fetch_all(&mut *guard).await?;
        Ok(Some(RoutineSchedule {
            _guard: guard,
            rows: rows.into_iter().map(|v| v.0).collect(),
        }))
    }
}

impl RoutineSchedule {
    /// Running typed runs, read after this tick's trigger starts were committed.
    pub(crate) async fn block_runs(&mut self, now: &str) -> Result<Vec<Value>, Error> {
        let rows: Vec<Json<Value>> = sqlx::query_scalar::<_,Json<Value>>("SELECT jsonb_build_object('trigger',false,'id',b.id,'entry_id',b.entry_id,'owner_id',b.owner_id,'revision',b.revision,'remote',b.value->'remote_proof'->>'kind') FROM code_block_runs b JOIN users u ON u.id=b.owner_id WHERE u.active AND b.state='running' AND b.value->'plan'->>'version'='3' AND (b.value->>'model_wait_until' IS NULL OR (b.value->>'model_wait_until')::timestamptz<=$1::text::timestamptz) ORDER BY b.updated LIMIT 20")
            .bind(now).fetch_all(&mut *self._guard).await?;
        Ok(rows.into_iter().map(|v| v.0).collect())
    }
}

impl RequestTransaction {
    /// The clock acts through a run's stored device grant exactly as that device's own request.
    pub(crate) async fn clock_device(&mut self, device: Uuid, bound: bool) -> Result<(), Error> {
        if self.session.device != Device::Worker {
            return Err(Error::Scope);
        }
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let row: Result<Option<(String, Vec<String>)>, _> = sqlx::query_as(
            "SELECT kind,capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked",
        )
        .bind(device)
        .bind(actor)
        .fetch_optional(self.connection())
        .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        let Some((kind, capabilities)) = row? else {
            return Err(Error::Scope);
        };
        self.session.device = match kind.as_str() {
            "desktop" if bound => Device::Desktop {
                id: device,
                app: "code".into(),
            },
            "mobile" if bound => Device::Mobile(device),
            _ if bound => return Err(Error::Scope),
            _ => Device::Paired(device),
        };
        self.session.capabilities = capabilities;
        Ok(())
    }

    /// Events written for a background run carry its stored causal chain.
    pub(crate) fn originate(&mut self, origin: &Value) -> Result<(), Error> {
        if origin.is_null() {
            return Ok(());
        }
        let origin: Vec<String> =
            serde_json::from_value(origin.clone()).map_err(|_| Error::Scope)?;
        if origin.len() > 32
            || origin.iter().any(|v| {
                v.len() != 24
                    || !v
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
        {
            return Err(Error::Scope);
        }
        self.automation_origin = origin;
        Ok(())
    }

    /// taskexec: what follows in this transaction is no longer caused by an automation.
    pub(crate) fn unoriginated(&mut self) {
        self.automation_origin.clear();
    }
}
