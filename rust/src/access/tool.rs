//! Local worker entry only: possession of database credentials is the transport authority.
//! The Python dispatcher retains origin/policy fences until their owning stages move to Rust.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::{Row, types::Json};
use uuid::Uuid;

/// SQL: the states of a run `t` whose calls, held steps, requests and messages her yes can still carry out. A limit, the
/// provider or a restart ends a run badly, not what it prepared: only her own stop does.
macro_rules! unstopped {
    () => {
        "t.state IN ('running','waiting_approval','completed','queued','pause_requested','paused','failed','interrupted')"
    };
}
pub(crate) use unstopped;

/// A routine's own tool calls, pending cards and continuations need the same revision.
/// A manual start also runs while its schedule is off.
macro_rules! current_routine {
    ($id:literal, $manual:literal, $revision:literal) => {
        concat!(
            "SELECT true FROM routines r WHERE r.id=",
            $id,
            " AND (r.enabled OR ",
            $manual,
            ") AND r.revision=",
            $revision,
            " FOR SHARE"
        )
    };
}
pub(crate) use current_routine;

/// SQL: a card `c` her yes still carries out although its run `t` failed or was interrupted: the yes is the call itself
/// (`runs_on_yes`, their names bound at `$names`), so the run need not go on. Her own stop ends it.
macro_rules! outlives {
    ($names:literal) => {
        concat!(
            "t.state IN ('failed','interrupted') AND c.name=ANY(",
            $names,
            ") AND NOT jsonb_exists(c.confirmation,'repeat')"
        )
    };
}
pub(crate) use outlives;

const OUTSIDE_AUDIENCE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
);
const INACTIVE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
);
/// A run of a routine that is no longer the one it started from: she reads it where her yes came too late.
const ROUTINE_MOVED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Routine wurde inzwischen geändert oder pausiert. Dieser Auftrag ist nicht mehr aktiv.",
);

/// The run of this task still holds its lease.
pub(crate) async fn leased(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    let live: bool =
        sqlx::query_scalar("SELECT lease_until>clock_timestamp() FROM tasks WHERE id=$1")
            .bind(task)
            .fetch_one(tx.connection())
            .await?;
    if !live {
        return Err(INACTIVE);
    }
    Ok(())
}

/// Writes `mark` into the result of a receipt that is still open, in the transaction at hand; whether it was open.
pub(crate) async fn mark(
    tx: &mut RequestTransaction,
    receipt: Uuid,
    mark: Value,
) -> Result<bool, ApiError> {
    let marked = sqlx::query("UPDATE assistant_tool_calls SET result=coalesce(result,'{}'::jsonb)||$2 WHERE id=$1 AND actor_id=lumen_uid() AND state='started'")
        .bind(receipt)
        .bind(Json(mark))
        .execute(tx.connection())
        .await?;
    Ok(marked.rows_affected() == 1)
}

pub struct ToolCall {
    pub request: RequestTransaction,
    pub name: String,
    pub arguments: Value,
    pub destination: String,
    /// The receipt that keeps this call, where a run made it.
    receipt: Option<Uuid>,
    task: Option<Uuid>,
    generation: Option<i32>,
    /// Whether the person watches this run (`tasks.watched`). A call outside any task is hers only from a
    /// phone: the token of any other device is held by every program on that computer.
    watched: bool,
    /// Her yes stands for exactly this call (`step_call`): the run it belongs to has ended, and it is not held again.
    allowed: bool,
    /// Her yes to the plan this call asked with (`on_yes`): the call is made once more, as the tool, in her answer.
    yes: Option<Yes>,
    /// Whether the tool asked her instead of carrying out the call (`asked_again`): the call, or her answer, then commits
    /// what it wrote and is refused.
    asked_again: bool,
    /// The pending step's sources were checked before the savepoint. A fresh
    /// authorization after a wait always builds a fresh call.
    step_workflow_checked: bool,
}

/// What a tool needs of her yes to carry out its plan (`tool_approval::reply`, `tool::carry`): the plan exactly as she was
/// shown it, the receipt that holds it, and the sign of the card she saw where a card was asked again.
#[derive(Clone)]
pub(crate) struct Yes {
    pub plan: Value,
    pub receipt: Uuid,
    pub renewed: Option<String>,
}

impl Database {
    pub(crate) async fn task_context(&self, task: Uuid) -> Result<RequestTransaction, ApiError> {
        let actor: Uuid = sqlx::query_scalar("SELECT actor_id FROM tasks WHERE id=$1")
            .bind(task)
            .fetch_optional(&self.pool)
            .await?
            .ok_or(INACTIVE)?;
        Ok(self.mcp_actor(actor).await?)
    }

