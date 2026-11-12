//! worker: trusted clock/dispatcher transactions. They run as the database owner like the
//! retired Python dispatcher and never execute user content.
use super::{Database, Error};
use sqlx::{Postgres, Transaction};

impl Database {
    pub(crate) async fn worker_transaction(&self) -> Result<Transaction<'static, Postgres>, Error> {
        self.transaction().await
    }
}
