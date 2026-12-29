//! Private queue identity is resolved from the live PDF task, never from a supplied actor.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::{api::ApiError, task_read};
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::{Row, types::Json};
use uuid::Uuid;
impl Database {
    pub(crate) async fn begin_pdf_job(
        &self,
        id: Uuid,
        generation: i32,
    ) -> Result<(RequestTransaction, Value), ApiError> {
        let mut tx = self.transaction().await?;
        let actor:Uuid=sqlx::query_scalar("SELECT t.actor_id FROM tasks t JOIN users u ON u.id=t.actor_id WHERE t.id=$1 AND t.kind='compose_pdf' AND t.target='server' AND u.active").bind(id).fetch_optional(&mut *tx).await?.ok_or(Error::Scope)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        let mut tx = RequestTransaction {
            session: Session {
                id: actor,
                name: String::new(),
                email: String::new(),
                admin: false,
                csrf: String::new(),
                device: Device::Worker,
                capabilities: vec![],
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        };
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("desktop-task:{id}"))
            .execute(tx.connection())
            .await?;
        let proof: Option<Json<Value>> =
            sqlx::query_scalar("SELECT lumen_lock_compose_pdf_task($1,$2,false,NULL)")
                .bind(id)
                .bind(self.origin())
                .fetch_one(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
        let proof = proof.ok_or(Error::Scope)?.0;
        let row=sqlx::query("SELECT state,generation,lease_until>clock_timestamp() AS live FROM tasks WHERE id=$1 FOR UPDATE").bind(id).fetch_one(tx.connection()).await?;
        if row.try_get::<&str, _>("state")? != "running"
            || row.try_get::<i32, _>("generation")? != generation
            || !row.try_get::<Option<bool>, _>("live")?.unwrap_or(false)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der PDF-Auftrag ist nicht mehr aktuell.",
            ));
        }
        sqlx::query("UPDATE tasks SET lease_until=now()+interval '60 seconds' WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>clock_timestamp()")
            .bind(id).bind(generation).execute(tx.connection()).await?;
        Ok((tx, proof))
    }
}