    pub async fn reader_tool(
        &self,
        device: Uuid,
        name: String,
        arguments: Value,
        writing: bool,
    ) -> Result<ToolCall, ApiError> {
        // MCP calls already authenticate the bearer at the endpoint; this local-only boundary rechecks its saved device.
        let permitted = if writing {
            matches!(
                name.as_str(),
                "lumen_code_prepare"
                    | "lumen_code_start"
                    | "lumen_code_control"
                    | "lumen_code_activation"
                    | "lumen_notification_send"
                    | "lumen_routine_prepare"
                    | "lumen_server_routine_create"
                    | "lumen_server_routine_edit"
                    | "lumen_server_routine_enable"
                    | "lumen_notification_state"
                    | "lumen_notification_remind"
                    | "lumen_project_task_update"
                    | "lumen_inbox_contact_save"
                    | "lumen_inbox_contact_archive"
                    | "lumen_inbox_calendar_propose"
                    | "lumen_inbox_calendar_edit"
                    | "lumen_calendar_propose"
                    | "lumen_inbox_draft"
                    | "lumen_inbox_organize"
                    | "lumen_inbox_rule_prepare"
                    | "lumen_project_task_action"
                    | "lumen_project_task_remind"
                    | "lumen_project_task_archive"
                    | "lumen_project_create"
                    | "lumen_project_update"
                    | "lumen_project_task_create"
                    | "lumen_project_link"
                    | "lumen_project_unlink"
                    | "lumen_household_save"
            )
        } else {
            matches!(
                name.as_str(),
                "lumen_service_catalogue"
                    // r24: paired media producers name their own retry key (request_id)
                    | "lumen_code_list"
                    | "lumen_code_read"
                    | "lumen_code_preview"
                    | "lumen_media_library"
                    | "lumen_paired_media_transcribe"
                    | "lumen_speak"
                    | "lumen_web_search"
                    | "lumen_web_read"
                    | "lumen_weather_places"
                    | "lumen_weather_forecast"
                    | "lumen_inbox_accounts"
                    | "lumen_inbox_folders"
                    | "lumen_inbox_labels"
                    | "lumen_inbox_organized"
                    | "lumen_inbox_search"
                    | "lumen_inbox_thread"
                    | "lumen_inbox_attachment_read"
                    | "lumen_about"
                    | "lumen_system_status"
                    | "lumen_app_diagnose"
                    | "lumen_devices_list"
                    | "lumen_backups_status"
                    | "lumen_routines_list"
                    | "lumen_routine_preview"
                    | "lumen_server_routine_preview"
                    | "lumen_routine_history"
                    | "lumen_server_routines"
                    | "lumen_server_routine_history"
                    | "lumen_notifications_list"
                    | "lumen_tasks_list"
                    | "lumen_inbox_read"
                    | "lumen_inbox_contacts"
                    | "lumen_inbox_recipients"
                    | "lumen_inbox_calendars"
                    | "lumen_calendar_accounts"
                    | "lumen_calendars_list"
                    | "lumen_calendar_events"
                    | "lumen_inbox_calendar_events"
                    | "lumen_inbox_calendar_search"
                    | "lumen_inbox_calendar_availability"
                    | "lumen_inbox_rule_templates"
                    | "lumen_inbox_rule_sources"
                    | "lumen_files_search"
                    | "lumen_files_versions"
                    | "lumen_drive_folders"
                    | "lumen_drive_info"
                    | "lumen_storage_usage"
                    | "lumen_reader_marks"
                    | "lumen_files_read"
                    | "lumen_files_describe"
                    | "lumen_server_translate"
                    | "lumen_notes_read"
                    | "lumen_notes_search"
                    | "lumen_memory_list"
                    | "lumen_memory_read"
                    | "lumen_project_read"
                    | "lumen_project_task_result"
                    | "lumen_project_task_actions"
                    | "lumen_project_resources"
                    | "lumen_projects_list"
                    | "lumen_project_tasks"
                    | "lumen_project_task_read"
                    | "lumen_household_list"
                    | "lumen_household_entries"
                    | "lumen_infrastructure_read"
                    | "lumen_bookmarks_read"
            )
        };
        if !permitted {
            return Err(Error::Scope.into());
        }
        let (capability, _, areas) = specification(&name)?;
        let mut tx = self.transaction().await?;
        let actor:Uuid=sqlx::query_scalar("SELECT u.id FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.id=$1 AND d.user_id=u.id AND NOT revoked) FOR SHARE OF u")
            .bind(device).fetch_optional(&mut *tx).await?.ok_or(Error::Device)?;
        let mut session = Session {
            id: actor,
            name: String::new(),
            email: String::new(),
            admin: false,
            csrf: String::new(),
            device: Device::Paired(device),
            capabilities: vec![],
        };
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        tool_device(
            &mut tx,
            &mut session,
            device,
            crate::tool_contract::grants(&name, capability),
            areas,
            !matches!(
                name.as_str(),
                "lumen_service_catalogue"
                    | "lumen_media_library"
                    | "lumen_notification_send"
                    | "lumen_notifications_list"
                    | "lumen_notification_state"
                    | "lumen_notification_remind"
                    | "lumen_inbox_calendars"
                    | "lumen_inbox_read"
                    | "lumen_inbox_accounts"
                    | "lumen_inbox_folders"
                    | "lumen_inbox_labels"
                    | "lumen_inbox_organized"
                    | "lumen_inbox_search"
                    | "lumen_inbox_thread"
                    | "lumen_inbox_attachment_read"
                    | "lumen_inbox_contacts"
                    | "lumen_inbox_recipients"
                    | "lumen_inbox_contact_save"
                    | "lumen_inbox_contact_archive"
                    | "lumen_calendar_accounts"
                    | "lumen_calendars_list"
                    | "lumen_calendar_events"
                    | "lumen_inbox_calendar_events"
                    | "lumen_inbox_calendar_search"
                    | "lumen_inbox_calendar_availability"
                    | "lumen_inbox_calendar_propose"
                    | "lumen_inbox_calendar_edit"
                    | "lumen_calendar_propose"
                    | "lumen_project_task_update"
                    | "lumen_project_task_remind"
                    | "lumen_project_task_archive"
                    | "lumen_project_task_action"
                    | "lumen_project_task_result"
                    | "lumen_project_task_actions"
                    | "lumen_project_read"
                    | "lumen_project_link"
                    | "lumen_project_unlink"
                    | "lumen_project_resources"
                    | "lumen_reader_marks"
                    | "lumen_project_create"
                    | "lumen_project_update"
                    | "lumen_project_task_create"
                    | "lumen_projects_list"
                    | "lumen_project_tasks"
                    | "lumen_project_task_read"
                    | "lumen_inbox_draft"
                    | "lumen_inbox_organize"
                    | "lumen_inbox_rule_templates"
                    | "lumen_inbox_rule_sources"
                    | "lumen_inbox_rule_prepare"
                    | "lumen_household_list"
                    | "lumen_household_entries"
                    | "lumen_household_save"
            ),
        )
        .await?;
        let destination = crate::file_upload::Owner(actor, None).sql();
        // Her own sign-in, as `task_create::mark` has it, is a phone; the token of a paired computer
        // (`Device::Paired`) is not: nobody watches that call, and the one rule of such a run decides.
        let watched = matches!(session.device, Device::Mobile(_));
        let request = RequestTransaction {
            session,
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        };
        Self::reader(request, destination, name, arguments, watched).await
    }

