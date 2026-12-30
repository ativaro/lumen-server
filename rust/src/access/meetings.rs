//! What happens to a meeting without a signed-in account: a guest asks where a link leads, and a meeting is over.
//! Each reads or ends exactly the meeting it names; neither hands out a transaction.
use super::{Database, Error, RequestTransaction};
use crate::{api::ApiError, calendar_recurrence};
use jiff::{SignedDuration, Timestamp, tz::TimeZone};
use serde_json::Value;
use sqlx::{PgConnection, types::Json as SqlJson};
use uuid::Uuid;

/// The note that something is missing, of one speaker at one time, taken away.
const UNGAP: &str = "DELETE FROM meeting_lines WHERE meeting_id=$1 AND speaker=$2 AND said=$3::text::timestamptz AND words='[Hier fehlt etwas]'";

/// All a guest learns about a meeting before joining.
pub(crate) struct Invitation {
    pub(crate) meeting: Uuid,
    pub(crate) link: i32,
    pub(crate) title: String,
    pub(crate) by: String,
    pub(crate) starts: Option<String>,
    pub(crate) script: bool,
}

/// Makes the next time of the repeating meeting `meeting` belongs to, as that one begins or is ended: one row, the first
/// of its rule after it that has not passed, with the same chat, title, guest link and rule. After a server that was off
/// that is one time, not all that were missed. Only while somebody can still call it off (who set it, as a member with an
/// active account, or one who manages the group); else the series ends here, and its key is answered.
async fn follows(conn: &mut PgConnection, meeting: Uuid) -> Result<Option<Uuid>, ApiError> {
    type Row = (Uuid, Uuid, Uuid, SqlJson<Value>, String);
    let row: Option<Row> = sqlx::query_as("SELECT series,chat_id,created_by,rule,to_jsonb(starts)#>>'{}' FROM chat_meetings WHERE id=$1 AND rule IS NOT NULL")
        .bind(meeting)
        .fetch_optional(&mut *conn)
        .await?;
    let Some((series, chat, by, rule, starts)) = row else {
        return Ok(None);
    };
    let held: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_members m JOIN users u ON u.id=m.user_id AND u.active JOIN chats c ON c.id=m.chat_id WHERE m.chat_id=$1 AND (m.user_id=$2 OR c.kind='group' AND m.admin))")
        .bind(chat)
        .bind(by)
        .fetch_one(&mut *conn)
        .await?;
    if !held {
        return Ok(Some(series));
    }
    let starts: Timestamp = starts.parse().map_err(|_| crate::api::invalid())?;
    let after = starts
        .checked_add(SignedDuration::from_micros(1))
        .map_err(|_| crate::api::invalid())?;
    let Some(time) = calendar_recurrence::next(&rule.0, after.max(Timestamp::now()))? else {
        return Ok(None);
    };
    schedule(
        conn,
        meeting,
        &rule.0,
        time["start"].as_str().ok_or_else(crate::api::invalid)?,
    )
    .await?;
    Ok(None)
}

