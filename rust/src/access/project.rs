use super::{Device, Error, RequestTransaction};
use uuid::Uuid;

impl RequestTransaction {
    pub(crate) async fn project_code_access(&mut self) -> Result<bool, Error> {
        use sqlx::Connection;
        let grants = self.project_resource_grants().await?;
        let has = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
        let device = match self.session.device {
            Device::Browser | Device::Worker => return Ok(true),
            Device::Paired(_) => return Ok(has("code")),
            Device::Mobile(id) | Device::Desktop { id, .. } => id,
        };
        if !has("code") || !has("tasks") {
            return Ok(false);
        }
        // Code is optional in task views; a denied Code grant must not abort their transaction.
        let mut check = self.connection().begin().await?;
        let result =
            sqlx::query_scalar::<_, i32>("SELECT lumen_lock_code_workflow_device($1,NULL)")
                .bind(device)
                .fetch_one(&mut *check)
                .await;
        match result {
            Ok(_) => {
                check.commit().await?;
                Ok(true)
            }
            Err(e) if e.as_database_error().and_then(|e| e.code()).as_deref() == Some("42501") => {
                check.rollback().await?;
                Ok(false)
            }
            Err(e) => {
                check.rollback().await?;
                Err(e.into())
            }
        }
    }

    pub(crate) async fn project_owner(&mut self, project: Uuid) -> Result<Uuid, Error> {
        Ok(
            sqlx::query_scalar("SELECT owner_id FROM project_collections WHERE id=$1")
                .bind(project)
                .fetch_one(self.connection())
                .await?,
        )
    }
    pub(crate) async fn project_people(
        &mut self,
        project: Uuid,
    ) -> Result<(Uuid, Vec<serde_json::Value>), Error> {
        let owner = self.project_owner(project).await?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rows:Vec<sqlx::types::Json<serde_json::Value>>=sqlx::query_scalar("WITH people AS (SELECT id,name,email,'manager'::text AS role,true AS owner FROM users WHERE id=$2 UNION ALL SELECT u.id,u.name,u.email,m.role,false FROM project_collection_members m JOIN users u ON u.id=m.user_id WHERE m.project_id=$1 AND u.id<>$2) SELECT jsonb_build_object('id',id,'name',name,'email',email,'role',role) FROM people ORDER BY owner DESC,name,id")
            .bind(project).bind(owner).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok((owner, rows.into_iter().map(|r| r.0).collect()))
    }

    pub(crate) async fn project_invitee(
        &mut self,
        project: Uuid,
        email: &str,
    ) -> Result<Option<Uuid>, Error> {
        let manager: bool =
            sqlx::query_scalar("SELECT coalesce(lumen_collection_role($1)='manager',false)")
                .bind(project)
                .fetch_one(self.connection())
                .await?;
        if !manager {
            return Err(Error::Scope);
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let person = sqlx::query_scalar("SELECT id FROM users WHERE lower(email)=$1 AND active")
            .bind(email)
            .fetch_optional(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(person)
    }

    /// Only an RLS-visible project may cross this private row-lock lookup.
    pub(crate) async fn lock_project(&mut self, project: Uuid) -> Result<bool, Error> {
        let visible: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1)")
                .bind(project)
                .fetch_one(&mut *self.transaction)
                .await?;
        if !visible {
            return Ok(false);
        }
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let owner: Option<Uuid> =
            sqlx::query_scalar("SELECT owner_id FROM project_collections WHERE id=$1 FOR SHARE")
                .bind(project)
                .fetch_optional(&mut *self.transaction)
                .await?;
        let member = if owner == Some(self.session.id) {
            true
        } else {
            sqlx::query("SELECT user_id FROM project_collection_members WHERE project_id=$1 AND user_id=lumen_uid() FOR SHARE")
                .bind(project).fetch_optional(&mut *self.transaction).await?.is_some()
        };
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        Ok(member)
    }

    /// Project source metadata uses the device's real grants, within the held project-app session.
    pub(crate) async fn project_resource_grants(&mut self) -> Result<Option<Vec<String>>, Error> {
        if matches!(self.session.device, Device::Browser | Device::Worker) {
            return Ok(None);
        }
        let Device::Desktop { id, .. } = self.session.device else {
            return Ok(Some(self.session.capabilities.clone()));
        };
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let capabilities = sqlx::query_scalar(
            "SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked",
        )
        .bind(id)
        .bind(self.session.id)
        .fetch_one(self.connection())
        .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(Some(capabilities))
    }
}