    /// A worker's proof is the still-pending look, never a device or a destination supplied by the script.
    pub(crate) async fn routine_reader(
        &self,
        routine: Uuid,
        look: Uuid,
        name: String,
        arguments: Value,
    ) -> Result<ToolCall, ApiError> {
        if !crate::tool_contract::local_read(&name, &arguments) {
            return Err(Error::Scope.into());
        }
        let actor: Uuid = sqlx::query_scalar(
            "SELECT user_id FROM routines WHERE id=$1 AND check_pending->>'id'=$2",
        )
        .bind(routine)
        .bind(look.to_string())
        .fetch_optional(&self.pool)
        .await?
        .ok_or(ROUTINE_MOVED)?;
        let mut request = self.mcp_actor(actor).await?;
        let destination = request.look_authority(routine, look, Some(&name)).await?;
        Self::reader(request, destination, name, arguments, false).await
    }

    async fn reader(
        request: RequestTransaction,
        destination: String,
        name: String,
        arguments: Value,
        watched: bool,
    ) -> Result<ToolCall, ApiError> {
        let mut call = ToolCall {
            request,
            name,
            arguments,
            destination,
            receipt: None,
            task: None,
            generation: None,
            watched,
            allowed: false,
            yes: None,
            asked_again: false,
            step_workflow_checked: false,
        };
        crate::acts::offered(&mut call.request, &call.name, call.watched, None).await?;
        Ok(call)
    }

    pub(crate) async fn tool_call(
        &self,
        task: Uuid,
        call: Uuid,
        generation: i32,
        note_write: bool,
    ) -> Result<ToolCall, ApiError> {
        let mut tx = self.transaction().await?;
        // Only identity is resolved before RLS, never file data or model-selected authority.
        let actor: Uuid = sqlx::query_scalar(
            "SELECT actor_id FROM assistant_tool_calls WHERE id=$1 AND task_id=$2",
        )
        .bind(call)
        .bind(task)
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(INACTIVE)?;
        let name: String =
            sqlx::query_scalar("SELECT name FROM users WHERE id=$1 AND active FOR SHARE")
                .bind(actor)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(INACTIVE)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        if note_write {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("desktop-task:{task}"))
                .execute(&mut *tx)
                .await?;
            sqlx::query("SELECT lumen_lock_desktop_task($1,$2,false,NULL,NULL)")
                .bind(task)
                .bind(self.origin())
                .execute(&mut *tx)
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        // Only key locks: the receipt may be closed while this call works (`taskexec_resume`), and `finish` then finds
        // it closed. On the task: generation and state are key columns (tasks_run_key), so a
        // stop, a completion, a takeover or an interruption waits for this call, while the run's
        // own writes of lease, progress and trace change no key column and do not wait.
        let row = sqlx::query("SELECT c.name,c.arguments,t.data_owner::text AS destination,t.tool_device_id,r.routine_id,r.manual_run,r.routine_revision,t.watched,t.initiator_id IS NOT NULL AND t.initiator_id<>t.actor_id AS shared_member,coalesce(t.engine_trace->'automation_origin','[]'::jsonb) AS automation_origin FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id JOIN tasks r ON r.id=(SELECT lumen_root($2)) WHERE c.id=$1 AND t.id=$2 AND c.actor_id=$3 AND t.actor_id=$3 AND c.data_owner=t.data_owner AND t.quellen IS NULL AND r.quellen IS NULL AND c.state='started' AND t.state='running' AND t.generation=$4 AND t.lease_until>clock_timestamp() FOR KEY SHARE OF t FOR KEY SHARE OF c")
            .bind(call).bind(task).bind(actor).bind(generation).fetch_optional(&mut *tx).await?.ok_or(INACTIVE)?;
        let tool: String = row.try_get("name")?;
        let mut session = Session {
            id: actor,
            name,
            email: String::new(),
            admin: false,
            csrf: String::new(),
            device: Device::Worker,
            capabilities: vec![],
        };
        task_authority(&mut tx, &row, &mut session, &tool).await?;
        let watched: bool = row.try_get("watched")?;
        let destination: String = row.try_get("destination")?;
        let live: bool =
            sqlx::query_scalar("SELECT lease_until>clock_timestamp() FROM tasks WHERE id=$1")
                .bind(task)
                .fetch_one(&mut *tx)
                .await?;
        if !live {
            return Err(INACTIVE);
        }
        let Json(arguments) = row.try_get("arguments")?;
        assembled(
            tx,
            &row,
            session,
            tool,
            arguments,
            destination,
            task,
            generation,
            watched,
            false,
            call,
        )
        .await
    }
}

