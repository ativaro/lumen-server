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
    pub(crate) async fn share_recipient(&mut self, email: &str) -> Result<Option<Value>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let person:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'email',email) FROM users WHERE lower(email)=$1 AND active").bind(email).fetch_optional(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(person.map(|v| v.0))
    }
}
