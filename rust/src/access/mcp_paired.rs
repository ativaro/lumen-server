//! Paired MCP bearer authority: the device token identifies the caller, never a tool argument.
use super::{Database, Error, digest};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    /// Same lookup, row locks and `last_seen` update as the bridge bearer check.
    pub(crate) async fn paired_mcp_caller(&self, token: &str) -> Result<Value, Error> {
        if token.is_empty() || token.chars().count() > 200 {
            return Err(Error::InvalidDeviceToken);
        }
        let hash = digest(token);
        let mut tx = self.transaction().await?;
        let user: Option<(Uuid, String)> = sqlx::query_as("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND d.token_hash=$1) FOR SHARE OF u")
            .bind(&hash).fetch_optional(&mut *tx).await?;
        let (id, name) = user.ok_or(Error::RevokedDeviceToken)?;
        let device: Option<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',$1::uuid,'name',$2::text,'device_id',id,'notification_cursor',notification_cursor,'capabilities',capabilities,'protocol',protocol,'permissions_revision',permissions_revision) FROM devices d WHERE user_id=$1 AND NOT revoked AND token_hash=$3 AND (kind='desktop' OR (kind='mobile' AND EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.user_id=d.user_id AND s.mobile_id IS NOT NULL AND s.expires>clock_timestamp()))) FOR UPDATE OF d")
            .bind(id).bind(&name).bind(&hash).fetch_optional(&mut *tx).await?;
        let device = device.ok_or(Error::RevokedDeviceToken)?.0;
        sqlx::query("UPDATE devices SET last_seen=now() WHERE id=($1::jsonb->>'device_id')::uuid")
            .bind(Json(&device))
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(device)
    }

    /// Rechecked at every tool call; a long-lived client does not retain revoked rights.
    pub(crate) async fn paired_mcp_require(
        &self,
        user: Uuid,
        device: Uuid,
        capability: &str,
    ) -> Result<(), Error> {
        let mut tx = self.transaction().await?;
        let valid: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND NOT d.revoked AND u.active AND $3=ANY(d.capabilities) AND (d.kind='desktop' OR (d.kind='mobile' AND EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.user_id=d.user_id AND s.mobile_id IS NOT NULL AND s.expires>clock_timestamp()))))")
            .bind(device).bind(user).bind(capability).fetch_one(&mut *tx).await?;
        tx.commit().await?;
        if valid {
            Ok(())
        } else {
            Err(Error::DeviceCapability)
        }
    }
}
