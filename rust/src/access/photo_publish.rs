//! The private publisher resolves identity from a current task, then runs domain writes under RLS.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::{api::ApiError, file_upload::Owner};
use axum::http::StatusCode;
use futures_util::TryStreamExt;
use serde_json::Value;
use sqlx::{Connection, Row, types::Json};
use uuid::Uuid;
impl Database {
    pub(crate) async fn begin_photo_publication(
        &self,
        id: Uuid,
        generation: i32,
        permissions: Option<i32>,
    ) -> Result<(RequestTransaction, Value), ApiError> {
        let mut tx = self.transaction().await?;
        let actor:Uuid=sqlx::query_scalar("SELECT actor_id FROM tasks WHERE id=$1 AND kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr','photo_import')").bind(id).fetch_optional(&mut *tx).await?.ok_or(Error::Scope)?;
        let active: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM users WHERE id=$1 AND active)")
                .bind(actor)
                .fetch_one(&mut *tx)
                .await?;
        if !active {
            return Err(Error::Scope.into());
        }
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
        // Preserve the existing asynchronous app/session fence; Photos never binds a Compose task.
        sqlx::query("SELECT lumen_lock_desktop_task($1,$2,false,NULL,NULL)")
            .bind(id)
            .bind(self.origin())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,tool_device_id FROM tasks WHERE id=$1 AND actor_id=lumen_uid()").bind(id).fetch_one(tx.connection()).await?;
        let owner = Owner::row(&row)?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|_| Error::Scope)?;
        tx.photo_device_current(row.try_get("tool_device_id")?, permissions)
            .await?;
        tx.upload_quota(&owner, 0, crate::file_upload::quota()?)
            .await?;
        let row:Json<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND target='server' AND state='running' AND generation=$2 AND lease_until>clock_timestamp() AND routine_id IS NULL AND parent_id IS NULL AND attachments='[]'::jsonb AND context_ids='[]'::jsonb AND service_refs='[]'::jsonb FOR UPDATE").bind(id).bind(generation).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Auftrag abgebrochen oder Berechtigung entzogen."))?;
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
            .execute(tx.connection())
            .await?;
        Ok((tx, row.0))
    }
}
impl RequestTransaction {
    /// begin_photo_publication holds this task's writable owner. Its composite foreign key also
    /// binds each face to a file of that owner. The savepoint restores role and timeout even on error.
    pub(crate) async fn visit_photo_faces(
        &mut self,
        owner: &Owner,
        mut visit: impl FnMut(Uuid, Uuid, &[f32]),
    ) -> Result<(), ApiError> {
        let mut scan = self.connection().begin().await?;
        sqlx::raw_sql("RESET ROLE; SET LOCAL statement_timeout=0")
            .execute(&mut *scan)
            .await?;
        let mut rows = sqlx::query_as::<_, (Uuid, Uuid, Vec<f32>)>(
            "SELECT x.id,x.person_id,x.embedding FROM photo_faces x JOIN files f ON f.id=x.file_id
             WHERE x.data_owner=$1::text::lumen_data_owner AND NOT x.hidden
             AND f.current AND NOT f.trashed AND f.purpose='user'
             AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))",
        )
        .bind(owner.sql())
        .fetch(&mut *scan);
        while let Some((id, person, embedding)) = rows.try_next().await? {
            visit(id, person, &embedding);
        }
        drop(rows);
        scan.rollback().await?;
        Ok(())
    }

    pub(crate) async fn photo_device_current(
        &mut self,
        device: Option<Uuid>,
        permissions: Option<i32>,
    ) -> Result<(), ApiError> {
        if let Some(device) = device {
            sqlx::query("RESET ROLE").execute(self.connection()).await?;
            let grant=sqlx::query("SELECT kind,revoked,permissions_revision,capabilities FROM devices WHERE id=$1 AND user_id=$2 FOR SHARE").bind(device).bind(self.session.id).fetch_optional(self.connection()).await?.ok_or(Error::Device)?;
            if grant.try_get::<bool, _>("revoked")? {
                return Err(Error::Device.into());
            }
            if grant.try_get::<&str, _>("kind")? == "mobile" {
                let caps: Vec<String> = grant.try_get("capabilities")?;
                let signed_in=sqlx::query("SELECT 1 FROM sessions WHERE device_id=$1 AND user_id=$2 AND expires>clock_timestamp() FOR SHARE").bind(device).bind(self.session.id).fetch_optional(self.connection()).await?.is_some();
                if !signed_in
                    || permissions != Some(grant.try_get("permissions_revision")?)
                    || !["photos", "tasks"]
                        .iter()
                        .all(|v| caps.iter().any(|c| c == v))
                {
                    return Err(Error::Scope.into());
                }
            }
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(self.connection())
                .await?;
        }
        Ok(())
    }
    pub(crate) async fn retire_photo_previous(
        &mut self,
        target: &str,
        key: &str,
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("INSERT INTO storage_gc(target_id,key) SELECT $1,$2 WHERE NOT EXISTS(SELECT 1 FROM files WHERE storage_target=$1 AND coalesce(storage_key,id::text)=$2) ON CONFLICT DO NOTHING").bind(target).bind(key).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
    pub async fn retire_photo_marker(
        &mut self,
        target: &str,
        key: Uuid,
        file: Uuid,
    ) -> Result<(), ApiError> {
        let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$3 AND storage_target=$1 AND coalesce(storage_key,id::text)=$2) OR EXISTS(SELECT FROM photo_import_items i JOIN photo_imports p ON p.id=i.import_id WHERE p.id=$3 AND p.storage_target=$1 AND i.staged=$2::text::uuid)").bind(target).bind(key.to_string()).bind(file).fetch_one(self.connection()).await?;
        if !visible {
            return Err(Error::Scope.into());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(key.to_string())
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
}
