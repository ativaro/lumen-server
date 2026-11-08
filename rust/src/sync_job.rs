//! Shared bounded local entry for mail and calendar synchronization.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use serde::Deserialize;
use serde_json::json;
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    operation: String,
    account: Option<Uuid>,
}
pub async fn run(calendar: bool) -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 8192 {
            return Err(invalid());
        }
        let input: Input = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent) {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let result = match input.operation.as_str() {
            "enqueue" if input.account.is_none() => {
                if calendar {
                    crate::calendar_sync::enqueue(&db).await
                } else {
                    db.inbox_sync_enqueue().await.map_err(ApiError::from)
                }
            }
            "process" => {
                if calendar {
                    crate::calendar_sync::process(&db, input.account).await
                } else {
                    crate::inbox_sync_job::process(&db, input.account).await
                }
            }
            _ => Err(invalid()),
        };
        db.close().await;
        result
    }
    .await;
    let value = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
