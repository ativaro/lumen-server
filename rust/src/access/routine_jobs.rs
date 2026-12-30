//! Global scheduler coordination exposes no arbitrary cross-account query path.
use super::{Database, Device, Error, Postgres, RequestTransaction, Transaction};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

/// The sync filed new mail for `$user` since the look before `$next`: a rule or routine on new mail then looks at once
/// (`woken`) instead of waiting out its 15 seconds. One that pauses longer (a provider said so) waits.
macro_rules! mail_came {
    ($user:literal, $next:literal) => {
        concat!(
            "EXISTS(SELECT 1 FROM mail_accounts a JOIN inbox_message_states m ON m.account_id=a.id AND m.folder='INBOX' WHERE a.user_id=", $user,
            " AND m.updated>", $next, "-interval '15 seconds' AND m.created>", $next, "-interval '15 seconds')"
        )
    };
}

/// A run (`$b`) whose step waits for the person and can do nothing until she answers or her time is up: the clock neither
/// reads its sources again for it nor lets it take a place among the due ones.
macro_rules! waits_for_her {
    ($b:literal) => {
        concat!(
            "EXISTS(SELECT 1 FROM tasks w WHERE w.id=(",
            $b,
            ".value->'steps'->",
            $b,
            ".cursor->>'waiting')::uuid AND (w.state='waiting_approval' OR EXISTS(SELECT 1 FROM acts a WHERE a.task_id=w.id AND a.state='proposed' AND a.expires>clock_timestamp()) OR EXISTS(SELECT 1 FROM proposals p WHERE p.task_id=w.id AND p.state='pending' AND p.expires>clock_timestamp())))"
        )
    };
}

impl Database {
    /// The Messwerte of the Infrastructure app whose time has come, claimed: their next time is set
    /// before they are read, so that a slow line is never read twice. At most 50 per tick.
    pub(crate) async fn infrastructure_metrics_due(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("UPDATE infrastructure_metrics SET next_run=now()+make_interval(mins=>every) WHERE id IN (SELECT m.id FROM infrastructure_metrics m JOIN users u ON u.id=m.user_id WHERE u.active AND m.next_run<=now() ORDER BY m.next_run,m.id LIMIT 50 FOR UPDATE OF m SKIP LOCKED) RETURNING id,user_id")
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
        Ok(sqlx::query_as("SELECT i.id,i.user_id FROM infrastructure_incidents i JOIN users u ON u.id=i.user_id WHERE u.active AND i.state='open' AND i.woken IS NULL AND i.opened<=now()-interval '15 minutes' AND (EXISTS(SELECT 1 FROM infrastructure_systems s WHERE s.id=ANY(i.systems) AND (s.wake OR EXISTS(SELECT 1 FROM infrastructure_wake_groups g WHERE g.user_id=i.user_id AND g.name=ANY(s.groups)))) OR EXISTS(SELECT 1 FROM infrastructure_share_wakes w JOIN infrastructure_shares m ON m.owner_id=w.owner_id AND m.user_id=w.user_id WHERE w.owner_id=i.user_id AND m.notify AND m.role<>'read' AND i.opened>w.since-interval '15 minutes')) ORDER BY i.opened,i.id LIMIT 50")
            .fetch_all(&self.pool)
            .await?)
    }

