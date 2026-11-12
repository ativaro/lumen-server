//! Device registry tables carry no `lumen_app` grant; owner checks stay in each device handler.
use super::{Database, Error, RequestTransaction};
use sqlx::{PgConnection, Postgres, Transaction};

impl RequestTransaction {
    /// Leave the RLS role for registry rows; call `actor_role` before reading user content.
    pub(crate) async fn registry(&mut self) -> Result<&mut PgConnection, Error> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        Ok(self.connection())
    }

    pub(crate) async fn actor_role(&mut self) -> Result<(), Error> {
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
}

impl Database {
    /// Unauthenticated registry transaction: only ticket exchange and token-bound disconnect.
    pub(crate) async fn registry_transaction(
        &self,
    ) -> Result<Transaction<'static, Postgres>, Error> {
        self.transaction().await
    }
}
