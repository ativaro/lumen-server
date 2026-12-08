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
        self.chat_event(chat, former, true).await
    }
    /// The same for what changes nothing the caller's own pages show.
    pub(crate) async fn chat_announce_others(&mut self, chat: Uuid) -> Result<(), ApiError> {
        self.chat_event(chat, None, false).await
    }
    async fn chat_event(
        &mut self,
        chat: Uuid,
        former: Option<Uuid>,
        caller: bool,
    ) -> Result<(), ApiError> {
        let payload = self.event_payload(serde_json::json!({"id": chat}));
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT ROW(who,NULL)::lumen_data_owner,'chat.changed',$2 FROM (SELECT user_id AS who FROM chat_members WHERE chat_id=$1 UNION SELECT $3::uuid WHERE $3::uuid IS NOT NULL) w WHERE $4 OR who IS DISTINCT FROM lumen_uid()")
            .bind(chat)
            .bind(Json(payload))
            .bind(former)
            .bind(caller)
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
