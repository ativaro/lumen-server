use super::{Device, Error, RequestTransaction};
use uuid::Uuid;

impl RequestTransaction {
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
        if self.session.device == Device::Browser {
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
