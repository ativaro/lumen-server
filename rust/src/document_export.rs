//! Explicit PDF recipes share native immutable publication and the existing offline codec.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    file_read,
    file_storage::Object,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::HashSet, path::PathBuf, time::Duration};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Bitte aktuelle PDF-Originale auswählen.",
);
const FIELDS: &[&str] = &[
    "version",
    "revision",
    "sha256",
    "size",
    "data_owner",
    "name",
    "mime",
    "purpose",
    "current",
    "trashed",
    "folder_id",
];

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Source {
    id: Uuid,
    revision: i64,
}
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Page {
    source: usize,
    page: u32,
    #[serde(default)]
    rotation: u16,
    #[serde(default)]
    boxes: Vec<[f64; 4]>,
}
fn dpi() -> u16 {
    200
}
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    #[serde(default, skip_serializing)]
    operation_id: Option<Uuid>,
    name: String,
    sources: Vec<Source>,
    pages: Vec<Page>,
    #[serde(default)]
    ocr: bool,
    #[serde(default = "dpi")]
    dpi: u16,
}
impl Plan {
    fn validate(&mut self) -> Result<(), ApiError> {
        self.name = crate::drive_edit::name(&json!({"name":self.name}))?.to_owned();
        if !self.name.to_lowercase().ends_with(".pdf")
            || !(1..=20).contains(&self.sources.len())
            || !(1..=2000).contains(&self.pages.len())
            || !matches!(self.dpi, 150 | 200 | 300)
        {
            return Err(invalid());
        }
        let mut ids = HashSet::new();
        if self
            .sources
            .iter()
            .any(|s| s.revision < 1 || !ids.insert(s.id))
            || self.pages.iter().map(|p| p.boxes.len()).sum::<usize>() > 10000
        {
            return Err(invalid());
        }
        for p in &self.pages {
            if p.source >= self.sources.len()
                || !(1..=2000).contains(&p.page)
                || !matches!(p.rotation, 0 | 90 | 180 | 270)
                || p.boxes.len() > 100
                || p.boxes.iter().any(|b| {
                    b.iter().any(|v| !v.is_finite() || !(0.0..=1.0).contains(v))
                        || b[0] >= b[2]
                        || b[1] >= b[3]
                })
            {
                return Err(invalid());
            }
        }
        Ok(())
    }
}

enum Access<H, T> {
    Http(H),
    Tool(T),
}
type Actor = Access<RequestTransaction, ToolCall>;
type Reader<'a> = Access<&'a mut RequestTransaction, &'a mut ToolCall>;

impl Reader<'_> {
    fn tx(&mut self) -> &mut RequestTransaction {
        match self {
            Self::Http(tx) => tx,
            Self::Tool(call) => &mut call.request,
        }
    }
    async fn file(&mut self, id: Uuid, origin: &str) -> Result<Value, ApiError> {
        match self {
            Self::Http(tx) => {
                file_read::authorize(tx, id, false).await?;
                let binding = file_read::binding(tx, id).await?;
                Ok(file_read::file(tx, id, binding, origin).await?.0)
            }
            Self::Tool(call) => {
                if matches!(call.request.session.device, Device::Mobile(_)) {
                    file_read::authorize(&mut call.request, id, false).await?;
                }
                Ok(call.file(id, origin).await?.0)
            }
        }
    }
}

impl Actor {
    fn reader(&mut self) -> Reader<'_> {
        match self {
            Self::Http(tx) => Reader::Http(tx),
            Self::Tool(call) => Reader::Tool(call),
        }
    }
    fn tx(&mut self) -> &mut RequestTransaction {
        match self {
            Self::Http(tx) => tx,
            Self::Tool(call) => &mut call.request,
        }
    }
    async fn finish(self) -> Result<(), ApiError> {
        match self {
            Self::Http(tx) => Ok(tx.commit().await?),
            Self::Tool(call) => call.finish().await,
        }
    }
    /// Commits a step that stored no export yet.
    async fn pause(self) -> Result<(), ApiError> {
        match self {
            Self::Http(tx) => Ok(tx.commit().await?),
            Self::Tool(call) => call.pause().await,
        }
    }
}

