//! One writer for interactive and source-bound background notes.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    document_write::{Write, create_in},
    note_watch::Watch,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write as IoWrite};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    task: Uuid,
    call: Uuid,
    generation: i32,
    parent: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    title: String,
    body: String,
    collection: Option<String>,
}

pub(crate) async fn create(
    call: &mut ToolCall,
    operation: Uuid,
    collection: Option<&str>,
) -> Result<Value, ApiError> {
    let args: Arguments = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.title.chars().count() > 200 || args.body.chars().count() > 16000 {
        return Err(invalid());
    }
    if let Some(collection) = collection
        && args
            .collection
            .as_deref()
            .is_some_and(|selected| selected != collection)
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die gewählte Notizsammlung ist für dieses Thema nicht freigegeben.",
        ));
    }
    let collection = collection
        .map(str::to_owned)
        .unwrap_or_else(|| args.collection.unwrap_or_default());
    crate::infrastructure_guides::note_scope(call, Some(&collection), None).await?;
    let body = Write::parse(
        json!({"operation_id":operation,"kind":"note","title":args.title,"body":args.body,"collection":collection,"ai_allowed":true}),
        true,
    )?;
    let (row, created) = create_in(&mut call.request, body).await?;
    if row["deleted"] != false || row["title"] != args.title || row["body"] != args.body {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die gespeicherte Notiz stimmt nicht mehr mit der Vorbereitung überein.",
        ));
    }
    let result = json!({"id":row["id"],"title":row["title"],"body":row["body"],"revision":row["revision"],"created":created,"url":format!("/?app=note&document={}",row["id"].as_str().ok_or_else(invalid)?)});
    Ok(result)
}

async fn execute(input: &[u8]) -> Result<Value, ApiError> {
    let proof: Proof = serde_json::from_slice(input).map_err(|_| invalid())?;
    if rustix::process::getppid().map(|p| i64::from(p.as_raw_nonzero().get())) != Some(proof.parent)
    {
        return Err(invalid());
    }
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let mut call = db
        .tool_call(proof.task, proof.call, proof.generation, true)
        .await?;
    if call.name != "lumen_notes_create" {
        return Err(invalid());
    }
    if Watch::load(&mut call).await?.is_some() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Beobachtungs-Vorbereitungen benötigen den laufenden Beobachtungsdienst.",
        ));
    }
    let result = create(&mut call, proof.call, None).await?;
    call.finish().await?;
    db.close().await;
    Ok(result)
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut input = vec![];
    std::io::stdin().take(8193).read_to_end(&mut input)?;
    let result = if input.len() > 8192 {
        Err(invalid())
    } else {
        tokio::time::timeout(std::time::Duration::from_secs(18), execute(&input))
            .await
            .unwrap_or(Err(ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Die Notizvorbereitung hat zu lange gedauert.",
            )))
    };
    let reply = match result {
        Ok(result) => json!({"result":result}),
        Err(e) => json!({"status":e.0.as_u16(),"detail":e.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
