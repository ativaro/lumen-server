//! What happens to a meeting without a signed-in account: a guest asks where a link leads, and a meeting is over.
//! Each reads or ends exactly the meeting it names; neither hands out a transaction.
use super::{Database, Error, RequestTransaction};
use uuid::Uuid;

/// The note that something is missing, of one speaker at one time, taken away.
const UNGAP: &str = "DELETE FROM meeting_lines WHERE meeting_id=$1 AND speaker=$2 AND said=$3::text::timestamptz AND words='[Hier fehlt etwas]'";

/// All a guest learns about a meeting before joining.
pub(crate) struct Invitation {
    pub(crate) link: i32,
    pub(crate) title: String,
    pub(crate) by: String,
    pub(crate) starts: Option<String>,
    pub(crate) script: bool,
}

impl Database {
    /// The meetings whose set time has come and of which nobody was told yet: each with its chat and a member of it with
    /// an active account, as whom the telling is done.
    pub(crate) async fn meetings_due(&self) -> Result<Vec<(Uuid, Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT m.id,m.chat_id,p.user_id FROM chat_meetings m CROSS JOIN LATERAL (SELECT c.user_id FROM chat_members c JOIN users u ON u.id=c.user_id AND u.active WHERE c.chat_id=m.chat_id LIMIT 1) p WHERE m.ended IS NULL AND m.begun IS NULL AND m.starts<=clock_timestamp() ORDER BY m.starts LIMIT 20")
            .fetch_all(&self.pool)
            .await?)
    }

    pub(crate) async fn meeting_invitation(
        &self,
        meeting: Uuid,
    ) -> Result<Option<Invitation>, Error> {
        let row: Option<(i32, String, String, Option<String>, bool)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.link,m.title,u.name,to_jsonb(m.starts)#>>'{{}}',m.script FROM chat_meetings m JOIN users u ON u.id=m.created_by AND u.active WHERE m.id=$1 AND {}", crate::chat_meetings::OPEN)))
            .bind(meeting)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(|(link, title, by, starts, script)| Invitation {
            link,
            title,
            by,
            starts,
            script,
        }))
    }

    /// Switches the transcript of a meeting that is on and tells the open pages. `first`: it went on just now and no
    /// member's one-time job for the minutes waits, so the page of who switched it on makes one. A job that could not
    /// be made is made by the next; one that already has a meeting with something said to write up is taken.
    pub(crate) async fn meeting_script(&self, meeting: Uuid, on: bool) -> Result<bool, Error> {
        let first: Option<bool> = sqlx::query_scalar("WITH was AS (SELECT id,script AS ran FROM chat_meetings WHERE id=$1 AND ended IS NULL FOR UPDATE), done AS (UPDATE chat_meetings m SET script=$2,script_switched=CASE WHEN m.script<>$2 THEN clock_timestamp() ELSE m.script_switched END FROM was WHERE m.id=was.id RETURNING m.chat_id,$2 AND NOT was.ran AND NOT EXISTS(SELECT 1 FROM routines r JOIN chat_members c ON c.chat_id=r.chat_id AND c.user_id=r.user_id WHERE r.chat_id=m.chat_id AND r.trigger='meeting.ended' AND r.once AND r.enabled AND r.ended IS NULL AND NOT EXISTS(SELECT 1 FROM events e JOIN meeting_lines l ON l.meeting_id=(e.payload->>'meeting')::uuid WHERE e.id>r.last_event AND e.kind='meeting.ended' AND e.payload->>'routine'=r.id::text)) AS first), told AS (INSERT INTO events(data_owner,kind,payload) SELECT ROW(c.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',d.chat_id) FROM done d JOIN chat_members c ON c.chat_id=d.chat_id) SELECT first FROM done")
            .bind(meeting)
            .bind(on)
            .fetch_optional(&self.pool)
            .await?;
        Ok(first.unwrap_or(false))
    }

    /// The chat of a meeting that takes speech now, and whether it is still on. Speech is taken while the transcript
    /// is on and for a minute after it went off or the meeting ended: what was said just before is still on its way.
    /// A meeting that ended takes it from members alone: a guest's ticket has no end of its own.
    /// A member who has left the chat speaks no more. `minutes`: how long that minute is. `taken`: this server took
    /// the sentence before, so neither the switch nor the end stands against it, however late it comes again.
    pub(crate) async fn meeting_hearing(
        &self,
        meeting: Uuid,
        member: Option<Uuid>,
        minutes: i32,
        taken: bool,
    ) -> Result<Option<(Uuid, bool)>, Error> {
        Ok(sqlx::query_as("SELECT chat_id,ended IS NULL FROM chat_meetings m WHERE id=$1 AND ($4 OR (ended IS NULL OR $2::uuid IS NOT NULL AND ended>clock_timestamp()-make_interval(mins=>$3)) AND (script OR script_switched>clock_timestamp()-make_interval(mins=>$3))) AND ($2::uuid IS NULL OR EXISTS(SELECT 1 FROM chat_members c JOIN users u ON u.id=c.user_id AND u.active WHERE c.chat_id=m.chat_id AND c.user_id=$2))")
            .bind(meeting)
            .bind(member)
            .bind(minutes)
            .bind(taken)
            .fetch_optional(&self.pool)
            .await?)
    }

    /// For a sentence that was taken and is written later: whether the meeting is still on; nothing for a member who
    /// has left the chat since.
    pub(crate) async fn meeting_speaker(
        &self,
        meeting: Uuid,
        member: Option<Uuid>,
    ) -> Result<Option<bool>, Error> {
        Ok(sqlx::query_scalar("SELECT ended IS NULL FROM chat_meetings m WHERE id=$1 AND ($2::uuid IS NULL OR EXISTS(SELECT 1 FROM chat_members c JOIN users u ON u.id=c.user_id AND u.active WHERE c.chat_id=m.chat_id AND c.user_id=$2))")
            .bind(meeting)
            .bind(member)
            .fetch_optional(&self.pool)
            .await?)
    }

    /// The number of the speaker's last line in a meeting, if it says `[Hier fehlt etwas]`.
    pub(crate) async fn meeting_gap(
        &self,
        meeting: Uuid,
        speaker: &str,
    ) -> Result<Option<i64>, Error> {
        Ok(sqlx::query_scalar("SELECT seq FROM (SELECT seq,words FROM meeting_lines WHERE meeting_id=$1 AND speaker=$2 ORDER BY seq DESC LIMIT 1) l WHERE words='[Hier fehlt etwas]'")
            .bind(meeting)
            .bind(speaker)
            .fetch_optional(&self.pool)
            .await?)
    }

    /// Whether the words of a sentence stand in the transcript: the line of this speaker at that very time.
    pub(crate) async fn meeting_written(
        &self,
        meeting: Uuid,
        speaker: &str,
        member: Option<Uuid>,
        said: &str,
    ) -> Result<bool, Error> {
        Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM meeting_lines WHERE meeting_id=$1 AND said=$2::text::timestamptz AND speaker=$3 AND user_id IS NOT DISTINCT FROM $4 AND words<>'[Hier fehlt etwas]')")
            .bind(meeting)
            .bind(said)
            .bind(speaker)
            .bind(member)
            .fetch_one(&self.pool)
            .await?)
    }

    /// Takes away the note of a gap where a sentence without words was said after all.
    pub(crate) async fn meeting_ungap(
        &self,
        meeting: Uuid,
        speaker: &str,
        said: &str,
    ) -> Result<(), Error> {
        sqlx::query(UNGAP)
            .bind(meeting)
            .bind(speaker)
            .bind(said)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// The members' lists of meetings are out of date (a recording began or ended).
    pub(crate) async fn meeting_changed(&self, meeting: Uuid) -> Result<(), Error> {
        sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT ROW(c.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',m.chat_id) FROM chat_meetings m JOIN chat_members c ON c.chat_id=m.chat_id WHERE m.id=$1")
            .bind(meeting)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// At the start of the server: the pages of a meeting with a gap may still hand in what the last one left
    /// waiting, so its minutes wait their minute from now (`meeting_unwritten`).
    pub(crate) async fn meetings_resumed(&self) -> Result<(), Error> {
        sqlx::query("UPDATE events e SET created=clock_timestamp() WHERE e.kind='meeting.ended' AND e.created>clock_timestamp()-interval '1 day' AND EXISTS(SELECT 1 FROM meeting_lines l WHERE l.meeting_id=(e.payload->>'meeting')::uuid AND l.words='[Hier fehlt etwas]')")
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// Words of an ended meeting still wait to be written: its minutes start a minute after the last of them, not a
    /// minute after the end (`routine_jobs`, `written!`).
    pub(crate) async fn meeting_unwritten(&self, meeting: Uuid) -> Result<(), Error> {
        sqlx::query("UPDATE events e SET created=clock_timestamp() FROM chat_meetings m WHERE m.id=$1 AND m.ended IS NOT NULL AND e.subject=m.chat_id::text AND e.kind='meeting.ended' AND e.payload->>'meeting'=m.id::text")
            .bind(meeting)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// Keeps one thing said as a line of the chat, numbered like a message, and wakes who waits for its words. A note
    /// of a gap at that very time gives way to it.
    pub(crate) async fn meeting_line(
        &self,
        meeting: Uuid,
        chat: Uuid,
        member: Option<Uuid>,
        speaker: &str,
        said: &str,
        words: &str,
    ) -> Result<i64, Error> {
        let mut tx = self.pool.begin().await?;
        sqlx::query(UNGAP)
            .bind(meeting)
            .bind(speaker)
            .bind(said)
            .execute(&mut *tx)
            .await?;
        let number: i64 = sqlx::query_scalar("INSERT INTO meeting_lines(chat_id,meeting_id,user_id,speaker,said,words) VALUES($1,$2,$3,$4,$5::text::timestamptz,$6) RETURNING seq")
            .bind(chat)
            .bind(meeting)
            .bind(member)
            .bind(speaker)
            .bind(said)
            .bind(words)
            .fetch_one(&mut *tx)
            .await?;
        let payload = serde_json::json!({"id": chat, "seq": number});
        super::share::watchers(
            &mut tx,
            (chat, number, words),
            (member, Some(speaker)),
            true,
            payload,
        )
        .await?;
        tx.commit().await?;
        Ok(number)
    }

    /// Ends a meeting, settles everyone's Mitteilung about it, leaves a note in the chat and tells the open pages. Where
    /// a transcript ran, who waits for that (`meeting.ended`: a routine or a wake of a member) gets the number of the
    /// note; it starts them after the minute for what was still on the way, and only if something was said. A meeting set
    /// for a time and called off before it leaves no note. `empty` is LiveKit's report that nobody is in its room any
    /// more. It ends a meeting that began at once, and one set for a time only once that time has come and something was
    /// written down: else it stays when the first to arrive steps out again. The open pages hear of that too, since
    /// whether it is still on may depend on who is in it (their branch reads the meeting as it was before `done`). A
    /// call nobody answered for (not joined, no „Später“, not read) is not settled: the Mitteilung stays as a missed one,
    /// and its ringing is over.
    pub(crate) async fn meeting_end(&self, meeting: Uuid, empty: bool) -> Result<(), Error> {
        let mut tx = self.pool.begin().await?;
        // A telling that the meeting has begun holds the row (`meeting_begins`). Waited for in a statement of its own, so
        // that the one below starts after it and settles the Mitteilungen it made.
        sqlx::query("SELECT 1 FROM chat_meetings WHERE id=$1 FOR UPDATE")
            .bind(meeting)
            .execute(&mut *tx)
            .await?;
        sqlx::query("WITH done AS (UPDATE chat_meetings SET ended=clock_timestamp() WHERE id=$1 AND ended IS NULL AND NOT ($2 AND starts IS NOT NULL AND NOT (starts<=clock_timestamp() AND EXISTS(SELECT 1 FROM meeting_lines l WHERE l.meeting_id=chat_meetings.id))) RETURNING id,chat_id,created_by,starts,script_switched), noted AS (INSERT INTO chat_messages(chat_id,sender_id,note,body) SELECT chat_id,created_by,'meeting',CASE WHEN script_switched IS NULL THEN '' ELSE id::text END FROM done WHERE starts IS NULL OR starts<=clock_timestamp() RETURNING chat_id,seq), woken AS (INSERT INTO events(data_owner,kind,payload) SELECT ROW(r.user_id,NULL)::lumen_data_owner,'meeting.ended',jsonb_build_object('id',n.chat_id,'seq',n.seq,'routine',r.id,'meeting',d.id) FROM noted n JOIN done d ON d.chat_id=n.chat_id AND d.script_switched IS NOT NULL JOIN routines r ON r.chat_id=n.chat_id AND r.trigger='meeting.ended' AND r.enabled AND r.ended IS NULL JOIN chat_members c ON c.chat_id=r.chat_id AND c.user_id=r.user_id AND c.since<n.seq JOIN users u ON u.id=r.user_id AND u.active), settled AS (UPDATE notifications n SET read=true,resolved=true,push_pending=false FROM done d WHERE n.source_key='meeting:'||d.id AND NOT (n.read AND n.resolved) AND (d.starts IS NOT NULL OR n.read OR n.resolved) RETURNING n.id,n.user_id), missed AS (UPDATE notifications n SET push_pending=false,title=regexp_replace(replace(n.title,'“ gestartet','“ verpasst'),'^(.*) hat eine Besprechung gestartet$','Verpasste Besprechung von \\1'),origin=CASE WHEN n.origin ? 'ring' THEN jsonb_set(n.origin,'{ring}',to_jsonb(to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'))) ELSE n.origin END FROM done d WHERE n.source_key='meeting:'||d.id AND d.starts IS NULL AND NOT n.read AND NOT n.resolved RETURNING n.id,n.user_id) INSERT INTO events(data_owner,kind,payload) SELECT ROW(m.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',d.chat_id) FROM chat_meetings d JOIN chat_members m ON m.chat_id=d.chat_id WHERE d.id=$1 AND d.ended IS NULL UNION ALL SELECT ROW(s.user_id,NULL)::lumen_data_owner,'notification.changed',jsonb_build_object('id',s.id) FROM (SELECT * FROM settled UNION ALL SELECT * FROM missed) s")
            .bind(meeting)
            .bind(empty)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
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

impl RequestTransaction {
    /// Notes that a meeting has come to its time, in this transaction, which holds its row from here on: it is told
    /// once, and after a rollback it is due again. Only the server writes the column. `None`: not due any more, or
    /// another holds it. Else its title, its set time and whether a Termin of `minutes` from then still lasts.
    pub(crate) async fn meeting_begins(
        &mut self,
        meeting: Uuid,
        minutes: i64,
    ) -> Result<Option<(String, String, bool)>, sqlx::Error> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let due = sqlx::query_as("UPDATE chat_meetings SET begun=clock_timestamp() WHERE id=(SELECT id FROM chat_meetings WHERE id=$1 AND ended IS NULL AND begun IS NULL AND starts<=clock_timestamp() FOR UPDATE SKIP LOCKED) RETURNING title,starts::text,starts>clock_timestamp()-make_interval(mins=>$2::int)")
            .bind(meeting)
            .bind(minutes)
            .fetch_optional(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(due)
    }

    /// Lock under the organizer's own rights before changing the protected start; the caller holds the meeting lock of
    /// the chat. A move takes every answer away, which only the server may: the start before it, and who had said they
    /// are not coming.
    pub(crate) async fn move_meeting(
        &mut self,
        meeting: Uuid,
        old_start: &str,
        start: &str,
    ) -> Result<Option<(String, Vec<Uuid>)>, sqlx::Error> {
        let previous: Option<String> = sqlx::query_scalar(
            "SELECT starts::text FROM chat_meetings
            WHERE id=$1 AND created_by=lumen_uid() AND ended IS NULL AND starts>clock_timestamp()
            AND $2::text::timestamptz>clock_timestamp() AND starts<>$2::text::timestamptz
            AND $3::text::timestamptz<>$2::text::timestamptz FOR UPDATE",
        )
        .bind(meeting)
        .bind(start)
        .bind(old_start)
        .fetch_optional(self.connection())
        .await?;
        let Some(previous) = previous else {
            return Ok(None);
        };
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("UPDATE chat_meetings SET starts=$2::text::timestamptz WHERE id=$1")
            .bind(meeting)
            .bind(start)
            .execute(self.connection())
            .await?;
        let declined = sqlx::query_scalar("WITH gone AS (DELETE FROM meeting_answers WHERE meeting_id=$1 RETURNING user_id,coming) SELECT user_id FROM gone WHERE NOT coming")
            .bind(meeting)
            .fetch_all(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(Some((previous, declined)))
    }
}