enum Proof {
    Http(HeaderMap),
    Tool {
        invocation: Vec<u8>,
        arguments: Value,
    },
}
impl Proof {
    async fn begin(&self, db: &Database) -> Result<Actor, ApiError> {
        match self {
            Self::Http(headers) => Ok(Actor::Http(
                db.begin(headers, &Method::POST, Scope::Area("drive"))
                    .await?,
            )),
            Self::Tool {
                invocation,
                arguments,
            } => {
                let call = crate::tool::authorize(db, invocation).await?.0;
                if call.name != "lumen_drive_pdf_export" || call.arguments != *arguments {
                    return Err(invalid());
                }
                Ok(Actor::Tool(call))
            }
        }
    }
    async fn check(&self, db: &Database, plan: &Plan, expected: &[Value]) -> Result<(), ApiError> {
        let mut actor = self.begin(db).await?;
        for (source, old) in plan.sources.iter().zip(expected) {
            let row = actor.reader().file(source.id, db.origin()).await?;
            if FIELDS.iter().any(|k| row[*k] != old[*k]) {
                return Err(CHANGED);
            }
        }
        actor.pause().await
    }
}

async fn replay(
    actor: &mut Reader<'_>,
    operation: Uuid,
    fingerprint: &str,
    origin: &str,
) -> Result<Option<Value>, ApiError> {
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(e) FROM document_exports e WHERE operation_id=$1")
            .bind(operation)
            .fetch_optional(actor.tx().connection())
            .await?;
    let Some(SqlJson(old)) = old else {
        return Ok(None);
    };
    if old["request_hash"] != fingerprint {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Exportkennung gehört zu anderen Einstellungen.",
        ));
    }
    let id = crate::drive_edit::id(&old, "file_id")?.ok_or_else(invalid)?;
    let row = actor.file(id, origin).await?;
    Ok(Some(
        json!({"file":file_read::public(row),"report":old["report"]}),
    ))
}

enum Selection {
    Previous(Value),
    Sources {
        fingerprint: String,
        originals: Vec<Value>,
        locations: Vec<crate::file_storage::Location>,
        total: u64,
    },
}

async fn select(
    mut actor: Reader<'_>,
    plan: &Plan,
    operation: Uuid,
    origin: &str,
) -> Result<Selection, ApiError> {
    let fingerprint = crate::file_upload::python_digest(&crate::file_upload::python_json(
        &serde_json::to_value(plan).map_err(|_| invalid())?,
    ));
    if let Some(value) = replay(&mut actor, operation, &fingerprint, origin).await? {
        return Ok(Selection::Previous(value));
    }
    let mut originals = Vec::new();
    let mut locations = Vec::new();
    let mut total = 0;
    for source in &plan.sources {
        let row = actor.file(source.id, origin).await?;
        if row["current"] != true
            || row["trashed"] != false
            || row["purpose"] != "user"
            || row["revision"] != source.revision
            || crate::document_source::capability(&row).format != "pdf"
        {
            return Err(CHANGED);
        }
        total += row["size"].as_u64().ok_or(CHANGED)?;
        locations.push(actor.tx().file_storage(source.id).await?);
        originals.push(row);
    }
    if total > 64 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Die PDF-Auswahl ist auf insgesamt 64 MiB begrenzt.",
        ));
    }
    Ok(Selection::Sources {
        fingerprint,
        originals,
        locations,
        total,
    })
}

