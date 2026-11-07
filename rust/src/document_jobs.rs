//! Fixed private queue producer and one-portion worker; decoding remains offline and credential-free.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    document_source,
};
use serde::Deserialize;
use serde_json::json;
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(tag = "kind", deny_unknown_fields)]
enum Operation {
    #[serde(rename = "enqueue")]
    Enqueue {},
    #[serde(rename = "prepare")]
    Prepare {
        file_id: Uuid,
        #[serde(default)]
        offset: i32,
    },
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    operation: Operation,
}

async fn execute(input: Input) -> Result<serde_json::Value, ApiError> {
    if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent) {
        return Err(invalid());
    }
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let result = async {
        match input.operation {
            Operation::Enqueue {} => Ok(json!({"enqueued":db.document_enqueue().await?})),
            Operation::Prepare { file_id, offset } => {
                if offset < 0 {
                    return Err(invalid());
                }
                let Some(source) = db.document_input(file_id, offset).await? else {
                    return Ok(json!({"prepared":false}));
                };
                let reading = document_source::capability(&source.row);
                let result = document_source::extract(
                    &db,
                    source.location.clone(),
                    &source.row,
                    &reading,
                    offset as u64,
                    None,
                    source.resume.clone(),
                )
                .await;
                let published = match result {
                    Ok(value) => db.document_publish(&source, value).await?,
                    Err(error) => {
                        let (code, transient) = match error {
                            document_source::Error::Decoder(code) => (code, false),
                            document_source::Error::Access(error) => {
                                ("storage_unavailable", error.0.as_u16() == 503)
                            }
                        };
                        db.document_failure(&source, code, transient).await?;
                        false
                    }
                };
                Ok(json!({"prepared":published}))
            }
        }
    }
    .await;
    db.close().await;
    result
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "Document worker parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = if raw.len() > 8192 {
        Err(invalid())
    } else {
        match serde_json::from_slice::<Input>(&raw) {
            Ok(input) => execute(input).await,
            Err(_) => Err(invalid()),
        }
    };
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
