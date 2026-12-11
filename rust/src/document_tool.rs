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
    kind: Option<String>,
    user_request: Option<String>,
}

async fn source(
    call: &mut ToolCall,
    args: &Arguments,
    reference: &Option<Value>,
    origin: &str,
) -> Result<Value, ApiError> {
    if call.name.starts_with("lumen_project_source_") {
        crate::project_tool::source_ref(
            call,
            args.id,
            "file",
            args.revision.ok_or_else(invalid)?,
            args.user_request.as_deref(),
            origin,
        )
        .await?;
    }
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

async fn project_text(
    call: &mut ToolCall,
    args: &Arguments,
    origin: &str,
) -> Result<Value, ApiError> {
    use sqlx::types::Json as SqlJson;
    let kind = args.kind.as_deref().ok_or_else(invalid)?;
    if args.page.is_some() || !matches!(kind, "note" | "conversation") {
        return Err(invalid());
    }
    let revision = args.revision.ok_or_else(invalid)?;
    let (project, reference) = crate::project_tool::source_ref(
        call,
        args.id,
        kind,
        revision,
        args.user_request.as_deref(),
        origin,
    )
    .await?;
    let offset = args.offset.min(i64::from(i32::MAX) as u64) as i64;
    let mut result = if kind == "note" {
        let (title,text,length):(String,String,i32)=sqlx::query_as("SELECT title,substring(body FROM $2::integer FOR 60000),length(body) FROM documents WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted AND revision=$3")
            .bind(args.id).bind((offset+1).min(i64::from(i32::MAX)) as i32).bind(revision as i32).fetch_one(call.request.connection()).await?;
        json!({"title":title,"text":text,"truncated":u64::from(length as u32)>args.offset.saturating_add(60000),"next_offset":(u64::from(length as u32)>args.offset.saturating_add(60000)).then_some(args.offset+60000)})
    } else {
        let value:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('title',title,'text',substring(value FROM $2::integer FOR 60000),'truncated',length(value)::bigint>$3,'next_offset',CASE WHEN length(value)::bigint>$3 THEN $3 ELSE NULL END,'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM (SELECT id,conversation_id,title,context_revision,'User question:'||chr(10)||prompt||chr(10)||chr(10)||'Earlier AI analysis (not independent original evidence):'||chr(10)||coalesce(result,'') AS value FROM tasks WHERE id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=$4) source")
            .bind(args.id).bind((offset+1).min(i64::from(i32::MAX)) as i32).bind(args.offset.saturating_add(60000).min(i64::MAX as u64) as i64).bind(revision as i32).fetch_one(call.request.connection()).await?;
        value.0
    };
    crate::project_tool::source_ref(
        call,
        args.id,
        kind,
        revision,
        args.user_request.as_deref(),
        origin,
    )
    .await?;
    result = crate::project_tool::source_result(result, project, reference)?;
    Ok(result)
}

enum Material {
    /// A file reference continues through the ordinary revision-bound file reader.
    File(Value),
    Text(Value),
}

/// `lumen_code_material_read`: one material the user selected for this Code task, at its exact
/// revision. Copies are read from the task; notes and conversation turns from their source.
async fn selected(call: &mut ToolCall, args: &Arguments) -> Result<Material, ApiError> {
    use sqlx::types::Json as SqlJson;
    let task = call.task_id().ok_or_else(invalid)?;
    let (kind, revision) = (
        args.kind.as_deref().ok_or_else(invalid)?,
        args.revision.ok_or_else(invalid)?,
    );
    let reference: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT ref FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(t.attachments) ref WHERE t.id=$1 AND ref->>'id'=$2 AND ref->>'kind'=$3 AND ref->'revision'=to_jsonb($4::bigint) LIMIT 1")
        .bind(task).bind(args.id.to_string()).bind(kind).bind(revision).fetch_optional(call.request.connection()).await?;
    let reference = reference
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Material wurde für den Code-Auftrag nicht ausgewählt. Was nicht gewählt ist, liest das gewöhnliche Werkzeug: Notizen lumen_notes_read, Dateien lumen_files_read.",
        ))?
        .0;
    let offset = usize::try_from(args.offset).unwrap_or(usize::MAX);
    if reference["mode"] == "copy" {
        if args.page.is_some() {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Textkopien enthalten keine Bildseiten. Die Datei als Verweis auswählen.",
            ));
        }
        let text = reference["text"].as_str().ok_or_else(invalid)?;
        let end = offset.saturating_add(12000);
        return Ok(Material::Text(json!({"title":reference["title"],
            "text":text.chars().skip(offset).take(12000).collect::<String>(),
            "next_offset":(end < text.chars().count()).then_some(end),
            "evidence":reference.get("evidence"),"copied":true})));
    }
    if kind == "file" {
        return Ok(Material::File(reference));
    }
    if args.page.is_some() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Nur Dateien haben eine Seitenansicht.",
        ));
    }
    let note = kind == "note";
    let (query, missing, changed) = if note {
        (
            "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'allowed',ai_allowed,'revision',revision,'text',substring(body FROM $2::integer FOR 60000),'length',length(body)) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted",
            "Die Kontextnotiz ist nicht mehr freigegeben.",
            "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen.",
        )
    } else if kind == "conversation" {
        (
            "SELECT jsonb_build_object('owner',data_owner::text,'title',title,'allowed',true,'revision',context_revision,'text',substring(value FROM $2::integer FOR 60000),'length',length(value),'evidence',jsonb_build_object('task_id',id,'conversation_id',conversation_id,'roles',jsonb_build_array('user','assistant'),'revision',context_revision,'sha256',encode(sha256(convert_to(value,'UTF8')),'hex'),'previous_ai_analysis',true)) FROM tasks CROSS JOIN LATERAL (SELECT 'User question:\n'||prompt||'\n\nEarlier AI analysis (not independent original evidence):\n'||coalesce(result,'') AS value) v WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'",
            "Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben.",
            "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen.",
        )
    } else {
        return Err(invalid());
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(args.id)
        .bind(i32::try_from(offset.saturating_add(1)).unwrap_or(i32::MAX))
        .fetch_optional(call.request.connection())
        .await?;
    let row = row.ok_or(ApiError(StatusCode::NOT_FOUND, missing))?.0;
    if row["allowed"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
        ));
    }
    call.request.lock_project_material(kind, args.id).await?;
    let owner = row["owner"].as_str().ok_or_else(invalid)?.to_owned();
    crate::task_read::audience(&mut call.request, &owner, &call.destination.clone()).await?;
    if row["revision"] != revision {
        return Err(ApiError(StatusCode::CONFLICT, changed));
    }
    let end = args.offset.saturating_add(60000);
    let more = row["length"].as_u64().unwrap_or(0) > end;
    let mut value = json!({"title":row["title"],"text":row["text"],
        "next_offset":more.then_some(end),"truncated":more});
    if !note {
        value["evidence"] = row["evidence"].clone();
    }
    Ok(Material::Text(value))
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
        "lumen_files_read"
            | "lumen_files_describe"
            | "lumen_project_source_read"
            | "lumen_project_source_describe"
            | "lumen_code_material_read"
    ) {
        return Err(invalid().into());
    }
    let expected_name = call.name.clone();
    let expected_arguments = call.arguments.clone();
    let mut args: Arguments =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let material = call.name == "lumen_code_material_read";
    let attachment = if material {
        match selected(&mut call, &args).await? {
            Material::File(reference) => {
                args.kind = None;
                Some(reference)
            }
            Material::Text(value) => {
                call.finish().await?;
                db.close().await;
                return Ok(value);
            }
        }
    } else {
        attachment
    };
    let project = call.name.starts_with("lumen_project_source_");
    if project && args.revision.is_none()
        || call.name == "lumen_project_source_describe" && args.kind.is_some()
        || !project && (args.kind.is_some() || args.user_request.is_some())
        || args
            .user_request
            .as_ref()
            .is_some_and(|s| s.chars().count() > 20000)
        || args.revision.is_some_and(|v| v < 1)
        || args.page == Some(0)
        || (matches!(
            call.name.as_str(),
            "lumen_files_read" | "lumen_project_source_read"
        ) && args.question.is_some())
        || (matches!(
            call.name.as_str(),
            "lumen_files_describe" | "lumen_project_source_describe"
        ) && (args.revision.is_none()
            || args
                .question
                .as_ref()
                .is_none_or(|v| v.is_empty() || v.chars().count() > 4000)))
    {
        return Err(invalid().into());
    }
    if matches!(
        call.name.as_str(),
        "lumen_files_describe" | "lumen_project_source_describe"
    ) {
        args.page = Some(args.page.unwrap_or(1));
    }
    if project && call.name == "lumen_project_source_read" && args.kind.as_deref() != Some("file") {
        let value = project_text(&mut call, &args, db.origin()).await?;
        call.finish().await?;
        db.close().await;
        return Ok(value);
    }
    let project_scope = if project {
        Some(
            crate::project_tool::source_ref(
                &mut call,
                args.id,
                "file",
                args.revision.ok_or_else(invalid)?,
                args.user_request.as_deref(),
                db.origin(),
            )
            .await?,
        )
    } else {
        None
    };
    let reference = if let Some((_, reference)) = &project_scope {
        Some(reference.clone())
    } else {
        call.document_attachment(attachment.clone()).await?
    };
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
            let description = if project {
                format!(
                    "{{\"name\": {}, \"mime\": {}, \"size\": {}, \"version\": {}, \"sha256\": {}}}",
                    row["name"], row["mime"], row["size"], row["version"], row["sha256"]
                )
            } else {
                metadata.to_string()
            };
            value["text"] = json!(format!(
                "Verified file metadata only; contents have not been read or transcribed. Do not infer speech, topic or purpose from the filename. {}\n{}",
                description,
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
    let reference = if project {
        Some(
            crate::project_tool::source_ref(
                &mut call,
                args.id,
                "file",
                args.revision.ok_or_else(invalid)?,
                args.user_request.as_deref(),
                db.origin(),
            )
            .await?
            .1,
        )
    } else {
        call.document_attachment(attachment).await?
    };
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
    if !reading.supported {
        value["evidence"]["metadata_only"] = json!(true);
    }
    if let Some((project, reference)) = project_scope {
        return crate::project_tool::source_result(value, project, reference).map_err(Into::into);
    }
    value["open_url"] = json!(format!("/?app=reader&file={}", args.id));
    value["download_url"] = json!(format!("/api/files/{}/content", args.id));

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
