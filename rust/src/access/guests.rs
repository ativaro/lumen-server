//! A guest of a chat has no account and no session. Their requests run as the role `lumen_guest` (migration 360),
//! which has no right on any table and may only call the three functions of that migration; `lumen.user_id` is never
//! set there, and no transaction leaves this file.
use super::{Database, RequestTransaction};
use crate::file_storage::Location;
use serde_json::Value;
use sqlx::{Postgres, Row, Transaction, types::Json};
use uuid::Uuid;

const VIEW: &str = "SELECT lumen_guest_view($1,$2,$3)";

impl Database {
    async fn guest_transaction(&self) -> Result<Transaction<'static, Postgres>, sqlx::Error> {
        let mut tx = self.pool.begin().await?;
        sqlx::query("SET LOCAL ROLE lumen_guest")
            .execute(&mut *tx)
            .await?;
        Ok(tx)
    }

    /// What this guest sees now; `None` when they are no guest (any more). Counts as a use of the link.
    pub(crate) async fn guest_view(
        &self,
        guest: Uuid,
        link: i32,
    ) -> Result<Option<Value>, sqlx::Error> {
        let mut tx = self.guest_transaction().await?;
        let seen: Option<Json<Value>> = sqlx::query_scalar(VIEW)
            .bind(guest)
            .bind(link)
            .bind(true)
            .fetch_one(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(seen.map(|view| view.0))
    }

    /// Stores a guest's text. `Some(None)`: this `key` was stored before; `Some(Some(..))`: a new message, with what
    /// the Mitteilungen need. `None`: no guest.
    pub(crate) async fn guest_send(
        &self,
        guest: Uuid,
        link: i32,
        words: &str,
        key: Uuid,
    ) -> Result<Option<Value>, sqlx::Error> {
        let mut tx = self.guest_transaction().await?;
        let stored: Option<Json<Value>> =
            sqlx::query_scalar("SELECT lumen_guest_send($1,$2,$3,$4)")
                .bind(guest)
                .bind(link)
                .bind(words)
                .bind(key)
                .fetch_one(&mut *tx)
                .await?;
        tx.commit().await?;
        Ok(stored.map(|stored| stored.0))
    }

    /// The name, size and place of the file of one message this guest sees.
    pub(crate) async fn guest_file(
        &self,
        guest: Uuid,
        link: i32,
        message: Uuid,
    ) -> Result<Option<(String, i64, Location)>, sqlx::Error> {
        let mut tx = self.guest_transaction().await?;
        let row = sqlx::query("SELECT * FROM lumen_guest_file($1,$2,$3)")
            .bind(guest)
            .bind(link)
            .bind(message)
            .fetch_optional(&mut *tx)
            .await?;
        tx.commit().await?;
        row.map(|row| {
            Ok((
                row.try_get("name")?,
                row.try_get("size")?,
                Location {
                    target: row.try_get("target")?,
                    key: row.try_get("key")?,
                    kind: row.try_get("kind")?,
                    checked: row.try_get("checked")?,
                    config: row.try_get("config")?,
                    header: row.try_get("header")?,
                },
            ))
        })
        .transpose()
    }

    /// Whether `guest` names a guest of a chat who is none any more. LiveKit reports who comes into a room; the guests
    /// of a meeting link are not in this table.
    pub(crate) async fn guest_barred(&self, guest: Uuid) -> Result<bool, sqlx::Error> {
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_guests WHERE id=$1) AND (lumen_guest_now($1,NULL)).id IS NULL")
            .bind(guest)
            .fetch_one(&self.pool)
            .await
    }

    /// The guests of a chat who are none any more, to put them out of its meetings.
    pub(crate) async fn guests_ended(&self, chat: Uuid) -> Result<Vec<Uuid>, sqlx::Error> {
        sqlx::query_scalar(
            "SELECT id FROM chat_guests WHERE chat_id=$1 AND (lumen_guest_now(id,NULL)).id IS NULL",
        )
        .bind(chat)
        .fetch_all(&self.pool)
        .await
    }

    /// The chats into which this account let guests.
    pub(crate) async fn chats_hosted(&self, person: Uuid) -> Result<Vec<Uuid>, sqlx::Error> {
        sqlx::query_scalar("SELECT DISTINCT chat_id FROM chat_guests WHERE invited_by=$1")
            .bind(person)
            .fetch_all(&self.pool)
            .await
    }
}

impl RequestTransaction {
    /// „Das sieht sie“: the guest's own function, asked inside a member's transaction, so that what is shown to a
    /// member is what the guest gets. Looking is no use of the link. The caller has checked that they may look.
    pub(crate) async fn as_guest(
        &mut self,
        guest: Uuid,
        link: i32,
    ) -> Result<Option<Value>, sqlx::Error> {
        sqlx::query("SET LOCAL ROLE lumen_guest")
            .execute(self.connection())
            .await?;
        let seen: Result<Option<Json<Value>>, _> = sqlx::query_scalar(VIEW)
            .bind(guest)
            .bind(link)
            .bind(false)
            .fetch_one(self.connection())
            .await;
        // A failed statement has aborted the transaction; its role goes with it.
        let seen = seen?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(seen.map(|view| view.0))
    }
}
