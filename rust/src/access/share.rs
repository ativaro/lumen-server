//! Identity lookup is limited to an authorized share view or an owner's explicit recipient.
use super::RequestTransaction;
use crate::api::ApiError;
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl RequestTransaction {
    pub(crate) async fn share_people(
        &mut self,
        owner: Uuid,
        recipients: &[Uuid],
    ) -> Result<(Value, Vec<Value>), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let owner: Json<Value> = sqlx::query_scalar(
            "SELECT jsonb_build_object('id',id,'name',name) FROM users WHERE id=$1",
        )
        .bind(owner)
        .fetch_one(self.connection())
        .await?;
        let names:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'email',email) FROM users WHERE id=ANY($1)").bind(recipients).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok((owner.0, names.into_iter().map(|v| v.0).collect()))
    }
    /// Name and address of those of `people` whose account is active, for the people of a Bestand
    /// the caller may already see.
    pub(crate) async fn share_active(&mut self, people: &[Uuid]) -> Result<Vec<Value>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let names:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'email',email) FROM users WHERE id=ANY($1) AND active ORDER BY name,id").bind(people).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(names.into_iter().map(|v| v.0).collect())
    }
    /// The other accounts of this server, name and address: who is of the house for the person of a Bestand. Only to
    /// match the sender of a Wunsch; an address from here is never shown to anyone the Wunsch did not bring it to.
    pub(crate) async fn house(&mut self) -> Result<Vec<(String, String)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let people =
            sqlx::query_as("SELECT name,lower(email) FROM users WHERE active AND id<>lumen_uid()")
                .fetch_all(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(people)
    }
    /// Chat: every active account sees the others' names, and nothing else of them.
    pub(crate) async fn chat_directory(&mut self) -> Result<Vec<(Uuid, String)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let people =
            sqlx::query_as("SELECT id,name FROM users WHERE active ORDER BY lower(name),id")
                .fetch_all(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(people)
    }
    /// Chat: tells the members of a chat, and `former` who just stopped being one, that it changed. A member's
    /// own rights cannot write into another account's event stream; the event names the chat and nothing else.
    pub(crate) async fn chat_announce(
        &mut self,
        chat: Uuid,
        former: Option<Uuid>,
    ) -> Result<(), ApiError> {
        let payload = self.event_payload(serde_json::json!({"id": chat}));
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT ROW(who,NULL)::lumen_data_owner,'chat.changed',$2 FROM (SELECT user_id AS who FROM chat_members WHERE chat_id=$1 UNION SELECT $3::uuid WHERE $3::uuid IS NOT NULL) w")
            .bind(chat)
            .bind(Json(payload))
            .bind(former)
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
    /// Chat: message `seq`, which the caller just wrote, is news to those who asked for it (`watchers`). A message
    /// Lumen sends (`chat::deliver`) is not announced this way, so no Lumen wakes another through a chat.
    pub(crate) async fn chat_message(
        &mut self,
        chat: Uuid,
        seq: i64,
        text: &str,
    ) -> Result<(), ApiError> {
        let payload = self.event_payload(serde_json::json!({"id": chat, "seq": seq}));
        let writer = (Some(self.session.id), None);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        watchers(self.connection(), (chat, seq, text), writer, false, payload).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
    /// Chat: the caller's „angekommen“ or „gelesen“ mark moved from after `was` up to `now`. That changes a tick
    /// only for members who wrote one of those messages and, with `own` („gelesen“), the unread count on the
    /// caller's own pages. Nobody else shows any of it, so nobody else is told: telling all of a chat made one
    /// message read the chat again N × N times.
    pub(crate) async fn chat_marked(
        &mut self,
        chat: Uuid,
        (was, now): (i64, i64),
        own: bool,
    ) -> Result<(), ApiError> {
        let payload = self.event_payload(serde_json::json!({"id": chat}));
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT ROW(user_id,NULL)::lumen_data_owner,'chat.changed',$2 FROM chat_members WHERE chat_id=$1 AND CASE WHEN user_id=lumen_uid() THEN $5 ELSE user_id IN (SELECT sender_id FROM chat_messages WHERE chat_id=$1 AND seq>$3 AND seq<=$4 AND note IS NULL) END")
            .bind(chat)
            .bind(Json(payload))
            .bind(was)
            .bind(now)
            .bind(own)
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
    pub(crate) async fn share_recipient(&mut self, email: &str) -> Result<Option<Value>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let person:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'email',email) FROM users WHERE lower(email)=$1 AND active").bind(email).fetch_optional(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(person.map(|v| v.0))
    }
}

/// What was written or said in a chat is news to those who asked for it: a routine or a wake on `chat.message` that
/// watches this chat, whose person is in it and may read it (`since`), is active, is not the writer, and whose
/// narrowing (words of the writer's name in `senders`, words of the text in `words`) fits. A guest of a meeting chooses
/// their own name, so without a writer no named sender is met; a chat guest is none either (`lumen_guest_send`).
/// `words_only`: what is said in a meeting reaches only who waits for words. One event for each; a chat nobody watches
/// writes nothing and costs one probe of an index. A writer without a given name is looked up.
pub(crate) async fn watchers(
    connection: &mut sqlx::PgConnection,
    (chat, seq, text): (Uuid, i64, &str),
    (writer, name): (Option<Uuid>, Option<&str>),
    words_only: bool,
    payload: Value,
) -> Result<(), sqlx::Error> {
    sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT ROW(r.user_id,NULL)::lumen_data_owner,'chat.message',$2||jsonb_build_object('routine',r.id) FROM routines r JOIN chat_members m ON m.chat_id=r.chat_id AND m.user_id=r.user_id AND m.since<$3 JOIN users w ON w.id=r.user_id AND w.active WHERE r.chat_id=$1 AND r.trigger='chat.message' AND r.enabled AND r.ended IS NULL AND r.user_id IS DISTINCT FROM $5::uuid AND (cardinality(r.senders)=0 OR $5::uuid IS NOT NULL AND EXISTS(SELECT 1 FROM unnest(r.senders) piece WHERE strpos(lower(coalesce($6,(SELECT name FROM users WHERE id=$5))),lower(piece))>0)) AND (cardinality(r.words)=0 AND NOT $7 OR EXISTS(SELECT 1 FROM unnest(r.words) piece WHERE strpos(lower($4),lower(piece))>0))")
        .bind(chat)
        .bind(sqlx::types::Json(payload))
        .bind(seq)
        .bind(text)
        .bind(writer)
        .bind(name)
        .bind(words_only)
        .execute(connection)
        .await?;
    Ok(())
}
