//! Fixed internal worker operations; never registered on the HTTP router.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Invocation {
    task: Uuid,
    call: Uuid,
    generation: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Folder {
    name: String,
    #[serde(default)]
    parent_id: Option<Uuid>,
}

fn empty(value: &Value) -> Result<(), ApiError> {
    if value.as_object().is_some_and(|o| o.is_empty()) {
        Ok(())
    } else {
        Err(invalid())
    }
}

async fn execute(input: &[u8]) -> Result<Value, ApiError> {
    if input.len() > 1024 {
        return Err(invalid());
    }
    let invocation: Invocation = serde_json::from_slice(input).map_err(|_| invalid())?;
    let database = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let mut call = database
        .tool_call(invocation.task, invocation.call, invocation.generation)
        .await?;
    let result = match call.name.as_str() {
        "lumen_files_search" | "lumen_drive_search" => {
            let args: Search =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.query.chars().count() > 200 || !(0..=5000).contains(&args.offset) {
                return Err(invalid());
            }
            let owners = call.file_owners().await?;
            crate::drive::search_files(&mut call.request, &args.query, args.offset, owners).await?
        }
        "lumen_drive_folders" => {
            empty(&call.arguments)?;
            let owners = call.file_owners().await?;
            crate::drive_listing::folder_rows(&mut call.request, owners).await?
        }
        "lumen_storage_usage" => {
            empty(&call.arguments)?;
            crate::drive_listing::usage(&mut call.request).await?
        }
        "lumen_drive_create_folder" => {
            let args: Folder =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            crate::drive_edit::edit_folder(
                &mut call.request,
                None,
                &json!({"id":invocation.call,"name":args.name,"parent_id":args.parent_id}),
                false,
            )
            .await?
        }
        _ => return Err(invalid()),
    };
    call.finish().await?;
    database.close().await;
    Ok(result)
}

pub async fn run() -> std::io::Result<()> {
    let mut input = Vec::new();
    std::io::stdin().take(1025).read_to_end(&mut input)?;
    let reply =
        match tokio::time::timeout(std::time::Duration::from_secs(15), execute(&input)).await {
            Ok(Ok(result)) => json!({"result":result}),
            Ok(Err(error)) => json!({"status":error.0.as_u16(),"detail":error.1}),
            Err(_) => json!({"status":503,"detail":"Die Dateisuche hat zu lange gedauert."}),
        };
    let output = serde_json::to_vec(&reply)?;
    if output.len() > 1024 * 1024 {
        return Err(std::io::Error::other("Tool response limit exceeded"));
    }
    std::io::stdout().write_all(&output)
}