async fn export(
    db: &Database,
    proof: Proof,
    mut actor: Actor,
    plan: Plan,
    operation: Uuid,
    selection: Selection,
) -> Result<Value, ApiError> {
    let (fingerprint, originals, locations, total) = match selection {
        Selection::Previous(value) => {
            actor.finish().await?;
            return Ok(value);
        }
        Selection::Sources {
            fingerprint,
            originals,
            locations,
            total,
        } => (fingerprint, originals, locations, total),
    };
    let _slot = db.pdf_processing_slot().await?.ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Ein PDF-Auftrag läuft bereits. Bitte später erneut versuchen.",
    ))?;
    let languages = crate::text_languages::of_person(actor.tx()).await?;
    actor.pause().await?;
    let probe = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| CHANGED)??;
    crate::file_copy::reserve(&probe, total + 64 * 1024 * 1024)?;
    let root = PathBuf::from(std::env::var_os("LUMEN_COMPOSE_SCRATCH").ok_or(CHANGED)?);
    let (directory, _lease) =
        crate::document_read::scratch(&root).map_err(crate::file_write::io_error)?;
    std::fs::create_dir(directory.path().join("work")).map_err(crate::file_write::io_error)?;
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(
        directory.path().join("work"),
        std::fs::Permissions::from_mode(0o700),
    )
    .map_err(crate::file_write::io_error)?;
    let work = async {
        for (position, (row, location)) in originals.iter().zip(locations).enumerate() {
            let path = directory.path().join(format!("source{position:02}.pdf"));
            let output = std::fs::OpenOptions::new()
                .read(true)
                .write(true)
                .create_new(true)
                .open(&path)
                .map_err(crate::file_write::io_error)?;
            crate::file_copy::verified(Object::open(location).await?, row, Some(output), true)
                .await?;
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o400))
                .map_err(crate::file_write::io_error)?;
        }
        crate::pdf_codec::process(
            directory.path(),
            &json!({"action":"export","pages":plan.pages,"ocr":plan.ocr,"dpi":plan.dpi,
                "languages":languages.as_str()}),
        )
        .await
    };
    tokio::pin!(work);
    let mut interval = tokio::time::interval(Duration::from_millis(250));
    let output = loop {
        tokio::select! {
            result=&mut work=>break result?,
            _=interval.tick()=>proof.check(db,&plan,&originals).await?,
        }
    };
    proof.check(db, &plan, &originals).await?;
    let pdf = output.pdf.ok_or(CHANGED)?;
    let mut pdf = tokio::fs::File::from_std(pdf);
    use sha2::{Digest, Sha256};
    use tokio::io::{AsyncReadExt, AsyncSeekExt};
    let mut hash = Sha256::new();
    let mut bytes = 0;
    let mut buffer = vec![0; 65536];
    loop {
        let n = pdf
            .read(&mut buffer)
            .await
            .map_err(crate::file_write::io_error)?;
        if n == 0 {
            break;
        }
        hash.update(&buffer[..n]);
        bytes += n as i64;
    }
    pdf.rewind().await.map_err(crate::file_write::io_error)?;
    let sha: String = hash.finalize().iter().map(|v| format!("{v:02x}")).collect();
    let mut actor = proof.begin(db).await?;
    let mut keys = std::collections::BTreeMap::new();
    let destination = crate::file_upload::Owner(actor.tx().session.id, None);
    keys.insert(destination.key(), destination.sql());
    for row in &originals {
        let owner = &row["data_owner"];
        let user = crate::drive_edit::id(owner, "user_id")?.ok_or(CHANGED)?;
        let project = crate::drive_edit::id(owner, "project_id")?;
        let owner = crate::file_upload::Owner(user, project);
        keys.insert(owner.key(), owner.sql());
    }
    for (key, scope) in keys {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(actor.tx().connection())
            .await?;
        let role: Option<String> =
            sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
                .bind(&scope)
                .fetch_one(actor.tx().connection())
                .await?;
        if role.is_some() {
            sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
                .bind(scope)
                .execute(actor.tx().connection())
                .await?;
        }
    }
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='180s'")
        .execute(actor.tx().connection())
        .await?;
    let mut ordered = plan.sources.clone();
    ordered.sort_by_key(|s| s.id);
    for source in &ordered {
        let row = actor.reader().file(source.id, db.origin()).await?;
        let old = originals
            .iter()
            .find(|v| v["id"] == source.id.to_string())
            .ok_or(CHANGED)?;
        if FIELDS.iter().any(|k| row[*k] != old[*k]) {
            return Err(CHANGED);
        }
    }
    let id = Uuid::new_v4();
    // The source ID records saved_from; size, hash and MIME describe the newly derived bytes.
    let metadata =
        json!({"id":plan.sources[0].id,"mime":"application/pdf","size":bytes,"sha256":sha});
    let file = crate::file_copy::publish_copy(db, actor.tx(), id, &plan.name, None, &metadata, pdf)
        .await?;
    let user = actor.tx().session.id;
    sqlx::query("INSERT INTO document_exports(operation_id,user_id,request_hash,file_id,report) VALUES($1,$2,$3,$4,$5)")
        .bind(operation).bind(user).bind(fingerprint).bind(id).bind(SqlJson(&output.report)).execute(actor.tx().connection()).await?;
    actor.finish().await?;
    Ok(json!({"file":file,"report":output.report}))
}

