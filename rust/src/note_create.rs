//! One writer for interactive and source-bound background notes.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    document_write::{Write, create_in},
    note_watch::Watch,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::Row;
use std::io::{Read, Write as IoWrite};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    task: Uuid,
    call: Uuid,
    generation: i32,
    parent: i64,
    guard: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    title: String,
    body: String,
    collection: Option<String>,
}

async fn execute(input: &[u8], capture: bool) -> Result<Value, ApiError> {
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
        .tool_call(proof.task, proof.call, proof.generation, !capture)
        .await?;
    if call.name != "lumen_notes_create" {
        return Err(invalid());
    }
    let args: Arguments = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.title.chars().count() > 200 || args.body.chars().count() > 16000 {
        return Err(invalid());
    }
    let watch = Watch::load(&mut call).await?;
    if capture {
        if proof.guard.is_some() {
            return Err(invalid());
        }
        let stamp = watch.ok_or_else(invalid)?.stamp(&mut call).await?;
        call.finish().await?;
        db.close().await;
        return Ok(json!(stamp));
    }
    let actor = call.request.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("note-receipts:{actor}"))
        .execute(call.request.connection())
        .await?;
    let (operation, collection) = if let Some(watch) = watch {
        watch.lock(&mut call).await?;
        let stamp = watch.stamp(&mut call).await?;
        if proof.guard.as_deref() != Some(&stamp) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Quellen oder Freigaben wurden während der Vorbereitung geändert. Bitte erneut prüfen.",
            ));
        }
        let collection = watch.preparation["note_collection"]
            .as_str()
            .ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Für dieses Thema ist keine Notizsammlung freigegeben.",
            ))?;
        if args.collection.as_deref().is_some_and(|v| v != collection) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Die gewählte Notizsammlung ist für dieses Thema nicht freigegeben.",
            ));
        }
        let revision=sqlx::query("SELECT payload->>'preparation_revision' AS revision FROM events WHERE data_owner=ROW($1,NULL)::lumen_data_owner AND kind='observation.rescheduled' AND payload->>'id'=$2 AND payload->>'revision'=$3 ORDER BY id DESC LIMIT 1")
            .bind(actor).bind(watch.routine.to_string()).bind(watch.revision.to_string()).fetch_optional(call.request.connection()).await?
            .map(|r|r.try_get::<String,_>("revision")).transpose()?.unwrap_or_else(||watch.revision.to_string());
        let fingerprint =
            crate::file_upload::python_digest(&crate::file_upload::python_json(&watch.snapshot));
        (
            Uuid::new_v5(
                &watch.routine,
                format!("{revision}:lumen_notes_create:None:{fingerprint}").as_bytes(),
            ),
            collection.to_owned(),
        )
    } else {
        if proof.guard.is_some() {
            return Err(invalid());
        }
        (proof.call, args.collection.unwrap_or_default())
    };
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
    call.finish().await?;
    db.close().await;
    Ok(result)
}

pub async fn run(capture: bool) -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut input = vec![];
    std::io::stdin().take(8193).read_to_end(&mut input)?;
    let result = if input.len() > 8192 {
        Err(invalid())
    } else {
        tokio::time::timeout(std::time::Duration::from_secs(18), execute(&input, capture))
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
