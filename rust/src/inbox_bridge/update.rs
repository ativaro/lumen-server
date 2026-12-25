//! Local maintenance probe only. The operator cannot provide an identity,
//! endpoint or credential. Return only a fingerprint of the covered bindings.
use super::*;
use sha2::{Digest, Sha256};

async fn inspect(db: &Database) -> Result<String, ApiError> {
    let mut tx = db.worker_transaction().await.map_err(|_| UNAVAILABLE)?;
    let accounts: Vec<(Uuid, Uuid)> = sqlx::query_as(
        "SELECT a.user_id,a.id FROM mail_accounts a JOIN users u ON u.id=a.user_id
         WHERE NOT a.revoked AND u.active AND a.preferences ? 'bridge' ORDER BY a.id",
    )
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    if accounts.is_empty() {
        return Err(UNAVAILABLE);
    }
    let mut signature = Sha256::new();
    let mut linked = BTreeSet::new();
    for (owner, id) in accounts {
        let mut tx = db.worker_actor(owner).await.map_err(|_| UNAVAILABLE)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        let (row, mail) = crate::mail_folders::account(&mut tx, id, false).await?;
        let p = binding(&row)?;
        if !linked.insert(p.id) {
            return Err(UNAVAILABLE);
        }
        let enabled = &row["preferences"]["bridge"];
        let senders: Vec<String> =
            serde_json::from_value(enabled["senders"].clone()).map_err(|_| UNAVAILABLE)?;
        p.selection(&senders, enabled["default"].as_str().ok_or(UNAVAILABLE)?)?;
        let pair = calendar_accounts::owned(&mut tx, id).await?;
        let dav = calendar_config(&p, &pair)?;
        let ends = targets(&mut tx, &p).await?;
        tx.commit().await?;
        probe(
            &p,
            &ends,
            Some(mail["password"].as_str().ok_or(UNAVAILABLE)?),
            Some(dav["password"].as_str().ok_or(UNAVAILABLE)?),
        )
        .await?;
        for key in [id, owner, p.id, p.imap_target, p.smtp_target, p.dav_target] {
            signature.update(key.as_bytes());
        }
        signature.update(serde_json::to_vec(enabled).map_err(|_| UNAVAILABLE)?);
    }
    Ok(signature
        .finalize()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect())
}

pub(crate) async fn check() -> Result<String, Box<dyn std::error::Error>> {
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL")?,
        &std::env::var("LUMEN_ORIGIN")?,
    )
    .await
    .map_err(|_| "Bridge database unavailable")?;
    let result = tokio::time::timeout(std::time::Duration::from_secs(180), inspect(&db)).await;
    db.close().await;
    Ok(result
        .map_err(|_| "Bridge probe timed out")?
        .map_err(|_| "Bridge compatibility check failed")?)
}
