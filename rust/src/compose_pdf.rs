//! Explicit uploaded PDFs retain their original session, immutable bytes and durable proof.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::{self, Owner},
    task_read,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{collections::BTreeMap, time::Duration};
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use tokio_stream::StreamExt;
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "PDF-Auftrag nicht gefunden.");
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der PDF-Verarbeitungsbereich ist nicht verfügbar.",
);
const INPUT: u64 = 50 * 1024 * 1024;

#[derive(Deserialize, Serialize)]
#[serde(default)]
pub struct Options {
    mode: String,
    language: String,
    style: String,
}
impl Default for Options {
    fn default() -> Self {
        Self {
            mode: "translate".into(),
            language: String::new(),
            style: String::new(),
        }
    }
}
impl Options {
    fn validate(&self) -> Result<(), ApiError> {
        if !matches!(self.mode.as_str(), "translate" | "rewrite" | "correct")
            || self.language.chars().count() > 100
            || self.style.chars().count() > 100
            || self.mode == "translate" && self.language.trim().is_empty()
        {
            return Err(invalid());
        }
        Ok(())
    }
}
pub(crate) async fn request_reader(
    tx: &mut RequestTransaction,
    origin: &str,
) -> Result<(), ApiError> {
    if !matches!(&tx.session.device, Device::Browser)
        && !matches!(&tx.session.device,Device::Desktop{app,..} if app=="compose")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "PDF-Aufträge benötigen eine aktuelle Compose- oder Browsersitzung.",
        ));
    }
    let (kind, device, csrf) = task_read::reader(tx)?;
    sqlx::query("SELECT lumen_lock_task_result_reader($1,$2,$3,$4,'tasks')")
        .bind(origin)
        .bind(kind)
        .bind(device)
        .bind(csrf)
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    Ok(())
}
async fn proof(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    request: bool,
) -> Result<Option<Value>, ApiError> {
    Ok(sqlx::query_scalar::<_, Option<SqlJson<Value>>>(
        "SELECT lumen_lock_compose_pdf_task($1,$2,$3,$4)",
    )
    .bind(id)
    .bind(origin)
    .bind(request)
    .bind(if request {
        Some(tx.session.csrf.clone())
    } else {
        None
    })
    .fetch_one(tx.connection())
    .await
    .map_err(|e| task_read::policy(e, task_read::DENIED))?
    .map(|v| v.0))
}
pub(crate) async fn read(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    area: &str,
) -> Result<Option<Value>, ApiError> {
    let (kind, device, csrf) = task_read::reader(tx)?;
    Ok(sqlx::query_scalar::<_, Option<SqlJson<Value>>>(
        "SELECT lumen_read_compose_pdf_task($1,$2,$3,$4,$5,$6)",
    )
    .bind(id)
    .bind(origin)
    .bind(kind)
    .bind(device)
    .bind(csrf)
    .bind(area)
    .fetch_one(tx.connection())
    .await
    .map_err(|e| task_read::policy(e, task_read::DENIED))?
    .map(|v| v.0))
}
fn public(row: Value) -> Value {
    let mut row = crate::file_read::public(row);
    if let Some(fields) = row.as_object_mut() {
        fields.remove("photo_background");
    }
    row
}
async fn result(tx: &mut RequestTransaction, id: Uuid, origin: &str) -> Result<Value, ApiError> {
    request_reader(tx, origin).await?;
    let row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND kind='compose_pdf'")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(MISSING)?;
    let current = read(tx, id, origin, "tasks").await?.ok_or(MISSING)?;
    let mut value = public(row.0);
    value["layout"] = current["report"].clone();
    value["original_url"] = json!(format!("/api/translate/pdf/{id}/original"));
    value["result_url"] = if current["output_id"].is_null() {
        Value::Null
    } else {
        json!(format!("/api/translate/pdf/{id}/result"))
    };
    read(tx, id, origin, "tasks").await?;
    Ok(value)
}

