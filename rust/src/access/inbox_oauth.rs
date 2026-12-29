use super::{Database, Device, Error, RequestTransaction, Session};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    /// Only an unexpired random flow ticket can cross the anonymous OAuth return boundary.
    pub(crate) async fn inbox_oauth_return(
        &self,
        hash: &str,
        phase: &str,
        provider: Option<&str>,
    ) -> Result<Option<(RequestTransaction, Value)>, Error> {
        if hash.len() != 64
            || !hash.bytes().all(|b| b.is_ascii_hexdigit())
            || !matches!(phase, "pending" | "launched")
        {
            return Err(Error::Scope);
        }
        let mut tx = self.transaction().await?;
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM inbox_oauth_flows f JOIN users u ON u.id=f.user_id AND u.active WHERE state_hash=$1 AND state=$2 AND ($3::text IS NULL OR provider=$3) AND expires>clock_timestamp() FOR UPDATE OF f")
            .bind(hash).bind(phase).bind(provider).fetch_optional(&mut *tx).await?;
        let Some(row) = row else { return Ok(None) };
        let actor: Uuid = row.0["user_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or(Error::Scope)?;
        let name: String =
            sqlx::query_scalar("SELECT name FROM users WHERE id=$1 AND active FOR SHARE")
                .bind(actor)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(Error::Login)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        // Two fixed-provider requests take at most 30 seconds; retain the once-only code fence.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='40s'")
            .execute(&mut *tx)
            .await?;
        Ok(Some((
            RequestTransaction {
                session: Session {
                    id: actor,
                    name,
                    email: String::new(),
                    admin: false,
                    csrf: String::new(),
                    device: Device::Worker,
                    capabilities: vec![],
                },
                transaction: tx,
                automation_origin: vec![],
                tool_scope: None,
                closed: Default::default(),
                _held: Default::default(),
            },
            row.0,
        )))
    }
}