/// `POST /api/drive/documents/export`: "Abbrechen" of the page ends this request, and a file that was cancelled must not
/// appear (`telemetry::with_the_page`).
pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    crate::telemetry::with_the_page(create_run(db, request)).await
}

async fn create_run(db: Database, request: Request) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    db.begin(&headers, &Method::POST, Scope::Area("drive"))
        .await?
        .commit()
        .await?;
    let raw = axum::body::to_bytes(request.into_body(), 4 * 1024 * 1024)
        .await
        .map_err(|_| invalid())?;
    let mut plan: Plan = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    plan.validate()?;
    let operation = plan.operation_id.ok_or_else(invalid)?;
    let proof = Proof::Http(headers);
    let mut actor = proof.begin(&db).await?;
    let selection = select(actor.reader(), &plan, operation, db.origin()).await?;
    Ok(Json(
        export(&db, proof, actor, plan, operation, selection).await?,
    ))
}

/// The export of a run, in its own process (`run`) or, on her yes to a held one, in the process of her answer
/// (`acts_tool`). After foreign content a watched run exports only with her yes (`acts::hold`).
pub(crate) async fn tool(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
    invocation: Vec<u8>,
) -> Result<Value, ApiError> {
    if call.name != "lumen_drive_pdf_export" {
        return Err(invalid());
    }
    let operation = operation.ok_or_else(invalid)?;
    crate::acts::staged(
        db,
        call,
        Some(operation),
        |db, call| {
            Box::pin(async move {
                let arguments = call.arguments.clone();
                let object = arguments.as_object().ok_or_else(invalid)?;
                if object.len() != 1 || !object.contains_key("plan") {
                    return Err(invalid());
                }
                let mut plan: Plan =
                    serde_json::from_value(arguments["plan"].clone()).map_err(|_| invalid())?;
                if plan.operation_id.is_some() {
                    return Err(invalid());
                }
                plan.validate()?;
                let selection = select(Reader::Tool(call), &plan, operation, db.origin()).await?;
                Ok((plan, selection))
            })
        },
        |call, (plan, selection)| async move {
            let proof = Proof::Tool {
                invocation,
                arguments: call.arguments.clone(),
            };
            let mut value =
                export(db, proof, Actor::Tool(call), plan, operation, selection).await?;
            value["open_url"] = json!(format!(
                "/?app=reader&file={}",
                value["file"]["id"].as_str().unwrap_or("")
            ));
            Ok(value)
        },
    )
    .await
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::{Read, Write};
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "PDF export parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 8192 {
            return Err(invalid());
        }
        let mut input: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        let parent = input
            .as_object_mut()
            .ok_or_else(invalid)?
            .remove("parent")
            .and_then(|v| v.as_i64())
            .ok_or_else(invalid)?;
        if rustix::process::getppid().map(|p| i64::from(p.as_raw_nonzero().get())) != Some(parent) {
            return Err(invalid());
        }
        let invocation = serde_json::to_vec(&input).map_err(|_| invalid())?;
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let (call, operation) = crate::tool::authorize(&db, &invocation).await?;
        let value = tool(&db, call, operation, invocation).await;
        db.close().await;
        value
    }
    .await;
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