impl Database {
    /// The call of a held step that she allowed (`acts_tool`): the same call as the run made, under the rights of the run it
    /// belongs to as they stand now (`confirmation_authority`: the run may be over or `queued` while it waits for the
    /// model provider; its routine, device and destination must still hold). Only a step in state `executing` opens it,
    /// so it is made once.
    pub(crate) async fn step_call(&self, act: Uuid) -> Result<ToolCall, ApiError> {
        let mut tx = self.transaction().await?;
        // Only identity is resolved before RLS, never what the step says it may do.
        let (actor, task): (Uuid, Uuid) = sqlx::query_as("SELECT user_id,task_id FROM acts WHERE id=$1 AND kind='tool' AND state='executing' AND task_id IS NOT NULL")
            .bind(act)
            .fetch_optional(&mut *tx)
            .await?
            .ok_or(INACTIVE)?;
        let name: String =
            sqlx::query_scalar("SELECT name FROM users WHERE id=$1 AND active FOR SHARE")
                .bind(actor)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(INACTIVE)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        let Json(step): Json<Value> =
            sqlx::query_scalar("SELECT step FROM acts WHERE id=$1 AND user_id=lumen_uid()")
                .bind(act)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(INACTIVE)?;
        let tool = step["tool"].as_str().ok_or(INACTIVE)?.to_owned();
        let generation: i32 =
            sqlx::query_scalar("SELECT generation FROM tasks WHERE id=$1 AND actor_id=lumen_uid()")
                .bind(task)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(INACTIVE)?;
        // Only the key lock, as every call of the run: her answer to another step of it takes the row (`acts::over`)
        // and does not wait for as long as this tool works.
        let row = sqlx::query(concat!("SELECT t.data_owner::text AS destination,t.tool_device_id,r.routine_id,r.manual_run,r.routine_revision,t.initiator_id IS NOT NULL AND t.initiator_id<>t.actor_id AS shared_member,coalesce(t.engine_trace->'automation_origin','[]'::jsonb) AS automation_origin FROM tasks t JOIN tasks r ON r.id=(SELECT lumen_root($1)) WHERE t.id=$1 AND t.actor_id=lumen_uid() AND t.generation=$2 AND ", unstopped!(), " FOR KEY SHARE OF t"))
            .bind(task).bind(generation).fetch_optional(&mut *tx).await?.ok_or(INACTIVE)?;
        let mut session = Session {
            id: actor,
            name,
            email: String::new(),
            admin: false,
            csrf: String::new(),
            device: Device::Worker,
            capabilities: vec![],
        };
        task_authority(&mut tx, &row, &mut session, &tool).await?;
        let destination: String = row.try_get("destination")?;
        // A step exists only for a call that was watched.
        assembled(
            tx,
            &row,
            session,
            tool,
            step["arguments"].clone(),
            destination,
            task,
            generation,
            true,
            true,
            act,
        )
        .await
    }
}

impl ToolCall {
    /// A tool's device capability, whether it only serves personal tasks, and its mobile areas.
    pub(crate) fn specification(
        tool: &str,
    ) -> Result<(&'static str, bool, &'static [&'static str]), ApiError> {
        specification(tool)
    }
    /// A workflow can consult mail or calendar sources. Prove them once for
    /// this step, outside the part that can be rolled back.
    pub(crate) async fn check_step_workflow(&mut self, db: &Database) -> Result<(), ApiError> {
        self.workflow(db).await?;
        self.step_workflow_checked = true;
        Ok(())
    }
    pub(crate) async fn workflow(&mut self, db: &Database) -> Result<(), ApiError> {
        if let Some(id) = self.task
            && !self.step_workflow_checked
        {
            let task: Json<Value> =
                sqlx::query_scalar("SELECT jsonb_build_object('id',id,'rerun_of',rerun_of,'idempotency_key',idempotency_key,'tool_device_id',tool_device_id) FROM tasks WHERE id=$1")
                    .bind(id)
                    .fetch_one(self.request.connection())
                    .await?;
            crate::code_workflow::local_tool(db, &mut self.request, &task.0, &self.name).await?;
        }
        Ok(())
    }
    /// Whether the caller may read with `tool`: a paired desktop or a phone only with that tool's own
    /// device grant, as when it calls the tool itself.
    pub(crate) fn allows(&self, tool: &str) -> bool {
        let Ok((capability, _, mobile)) = specification(tool) else {
            return false;
        };
        let held = |c: &str| self.request.session.capabilities.iter().any(|v| v == c);
        match self.request.session.device {
            Device::Browser | Device::Worker => true,
            Device::Mobile(_) => !mobile.is_empty() && mobile.iter().all(|c| held(c)),
            Device::Paired(_) | Device::Desktop { .. } => {
                crate::tool_contract::grants(tool, capability)
                    .into_iter()
                    .any(held)
            }
        }
    }
    pub(crate) fn task_id(&self) -> Option<Uuid> {
        self.task
    }
    /// Whether the person watches this run: `tasks.watched`, written when the task was created.
    pub(crate) fn watched(&self) -> bool {
        self.watched
    }
    /// Borrow the call with the local semantics of an allowed step. The owner
    /// keeps its lease and receipt and is the only one who can commit.
    pub(crate) async fn with_step_rights<T>(
        &mut self,
        apply: impl AsyncFnOnce(&mut Self) -> T,
    ) -> T {
        let saved = (
            self.watched,
            self.allowed,
            self.arguments.clone(),
            self.request.tool_scope,
            self.asked_again,
        );
        self.watched = true;
        self.allowed = true;
        let result = apply(self).await;
        (
            self.watched,
            self.allowed,
            self.arguments,
            self.request.tool_scope,
            self.asked_again,
        ) = saved;
        result
    }

    /// Whether her yes stands for exactly this call (`Database::step_call`): it is not held again.
    pub(crate) fn allowed(&self) -> bool {
        self.allowed
    }
    /// The exact task run a proposal made through this call belongs to.
    pub(crate) fn run(&self) -> Option<(Uuid, i32)> {
        self.task.zip(self.generation)
    }
    /// The call a receipt holds, made once more on her yes, in the transaction and the session of her answer and with the plan
    /// she was shown (`tool::carry`). The run it belongs to still waits for this answer.
    pub(crate) async fn on_yes(
        mut request: RequestTransaction,
        name: String,
        arguments: Value,
        (task, generation): (Uuid, i32),
        yes: Yes,
    ) -> Result<ToolCall, ApiError> {
        let (destination, watched): (String, bool) = sqlx::query_as(
            "SELECT data_owner::text,watched FROM tasks WHERE id=$1 AND actor_id=lumen_uid()",
        )
        .bind(task)
        .fetch_optional(request.connection())
        .await?
        .ok_or(INACTIVE)?;
        Ok(ToolCall {
            request,
            name,
            arguments,
            destination,
            receipt: None,
            task: Some(task),
            generation: Some(generation),
            watched,
            allowed: true,
            yes: Some(yes),
            asked_again: false,
            step_workflow_checked: false,
        })
    }
    /// Her yes to the plan this call was made for, if it is made on her yes.
    pub(crate) fn yes(&self) -> Option<&Yes> {
        self.yes.as_ref()
    }
    /// The tool asked her again instead of carrying out her yes (`tool_approval::ask_again`).
    pub(crate) fn asked_again(&mut self) {
        self.asked_again = true;
    }
    pub(crate) fn was_asked_again(&self) -> bool {
        self.asked_again
    }
    /// What the call worked in: the transaction of her answer, once the tool is through.
    pub(crate) fn into_request(self) -> RequestTransaction {
        self.request
    }
    pub(crate) async fn document_attachment(
        &mut self,
        reference: Option<Value>,
    ) -> Result<Option<Value>, ApiError> {
        let Some(reference) = reference else {
            return Ok(None);
        };
        let task = self.task.ok_or_else(crate::api::invalid)?;
        // R12's existing conversation selection supplies this witness; it must be a real confirmed source in this conversation.
        let saved:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN tasks current ON current.id=$1 CROSS JOIN LATERAL jsonb_array_elements(t.attachments) ref WHERE t.data_owner=current.data_owner AND NOT t.dismissed AND (t.id=current.id OR (t.conversation_id=current.conversation_id AND t.kind='assistant' AND (t.created,t.id)<=(current.created,current.id))) AND ref=$2::jsonb)")
            .bind(task).bind(Json(&reference)).fetch_one(self.request.connection()).await?;
        if !saved {
            return Err(Error::Scope.into());
        }
        Ok(Some(reference))
    }