    /// Proposals taken without asking that wait to be sent, across accounts, oldest first.
    pub(crate) async fn infrastructure_unasked(&self) -> Result<Vec<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT p.id,p.user_id FROM infrastructure_proposals p JOIN users u ON u.id=p.user_id WHERE u.active AND p.unasked AND p.state='executing' AND p.started IS NULL ORDER BY p.created,p.id LIMIT 20")
            .fetch_all(&self.pool)
            .await?)
    }

    /// Wakes of Lumen's own: one whose end date has passed or whose conversation is gone ends (also
    /// an event wake, which no clock ever calls); a wake or a one-time routine that ended more than
    /// two days ago goes, since its runs count in the budget of the last 24 hours until then. It stays while a run of it still
    /// works or waits for the person's yes: without its wake that run would no longer be one of theirs.
    pub(crate) async fn wake_purge(&self) -> Result<u64, crate::api::ApiError> {
        let swept = sqlx::query("UPDATE routines r SET ended=now(),next_run=NULL,pending='[]'::jsonb WHERE r.origin='lumen' AND r.ended IS NULL AND (r.until<now() OR NOT EXISTS(SELECT 1 FROM tasks t WHERE t.conversation_id=r.wake_conversation AND NOT t.dismissed))")
            .execute(&self.pool)
            .await?
            .rows_affected();
        Ok(swept
            + sqlx::query(
                "DELETE FROM routines r WHERE r.ended<now()-interval '2 days' AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.routine_id=r.id AND (t.state<>ALL($1)
                  OR t.state IN ('failed','interrupted') AND NOT t.dismissed AND NOT t.conversation_deleted
                  AND NOT EXISTS(SELECT 1 FROM tasks m WHERE m.rerun_of=t.id)))",
            )
            .bind(&crate::wake::TERMINAL[..])
            .execute(&self.pool)
            .await?
            .rows_affected())
    }

    /// The looks under way (`look`), the oldest first. Read under the clock's lock, which `routine_schedule` holds.
    pub(crate) async fn routine_looks(&self) -> Result<Vec<Value>, crate::api::ApiError> {
        let rows: Vec<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'user_id',user_id,'pending',check_pending) FROM routines r WHERE check_pending IS NOT NULL AND check_rule IS NULL AND EXISTS(SELECT 1 FROM users u WHERE u.id=r.user_id AND u.active) ORDER BY check_pending->>'since'")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.into_iter().map(|row| row.0).collect())
    }

    pub(crate) async fn routine_schedule(
        &self,
        now: &str,
    ) -> Result<Option<RoutineSchedule>, Error> {
        // The lock holds while every due routine is served, however long that takes.
        let Some(mut guard) = self.worker_lock(86249003).await? else {
            return Ok(None);
        };
        let rows:Vec<Json<Value>> = sqlx::query_scalar(concat!("SELECT to_jsonb(r)||jsonb_build_object('woken',r.next_run>$1::text::timestamptz) FROM routines r JOIN users u ON u.id=r.user_id WHERE r.enabled AND u.active AND lumen_data_actor_role(r.data_owner,u.id) IN ('manager','editor') AND (r.next_run<=$1::text::timestamptz OR r.next_run<=$1::text::timestamptz+interval '15 seconds' AND r.trigger='mail.received' AND ", mail_came!("r.user_id", "r.next_run"), ") ORDER BY r.next_run,r.id"))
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
        let rows:Vec<Json<Value>> = sqlx::query_scalar(concat!("SELECT jsonb_build_object('trigger',true,'entry_id',t.entry_id,'owner_id',t.owner_id,'revision',t.revision,'entry_revision',t.entry_revision,'woken',t.next_run>$1::text::timestamptz) FROM code_block_triggers t JOIN users u ON u.id=t.owner_id WHERE t.enabled AND u.active AND (t.next_run<=$1::text::timestamptz OR t.next_run<=$1::text::timestamptz+interval '15 seconds' AND t.observed ? 'high' AND ", mail_came!("t.owner_id", "t.next_run"), ") AND NOT EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=t.entry_id AND (b.state='waiting_approval' OR b.state='running' AND ", waits_for_her!("b"), ")) ORDER BY t.updated LIMIT 20"))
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
        let rows: Vec<Json<Value>> = sqlx::query_scalar::<_,Json<Value>>(concat!("SELECT jsonb_build_object('trigger',false,'id',b.id,'entry_id',b.entry_id,'owner_id',b.owner_id,'revision',b.revision,'remote',b.value->'remote_proof'->>'kind') FROM code_block_runs b JOIN users u ON u.id=b.owner_id WHERE u.active AND b.state='running' AND b.value->'plan'->>'version'='3' AND (b.value->>'model_wait_until' IS NULL OR b.value->'steps'->b.cursor->>'task_id' IS NOT NULL OR (b.value->>'model_wait_until')::timestamptz<=$1::text::timestamptz) AND NOT ", waits_for_her!("b"), " ORDER BY b.updated LIMIT 20"))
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
}

impl super::ToolCall {
    /// Only the current tool receipt may delegate this turn to the clock.
    pub(crate) async fn bind_wake_source(
        &mut self,
        db: &Database,
        wake: Uuid,
        receipt: Uuid,
    ) -> Result<(), crate::api::ApiError> {
        let (task, generation) = self.run().ok_or(Error::Scope)?;
        self.request
            .bind_code_wake(db.origin(), task, wake, Some((generation, receipt)))
            .await
    }
}

