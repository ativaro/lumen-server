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
    task: Uuid,
}

impl Database {
    pub(crate) async fn tool_call(
        &self,
        task: Uuid,
        call: Uuid,
        generation: i32,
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
        let row = sqlx::query("SELECT c.name,c.arguments,t.data_owner::text AS destination,t.tool_device_id,t.routine_id,t.manual_run,t.routine_revision FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=$1 AND t.id=$2 AND c.actor_id=$3 AND t.actor_id=$3 AND c.data_owner=t.data_owner AND c.state='started' AND t.state='running' AND t.generation=$4 AND t.lease_until>clock_timestamp() FOR SHARE OF t,c")
            .bind(call).bind(task).bind(actor).bind(generation).fetch_optional(&mut *tx).await?.ok_or(INACTIVE)?;
        let tool: String = row.try_get("name")?;
        let (capability, private, mobile_areas): (&str, bool, &[&str]) = match tool.as_str() {
            "lumen_files_search" | "lumen_drive_folders" => ("artifacts", false, &["drive"]),
            "lumen_drive_create_folder" => ("artifacts", false, &["drive", "photos"]),
            "lumen_storage_usage" => ("artifacts", true, &[]),
            "lumen_drive_search" => ("drive", true, &["drive"]),
            _ => return Err(crate::api::invalid()),
        };
        if let Some(routine) = row.try_get::<Option<Uuid>, _>("routine_id")? {
            let allowed = sqlx::query(
                "SELECT id FROM routines WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR SHARE",
            )
            .bind(routine)
            .bind(row.try_get::<bool, _>("manual_run")?)
            .bind(row.try_get::<Option<i32>, _>("routine_revision")?)
            .fetch_optional(&mut *tx)
            .await?
            .is_some();
            if !allowed {
                return Err(INACTIVE);
            }
        }
        let mut session = Session {
            id: actor,
            name,
            email: String::new(),
            admin: false,
            csrf: String::new(),
            device: Device::Browser,
            capabilities: vec![],
        };
        if let Some(device) = row.try_get::<Option<Uuid>, _>("tool_device_id")? {
            sqlx::query("RESET ROLE").execute(&mut *tx).await?;
            let device_row = sqlx::query("SELECT kind,capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
                .bind(device).bind(actor).fetch_optional(&mut *tx).await?.ok_or(Error::Device)?;
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(&mut *tx)
                .await?;
            let mobile = device_row.try_get::<&str, _>("kind")? == "mobile";
            session.capabilities = device_row.try_get("capabilities")?;
            let required = if mobile { mobile_areas } else { &[capability] };
            if required.is_empty()
                || !std::iter::once(&"tasks")
                    .chain(required.iter())
                    .all(|c| session.capabilities.iter().any(|v| v == *c))
            {
                return Err(Error::DeviceCapability.into());
            }
            if mobile {
                for area in std::iter::once(&"tasks").chain(required.iter()) {
                    sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                        .bind(device)
                        .bind(area)
                        .execute(&mut *tx)
                        .await?;
                }
                session.device = Device::Mobile(device);
            } else {
                session.device = Device::Paired(device);
            }
        }
        let destination: String = row.try_get("destination")?;
        let allowed: bool = sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)")
            .bind(&destination).fetch_one(&mut *tx).await?;
        if !allowed {
            return Err(Error::Scope.into());
        }
        if private {
            let private: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) WHERE user_id<>lumen_uid())")
                .bind(&destination).fetch_one(&mut *tx).await?;
            if !private {
                return Err(Error::Scope.into());
            }
        }
        let live: bool =
            sqlx::query_scalar("SELECT lease_until>clock_timestamp() FROM tasks WHERE id=$1")
                .bind(task)
                .fetch_one(&mut *tx)
                .await?;
        if !live {
            return Err(INACTIVE);
        }
        let Json(arguments) = row.try_get("arguments")?;
        Ok(ToolCall {
            request: RequestTransaction {
                session,
                transaction: tx,
            },
            name: tool,
            arguments,
            destination,
            task,
        })
    }
}

impl ToolCall {
    pub(crate) async fn finish(mut self) -> Result<(), ApiError> {
        let live: bool =
            sqlx::query_scalar("SELECT lease_until>clock_timestamp() FROM tasks WHERE id=$1")
                .bind(self.task)
                .fetch_one(self.request.connection())
                .await?;
        if !live {
            return Err(INACTIVE);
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
