//! Paired MCP bearer authority: the device token identifies the caller, never a tool argument.
use super::{Database, Device, Error, PairedCredential, RequestTransaction};
use serde_json::Value;
use sha2::{Digest, Sha256};
use sqlx::types::Json;
use uuid::Uuid;

pub(crate) const PROGRAM_PREFIX: &str = "lmp1.";

#[derive(Clone, Copy)]
pub(crate) struct McpIdentity {
    pub(crate) user: Uuid,
    pub(crate) device: Uuid,
    proof: sha2::digest::Output<Sha256>,
    pub(crate) program: bool,
}

impl McpIdentity {
    pub(crate) async fn require(self, db: &Database, capability: &str) -> Result<(), Error> {
        self.begin(db, Some(capability)).await?.commit().await
    }

    /// Only the MCP authenticator creates this proof. A new transaction also checks revocation.
    pub(crate) async fn begin(
        self,
        db: &Database,
        capability: Option<&str>,
    ) -> Result<RequestTransaction, Error> {
        let hash = super::digest_text(&self.proof);
        let credential = if self.program {
            PairedCredential::McpProgram
        } else {
            PairedCredential::McpDevice
        };
        let tx = db.begin_paired_hash(&hash, capability, credential).await?;
        if tx.session.id != self.user
            || !matches!(tx.session.device, Device::Paired(id) if id == self.device)
        {
            return Err(Error::RevokedDeviceToken);
        }
        Ok(tx)
    }
}

impl Database {
    /// Same lookup, row locks and `last_seen` update as the bridge bearer check.
    pub(crate) async fn paired_mcp_caller(
        &self,
        token: &str,
    ) -> Result<(McpIdentity, Value), Error> {
        if token.is_empty() || token.chars().count() > 200 {
            return Err(Error::InvalidDeviceToken);
        }
        let program = token.starts_with(PROGRAM_PREFIX);
        let proof = Sha256::digest(token.as_bytes());
        let hash = super::digest_text(&proof);
        let mut tx = self.transaction().await?;
        let user: Option<(Uuid, String)> = sqlx::query_as("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND ((NOT $2 AND d.token_hash=$1) OR ($2 AND d.kind='desktop' AND d.program_hash=$1))) FOR SHARE OF u")
            .bind(&hash).bind(program).fetch_optional(&mut *tx).await?;
        let (id, name) = user.ok_or(Error::RevokedDeviceToken)?;
        let device: Option<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',$1::uuid,'name',$2::text,'device_id',id,'notification_cursor',notification_cursor,'capabilities',capabilities,'protocol',protocol,'permissions_revision',permissions_revision) FROM devices d WHERE user_id=$1 AND NOT revoked AND ((NOT $4 AND token_hash=$3) OR ($4 AND kind='desktop' AND program_hash=$3)) AND (kind='desktop' OR (kind='mobile' AND EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.user_id=d.user_id AND s.mobile_id IS NOT NULL AND s.expires>clock_timestamp()))) FOR UPDATE OF d")
            .bind(id).bind(&name).bind(&hash).bind(program).fetch_optional(&mut *tx).await?;
        let device = device.ok_or(Error::RevokedDeviceToken)?.0;
        sqlx::query("UPDATE devices SET last_seen=now() WHERE id=($1::jsonb->>'device_id')::uuid")
            .bind(Json(&device))
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        let device_id = device["device_id"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .ok_or(Error::InvalidDeviceToken)?;
        Ok((
            McpIdentity {
                user: id,
                device: device_id,
                proof,
                program,
            },
            device,
        ))
    }
}
