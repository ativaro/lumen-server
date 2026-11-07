//! Private, actor-bound import checkpoints expose only authority booleans, never bypassed file data.
use super::{Database, Error};
use crate::api::ApiError;
use sqlx::Row;
use uuid::Uuid;
impl Database {
    pub(crate) async fn photo_import_heartbeat(
        &self,
        task: Uuid,
        generation: i32,
        actor: Uuid,
        source: Option<Uuid>,
        progress: Option<&str>,
    ) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        let current=sqlx::query("UPDATE tasks t SET lease_until=clock_timestamp()+interval '60 seconds',result=coalesce($5,result),updated=CASE WHEN $5::text IS NULL THEN updated ELSE now() END WHERE t.id=$1 AND t.generation=$2 AND t.actor_id=$3 AND t.target='server' AND t.kind='photo_import' AND t.state='running' AND t.lease_until>clock_timestamp() AND EXISTS(SELECT 1 FROM users WHERE id=t.actor_id AND active) AND lumen_data_actor_role(t.data_owner,t.actor_id) IN ('manager','editor') AND (t.tool_device_id IS NULL OR EXISTS(SELECT 1 FROM devices WHERE id=t.tool_device_id AND user_id=t.actor_id AND NOT revoked AND kind!='mobile')) AND ($4::uuid IS NULL OR EXISTS(SELECT 1 FROM files f JOIN photo_import_items i ON i.file_id=f.id WHERE i.import_id=t.photo_import_id AND f.id=$4 AND f.data_owner=t.data_owner AND f.current AND NOT f.trashed AND f.purpose='user' AND lumen_photo_contains(f.data_owner,f.folder_id))) RETURNING data_owner::text AS owner,lumen_data_key(data_owner) AS key").bind(task).bind(generation).bind(actor).bind(source).bind(progress).fetch_optional(&mut *tx).await?.ok_or(crate::api::ApiError(axum::http::StatusCode::CONFLICT,"Auftrag abgebrochen oder Berechtigung entzogen."))?;
        if progress.is_some() {
            let key: String = current.try_get("key")?;
            let locked: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(key)
                    .fetch_one(&mut *tx)
                    .await?;
            if locked {
                sqlx::query("INSERT INTO events(data_owner,kind,payload) VALUES($1::text::lumen_data_owner,'task.changed',jsonb_build_object('id',$2::text,'state','running'))").bind(current.try_get::<String,_>("owner")?).bind(task.to_string()).execute(&mut *tx).await?;
            }
        }
        tx.commit().await.map_err(|_| Error::Database)?;
        Ok(())
    }
}
impl super::RequestTransaction {
    pub(crate) async fn lock_import_source(
        &mut self,
        id: Uuid,
        owner: &crate::file_upload::Owner,
    ) -> Result<(), ApiError> {
        let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM sources WHERE id=$1 AND data_owner=$2::text::lumen_data_owner)").bind(id).bind(owner.sql()).fetch_one(self.connection()).await?;
        if !visible {
            return Err(super::Error::Scope.into());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let found = sqlx::query(
            "SELECT 1 FROM sources WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR SHARE",
        )
        .bind(id)
        .bind(owner.sql())
        .fetch_optional(self.connection())
        .await?
        .is_some();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if !found {
            return Err(super::Error::Scope.into());
        }
        Ok(())
    }
}