    pub(crate) async fn document_area(&mut self, area: &str) -> Result<(), ApiError> {
        if matches!(self.request.session.device, Device::Worker) {
            return Ok(());
        }
        if !self.request.session.capabilities.iter().any(|v| v == area) {
            return Err(Error::DeviceCapability.into());
        }
        if let Device::Mobile(device) = self.request.session.device {
            sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                .bind(device)
                .bind(area)
                .execute(self.request.connection())
                .await
                .map_err(|e| {
                    crate::task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben.")
                })?;
        }
        Ok(())
    }
    pub(crate) async fn file(&mut self, id: Uuid, origin: &str) -> Result<(Value, bool), ApiError> {
        let binding = crate::file_read::binding(&mut self.request, id).await?;
        let result = crate::file_read::file(&mut self.request, id, binding, origin).await?;
        let allowed:bool=sqlx::query_scalar("SELECT (f.purpose='user' AND (d.o).project_id IS NULL AND (d.o).user_id=lumen_uid()) OR (lumen_data_role(f.data_owner) IS NOT NULL AND NOT EXISTS(SELECT 1 FROM lumen_data_members(d.o) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(f.data_owner) allowed WHERE allowed.user_id=recipient.user_id))) FROM files f CROSS JOIN (SELECT $2::text::lumen_data_owner o) d WHERE f.id=$1")
            .bind(id).bind(&self.destination).fetch_one(self.request.connection()).await?;
        if !allowed {
            return Err(OUTSIDE_AUDIENCE);
        }
        Ok(result)
    }
    /// `file` for a folder: the same rule for who may see it.
    pub(crate) async fn folder(&mut self, id: Uuid) -> Result<Value, ApiError> {
        let (owner, row) = crate::drive_edit::row(&mut self.request, id, true, false).await?;
        if self
            .file_owners()
            .await?
            .is_some_and(|readers| !readers.contains(&owner.sql()))
        {
            return Err(OUTSIDE_AUDIENCE);
        }
        Ok(row)
    }
    pub(crate) fn receipt(&self) -> Option<Uuid> {
        self.receipt
    }
    /// Keeps on the receipt, in the call's own transaction, what its commit means. Where the answer never arrives,
    /// `taskexec_resume` reads it there. A receipt that is closed already belongs to a later attempt, and nothing of
    /// this one is committed; her yes is carried out after its receipt was closed.
    pub(crate) async fn note(&mut self, noted: Value) -> Result<(), ApiError> {
        let Some(receipt) = self
            .receipt
            .filter(|_| !crate::tool_contract::read_only(&self.name))
        else {
            return Ok(());
        };
        if !mark(&mut self.request, receipt, noted).await? && !self.allowed {
            return Err(INACTIVE);
        }
        Ok(())
    }
    /// Commits the change: it stands.
    pub async fn finish(mut self) -> Result<(), ApiError> {
        self.note(serde_json::json!({"stands":true})).await?;
        self.pause().await
    }
    /// Commits before the call goes elsewhere: from here on the database alone does not know what becomes of it.
    pub(crate) async fn release(mut self) -> Result<(), ApiError> {
        self.note(serde_json::json!({"stands":false,"left":true}))
            .await?;
        self.pause().await
    }
    /// Commits a call that has changed nothing yet, so that it holds no lock while it waits.
    pub(crate) async fn pause(mut self) -> Result<(), ApiError> {
        // The run of an allowed step is over: its lease is no part of her yes.
        if let Some(task) = self.task.filter(|_| !self.allowed) {
            leased(&mut self.request, task).await?;
        }
        self.request.commit().await?;
        Ok(())
    }
    pub(crate) async fn file_owners(&mut self) -> Result<Option<Vec<String>>, ApiError> {
        let personal: bool = sqlx::query_scalar("SELECT (o).user_id=lumen_uid() AND (o).project_id IS NULL FROM (SELECT $1::text::lumen_data_owner o) d")
            .bind(&self.destination).fetch_one(self.request.connection()).await?;
        if personal {
            return Ok(None);
        }
        let owners = sqlx::query_scalar("WITH source AS (SELECT lumen_data_destinations() AS owner) SELECT owner::text FROM source WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id))")
            .bind(&self.destination).fetch_all(self.request.connection()).await?;
        Ok(Some(owners))
    }
}

