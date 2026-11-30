//! Local worker entry only: possession of database credentials is the transport authority.
//! The Python dispatcher retains origin/policy fences until their owning stages move to Rust.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::{Row, types::Json};
use uuid::Uuid;

const INACTIVE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
);

pub(crate) struct ToolCall {
    pub request: RequestTransaction,
    pub name: String,
    pub arguments: Value,
    pub destination: String,
    task: Option<Uuid>,
    generation: Option<i32>,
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

    pub(crate) async fn reader_tool(
        &self,
        device: Uuid,
        name: String,
        arguments: Value,
        writing: bool,
    ) -> Result<ToolCall, ApiError> {
        // MCP calls already authenticate the bearer in Python; this local-only boundary rechecks its saved device.
        let permitted = if writing {
            matches!(
                name.as_str(),
                "lumen_service_call"
                    | "lumen_code_prepare"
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
                    | "lumen_paired_media_script"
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
                    | "lumen_desktop_diagnostic_result"
                    | "lumen_desktop_result"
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
                    | "lumen_drive_search"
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
                    | "lumen_project_watch_read"
                    | "lumen_project_resources"
                    | "lumen_projects_list"
                    | "lumen_project_tasks"
                    | "lumen_project_task_read"
                    | "lumen_household_list"
                    | "lumen_household_entries"
                    | "lumen_infrastructure_read"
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
            capability,
            areas,
            !matches!(
                name.as_str(),
                "lumen_service_catalogue"
                    | "lumen_media_library"
                    | "lumen_notification_send"
                    | "lumen_service_call"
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
                    | "lumen_project_watch_read"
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
        Ok(ToolCall {
            request: RequestTransaction {
                session,
                transaction: tx,
                automation_origin: vec![],
            },
            name,
            arguments,
            destination,
            task: None,
            generation: None,
        })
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
            let project: Option<Uuid> = sqlx::query_scalar("SELECT r.project_id FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE t.id=$1 AND t.actor_id=$2 AND t.watch_snapshot IS NOT NULL AND t.watch_snapshot<>'{}'::jsonb")
                .bind(task).bind(actor).fetch_optional(&mut *tx).await?.flatten();
            if let Some(project) = project {
                sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(format!("project:{project}"))
                    .execute(&mut *tx)
                    .await?;
            }
            sqlx::query("SELECT lumen_lock_desktop_task($1,$2,false,NULL,NULL)")
                .bind(task)
                .bind(self.origin())
                .execute(&mut *tx)
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
        // Only a key lock on the task: generation and state are key columns (tasks_run_key), so a
        // stop, a completion, a takeover or an interruption waits for this call, while the run's
        // own writes of lease, progress and trace change no key column and do not wait.
        let row = sqlx::query("SELECT c.name,c.arguments,t.data_owner::text AS destination,t.tool_device_id,t.routine_id,t.manual_run,t.routine_revision,t.tools_enabled,coalesce(t.engine_trace->'automation_origin','[]'::jsonb) AS automation_origin FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=$1 AND t.id=$2 AND c.actor_id=$3 AND t.actor_id=$3 AND c.data_owner=t.data_owner AND c.state='started' AND t.state='running' AND t.generation=$4 AND t.lease_until>clock_timestamp() FOR KEY SHARE OF t FOR SHARE OF c")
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
        let Json(automation_origin): Json<Vec<String>> = row.try_get("automation_origin")?;
        if automation_origin.len() > 32
            || automation_origin
                .iter()
                .any(|v| v.len() != 24 || !v.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err(crate::api::invalid());
        }
        Ok(ToolCall {
            request: RequestTransaction {
                session,
                transaction: tx,
                automation_origin,
            },
            name: tool,
            arguments,
            destination,
            task: Some(task),
            generation: Some(generation),
        })
    }
}

impl ToolCall {
    /// A tool's device capability, whether it only serves personal tasks, and its mobile areas.
    pub(crate) fn specification(
        tool: &str,
    ) -> Result<(&'static str, bool, &'static [&'static str]), ApiError> {
        specification(tool)
    }
    pub(crate) async fn workflow(&mut self, db: &Database) -> Result<(), ApiError> {
        if let Some(id) = self.task {
            let task: Json<Value> =
                sqlx::query_scalar("SELECT jsonb_build_object('id',id,'rerun_of',rerun_of,'idempotency_key',idempotency_key,'tool_device_id',tool_device_id,'watched',watch_snapshot IS NOT NULL AND watch_snapshot<>'null'::jsonb AND watch_snapshot<>'{}'::jsonb) FROM tasks WHERE id=$1")
                    .bind(id)
                    .fetch_one(self.request.connection())
                    .await?;
            if task.0["watched"] == true {
                return Err(Error::Scope.into());
            }
            let project: Option<Json<Value>> =
                sqlx::query_scalar("SELECT metadata FROM project_chat_contexts WHERE task_id=$1")
                    .bind(id)
                    .fetch_optional(self.request.connection())
                    .await?;
            if project.is_some_and(|context| {
                !crate::tool_contract::project(
                    &self.name,
                    crate::tool_contract::project_web(&context.0),
                )
            }) {
                return Err(Error::Scope.into());
            }
            crate::code_workflow::local_tool(db, &mut self.request, &task.0, &self.name).await?;
        }
        Ok(())
    }
    pub(crate) fn task_id(&self) -> Option<Uuid> {
        self.task
    }
    /// The exact task run a proposal made through this call belongs to.
    pub(crate) fn run(&self) -> Option<(Uuid, i32)> {
        self.task.zip(self.generation)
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
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
            ));
        }
        Ok(result)
    }
    pub(crate) async fn finish(mut self) -> Result<(), ApiError> {
        if let Some(task) = self.task {
            let live: bool =
                sqlx::query_scalar("SELECT lease_until>clock_timestamp() FROM tasks WHERE id=$1")
                    .bind(task)
                    .fetch_one(self.request.connection())
                    .await?;
            if !live {
                return Err(INACTIVE);
            }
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
        "lumen_service_catalogue" | "lumen_service_call" => ("services", true, &["services"]),
        "lumen_inbox_accounts"
        | "lumen_inbox_folders"
        | "lumen_inbox_labels"
        | "lumen_inbox_organized"
        | "lumen_inbox_search"
        | "lumen_inbox_thread"
        | "lumen_inbox_attachment_read" => ("inbox", true, &["inbox"]),
        "lumen_media_list" | "lumen_media_script" | "lumen_media_result" | "lumen_media_speak" => {
            ("media", true, &["media"])
        }
        "lumen_media_transcribe" => ("media", true, &["media", "drive"]),
        // r24: the paired MCP names keep their former device capabilities
        "lumen_media_library" | "lumen_paired_media_transcribe" => ("artifacts", true, &[]),
        "lumen_paired_media_script" | "lumen_speak" => ("tasks", true, &[]),
        "lumen_browser_sessions"
        | "lumen_browser_start"
        | "lumen_browser_tools"
        | "lumen_browser_call"
        | "lumen_browser_close" => ("services", true, &["services"]),
        "lumen_tool_read" => ("code", true, &[]),
        "lumen_code_list"
        | "lumen_code_read"
        | "lumen_code_prepare"
        | "lumen_code_preview"
        | "lumen_code_start"
        | "lumen_code_control"
        | "lumen_code_activation" => ("tasks", true, &[]),
        "lumen_code_ports"
        | "lumen_code_git"
        | "lumen_code_process_start"
        | "lumen_code_process_status"
        | "lumen_code_process_stop"
        | "lumen_code_result"
        | "lumen_code_material_read" => ("code", true, &[]),
        "lumen_app_diagnose" => ("tasks", true, &["tasks"]),
        "lumen_system_status" => ("tasks", false, &[]),
        "lumen_about" => ("tasks", false, &["tasks"]),
        "lumen_news_since" => ("tasks", true, &["tasks"]),
        "lumen_initiative_propose"
        | "lumen_initiative_read"
        | "lumen_initiative_plan_propose"
        | "lumen_initiative_step_done"
        | "lumen_initiative_wait"
        | "lumen_initiative_finish"
        | "lumen_initiative_decision"
        | "lumen_initiative_balance" => ("projects", true, &["projects"]),
        "lumen_act" => ("tasks", true, &["tasks"]),
        "lumen_house_read" => ("services", true, &["services"]),
        "lumen_backups_status" => ("backup", true, &[]),
        "lumen_devices_list"
        | "lumen_desktop_diagnose"
        | "lumen_desktop_diagnostic_result"
        | "lumen_desktop_check"
        | "lumen_desktop_result"
        | "lumen_desktop_wake" => ("desktop", true, &["device_control"]),
        "lumen_web_search"
        | "lumen_web_read"
        | "lumen_weather_places"
        | "lumen_weather_forecast" => ("tasks", false, &["tasks"]),
        "lumen_notification_send"
        | "lumen_notifications_list"
        | "lumen_notification_state"
        | "lumen_notification_remind" => ("notifications", true, &["notifications"]),
        "lumen_tasks_list"
        | "lumen_routine_preview"
        | "lumen_routine_prepare"
        | "lumen_server_routine_preview"
        | "lumen_server_routine_create"
        | "lumen_server_routine_edit"
        | "lumen_server_routine_enable"
        | "lumen_routines_list"
        | "lumen_routine_history"
        | "lumen_server_routines"
        | "lumen_server_routine_history" => ("tasks", false, &["tasks"]),
        "lumen_observations_list"
        | "lumen_observation_read"
        | "lumen_observation_propose"
        | "lumen_observation_control" => ("tasks", true, &["tasks"]),
        "lumen_project_source_read" | "lumen_project_source_describe" => {
            ("projects", true, &["projects"])
        }
        "lumen_project_task_update"
        | "lumen_project_task_remind"
        | "lumen_project_task_archive"
        | "lumen_project_task_action"
        | "lumen_project_task_result"
        | "lumen_project_task_actions"
        | "lumen_project_watch_read"
        | "lumen_project_watch_propose"
        | "lumen_project_watch_control"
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
        "lumen_inbox_draft" | "lumen_inbox_organize" | "lumen_inbox_rule_prepare" => {
            ("inbox", true, &["inbox"])
        }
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
        "lumen_drive_search" | "lumen_drive_info" | "lumen_drive_edit" | "lumen_drive_copy" => {
            ("drive", true, &["drive"])
        }
        // vault2: Vault labels, proposals and request status
        "lumen_vault_entries"
        | "lumen_vault_request"
        | "lumen_vault_http_request"
        | "lumen_vault_request_status"
        | "lumen_vault_status" => ("vault_sync", true, &["vault_sync"]),
        "lumen_vault_mcp_propose" => ("services", true, &["services", "vault_sync"]),
        // Mobile devices never received the assistant household tool; MCP keeps its own grant.
        "lumen_household_list" => ("household", false, &[]),
        "lumen_household_entries" | "lumen_household_save" => ("household", false, &["household"]),
        "lumen_infrastructure_read"
        | "lumen_infrastructure_record"
        | "lumen_infrastructure_plan"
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

/// What a task run must still hold to use `tool`: an open routine, its device grants and a
/// writable (for private tools: unshared) destination. `row` carries the task columns.
async fn task_authority(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    row: &sqlx::postgres::PgRow,
    session: &mut Session,
    tool: &str,
) -> Result<(), ApiError> {
    let (capability, private, mobile_areas) = specification(tool)?;
    if let Some(routine) = row.try_get::<Option<Uuid>, _>("routine_id")? {
        // A routine without its own tools uses only what its prepared routine uses, and only there.
        let template: Option<String> = sqlx::query_scalar(
            "SELECT template FROM routines WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR SHARE",
        )
        .bind(routine)
        .bind(row.try_get::<bool, _>("manual_run")?)
        .bind(row.try_get::<Option<i32>, _>("routine_revision")?)
        .fetch_optional(&mut **tx)
        .await?;
        let prepared = template
            .as_deref()
            .is_some_and(|t| crate::routines::template_tools(t).contains(&tool));
        if !row.try_get::<bool, _>("tools_enabled")? && !prepared {
            return Err(Error::Scope.into());
        }
        if template.is_none() {
            return Err(INACTIVE);
        }
    }
    if let Some(device) = row.try_get::<Option<Uuid>, _>("tool_device_id")? {
        tool_device(tx, session, device, capability, mobile_areas, true).await?;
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

/// A Vault consent stays bound to the run that proposed it: the task keeps that generation
/// and still holds the authority it needed for `lumen_vault_request`. Errors abort `tx`.
pub(crate) async fn vault_task(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
) -> Result<(), ApiError> {
    let row = sqlx::query("SELECT data_owner::text AS destination,tool_device_id,routine_id,manual_run,routine_revision,tools_enabled FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND state IN ('running','waiting_approval','completed') FOR SHARE")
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
    task_authority(
        &mut tx.transaction,
        &row,
        &mut session,
        "lumen_vault_request",
    )
    .await
}

async fn tool_device(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    session: &mut Session,
    device: Uuid,
    capability: &str,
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
    let required = if mobile { mobile_areas } else { &[capability] };
    if required.is_empty()
        || !std::iter::once(&"tasks")
            .filter(|_| requires_tasks)
            .chain(required.iter())
            .all(|c| session.capabilities.iter().any(|v| v == *c))
    {
        return Err(Error::DeviceCapability.into());
    }
    if mobile {
        for area in std::iter::once(&"tasks")
            .filter(|_| requires_tasks)
            .chain(required.iter())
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
