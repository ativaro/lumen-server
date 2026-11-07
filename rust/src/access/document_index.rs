//! Privileged derivative mutations are restricted to the already authenticated account.
use super::{Error, RequestTransaction};

impl RequestTransaction {
    pub(crate) async fn clear_document_index(&mut self) -> Result<(), Error> {
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM document_preparations p USING files f WHERE p.file_id=f.id AND (f.data_owner).user_id=$1")
            .bind(actor).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn retry_document_index(&mut self) -> Result<(), Error> {
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("UPDATE document_preparations p SET state='partial',error_code=NULL,updated=now() FROM files f WHERE p.file_id=f.id AND (f.data_owner).user_id=$1 AND p.state IN ('failed','budget')")
            .bind(actor).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
}