fn specification(tool: &str) -> Result<(&'static str, bool, &'static [&'static str]), ApiError> {
    Ok(match tool {
        "lumen_service_catalogue" => ("services", true, &["services"]),
        "lumen_inbox_accounts"
        | "lumen_inbox_folders"
        | "lumen_inbox_labels"
        | "lumen_inbox_organized"
        | "lumen_inbox_search"
        | "lumen_inbox_thread"
        | "lumen_inbox_attachment_read" => ("inbox", true, &["inbox"]),
        "lumen_media_list" | "lumen_media_result" | "lumen_media_speak" => {
            ("media", true, &["media"])
        }
        "lumen_media_transcribe" => ("media", true, &["media", "drive"]),
        // r24: the paired MCP names keep their former device capabilities
        "lumen_media_library" | "lumen_paired_media_transcribe" => ("artifacts", true, &[]),
        "lumen_speak" => ("tasks", true, &[]),
        "lumen_tool_read" => ("code", true, &[]),
        "lumen_code_list"
        | "lumen_code_read"
        | "lumen_code_prepare"
        | "lumen_code_preview"
        | "lumen_code_start"
        | "lumen_code_activation" => ("tasks", true, &[]),
        // A run of her phone withdraws what waits with it (`calendar_tool::alone`).
        "lumen_code_control" => ("tasks", true, &["tasks"]),
        "lumen_code_ports"
        | "lumen_code_git"
        | "lumen_code_result"
        | "lumen_code_material_read" => ("code", true, &[]),
        "lumen_app_diagnose" => ("tasks", true, &["tasks"]),
        "lumen_system_status" => ("tasks", false, &[]),
        "lumen_about" => ("tasks", false, &["tasks"]),
        "lumen_news_since" => ("tasks", true, &["tasks"]),
        "lumen_bookmarks_read" | "lumen_bookmarks_save" => ("tasks", true, &["tasks"]),
        "lumen_chat_read" | "lumen_chat_write" => ("chat", true, &["chat"]),
        "lumen_house_read"
        | "lumen_house_call"
        | "lumen_service_read"
        | "lumen_service_propose" => ("services", true, &["services"]),
        "lumen_backups_status" => ("backup", true, &[]),
        "lumen_devices_list" | "lumen_desktop_wake" => ("desktop", true, &["device_control"]),
        "lumen_web_search"
        | "lumen_web_read"
        | "lumen_weather_places"
        | "lumen_weather_forecast" => ("tasks", false, &["tasks"]),
        "lumen_notification_send"
        | "lumen_notifications_list"
        | "lumen_notification_state"
        | "lumen_notification_remind" => ("notifications", true, &["notifications"]),
        "lumen_wake" | "lumen_subtask" => ("tasks", true, &["tasks"]),
        "lumen_computer_run"
        | "lumen_computer_status"
        | "lumen_computer_stop"
        | "lumen_computer_hand_over" => ("tasks", true, &["tasks"]),
        // Their places ask for their own grants on top (`file_transfer`).
        "lumen_files_transfer" | "lumen_drive_update" => ("tasks", true, &["tasks"]),
        "lumen_tasks_list"
        | "lumen_routine_preview"
        | "lumen_routine_prepare"
        | "lumen_routine_edit"
        | "lumen_server_routine_preview"
        | "lumen_server_routine_create"
        | "lumen_server_routine_edit"
        | "lumen_server_routine_enable"
        | "lumen_routines_list"
        | "lumen_routine_history"
        | "lumen_server_routines"
        | "lumen_server_routine_history" => ("tasks", false, &["tasks"]),
        "lumen_project_source_read" | "lumen_project_source_describe" | "lumen_output_submit" => {
            ("projects", true, &["projects"])
        }
        "lumen_project_task_update"
        | "lumen_project_task_remind"
        | "lumen_project_task_archive"
        | "lumen_project_task_action"
        | "lumen_project_task_result"
        | "lumen_project_task_actions"
        | "lumen_project_read"
        | "lumen_project_link"
        | "lumen_project_unlink"
        | "lumen_project_resources"
        | "lumen_projects_list"
        | "lumen_project_create"
        | "lumen_project_update"
        | "lumen_project_tasks"
        | "lumen_project_task_read"
        | "lumen_project_task_create" => ("projects", true, &["projects"]),
        "lumen_memory_list"
        | "lumen_memory_read"
        | "lumen_memory_forget"
        | "lumen_memory_propose" => ("memory", false, &["memory_sync"]),
        "lumen_notes_create" => ("memory", true, &["notes"]),
        // The bins of several apps: the right of each thing's app is asked per item (`trash_tool`).
        "lumen_trash" | "lumen_trash_list" => ("tasks", true, &["tasks"]),
        "lumen_inbox_draft"
        | "lumen_inbox_draft_edit"
        | "lumen_inbox_organize"
        | "lumen_inbox_change"
        | "lumen_inbox_rule_prepare" => ("inbox", true, &["inbox"]),
        "lumen_inbox_read"
        | "lumen_inbox_tasks"
        | "lumen_inbox_task_create"
        | "lumen_inbox_rule_templates"
        | "lumen_inbox_rule_sources"
        | "lumen_inbox_contacts"
        | "lumen_inbox_recipients"
        | "lumen_inbox_contact_save"
        | "lumen_inbox_contact_archive" => ("inbox", true, &["inbox"]),
        "lumen_inbox_calendars"
        | "lumen_calendar_accounts"
        | "lumen_calendars_list"
        | "lumen_calendar_events"
        | "lumen_inbox_calendar_events"
        | "lumen_inbox_calendar_search"
        | "lumen_inbox_calendar_availability"
        | "lumen_inbox_calendar_propose"
        | "lumen_inbox_calendar_edit"
        | "lumen_calendar_propose" => ("inbox", true, &["inbox"]),
        "lumen_files_read" | "lumen_files_describe" => ("artifacts", false, &["tasks"]),
        "lumen_drive_pdf_export" => ("drive", true, &["drive"]),
        "lumen_server_translate" => ("tasks", false, &["translate"]),
        "lumen_notes_read"
        | "lumen_notes_search"
        | "lumen_notes_propose_edit"
        | "lumen_notes_propose_connections" => ("memory", false, &["notes"]),
        "lumen_reader_marks" => ("artifacts", false, &["artifacts"]),
        "lumen_files_search" | "lumen_drive_folders" => ("artifacts", false, &["drive"]),
        "lumen_drive_create_folder" => ("artifacts", false, &["drive", "photos"]),
        "lumen_storage_usage" => ("artifacts", true, &[]),
        "lumen_files_versions" => ("artifacts", false, &["drive", "photos", "artifacts"]),
        "lumen_drive_info" | "lumen_drive_edit" | "lumen_drive_copy" => ("drive", true, &["drive"]),
        // vault2: Vault labels, proposals and request status
        "lumen_vault_entries"
        | "lumen_vault_request"
        | "lumen_vault_http_request"
        | "lumen_vault_request_status"
        | "lumen_vault_status" => ("vault_sync", true, &["vault_sync"]),
        "lumen_vault_mcp_propose" => ("services", true, &["services", "vault_sync"]),
        "lumen_household_list" | "lumen_household_entries" => ("household", false, &["household"]),
        "lumen_household_save" => ("household", true, &["household"]),
        "lumen_infrastructure_read"
        | "lumen_infrastructure_record"
        | "lumen_infrastructure_run"
        | "lumen_infrastructure_inventory"
        | "lumen_infrastructure_measure"
        | "lumen_infrastructure_incident"
        | "lumen_infrastructure_desired"
        | "lumen_infrastructure_wish"
        | "lumen_infrastructure_propose" => ("services", true, &["services"]),
        _ => return Err(crate::api::invalid()),
    })
}

/// What every call of a tool ends with, whoever made it (the run: `tool_call`, her yes to a held step: `step_call`):
/// every tool of every run writes as its run reads (what a run that has read nothing foreign writes is its own, what
/// any other writes is foreign: `outflow::stamp`), the run's automation origin, and the readers of the place.
#[allow(clippy::too_many_arguments)]
async fn assembled(
    mut tx: sqlx::Transaction<'static, sqlx::Postgres>,
    row: &sqlx::postgres::PgRow,
    session: Session,
    name: String,
    arguments: Value,
    destination: String,
    task: Uuid,
    generation: i32,
    watched: bool,
    allowed: bool,
    receipt: Uuid,
) -> Result<ToolCall, ApiError> {
    crate::outflow::stamp(&mut tx, task).await?;
    let Json(automation_origin): Json<Vec<String>> = row.try_get("automation_origin")?;
    if automation_origin.len() > 32
        || automation_origin
            .iter()
            .any(|v| v.len() != 24 || !v.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err(crate::api::invalid());
    }
    let mut call = ToolCall {
        request: RequestTransaction {
            session,
            transaction: tx,
            automation_origin,
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        },
        name,
        arguments,
        destination,
        receipt: Some(receipt),
        task: Some(task),
        generation: Some(generation),
        watched,
        allowed,
        yes: None,
        asked_again: false,
        step_workflow_checked: false,
    };
    if row.try_get::<bool, _>("shared_member")? {
        crate::infrastructure_shares::run_reader(&mut call.request, task).await?;
    }
    // Where others read, every call of a run is asked here, whatever executes it.
    if !crate::project_chat::readers(&mut call.request, task)
        .await?
        .allows(&call.name)
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Hier lesen andere mit (Projekt oder Chat). Was Persönliches der Person liest oder ändert, gibt es hier nicht; sie kann dich mit „Nur ich“ fragen.",
        ));
    }
    Ok(call)
}

