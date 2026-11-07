//! Task-receipt-bound portions, confirmed copies and visual-page source checks.
use crate::{
    access::{Database, Device, ToolCall},
    api::{ApiError, invalid},
    document_source::{self, Error},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    id: Uuid,
    #[serde(default)]
    offset: u64,
    revision: Option<i64>,
    page: Option<u32>,
    question: Option<String>,
}

async fn source(
    call: &mut ToolCall,
    args: &Arguments,
    reference: &Option<Value>,
    origin: &str,
) -> Result<Value, ApiError> {
    if matches!(call.request.session.device, Device::Mobile(_)) {
        crate::file_read::authorize(&mut call.request, args.id, false).await?;
    }
    if reference.is_none() {
        call.document_area("drive").await?;
    }
    let (row, _) = call.file(args.id, origin).await?;
    if row["trashed"] != false
        || reference.is_none() && (row["current"] != true || row["purpose"] != "user")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine verwendete Quelle ist nicht mehr freigegeben.",
        ));
    }
    let version = reference
        .as_ref()
        .map(|r| r["revision"].clone())
        .unwrap_or_else(|| row["version"].clone());
    if row["version"] != version || args.revision.is_some_and(|v| version != v) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dateiversion stimmt nicht überein.",
        ));
    }
    if reference.is_none() && args.offset > 0 && args.revision.is_none() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Zum Weiterlesen bitte die revision des ersten Abschnitts mitgeben.",
        ));
    }
    Ok(row)
}

