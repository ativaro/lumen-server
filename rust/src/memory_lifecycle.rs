//! Forgetting erases retained proposal text and prevents automatic relearning.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    file_upload::Owner,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use uuid::Uuid;

pub(crate) fn fingerprint(text: &str) -> String {
    let folded = caseless::default_case_fold_str(text);
    let words = folded
        .split(|c| !crate::note_unicode::word(c))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    Sha256::digest(words.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

pub(crate) async fn forget(
    tx: &mut RequestTransaction,
    owner: &Owner,
    old: &Value,
) -> Result<(), ApiError> {
    let id: Uuid = old["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    for text in [
        old["title"].as_str(),
        old["body"].as_str(),
        old["memory_meta"]["evidence"].as_str(),
    ]
    .into_iter()
    .flatten()
    .filter(|s| !s.is_empty())
    {
        sqlx::query("INSERT INTO memory_forgotten(data_owner,digest) VALUES($1::text::lumen_data_owner,$2) ON CONFLICT DO NOTHING").bind(owner.sql()).bind(fingerprint(text)).execute(tx.connection()).await?;
    }
    sqlx::query("UPDATE proposals SET title='',body='',before='{}',memory_meta='{}',state=CASE WHEN state='pending' THEN 'revoked' ELSE state END WHERE document_id=$1").bind(id).execute(tx.connection()).await?;
    Ok(())
}