impl RequestTransaction {
    pub(crate) fn may_show_reads(&self, names: &Value) -> bool {
        let held = |area: &str| self.session.capabilities.iter().any(|v| v == area);
        names.as_object().is_none_or(|names| {
            names.keys().all(|name| {
                let Ok((cap, _, areas)) = specification(name) else {
                    return false;
                };
                match self.session.device {
                    Device::Mobile(_) => !areas.is_empty() && areas.iter().all(|a| held(a)),
                    Device::Paired(_) => crate::tool_contract::grants(name, cap)
                        .iter()
                        .any(|a| held(a)),
                    _ => true,
                }
            })
        })
    }
    /// Lock and derive exactly the destination and device a start here would have. A phone
    /// that commissioned the wake cannot enlarge its grants by having a script read for it.
    pub(crate) async fn look_authority(
        &mut self,
        routine: Uuid,
        look: Uuid,
        tool: Option<&str>,
    ) -> Result<String, ApiError> {
        let source:Option<Uuid>=sqlx::query_scalar("SELECT wake_conversation FROM routines WHERE id=$1 AND user_id=lumen_uid() AND check_rule IS NOT NULL AND check_pending->>'id'=$2 AND check_pending->>'revision'=revision::text AND (enabled OR check_pending ? 'hand') AND (ended IS NULL OR check_pending ? 'post') FOR SHARE")
            .bind(routine).bind(look.to_string()).fetch_optional(self.connection()).await?.ok_or(ROUTINE_MOVED)?;
        if !crate::own_computer::hers_unwatched(self, routine).await? {
            return Err(Error::Scope.into());
        }
        let device = if let Some(conversation) = source {
            if crate::project_chat::shared(self, conversation).await? {
                return Err(Error::Scope.into());
            }
            self.woken_project(conversation).await?;
            if let Some(id) = crate::wake::held_to(self, conversation).await? {
                Some(id)
            } else {
                sqlx::query_scalar("SELECT tool_device_id FROM tasks WHERE id=$1 AND asked AND watched AND tool_device_id IS NOT NULL")
                    .bind(conversation).fetch_optional(self.connection()).await?
            }
        } else {
            None
        };
        let row=sqlx::query("SELECT data_owner::text AS destination,id AS routine_id,revision AS routine_revision,check_pending ? 'hand' AS manual_run,$2::uuid AS tool_device_id FROM routines WHERE id=$1")
            .bind(routine).bind(device).fetch_one(self.connection()).await?;
        // A wake also needs its device and its task area when the command calls no tools.
        if let Some(name) = tool.or(device.map(|_| "lumen_wake")) {
            task_authority(&mut self.transaction, &row, &mut self.session, name).await?;
        }
        Ok(row.try_get("destination")?)
    }
}