/// An earlier time can temporarily displace the one people already answered.
/// Reuse that meeting, with its own membership-bound answers, when its time
/// comes to the front again. The series still has exactly one open invitation.
async fn schedule(
    conn: &mut PgConnection,
    previous: Uuid,
    rule: &Value,
    at: &str,
) -> Result<Uuid, sqlx::Error> {
    let found:Option<Uuid> = sqlx::query_scalar(
        "UPDATE chat_meetings m SET rule=$2,ended=NULL,link=p.link FROM chat_meetings p
         WHERE p.id=$1 AND m.series=p.series AND m.starts=$3::text::timestamptz
           AND m.ended IS NOT NULL AND m.begun IS NULL AND m.rule->>'_waiting'='true' RETURNING m.id")
        .bind(previous).bind(SqlJson(rule)).bind(at).fetch_optional(&mut *conn).await?;
    if let Some(id) = found {
        return Ok(id);
    }
    sqlx::query_scalar("INSERT INTO chat_meetings(id,chat_id,created_by,title,starts,link,series,rule)
         SELECT $2,chat_id,created_by,title,$3::text::timestamptz,link,series,$4 FROM chat_meetings WHERE id=$1
         ON CONFLICT DO NOTHING RETURNING id")
        .bind(previous).bind(Uuid::new_v4()).bind(at).bind(SqlJson(rule))
        .fetch_optional(conn).await.map(|id|id.unwrap_or(previous))
}

/// A time of a series begins: what told of the times before it is done with, also the word that one of them up to that
/// day would not be (`meeting:{series}:{day}`) or that one was moved to a time that has come by now
/// (`meeting:{series}:moved:{day}`). The word about a later day stays.
async fn outdated(conn: &mut PgConnection, meeting: Uuid) -> Result<(), ApiError> {
    let row: Option<(Uuid, String, Option<String>)> = sqlx::query_as("SELECT series,to_jsonb(starts)#>>'{}',rule->>'timezone' FROM chat_meetings WHERE id=$1 AND series IS NOT NULL")
        .bind(meeting)
        .fetch_optional(&mut *conn)
        .await?;
    let Some((series, starts, zone)) = row else {
        return Ok(());
    };
    let starts: Timestamp = starts.parse().map_err(|_| crate::api::invalid())?;
    let zone = TimeZone::get(zone.as_deref().unwrap_or("UTC")).unwrap_or(TimeZone::UTC);
    let day = starts.to_zoned_datetime(zone).date().to_string();
    sqlx::query("WITH old AS (UPDATE notifications n SET read=true,resolved=true,push_pending=false WHERE NOT (n.read AND n.resolved) AND (n.source_key IN (SELECT 'meeting:'||m.id FROM chat_meetings m WHERE m.series=$1 AND m.id<>$2) OR n.source_key>'meeting:'||$1::text||':' AND n.source_key<='meeting:'||$1::text||':'||$3 OR n.source_key LIKE 'meeting:'||$1::text||':moved:%' AND (n.origin->>'moved')::timestamptz<=$4::text::timestamptz) RETURNING n.id,n.user_id) INSERT INTO events(data_owner,kind,payload) SELECT ROW(user_id,NULL)::lumen_data_owner,'notification.changed',jsonb_build_object('id',id) FROM old")
        .bind(series)
        .bind(meeting)
        .bind(day)
        .bind(starts.to_string())
        .execute(&mut *conn)
        .await?;
    Ok(())
}

/// Ends a meeting, settles everyone's Mitteilung about it, leaves a note in the chat and tells the open pages. Where
/// a transcript ran, who waits for that (`meeting.ended`: a routine or a wake of a member) gets the number of the
/// note; it starts them after the minute for what was still on the way, and only if something was said. A meeting set
/// for a time and called off before it leaves no note. `empty` is LiveKit's report that nobody is in its room any
/// more. It ends a meeting that began at once, and one set for a time only once that time has come and something was
/// written down: else it stays when the first to arrive steps out again. The open pages hear of that too, since
/// whether it is still on may depend on who is in it (their branch reads the meeting as it was before `done`). A
/// call nobody answered for (not joined, no „Später“, not read) is not settled: the Mitteilung stays as a missed one,
/// and its ringing is over. The note of a call the other never took says who that was (`about`). A time of a series
/// that ends before the clock has called it makes the next one here.
async fn ends(conn: &mut PgConnection, meeting: Uuid, empty: bool) -> Result<(), ApiError> {
    // A telling that the meeting has begun holds the row (`meeting_begins`). Waited for in a statement of its own, so
    // that the one below starts after it and settles the Mitteilungen it made.
    // The lock of the meeting's chat (`chat_meetings::lock`) first: who calls times of a series off holds it.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-meeting:'||chat_id,0)) FROM chat_meetings WHERE id=$1")
        .bind(meeting)
        .execute(&mut *conn)
        .await?;
    let uncalled: Option<bool> = sqlx::query_scalar(
        "SELECT begun IS NULL AND ended IS NULL FROM chat_meetings WHERE id=$1 FOR UPDATE",
    )
    .bind(meeting)
    .fetch_optional(&mut *conn)
    .await?;
    sqlx::query("WITH done AS (UPDATE chat_meetings SET ended=clock_timestamp() WHERE id=$1 AND ended IS NULL AND NOT ($2 AND starts IS NOT NULL AND NOT (starts<=clock_timestamp() AND EXISTS(SELECT 1 FROM meeting_lines l WHERE l.meeting_id=chat_meetings.id))) RETURNING id,chat_id,created_by,starts,script_switched), noted AS (INSERT INTO chat_messages(chat_id,sender_id,note,body,about) SELECT chat_id,created_by,'meeting',CASE WHEN script_switched IS NULL THEN '' ELSE id::text END,CASE WHEN starts IS NULL THEN (SELECT o.user_id FROM chats c JOIN chat_members o ON o.chat_id=c.id WHERE c.id=done.chat_id AND c.kind<>'group' AND o.user_id<>done.created_by AND NOT EXISTS(SELECT 1 FROM meeting_answers a WHERE a.meeting_id=done.id AND a.user_id=o.user_id AND a.coming)) END FROM done WHERE starts IS NULL OR starts<=clock_timestamp() RETURNING chat_id,seq), woken AS (INSERT INTO events(data_owner,kind,payload) SELECT ROW(r.user_id,NULL)::lumen_data_owner,'meeting.ended',jsonb_build_object('id',n.chat_id,'seq',n.seq,'routine',r.id,'meeting',d.id) FROM noted n JOIN done d ON d.chat_id=n.chat_id AND d.script_switched IS NOT NULL JOIN routines r ON r.chat_id=n.chat_id AND r.trigger='meeting.ended' AND r.enabled AND r.ended IS NULL JOIN chat_members c ON c.chat_id=r.chat_id AND c.user_id=r.user_id AND c.since<n.seq JOIN users u ON u.id=r.user_id AND u.active), settled AS (UPDATE notifications n SET read=true,resolved=true,push_pending=false FROM done d WHERE n.source_key='meeting:'||d.id AND NOT (n.read AND n.resolved) AND (d.starts IS NOT NULL OR n.read OR n.resolved) RETURNING n.id,n.user_id), missed AS (UPDATE notifications n SET push_pending=false,title=regexp_replace(regexp_replace(n.title,'“ gestartet$','“ verpasst'),'^(.*) ruft an$','Verpasster Anruf von \\1'),origin=CASE WHEN n.origin ? 'ring' THEN jsonb_set(n.origin,'{ring}',to_jsonb(to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'))) ELSE n.origin END FROM done d WHERE n.source_key='meeting:'||d.id AND d.starts IS NULL AND NOT n.read AND NOT n.resolved RETURNING n.id,n.user_id) INSERT INTO events(data_owner,kind,payload) SELECT ROW(m.user_id,NULL)::lumen_data_owner,'chat.changed',jsonb_build_object('id',d.chat_id) FROM chat_meetings d JOIN chat_members m ON m.chat_id=d.chat_id WHERE d.id=$1 AND d.ended IS NULL UNION ALL SELECT ROW(s.user_id,NULL)::lumen_data_owner,'notification.changed',jsonb_build_object('id',s.id) FROM (SELECT * FROM settled UNION ALL SELECT * FROM missed) s")
        .bind(meeting)
        .bind(empty)
        .execute(&mut *conn)
        .await?;
    let ended: Option<bool> =
        sqlx::query_scalar("SELECT ended IS NOT NULL FROM chat_meetings WHERE id=$1")
            .bind(meeting)
            .fetch_optional(&mut *conn)
            .await?;
    if uncalled == Some(true) && ended == Some(true) {
        // a series that nobody can call off any more ends here without clearing the calendars, which the
        // clock's step does; it takes a room emptied in the seconds before that step.
        follows(conn, meeting).await?;
    }
    Ok(())
}

impl Database {
    /// The meetings whose set time has come and of which nobody was told yet: each with its chat and a member of it with
    /// an active account, as whom the telling is done.
    pub(crate) async fn meetings_due(&self) -> Result<Vec<(Uuid, Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT m.id,m.chat_id,p.user_id FROM chat_meetings m CROSS JOIN LATERAL (SELECT c.user_id FROM chat_members c JOIN users u ON u.id=c.user_id AND u.active WHERE c.chat_id=m.chat_id LIMIT 1) p WHERE m.ended IS NULL AND m.begun IS NULL AND m.starts<=clock_timestamp() ORDER BY m.starts LIMIT 20")
            .fetch_all(&self.pool)
            .await?)
    }

    /// The open meetings a guest link leads to, the earliest first: `key` is a meeting, or the series whose link holds for
    /// every time of it (`chat_meetings::counting` says which one counts).
    pub(crate) async fn meeting_invitations(&self, key: Uuid) -> Result<Vec<Invitation>, Error> {
        let rows: Vec<(Uuid, i32, String, String, Option<String>, bool)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,m.link,m.title,u.name,to_jsonb(m.starts)#>>'{{}}',m.script FROM chat_meetings m JOIN users u ON u.id=m.created_by AND u.active WHERE coalesce(m.series,m.id)=$1 AND {} ORDER BY coalesce(m.starts,m.created),m.id", crate::chat_meetings::OPEN)))
            .bind(key)
            .fetch_all(&self.pool)
            .await?;
        Ok(rows
            .into_iter()
            .map(|(meeting, link, title, by, starts, script)| Invitation {
                meeting,
                link,
                title,
                by,
                starts,
                script,
            })
            .collect())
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

    /// Ends a meeting as LiveKit reports it, in a transaction of its own (`ends`).
    pub(crate) async fn meeting_end(&self, meeting: Uuid, empty: bool) -> Result<(), ApiError> {
        let mut tx = self.pool.begin().await?;
        ends(&mut tx, meeting, empty).await?;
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
    /// Ends a meeting for everyone inside the request that ends it, so that the end and what the request writes beside it
    /// (the Termine) hold or fail together. Only the server writes the column.
    pub(crate) async fn end_meeting(&mut self, meeting: Uuid) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        ends(self.connection(), meeting, false).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    /// What still counts of a series: `rule` with the times called off, or none, after which no further time is made.
    /// Only the server writes the column.
    pub(crate) async fn series_rule(
        &mut self,
        series: Uuid,
        rule: Option<&Value>,
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("UPDATE chat_meetings SET rule=$2 WHERE series=$1 AND ended IS NULL")
            .bind(series)
            .bind(rule.map(SqlJson))
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    /// Notes that a meeting has come to its time, in this transaction, which holds its row from here on: it is told
    /// once, and after a rollback it is due again. Only the server writes the column. `None`: not due any more, or
    /// another holds it. Else its title, its set time and whether a Termin of `minutes` from then still lasts, and of a
    /// series that ends here because nobody can call it off, its key. The next time of a series is made with it.
    pub(crate) async fn meeting_begins(
        &mut self,
        meeting: Uuid,
        minutes: i64,
    ) -> Result<Option<(String, String, bool, Option<Uuid>)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let due: Option<(String, String, bool)> = sqlx::query_as("UPDATE chat_meetings SET begun=clock_timestamp() WHERE id=(SELECT id FROM chat_meetings WHERE id=$1 AND ended IS NULL AND begun IS NULL AND starts<=clock_timestamp() FOR UPDATE SKIP LOCKED) RETURNING title,starts::text,starts>clock_timestamp()-make_interval(mins=>$2::int)")
            .bind(meeting)
            .bind(minutes)
            .fetch_optional(self.connection())
            .await?;
        let mut unheld = None;
        if due.is_some() {
            outdated(self.connection(), meeting).await?;
            unheld = follows(self.connection(), meeting).await?;
        }
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(due.map(|(title, starts, lasts)| (title, starts, lasts, unheld)))
    }

    /// Keep the answers on a displaced invitation. Only a time that actually
    /// moves loses its answers, even if it was waiting behind another one.
    pub(crate) async fn reschedule(
        &mut self,
        meeting: Uuid,
        rule: &Value,
        next: Timestamp,
        current: Timestamp,
        moved: Timestamp,
    ) -> Result<Uuid, sqlx::Error> {
        let displaced = current != next && current != moved;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let at = next.to_string();
        sqlx::query(
            "UPDATE chat_meetings m SET rule=NULL FROM chat_meetings p
            WHERE p.id=$1 AND p.series=m.series AND m.rule->>'_waiting'='true'
            AND m.starts=$2::text::timestamptz",
        )
        .bind(meeting)
        .bind(moved.to_string())
        .execute(self.connection())
        .await?;
        let returning: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM chat_meetings m JOIN chat_meetings p ON p.series=m.series
             WHERE p.id=$1 AND m.rule->>'_waiting'='true' AND m.starts=$2::text::timestamptz)",
        )
        .bind(meeting)
        .bind(&at)
        .fetch_one(self.connection())
        .await?;
        if current == moved {
            sqlx::query("DELETE FROM meeting_answers WHERE meeting_id=$1")
                .bind(meeting)
                .execute(self.connection())
                .await?;
        }
        let id = if displaced || returning {
            sqlx::query(
                "UPDATE chat_meetings SET ended=clock_timestamp(),
                rule=CASE WHEN $2 THEN rule||jsonb_build_object('_waiting',true) END
                WHERE id=$1 AND begun IS NULL AND created_by=lumen_uid()",
            )
            .bind(meeting)
            .bind(displaced)
            .execute(self.connection())
            .await?;
            schedule(self.connection(), meeting, rule, &at).await?
        } else {
            sqlx::query("UPDATE chat_meetings SET rule=$2,starts=$3::text::timestamptz WHERE id=$1 AND begun IS NULL AND created_by=lumen_uid()")
                .bind(meeting).bind(SqlJson(rule)).bind(at).execute(self.connection()).await?;
            meeting
        };
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(id)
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
            WHERE id=$1 AND series IS NULL AND created_by=lumen_uid() AND ended IS NULL AND starts>clock_timestamp()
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
