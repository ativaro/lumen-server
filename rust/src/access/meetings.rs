//! What happens to a meeting without a signed-in account: a guest asks where a link leads, and a meeting is over.
//! Each reads or ends exactly the meeting it names; neither hands out a transaction.
use super::{Database, Error};
use uuid::Uuid;

/// All a guest learns about a meeting before joining.
pub(crate) struct Invitation {
    pub(crate) link: i32,
    pub(crate) title: String,
    pub(crate) by: String,
    pub(crate) starts: Option<String>,
}

impl Database {
    pub(crate) async fn meeting_invitation(
        &self,
        meeting: Uuid,
    ) -> Result<Option<Invitation>, Error> {
        let row: Option<(i32, String, String, Option<String>)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.link,m.title,u.name,to_jsonb(m.starts)#>>'{{}}' FROM chat_meetings m JOIN users u ON u.id=m.created_by AND u.active WHERE m.id=$1 AND {}", crate::chat_meetings::OPEN)))
            .bind(meeting)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(|(link, title, by, starts)| Invitation {
            link,
            title,
            by,
            starts,
        }))
    }

    /// Ends a meeting, settles everyone's Mitteilung about it and tells the open pages. `empty` is LiveKit's report
    /// that nobody is in its room any more. It ends only a meeting that began at once: one set for a time stays when
    /// the first to arrive steps out again.
    pub(crate) async fn meeting_end(&self, meeting: Uuid, empty: bool) -> Result<(), Error> {
        sqlx::query("WITH done AS (UPDATE chat_meetings SET ended=clock_timestamp() WHERE id=$1 AND ended IS NULL AND NOT ($2 AND starts IS NOT NULL) RETURNING id,chat_id), settled AS (UPDATE notifications n SET read=true,resolved=true,push_pending=false FROM done d WHERE n.source_key='meeting:'||d.id AND NOT (n.read AND n.resolved) RETURNING n.id,n.user_id) INSERT INTO events(data_owner,kind,payload) SELECT ROW(m.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',d.chat_id) FROM done d JOIN chat_members m ON m.chat_id=d.chat_id UNION ALL SELECT ROW(s.user_id,NULL)::lumen_data_owner,'notification.changed',jsonb_build_object('id',s.id) FROM settled s")
            .bind(meeting)
            .bind(empty)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// The meetings of a chat that have not ended, for someone who was just taken out of it.
    pub(crate) async fn meetings_of(&self, chat: Uuid) -> Result<Vec<Uuid>, Error> {
        Ok(sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
            "SELECT m.id FROM chat_meetings m WHERE m.chat_id=$1 AND {}",
            crate::chat_meetings::OPEN
        )))
        .bind(chat)
        .fetch_all(&self.pool)
        .await?)
    }
}