async fn execute(input: &[u8]) -> Result<Value, Error> {
    let mut invocation: Value = serde_json::from_slice(input).map_err(|_| invalid())?;
    let object = invocation.as_object_mut().ok_or_else(invalid)?;
    let parent = object
        .remove("parent")
        .and_then(|v| v.as_i64())
        .ok_or_else(invalid)?;
    if rustix::process::getppid().map(|p| i64::from(p.as_raw_nonzero().get())) != Some(parent) {
        return Err(invalid().into());
    }
    let attachment = object.remove("attachment").filter(|v| !v.is_null());
    let proof = serde_json::to_vec(&invocation).map_err(|_| invalid())?;
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let mut call = crate::tool::authorize(&db, &proof).await?.0;
    if !matches!(
        call.name.as_str(),
        "lumen_files_read" | "lumen_files_describe"
    ) {
        return Err(invalid().into());
    }
    let expected_name = call.name.clone();
    let expected_arguments = call.arguments.clone();
    let mut args: Arguments =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.revision.is_some_and(|v| v < 1)
        || args.page == Some(0)
        || (call.name == "lumen_files_read" && args.question.is_some())
        || (call.name == "lumen_files_describe"
            && (args.revision.is_none()
                || args
                    .question
                    .as_ref()
                    .is_none_or(|v| v.is_empty() || v.chars().count() > 4000)))
    {
        return Err(invalid().into());
    }
    if call.name == "lumen_files_describe" {
        args.page = Some(args.page.unwrap_or(1));
    }
    let reference = call.document_attachment(attachment.clone()).await?;
    if let Some(reference) = &reference {
        if reference["kind"] != "file" || reference["id"] != args.id.to_string() {
            return Err(invalid().into());
        }
        if reference["mode"] == "copy" {
            if matches!(call.request.session.device, Device::Mobile(_)) {
                for area in ["drive", "photos", "artifacts"] {
                    call.document_area(area).await?;
                }
            }
            if args.page.is_some() {
                return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY,"Diese bestätigte Textkopie enthält keine Seitenbilder. Für eine Sichtprüfung die aktuelle Quelldatei lesen.").into());
            }
            if args.revision.is_some_and(|v| reference["revision"] != v) {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die ausgewählte Dateiversion stimmt nicht überein.",
                )
                .into());
            }
            let text = reference["text"].as_str().ok_or_else(invalid)?;
            let text: String = text
                .chars()
                .skip(usize::try_from(args.offset).unwrap_or(usize::MAX))
                .take(60000)
                .collect();
            let mut value = json!({"title":reference["title"],"text":text});
            if reference["text"]
                .as_str()
                .ok_or_else(invalid)?
                .chars()
                .count() as u64
                > args.offset.saturating_add(60000)
            {
                value["next_offset"] = json!(args.offset + 60000);
            }
            call.finish().await?;
            db.close().await;
            return Ok(value);
        }
        if reference["mode"] != "reference" {
            return Err(invalid().into());
        }
    }
    let row = source(&mut call, &args, &reference, db.origin()).await?;
    let reading = document_source::capability(&row);
    if args.page.is_some() && (args.offset != 0 || !matches!(reading.format, "pdf" | "image")) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Seitenansichten benötigen PDF/Bild, page ab 1 und offset 0.",
        )
        .into());
    }
    if !reading.supported && (args.offset > 0 || args.page.is_some()) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Dateidaten haben keine Seitenansicht oder Lesefortsetzung.",
        )
        .into());
    }
    let prepared = if args.page.is_none() && reading.supported {
        crate::document_index::prepared(&mut call.request, &row, reading.format, args.offset)
            .await?
    } else {
        None
    };
    let (cached, resume) = document_source::cached(&row, reading.format, args.offset, args.page);
    let location =
        if prepared.is_none() && cached.is_none() && (reading.supported || reading.format == "wav")
        {
            Some(call.request.file_storage(args.id).await?)
        } else {
            None
        };
    call.finish().await?;
    let mut parsed = if let Some(value) = prepared.or(cached) {
        Ok(value)
    } else if let Some(location) = location {
        document_source::extract(
            &db,
            location,
            &row,
            &reading,
            args.offset,
            args.page,
            resume,
        )
        .await
    } else {
        Ok(
            json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
        )
    };
    if !reading.supported {
        if let Err(Error::Decoder(code)) = parsed {
            parsed = Ok(
                json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false},"inspection_error":code}),
            );
        }
        if let Ok(value) = &mut parsed {
            let metadata = json!({"name":row["name"],"mime":row["mime"],"size":row["size"],"version":row["version"],"sha256":row["sha256"]});
            value["text"] = json!(format!(
                "Verified file metadata only; contents have not been read or transcribed. Do not infer speech, topic or purpose from the filename. {}\n{}",
                metadata,
                value["text"].as_str().ok_or_else(invalid)?
            ));
            value["metadata"] = metadata;
            value["content_status"] = json!("metadata_only");
        }
    }
    let mut call = crate::tool::authorize(&db, &proof).await?.0;
    if call.name != expected_name || call.arguments != expected_arguments {
        return Err(invalid().into());
    }
    let reference = call.document_attachment(attachment).await?;
    let current = source(&mut call, &args, &reference, db.origin()).await?;
    if ["version", "sha256", "size", "data_owner", "purpose"]
        .iter()
        .any(|k| current[*k] != row[*k])
        || document_source::capability(&current).format != reading.format
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontextdatei wurde während des Lesens geändert oder entzogen.",
        )
        .into());
    }
    call.finish().await?;
    db.close().await;
    let mut value = document_source::result(&current, parsed?, reading.format, args.offset)?;
    value["open_url"] = json!(format!("/?app=reader&file={}", args.id));
    value["download_url"] = json!(format!("/api/files/{}/content", args.id));
    if !reading.supported {
        value["evidence"]["metadata_only"] = json!(true);
    }
    Ok(value)
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "Document parent protection unavailable")?;
    let mut input = Vec::new();
    std::io::stdin()
        .take(1024 * 1024 + 1)
        .read_to_end(&mut input)?;
    let result = if input.len() > 1024 * 1024 {
        Err(Error::Access(invalid()))
    } else {
        execute(&input).await
    };
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(Error::Access(error)) => json!({"status":error.0.as_u16(),"detail":error.1}),
        Err(Error::Decoder(code)) => {
            json!({"status":422,"detail":crate::document_read::detail(code),"document_error":code})
        }
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