impl RequestTransaction {
    /// The clock can also be delegated the receipt of the card just settled for this turn.
    pub(crate) async fn bind_code_wake(
        &mut self,
        server: &str,
        task: Uuid,
        wake: Uuid,
        proof: Option<(i32, Uuid)>,
    ) -> Result<(), crate::api::ApiError> {
        let source: Option<(Uuid, String)> =
            sqlx::query_as("SELECT entry_id,session_id FROM code_native_turns WHERE task_id=$1")
                .bind(task)
                .fetch_optional(self.connection())
                .await?;
        let Some((entry, session)) = source else {
            return Ok(());
        };
        crate::code_runtime::turn_origin(self, task, entry).await?;
        let lineage =
            crate::code_runtime::turn_materials(self, server, entry, Some(&session), None).await?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let saved = sqlx::query_scalar::<_, bool>("SELECT lumen_record_code_wake($1,$2,$3,$4,$5)")
            .bind(task)
            .bind(proof.map(|(generation, _)| generation))
            .bind(proof.map(|(_, receipt)| receipt))
            .bind(wake)
            .bind(lineage)
            .fetch_one(self.connection())
            .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if !saved? {
            return Err(Error::Scope.into());
        }
        Ok(())
    }

    /// Before either a look or its turn, lock the Code project of the conversation, if any.
    pub(crate) async fn woken_project(
        &mut self,
        conversation: Uuid,
    ) -> Result<Option<(Uuid, String)>, crate::api::ApiError> {
        let project: Option<(Uuid, String)> =
            sqlx::query_as("SELECT entry_id,session_id FROM code_native_turns WHERE task_id=$1")
                .bind(conversation)
                .fetch_optional(self.connection())
                .await?;
        let Some((project, session)) = project else {
            return Ok(None);
        };
        if self.session.device != Device::Worker {
            return Err(Error::Scope.into());
        }
        match crate::code_runtime::history::lock_existing(self, project).await {
            Ok(true) => Ok(Some((project, session))),
            Ok(false) => Err(Error::Scope.into()),
            Err(error) if crate::routine_jobs::busy(&error) => Err(crate::api::ApiError(
                axum::http::StatusCode::CONFLICT,
                "Das Projekt ist noch beschäftigt.",
            )),
            Err(error) => Err(error.into()),
        }
    }

    /// The ordinary clock already holds the occurrence. Only that transaction
    /// can bind its new turn, before the outbox makes the task dispatchable.
    pub(crate) async fn bind_woken_turn(
        &mut self,
        task: Uuid,
        conversation: Uuid,
        parent: Uuid,
        due: Option<&str>,
        server: &str,
    ) -> Result<(), crate::api::ApiError> {
        let Some((project, session)) = self.woken_project(conversation).await? else {
            return Ok(());
        };
        crate::code_runtime::capacity(self, project).await?;
        let prior =
            crate::code_runtime::history::History::load(self, project, &session, None).await?;
        let tip = tokio::task::spawn_blocking(move || prior.restore().map(|(tip, _)| tip))
            .await
            .map_err(|_| Error::Scope)??;
        let confirmed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN code_native_turns n ON n.task_id=t.id WHERE t.id=$1 AND t.state='completed' AND t.engine_trace->>'code_snapshot'=$2 AND n.entry_id=$3 AND n.session_id=$4 FOR SHARE OF t)")
            .bind(parent).bind(tip.to_string()).bind(project).bind(session).fetch_one(self.connection()).await?;
        if !confirmed {
            return Err(Error::Scope.into());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let bound = sqlx::query_scalar::<_, Option<bool>>("SELECT lumen_issue_code_wake($1,$2)")
            .bind(task)
            .bind(due)
            .fetch_one(self.connection())
            .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        match bound? {
            Some(true) => {}
            Some(false) => return Err(Error::Scope.into()),
            None => {
                return Err(crate::api::ApiError(
                    axum::http::StatusCode::CONFLICT,
                    "Das Projekt ist noch beschäftigt.",
                ));
            }
        }
        let (entry,device,Json(lineage)):(Uuid,Option<Uuid>,Json<Vec<String>>)=sqlx::query_as("SELECT entry_id,device_id,wake_origin->'lineage' FROM code_native_turns WHERE task_id=$1")
            .bind(task).fetch_one(self.connection()).await?;
        if let Some(device) = device {
            self.clock_device(device, true).await?;
        }
        crate::code_runtime::turn_origin(self, task, entry).await?;
        crate::code_runtime::turn_materials(self, server, entry, None, Some(lineage)).await?;
        Ok(())
    }
}