struct Pdf {
    file: tokio::fs::File,
    size: u64,
    sha: String,
}
async fn publish(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    purpose: &str,
    name: &str,
    source: Option<Uuid>,
    pdf: Pdf,
) -> Result<(), ApiError> {
    let Pdf { file, size, sha } = pdf;
    let owner = Owner(tx.session.id, None);
    tx.upload_quota(&owner, size, file_upload::quota()?).await?;
    let target = tx.app_data_target().await?;
    db.register_upload(&target, id).await?;
    tx.upload_publication_lock(&target, id).await?;
    db.write_upload(&target, id, file.into_std().await).await?;
    sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES($1,$2::text::lumen_data_owner,$3,$4,'application/pdf',$5,$6,$1,$7,$8,$9)").bind(id).bind(owner.sql()).bind(tx.session.id).bind(name).bind(size as i64).bind(sha).bind(&target).bind(purpose).bind(source).execute(tx.connection()).await?;
    crate::drive_edit::event(tx, &owner, "file.created", json!({"id":id})).await?;
    tx.complete_upload(&target, id).await?;
    Ok(())
}
pub async fn create(
    State(db): State<Database>,
    Query(options): Query<Options>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    options.validate()?;
    let headers = request.headers().clone();
    let key = headers
        .get("x-lumen-operation")
        .and_then(|v| v.to_str().ok())
        .filter(|v| (1..=128).contains(&v.chars().count()))
        .ok_or_else(invalid)?
        .to_owned();
    if headers.get_all("x-lumen-operation").iter().count() != 1 {
        return Err(invalid());
    }
    if headers
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.split(';').next())
        != Some("application/pdf")
    {
        return Err(ApiError(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "Bitte eine PDF-Datei senden.",
        ));
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("translate"))
        .await?;
    request_reader(&mut tx, db.origin()).await?;
    tx.commit().await?;
    let arriving = db.arriving_upload().await?;
    let file = crate::file_content::scratch_file()?;
    let room = arriving
        .room(&file, crate::file_upload::announced(&headers).min(INPUT))
        .await?;
    crate::file_copy::reserve(&file, INPUT)?;
    let mut file = tokio::fs::File::from_std(file);
    let mut digest = Sha256::new();
    let mut size = 0u64;
    let mut header: Vec<u8> = Vec::new();
    let mut stream = request.into_body().into_data_stream();
    tokio::time::timeout(Duration::from_secs(120), async {
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| invalid())?;
            size += chunk.len() as u64;
            if size > INPUT {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "PDF-Dateien dürfen höchstens 50 MiB groß sein.",
                ));
            }
            header.extend(chunk.iter().take(5 - header.len()));
            digest.update(&chunk);
            crate::file_upload::stage(&mut file, &chunk, &room).await?;
        }
        Ok::<_, ApiError>(())
    })
    .await
    .map_err(|_| STORAGE)??;
    if size == 0 || header != b"%PDF-" {
        return Err(invalid());
    }
    file.flush().await.map_err(|_| STORAGE)?;
    file.rewind().await.map_err(|_| STORAGE)?;
    let _slot = db.upload_slot().await?;
    let sha: String = digest
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let fingerprint = file_upload::python_digest(
        &serde_json::to_string(&BTreeMap::from([
            ("source", json!(sha)),
            ("size", json!(size)),
            (
                "options",
                serde_json::to_value(&options).map_err(|_| invalid())?,
            ),
        ]))
        .map_err(|_| invalid())?,
    );
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("translate"))
        .await?;
    request_reader(&mut tx, db.origin()).await?;
    let user = tx.session.id;
    let owner = Owner(user, None);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{user}"))
        .execute(tx.connection())
        .await?;
    if let Some(old) = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(t) FROM tasks t WHERE actor_id=$1 AND idempotency_key=$2",
    )
    .bind(user)
    .bind(&key)
    .fetch_optional(tx.connection())
    .await?
    {
        if old.0["kind"] != "compose_pdf" || old.0["request_hash"] != fingerprint {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Auftrags-ID wurde bereits anders verwendet.",
            ));
        }
        let id = crate::drive_edit::id(&old.0, "id")?.ok_or_else(invalid)?;
        proof(&mut tx, id, db.origin(), true).await?;
        let old = public(old.0);
        tx.commit().await?;
        return Ok(Json(old));
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    crate::translate::limits(&mut tx, &owner).await?;
    let id = Uuid::new_v4();
    let input = Uuid::new_v5(&id, b"compose-pdf-input");
    publish(
        &db,
        &mut tx,
        input,
        "context",
        &format!("Lumen-Compose-Original-{id}.pdf"),
        None,
        Pdf { file, size, sha },
    )
    .await?;
    let device = task_read::device(&tx);
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,idempotency_key,request_hash,conversation_id,tools_enabled,tool_device_id) VALUES($1,$2::text::lumen_data_owner,$3,'Lumen Compose PDF','PDF layout transformation','compose_pdf','server',$4,$5,$1,false,$6) RETURNING to_jsonb(tasks)").bind(id).bind(owner.sql()).bind(user).bind(key).bind(fingerprint).bind(device).fetch_one(tx.connection()).await?;
    let csrf = tx.session.csrf.clone();
    sqlx::query("SELECT lumen_bind_compose_pdf_task($1,$2,$3,$4,$5)")
        .bind(id)
        .bind(input)
        .bind(SqlJson(&options))
        .bind(db.origin())
        .bind(csrf)
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
        .bind(id)
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(&mut tx, &owner, "task.created", json!({"id":id})).await?;
    proof(&mut tx, id, db.origin(), true).await?;
    tx.commit().await?;
    Ok(Json(public(row.0)))
}
pub async fn details(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("translate"))
        .await?;
    let value = result(&mut tx, id, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn history(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("translate"))
        .await?;
    request_reader(&mut tx, db.origin()).await?;
    let user = tx.session.id;
    let ids=sqlx::query_scalar::<_,Uuid>("SELECT id FROM tasks WHERE actor_id=$1 AND kind='compose_pdf' AND NOT dismissed ORDER BY created DESC,id DESC LIMIT 20").bind(user).fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for id in ids {
        sqlx::query("SAVEPOINT pdf_history")
            .execute(tx.connection())
            .await?;
        match result(&mut tx, id, db.origin()).await {
            Ok(v) => values.push(v),
            Err(e) if matches!(e.0, StatusCode::FORBIDDEN | StatusCode::NOT_FOUND) => {
                sqlx::query("ROLLBACK TO SAVEPOINT pdf_history")
                    .execute(tx.connection())
                    .await?;
            }
            Err(e) => return Err(e),
        }
        sqlx::query("RELEASE SAVEPOINT pdf_history")
            .execute(tx.connection())
            .await?;
    }
    request_reader(&mut tx, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(json!(values)))
}
pub async fn cancel(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("translate"))
        .await?;
    request_reader(&mut tx, db.origin()).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("desktop-task:{id}"))
        .execute(tx.connection())
        .await?;
    read(&mut tx, id, db.origin(), "tasks")
        .await?
        .ok_or(MISSING)?;
    let changed:Option<String>=sqlx::query_scalar("UPDATE tasks SET state='cancelled',revision=revision+1,updated=now(),lease_until=NULL WHERE id=$1 AND kind='compose_pdf' AND state IN ('queued','running') RETURNING data_owner::text").bind(id).fetch_optional(tx.connection()).await?;
    if changed.is_some() {
        let user = tx.session.id;
        crate::drive_edit::event(
            &mut tx,
            &Owner(user, None),
            "task.changed",
            json!({"id":id,"state":"cancelled"}),
        )
        .await?;
    }
    let value = result(&mut tx, id, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Operation {
    Inspect,
    Publish {
        manifest: Value,
        translations: Value,
    },
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Job {
    parent: i32,
    task: Uuid,
    generation: i32,
    operation: Operation,
}

async fn process(db: &Database, job: Job) -> Result<Value, ApiError> {
    if job.generation < 1 {
        return Err(invalid());
    }
    let _slot = db.pdf_processing_slot().await?.ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Ein PDF-Auftrag läuft bereits. Bitte später erneut versuchen.",
    ))?;
    let (mut tx, original) = db.begin_pdf_job(job.task, job.generation).await?;
    let source = &original["source"];
    let id = crate::drive_edit::id(source, "id")?.ok_or_else(invalid)?;
    let location = tx.file_storage(id).await?;
    tx.commit().await?;
    let probe = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| STORAGE)??;
    crate::file_copy::reserve(
        &probe,
        source["size"].as_u64().ok_or_else(invalid)? + 64 * 1024 * 1024,
    )?;
    let root = std::path::PathBuf::from(std::env::var_os("LUMEN_COMPOSE_SCRATCH").ok_or(STORAGE)?);
    let (directory, _lease) = crate::document_read::scratch(&root).map_err(|_| STORAGE)?;
    let path = directory.path();
    let work = path.join("work");
    std::fs::create_dir(&work).map_err(|_| STORAGE)?;
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(&work, std::fs::Permissions::from_mode(0o700)).map_err(|_| STORAGE)?;
    let output = std::fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .read(true)
        .open(path.join("source.pdf"))
        .map_err(|_| STORAGE)?;
    let stored = crate::file_storage::Object::open(location).await?;
    crate::file_copy::verified(stored, source, Some(output), true).await?;
    let request = match &job.operation {
        Operation::Inspect => json!({"action":"inspect"}),
        Operation::Publish {
            manifest,
            translations,
        } => json!({"action":"write","manifest":manifest,"translations":translations}),
    };
    let decode = crate::pdf_codec::process(path, &request);
    tokio::pin!(decode);
    let output = loop {
        tokio::select! {
            value=&mut decode=>break value?,
            _=tokio::time::sleep(Duration::from_millis(250))=>{let(tx,current)=db.begin_pdf_job(job.task,job.generation).await?;if current["source"]!=*source || current["options"]!=original["options"]{return Err(ApiError(StatusCode::CONFLICT,"Die PDF-Quelle wurde geändert."))}tx.commit().await?;}
        }
    };
    let pdf = if let Some(file) = output.pdf {
        Some(
            tokio::task::spawn_blocking(move || {
                let mut file = file;
                use std::io::{Read, Seek};
                let size = file.metadata().map_err(|_| STORAGE)?.len();
                let mut hash = Sha256::new();
                let mut buffer = [0u8; 64 * 1024];
                loop {
                    let n = file.read(&mut buffer).map_err(|_| STORAGE)?;
                    if n == 0 {
                        break;
                    }
                    hash.update(&buffer[..n]);
                }
                file.rewind().map_err(|_| STORAGE)?;
                let sha = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
                Ok::<_, ApiError>(Pdf {
                    file: tokio::fs::File::from_std(file),
                    size,
                    sha,
                })
            })
            .await
            .map_err(|_| STORAGE)??,
        )
    } else {
        None
    };
    let (mut tx, current) = db.begin_pdf_job(job.task, job.generation).await?;
    if current["source"] != *source || current["options"] != original["options"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die PDF-Quelle wurde geändert.",
        ));
    }
    match job.operation {
        Operation::Inspect => {
            tx.commit().await?;
            Ok(json!({"manifest":output.report,"options":original["options"]}))
        }
        Operation::Publish { .. } => {
            let id = Uuid::new_v5(
                &job.task,
                format!("compose-pdf-result:{}", job.generation).as_bytes(),
            );
            publish(
                db,
                &mut tx,
                id,
                "task_result",
                &format!("Lumen-Compose-{}.pdf", job.task),
                Some(crate::drive_edit::id(source, "id")?.ok_or_else(invalid)?),
                pdf.ok_or(STORAGE)?,
            )
            .await?;
            sqlx::query("SELECT lumen_finish_compose_pdf_task($1,$2,$3,$4,$5)")
                .bind(job.task)
                .bind(db.origin())
                .bind(job.generation)
                .bind(id)
                .bind(SqlJson(&output.report))
                .execute(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
            // The completion function sealed this new result; store its program text in the person's
            // language in the same transaction. Existing PDFs and their results are never rewritten.
            let ready = crate::english::say(crate::english::chosen(&mut tx).await?, "PDF fertig.");
            sqlx::query("UPDATE tasks SET result=$2 WHERE id=$1")
                .bind(job.task)
                .bind(ready)
                .execute(tx.connection())
                .await?;
            let user = tx.session.id;
            crate::drive_edit::event(
                &mut tx,
                &Owner(user, None),
                "task.completed",
                json!({"id":job.task}),
            )
            .await?;
            tx.commit().await?;
            Ok(json!({"report":output.report}))
        }
    }
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::{Read, Write};
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "PDF parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(8 * 1024 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 8 * 1024 * 1024 {
            return Err(invalid());
        }
        let job: Job = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if rustix::process::getppid().map(|v| v.as_raw_nonzero().get()) != Some(job.parent) {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let result = process(&db, job).await;
        db.close().await;
        result
    }
    .await;
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