/// What a task run must still hold to use `tool`: an open routine (that of its root: a subtask holds what its run
/// holds), its device grants and a writable (for private tools: unshared) destination. The same for every run. `row`
/// carries the task columns.
async fn task_authority(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    row: &sqlx::postgres::PgRow,
    session: &mut Session,
    tool: &str,
) -> Result<(), ApiError> {
    let (capability, private, mobile_areas) = specification(tool)?;
    if let Some(routine) = row.try_get::<Option<Uuid>, _>("routine_id")? {
        let open: Option<bool> = sqlx::query_scalar(current_routine!("$1", "$2", "$3"))
            .bind(routine)
            .bind(row.try_get::<bool, _>("manual_run")?)
            .bind(row.try_get::<Option<i32>, _>("routine_revision")?)
            .fetch_optional(&mut **tx)
            .await?;
        if open.is_none() {
            return Err(ROUTINE_MOVED);
        }
    }
    if let Some(device) = row.try_get::<Option<Uuid>, _>("tool_device_id")? {
        let grants = crate::tool_contract::grants(tool, capability);
        tool_device(tx, session, device, grants, mobile_areas, true).await?;
    }
    let destination: String = row.try_get("destination")?;
    let allowed: bool = sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)")
        .bind(&destination).fetch_one(&mut **tx).await?;
    if !allowed {
        return Err(Error::Scope.into());
    }
    if private {
        let private: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) WHERE user_id<>lumen_uid())")
            .bind(&destination).fetch_one(&mut **tx).await?;
        if !private {
            return Err(Error::Scope.into());
        }
    }
    Ok(())
}

/// Recheck the proposing run and its originating device before carrying out a consent.
pub(crate) async fn confirmation_authority(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
    name: &str,
) -> Result<Session, ApiError> {
    let row = sqlx::query(concat!("SELECT t.data_owner::text AS destination,t.tool_device_id,r.routine_id,r.manual_run,r.routine_revision FROM tasks t JOIN tasks r ON r.id=(SELECT lumen_root($1)) WHERE t.id=$1 AND t.actor_id=lumen_uid() AND t.generation=$2 AND ", unstopped!(), " FOR SHARE OF t"))
        .bind(task)
        .bind(generation)
        .fetch_optional(&mut *tx.transaction)
        .await?
        .ok_or(INACTIVE)?;
    let mut session = Session {
        id: tx.session.id,
        name: String::new(),
        email: String::new(),
        admin: false,
        csrf: String::new(),
        device: Device::Worker,
        capabilities: vec![],
    };
    task_authority(&mut tx.transaction, &row, &mut session, name).await?;
    Ok(session)
}

async fn tool_device(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    session: &mut Session,
    device: Uuid,
    grants: [&str; 2],
    mobile_areas: &[&str],
    requires_tasks: bool,
) -> Result<(), ApiError> {
    let actor = session.id;
    sqlx::query("RESET ROLE").execute(&mut **tx).await?;
    let device_row = sqlx::query("SELECT kind,capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
        .bind(device).bind(actor).fetch_optional(&mut **tx).await?.ok_or(Error::Device)?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(&mut **tx)
        .await?;
    let mobile = device_row.try_get::<&str, _>("kind")? == "mobile";
    session.capabilities = device_row.try_get("capabilities")?;
    let held = |c: &str| session.capabilities.iter().any(|v| v == c);
    // A phone needs every one of the tool's data areas, a paired computer one of its grants.
    let covered = match mobile {
        true => !mobile_areas.is_empty() && mobile_areas.iter().all(|c| held(c)),
        false => grants.iter().any(|c| held(c)),
    };
    if !covered || (requires_tasks && !held("tasks")) {
        return Err(Error::DeviceCapability.into());
    }
    if mobile {
        for area in std::iter::once(&"tasks")
            .filter(|_| requires_tasks)
            .chain(mobile_areas.iter())
        {
            sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                .bind(device)
                .bind(area)
                .execute(&mut **tx)
                .await
                .map_err(|e| {
                    crate::task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben.")
                })?;
        }
        session.device = Device::Mobile(device);
    } else {
        session.device = Device::Paired(device);
    }
    Ok(())
}
