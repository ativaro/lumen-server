//! The text of voice messages (`crate::chat_said`, migration 461): what waits and how one ends. Nobody is signed in
//! here; each statement touches only the message it names and hands out no transaction.
use super::{Database, Error};
use uuid::Uuid;

/// One voice message that waits for its text.
pub(crate) struct Unwritten {
    pub(crate) id: Uuid,
    pub(crate) sender: Uuid,
    pub(crate) file: Uuid,
    pub(crate) tries: i16,
}

/// Writes how one ended and tells the members of its chat.
macro_rules! told {
    ($update:literal) => {
        concat!(
            "WITH done AS (",
            $update,
            " RETURNING chat_id) INSERT INTO events(data_owner,kind,payload) SELECT ROW(c.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',c.chat_id) FROM done d JOIN chat_members c ON c.chat_id=d.chat_id"
        )
    };
}

impl Database {
    /// The oldest ones that wait. More than one: another process may hold the first.
    pub(crate) async fn said_waiting(&self) -> Result<Vec<Unwritten>, Error> {
        let rows: Vec<(Uuid, Uuid, Uuid, i16)> = sqlx::query_as("SELECT id,sender_id,(file->>'id')::uuid,said_tries FROM chat_messages WHERE said_due IS NOT NULL ORDER BY said_due,id LIMIT 8")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows
            .into_iter()
            .map(|(id, sender, file, tries)| Unwritten {
                id,
                sender,
                file,
                tries,
            })
            .collect())
    }

    /// Counts a start before the work, so that a recording the server dies with is not begun for ever. False where it
    /// waits no more.
    pub(crate) async fn said_begun(&self, message: Uuid) -> Result<bool, Error> {
        Ok(sqlx::query(
            "UPDATE chat_messages SET said_tries=said_tries+1 WHERE id=$1 AND said_due IS NOT NULL",
        )
        .bind(message)
        .execute(&self.pool)
        .await?
        .rows_affected()
            == 1)
    }

    /// The server ends in the middle: that start does not count.
    pub(crate) async fn said_returned(&self, message: Uuid) -> Result<(), Error> {
        sqlx::query("UPDATE chat_messages SET said_tries=said_tries-1 WHERE id=$1 AND said_due IS NOT NULL AND said_tries>0")
            .bind(message)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// Whether it still waits and its recording can still be heard (`lumen_chat_said`): not taken back, not in the bin.
    pub(crate) async fn said_stands(&self, message: Uuid) -> Result<bool, Error> {
        Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_messages m WHERE m.id=$1 AND m.said_due IS NOT NULL AND lumen_chat_said(m) IS NOT NULL)")
            .bind(message)
            .fetch_one(&self.pool)
            .await?)
    }

    /// The words of the message this one's recording was passed on from (`files.saved_from`), where they can be read.
    pub(crate) async fn said_before(&self, message: Uuid) -> Result<Option<String>, Error> {
        Ok(sqlx::query_scalar("SELECT lumen_chat_said(o)->>'text' FROM chat_messages m JOIN files f ON f.id=(m.file->>'id')::uuid JOIN chat_messages o ON o.voice IS NOT NULL AND o.file->>'id'=f.saved_from::text WHERE m.id=$1 AND lumen_chat_said(o)->>'text' IS NOT NULL LIMIT 1")
            .bind(message)
            .fetch_optional(&self.pool)
            .await?)
    }

    /// The words; `None`: it could not be written down. Nothing where it waits no more. What a message sent just now
    /// says reaches who waits for one of these words (`share::watchers`), as what is said in a meeting does; words
    /// asked for later („Als Text“) are old news.
    pub(crate) async fn said_written(
        &self,
        message: Uuid,
        words: Option<&str>,
    ) -> Result<(), Error> {
        let mut tx = self.pool.begin().await?;
        let new: Option<(Uuid, i64, Uuid)> = sqlx::query_as("SELECT chat_id,seq,sender_id FROM chat_messages WHERE id=$1 AND said_due<created+interval '1 minute' FOR UPDATE")
            .bind(message)
            .fetch_optional(&mut *tx)
            .await?;
        sqlx::query(told!(
            "UPDATE chat_messages SET said=$2,said_due=NULL WHERE id=$1 AND said_due IS NOT NULL"
        ))
        .bind(message)
        .bind(words)
        .execute(&mut *tx)
        .await?;
        if let (Some((chat, seq, sender)), Some(words)) = (new, words) {
            let payload = serde_json::json!({"id": chat, "seq": seq});
            super::share::watchers(
                &mut tx,
                (chat, seq, words),
                (Some(sender), None),
                true,
                payload,
            )
            .await?;
        }
        tx.commit().await?;
        Ok(())
    }

    /// Its recording cannot be heard: it waits no more, as if it had never been asked for.
    pub(crate) async fn said_dropped(&self, message: Uuid) -> Result<(), Error> {
        sqlx::query(told!("UPDATE chat_messages SET said_due=NULL,said_tries=0 WHERE id=$1 AND said_due IS NOT NULL"))
            .bind(message)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// „Als Text“: a voice message without words waits for them, again after a failure.
    pub(crate) async fn said_asked(&self, message: Uuid) -> Result<(), Error> {
        sqlx::query(told!("UPDATE chat_messages SET said_due=clock_timestamp(),said_tries=0 WHERE id=$1 AND voice IS NOT NULL AND withdrawn IS NULL AND said IS NULL AND said_due IS NULL"))
            .bind(message)
            .execute(&self.pool)
            .await?;
        Ok(())
    }
}
