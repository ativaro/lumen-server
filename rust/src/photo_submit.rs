//! Native photo producers retain the existing request hashes, outbox and worker publication.
use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid},
    drive_edit,
    file_upload::{self, Owner},
    photo_catalog::{self, ELIGIBLE, LISTED, mimes},
    photo_producer::Part,
    task_read,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;
const WRITE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Bereich ist nicht freigegeben.",
);
const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auftrags-ID wurde bereits anders verwendet.",
);

#[derive(Clone, Copy, PartialEq, Eq)]
enum PhotoJob {
    Preview,
    Ocr,
    Analyze,
    Vector,
    Words,
    Edit,
    Import,
}
impl PhotoJob {
    fn automatic(part: Part) -> Self {
        match part {
            Part::Preview => Self::Preview,
            Part::Analysis => Self::Analyze,
            Part::Vector => Self::Vector,
            Part::Words => Self::Words,
        }
    }

    fn kind(self) -> &'static str {
        match self {
            Self::Preview => "photo_process",
            Self::Ocr => "photo_ocr",
            Self::Analyze | Self::Vector | Self::Words => "photo_analyze",
            Self::Edit => "photo_edit",
            Self::Import => "photo_import",
        }
    }
    fn prompt(self, name: &str) -> String {
        let prefix = match self {
            Self::Preview => "Fotovorschau erstellen",
            Self::Ocr => "Text aus Foto erkennen",
            Self::Analyze => "Personen und Motive erkennen",
            Self::Vector => "Foto für die Suche vorbereiten",
            Self::Words => "Text im Foto lesen",
            Self::Edit => "Bildvariante erstellen",
            Self::Import => return "Lumen Fotos: Ordner importieren".into(),
        };
        format!("{prefix}: {name}")
    }
}

#[derive(Clone, Copy)]
struct Submission<'a> {
    job: PhotoJob,
    owner: &'a Owner,
    photo: Uuid,
    name: &'a str,
    key: &'a str,
    origin: &'a str,
    background: bool,
    recipe: Option<&'a Value>,
    prompt: Option<&'a str>,
}

fn fingerprint(request: &Submission<'_>) -> String {
    let Submission {
        job,
        owner,
        photo,
        name,
        key,
        background,
        recipe,
        ..
    } = *request;
    let prompt = request
        .prompt
        .map(str::to_owned)
        .unwrap_or_else(|| job.prompt(name));
    let mut body = json!({"prompt":prompt,"kind":job.kind(),"target":"server","context_ids":[],"idempotency_key":key,"data_owner":[owner.0,owner.1]});
    body[if job == PhotoJob::Import {
        "photo_import_id"
    } else {
        "media_file"
    }] = json!(photo);
    if let Some(recipe) = recipe {
        body["photo_recipe"] = recipe.clone();
    }
    if background {
        body["photo_background"] = json!(true);
    }
    file_upload::python_digest(&file_upload::python_json(&body))
}

async fn replay(
    tx: &mut RequestTransaction,
    request: &Submission<'_>,
) -> Result<Option<Uuid>, ApiError> {
    let Submission { key, .. } = *request;
    let actor = tx.session.id;
    let row =
        sqlx::query("SELECT id,request_hash FROM tasks WHERE actor_id=$1 AND idempotency_key=$2")
            .bind(actor)
            .bind(key)
            .fetch_optional(tx.connection())
            .await?;
    let Some(row) = row else {
        return Ok(None);
    };
    let hash: String = row.try_get("request_hash")?;
    if hash != fingerprint(request) {
        return Err(CONFLICT);
    }
    let id = row.try_get("id")?;
    bind_desktop(tx, id, request.origin).await?;
    Ok(Some(id))
}

pub(crate) fn limit(name: &str, default: i64) -> Result<i64, ApiError> {
    std::env::var(name).map_or(Ok(default), |s| {
        s.trim().parse().map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Auftragslimits sind ungültig konfiguriert.",
            )
        })
    })
}

fn ready(job: PhotoJob, recipe: Option<&Value>, background: bool) -> Result<(), ApiError> {
    if job == PhotoJob::Analyze && !background && !photo_catalog::models_ready(false) {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokalen Fotomodelle sind auf diesem Server noch nicht eingerichtet.",
        ));
    }
    if job == PhotoJob::Edit
        && recipe.is_some_and(|r| crate::photo_recipe::loads_model(r["operation"].as_str()))
        && !photo_catalog::models_ready(true)
    {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokalen Bildbearbeitungsmodelle sind noch nicht eingerichtet.",
        ));
    }
    if job == PhotoJob::Ocr && !photo_catalog::ocr_ready() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokale Texterkennung ist noch nicht eingerichtet.",
        ));
    }
    if job != PhotoJob::Import && !photo_catalog::processor_ready() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokale Bildverarbeitung fehlt im Server-Image.",
        ));
    }
    Ok(())
}

pub(crate) async fn task_source(
    tx: &mut RequestTransaction,
    kind: &str,
    id: Uuid,
    recipe: Option<&Value>,
) -> Result<Owner, ApiError> {
    let job = match kind {
        "photo_process" => PhotoJob::Preview,
        "photo_analyze" => PhotoJob::Analyze,
        "photo_edit" => PhotoJob::Edit,
        "photo_ocr" => PhotoJob::Ocr,
        _ => return Err(invalid()),
    };
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,'photos')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    let row = source(tx, id).await?;
    if job != PhotoJob::Preview && row.try_get::<&str, _>("mime")?.starts_with("video/") {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Diese Aktion benötigt ein Standbild. Videos können in Photos abgespielt werden.",
        ));
    }
    ready(job, recipe, false)?;
    Owner::row(&row)
}

async fn submit(tx: &mut RequestTransaction, request: Submission<'_>) -> Result<Uuid, ApiError> {
    let Submission {
        job,
        owner,
        photo,
        name,
        key,
        origin,
        background,
        recipe,
        ..
    } = request;
    if background && !matches!(tx.session.device, Device::Worker) {
        return Err(Error::Scope.into());
    }
    ready(job, recipe, background)?;
    let prompt = request
        .prompt
        .map(str::to_owned)
        .unwrap_or_else(|| job.prompt(name));
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-owner:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, "Dieser Bereich ist nicht freigegeben."))?;
    if background {
        let manager: bool = sqlx::query_scalar(
            "SELECT coalesce(lumen_data_role($1::text::lumen_data_owner)='manager',false)",
        )
        .bind(owner.sql())
        .fetch_one(tx.connection())
        .await?;
        if !manager {
            return Err(WRITE);
        }
    }
    if let Some(id) = replay(tx, &request).await? {
        return Ok(id);
    }
    if job == PhotoJob::Import {
        let active:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE photo_import_id=$1 AND state IN ('queued','running'))").bind(photo).fetch_one(tx.connection()).await?;
        if active {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Import läuft bereits.",
            ));
        }
    }
    let actor = tx.session.id;
    if !background {
        crate::translate::limits(tx, owner).await?;
    }
    let id = Uuid::new_v4();
    let title = if request.prompt.is_none() {
        crate::english::say(crate::english::chosen(tx).await?, &prompt)
    } else {
        prompt.clone()
    };
    let title = title.chars().take(100).collect::<String>();
    let device = task_read::device(tx);
    let hash = fingerprint(&request);
    let created:Option<Uuid>=sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,parent_id,conversation_id,attachments,service_refs,media_file,speech_language,model,persona_choice,tools_enabled,tool_device_id,photo_import_id,photo_recipe,photo_background,dismissed) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$10,'server','[]',$6,$7,NULL,$1,'[]','[]',$8,'auto',NULL,'',false,$9,$13,$12,$11,$11) ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id")
        .bind(id).bind(owner.sql()).bind(actor).bind(title).bind(&prompt).bind(key).bind(hash).bind((job!=PhotoJob::Import).then_some(photo)).bind(device).bind(job.kind()).bind(background).bind(recipe.map(SqlJson)).bind((job==PhotoJob::Import).then_some(photo)).fetch_optional(tx.connection()).await?;
    if created.is_none() {
        return replay(tx, &request).await?.ok_or(CONFLICT);
    }
    bind_desktop(tx, id, origin).await?;
    // Browser/Mobile tasks stay unbound; the same result-reader fences are checked before commit.
    task_read::result_area(tx, id, origin, "tasks").await?;
    sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
        .bind(id)
        .execute(tx.connection())
        .await?;
    drive_edit::event(tx, owner, "task.created", json!({"id":id})).await?;
    Ok(id)
}

async fn bind_desktop(
    tx: &mut RequestTransaction,
    task: Uuid,
    origin: &str,
) -> Result<(), ApiError> {
    if let Device::Desktop { id, app } = &tx.session.device {
        if app != "photos" {
            return Err(Error::Scope.into());
        }
        let (device, csrf) = (*id, tx.session.csrf.clone());
        sqlx::query("SELECT lumen_bind_desktop_task($1,$2,$3,$4)")
            .bind(task)
            .bind(device)
            .bind(csrf)
            .bind(origin)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    Ok(())
}

/// Mobile producers keep their reviewed admission: live `photos` and `tasks` grants, checked
/// again before commit with the current-session clock of the result reader.
async fn mobile(tx: &mut RequestTransaction, origin: &str) -> Result<(), ApiError> {
    mobile_grants(tx, origin, &["photos", "tasks"]).await
}

/// The reviewed Mobile route grants (always including `tasks`) and the live current session.
pub async fn mobile_grants(
    tx: &mut RequestTransaction,
    origin: &str,
    areas: &[&str],
) -> Result<(), ApiError> {
    if let Device::Desktop { id, app } = &tx.session.device {
        let (id, app) = (*id, app.clone());
        if app != "photos"
            || tx
                .project_resource_grants()
                .await?
                .is_none_or(|caps| !areas.iter().all(|area| caps.iter().any(|cap| cap == area)))
        {
            return Err(Error::Scope.into());
        }
        return crate::task_access::app_reader(tx, id, &app, origin).await;
    }
    let Device::Mobile(device) = tx.session.device else {
        return Ok(());
    };
    for &area in areas {
        sqlx::query("SELECT lumen_lock_mobile($1,$2)")
            .bind(device)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben."))?;
    }
    task_read::check_reader_area(tx, origin, "tasks").await
}

async fn source(tx: &mut RequestTransaction, id: Uuid) -> Result<sqlx::postgres::PgRow, ApiError> {
    photo_catalog::original(tx, id).await?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM files WHERE id=$1").bind(id).fetch_one(tx.connection()).await?;
    if !row.try_get::<bool, _>("can_write")? {
        return Err(WRITE);
    }
    let owner = Owner::row(&row)?;
    for lock in [
        format!("task-user:{}", tx.session.id),
        format!("task-space:{}", owner.key()),
        format!("task-owner:{}", owner.key()),
        owner.key(),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(lock)
            .execute(tx.connection())
            .await?;
    }
    let sql = format!(
        "SELECT (f.data_owner).user_id AS owner,(f.data_owner).project_id AS project,f.name,f.mime,f.revision,lumen_data_role(f.data_owner) IN ('manager','editor') AS can_write FROM files f WHERE f.id=$2 AND {ELIGIBLE} FOR SHARE OF f"
    );
    let row = sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.",
        ))?;
    if !row.try_get::<bool, _>("can_write")? {
        return Err(WRITE);
    }
    Ok(row)
}

async fn latest_preview(
    tx: &mut RequestTransaction,
    id: Uuid,
    active_only: bool,
) -> Result<Option<Uuid>, ApiError> {
    sqlx::query_scalar(include_str!("photo_latest_preview.sql"))
        .bind(id)
        .bind(active_only)
        .fetch_optional(tx.connection())
        .await
        .map_err(Into::into)
}

pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    let mut access = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    mobile(&mut access, db.origin()).await?;
    access.commit().await?;
    let prepare = uri.path().ends_with("/prepare");
    let job = if uri.path().starts_with("/api/photos/discover/analyze/") {
        PhotoJob::Analyze
    } else if uri.path().ends_with("/variants") {
        PhotoJob::Edit
    } else if uri.path().ends_with("/text") {
        PhotoJob::Ocr
    } else {
        PhotoJob::Preview
    };
    let id = uri
        .path()
        .strip_prefix("/api/photos/discover/analyze/")
        .or_else(|| uri.path().strip_prefix("/api/photos/"))
        .and_then(|s| s.split('/').next())
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(
            request.into_body(),
            if job == PhotoJob::Edit { 262144 } else { 8192 },
        ),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let recipe = if job == PhotoJob::Edit {
        Some(crate::photo_recipe::stored(&body["recipe"])?)
    } else {
        None
    };
    let revision = if prepare {
        Some(drive_edit::revision(&body)?)
    } else {
        None
    };
    let key = if prepare {
        format!("photo-prepare-v1:{id}")
    } else {
        format!(
            "{}:{}",
            if job == PhotoJob::Edit {
                "photo-edit"
            } else if job == PhotoJob::Analyze {
                "photo-analyze"
            } else if job == PhotoJob::Ocr {
                "photo-ocr"
            } else {
                "photo"
            },
            drive_edit::id(&body, "request_id")?.ok_or_else(invalid)?
        )
    };
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    mobile(&mut tx, db.origin()).await?;
    if !prepare {
        task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    }
    let row = source(&mut tx, id).await?;
    let owner = Owner::row(&row)?;
    if job != PhotoJob::Preview && row.try_get::<&str, _>("mime")?.starts_with("video/") {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Diese Aktion benötigt ein Standbild. Videos können in Photos abgespielt werden.",
        ));
    }
    let current_revision = i64::from(row.try_get::<i32, _>("revision")?);
    if revision.is_some_and(|v| v != current_revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Foto wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    if prepare {
        let ready: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM photos WHERE file_id=$1 AND thumbnail_id IS NOT NULL)",
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
        if ready {
            mobile(&mut tx, db.origin()).await?;
            tx.commit().await?;
            return Ok(Json(json!({"ready":true,"task":null})));
        }
    }
    let existing: Option<Uuid> = if job == PhotoJob::Preview {
        let actor = tx.session.id;
        let replayed: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM tasks WHERE actor_id=$1 AND idempotency_key=$2)",
        )
        .bind(actor)
        .bind(&key)
        .fetch_one(tx.connection())
        .await?;
        if prepare || !replayed {
            latest_preview(&mut tx, id, !prepare).await?
        } else {
            None
        }
    } else if job == PhotoJob::Analyze {
        let replayed: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM tasks WHERE actor_id=$1 AND idempotency_key=$2)",
        )
        .bind(tx.session.id)
        .bind(&key)
        .fetch_one(tx.connection())
        .await?;
        if replayed {
            None
        } else {
            sqlx::query_scalar("SELECT id FROM tasks WHERE media_file=$1 AND kind='photo_analyze' AND state IN ('queued','running','paused','pause_requested') ORDER BY created DESC,id DESC LIMIT 1").bind(id).fetch_optional(tx.connection()).await?
        }
    } else {
        None
    };
    let task = if let Some(task) = existing {
        task
    } else {
        submit(
            &mut tx,
            Submission {
                job,
                owner: &owner,
                photo: id,
                name: row.try_get("name")?,
                key: &key,
                origin: db.origin(),
                background: false,
                recipe: recipe.as_ref(),
                prompt: None,
            },
        )
        .await?
    };
    let result = if prepare {
        let task = sqlx::query_scalar::<_, SqlJson<Value>>(
            "SELECT jsonb_build_object('id',id,'state',state,'error',error) FROM tasks WHERE id=$1",
        )
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
        json!({"ready":false,"task":task.0})
    } else {
        public(&mut tx, task, db.origin()).await?
    };
    mobile(&mut tx, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub async fn import_start(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = request
        .uri()
        .path()
        .strip_prefix("/api/photos/imports/")
        .and_then(|v| v.strip_suffix("/start"))
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let headers = request.headers().clone();
    let initial = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    initial.commit().await?;
    let raw = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    let key = format!(
        "photo-import:{}",
        drive_edit::id(&body, "request_id")?.ok_or_else(invalid)?
    );
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        // Python order: the tasks reader check, the manifest, then the Mobile job-kind refusal.
        task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
        manifest(&mut tx, id).await?;
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Auftrag ist für mobile Geräte nicht freigegeben.",
        ));
    }
    task_read::check_reader(&mut tx, db.origin()).await?;
    let partial = drive_edit::boolean(&body, "finish_partial", Some(false))?;
    let owner = import_source(&mut tx, id).await?;
    let task = submit(
        &mut tx,
        Submission {
            job: PhotoJob::Import,
            owner: &owner,
            photo: id,
            name: "",
            key: &key,
            origin: db.origin(),
            background: false,
            recipe: None,
            prompt: None,
        },
    )
    .await?;
    if partial {
        sqlx::query(
            "UPDATE photo_imports SET partial_task=$2 WHERE id=$1 AND uploader=lumen_uid()",
        )
        .bind(id)
        .bind(task)
        .execute(tx.connection())
        .await?;
    }
    let result = public(&mut tx, task, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// The import manifest with its writable data owner (former `photo_import.manifest(write=True)`).
pub(crate) async fn manifest(tx: &mut RequestTransaction, id: Uuid) -> Result<Owner, ApiError> {
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) AS can_write FROM photo_imports WHERE id=$1").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Import nicht gefunden."))?;
    if !row.try_get::<bool, _>("can_write")? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist schreibgeschützt.",
        ));
    }
    Owner::row(&row)
}

pub(crate) async fn import_source(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Owner, ApiError> {
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let owner = manifest(tx, id).await?;
    for key in [
        format!("task-user:{}", tx.session.id),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    let row=sqlx::query("SELECT source_id,source_path,source_device,source_inode,folder_id,album_id,parts FROM photo_imports WHERE id=$1 AND NOT abandoned AND data_owner=$2::text::lumen_data_owner FOR UPDATE").bind(id).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Import nicht gefunden."))?;
    let copying:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_import_items WHERE import_id=$1 AND state IN ('pending','failed'))").bind(id).fetch_one(tx.connection()).await?;
    let delivery = row.try_get::<Option<i64>, _>("parts")?.is_some();
    if copying || delivery {
        let mut folder: Option<Uuid> = row.try_get("folder_id")?;
        if folder.is_none() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Import hat noch kein Photos-Verzeichnis. Bitte eine neue Importvorschau erstellen.",
            ));
        }
        let mut album = row.try_get("album_id")?;
        if delivery {
            album = crate::photo_import::existing_album(tx, album).await?;
        }
        if crate::photo_import::destination(tx, &mut folder, album).await? != owner {
            return Err(WRITE);
        }
        if delivery {
            tx.photo_import_storage_name(id).await?;
            return Ok(owner);
        }
        let origin = crate::photo_import::source(tx, row.try_get("source_id")?).await?;
        let path: String = row.try_get("source_path")?;
        let device: i64 = row.try_get("source_device")?;
        let inode: i64 = row.try_get("source_inode")?;
        tokio::task::spawn_blocking(move || {
            let fd = origin.open(&path)?;
            let stat = rustix::fs::fstat(&fd).map_err(|_| crate::access::Error::Database)?;
            if i64::try_from(stat.st_dev).ok() != Some(device)
                || i64::try_from(stat.st_ino).ok() != Some(inode)
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Importquelle wurde geändert. Bitte Vorschau neu erstellen.",
                ));
            }
            Ok::<_, ApiError>(())
        })
        .await
        .map_err(|_| Error::Database)??;
        tx.photo_import_storage_name(id).await?;
    }
    Ok(owner)
}

pub async fn compare(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let mut initial = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    mobile(&mut initial, db.origin()).await?;
    initial.commit().await?;
    let raw = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    let request = drive_edit::id(&body, "request_id")?.ok_or_else(invalid)?;
    let prefix = format!("photo-compare-v1:{request}:account:");
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    mobile(&mut tx, db.origin()).await?;
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{actor}"))
        .execute(tx.connection())
        .await?;
    let previous:Vec<Uuid>=sqlx::query_scalar("SELECT id FROM tasks WHERE actor_id=$1 AND starts_with(idempotency_key,$2) ORDER BY created,id").bind(actor).bind(&prefix).fetch_all(tx.connection()).await?;
    let mut tasks = previous;
    if tasks.is_empty() {
        let sql = format!(
            "SELECT f.id FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE lumen_data_role(f.data_owner) IN ('manager','editor') AND {LISTED} AND coalesce(p.metadata->>'comparison_version','')!='1' AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND starts_with(t.idempotency_key,'photo-compare-v1:')) AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_process' AND t.state IN ('queued','running','paused','pause_requested')) ORDER BY f.created DESC,f.id DESC LIMIT 10"
        );
        let chosen: Vec<Uuid> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
            .bind(mimes())
            .fetch_all(tx.connection())
            .await?;
        for photo in chosen {
            let row = source(&mut tx, photo).await?;
            let owner = Owner::row(&row)?;
            let name: &str = row.try_get("name")?;
            let key = format!("{prefix}{photo}");
            let prompt = format!("Fotovergleich vorbereiten: {name}");
            tasks.push(
                submit(
                    &mut tx,
                    Submission {
                        job: PhotoJob::Preview,
                        owner: &owner,
                        photo,
                        name,
                        key: &key,
                        origin: db.origin(),
                        background: false,
                        recipe: None,
                        prompt: Some(&prompt),
                    },
                )
                .await?,
            );
        }
    }
    let mut result = Vec::new();
    for id in tasks {
        task_read::result_area(&mut tx, id, db.origin(), "tasks").await?;
        let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t)-'data_owner'-'owner_user_id'-'owner_project_id'-'photo_background' FROM tasks t WHERE id=$1").bind(id).fetch_one(tx.connection()).await?;
        result.push(crate::drive::public_row(row));
    }
    mobile(&mut tx, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}

/// The publisher already holds the task and writable owner. Never wait for a
/// concurrent manual submission in the opposite lock order. Leave retries on
/// their file, so a successful retry remains newer than its last failure.
pub(crate) async fn advance(
    tx: &mut RequestTransaction,
    task: &Value,
    source: Uuid,
    identity: Uuid,
    generation: i32,
    part: Part,
) -> Result<Option<Uuid>, ApiError> {
    let owner = crate::photo_publish::owner(task)?;
    let actor = tx.session.id;
    let job = PhotoJob::automatic(part);
    for key in [
        format!("task-user:{actor}"),
        format!("task-owner:{}", owner.key()),
        owner.key(),
    ] {
        if !sqlx::query_scalar::<_, bool>(
            "SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))",
        )
        .bind(key)
        .fetch_one(tx.connection())
        .await?
        {
            return Ok(None);
        }
    }
    let sql = crate::photo_producer::with_history(include_str!("photo_next.sql"), "$5");
    let Some((photo, name)) = sqlx::query_as::<_, (Uuid, String)>(sqlx::AssertSqlSafe(sql))
        .persistent(false)
        .bind(mimes())
        .bind(source)
        .bind(owner.0)
        .bind(owner.1)
        .bind(part.key())
        .bind(identity)
        .bind(job.kind())
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(None);
    };
    let prompt = job.prompt(&name);
    let title = crate::english::say(crate::english::chosen(tx).await?, &prompt)
        .chars()
        .take(100)
        .collect::<String>();
    let key = task["idempotency_key"].as_str().ok_or(CONFLICT)?;
    let hash = fingerprint(&Submission {
        job,
        owner: &owner,
        photo,
        name: &name,
        key,
        origin: "",
        background: true,
        recipe: None,
        prompt: None,
    });
    let moved=sqlx::query("UPDATE tasks SET media_file=$1,prompt=$2,title=$3,request_hash=$4,result='',updated=now(),revision=revision+1
        WHERE id=$5 AND generation=$6 AND media_file=$7 AND photo_background AND actor_id=lumen_uid()
          AND state='running' AND lease_until>clock_timestamp()")
        .bind(photo).bind(prompt).bind(title).bind(hash).bind(identity).bind(generation).bind(source)
        .execute(tx.connection()).await?;
    if moved.rows_affected() != 1 {
        return Err(CONFLICT);
    }
    drive_edit::event(
        tx,
        &owner,
        "task.changed",
        json!({"id":identity,"state":"running"}),
    )
    .await?;
    Ok(Some(photo))
}

pub(crate) async fn background(
    db: &Database,
    id: Uuid,
    actor: Uuid,
    part: Part,
) -> Result<bool, ApiError> {
    let mut tx = db.begin_photo_background(id, actor).await?;
    let row = source(&mut tx, id).await?;
    if !row.try_get::<&str, _>("mime")?.starts_with("image/") {
        return Ok(false);
    }
    let owner = Owner::row(&row)?;
    let sql = crate::photo_producer::with_history(
        "SELECT EXISTS(SELECT FROM files f JOIN photo_libraries library ON library.data_owner=f.data_owner
         {history} WHERE f.id=$1 AND library.enabled AND {due})",
        "$2",
    );
    let due: bool = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(id)
        .bind(part.key())
        .fetch_one(tx.connection())
        .await?;
    if !due {
        return Ok(false);
    }
    let task = submit(
        &mut tx,
        Submission {
            job: PhotoJob::automatic(part),
            owner: &owner,
            photo: id,
            name: row.try_get("name")?,
            key: &format!("photo-auto:{}", Uuid::new_v4()),
            origin: db.origin(),
            background: true,
            recipe: None,
            prompt: None,
        },
    )
    .await?;
    let automatic: bool = sqlx::query_scalar("SELECT photo_background FROM tasks WHERE id=$1")
        .bind(task)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
    tx.commit().await?;
    Ok(automatic)
}

async fn public(tx: &mut RequestTransaction, id: Uuid, origin: &str) -> Result<Value, ApiError> {
    let bound = task_read::result_area(tx, id, origin, "tasks").await?;
    let value = task_read::public_row(tx, id, bound).await?;
    task_read::result_area(tx, id, origin, "tasks").await?;
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn request_hash_matches_python_owner_tuple_and_unicode_vectors() {
        let owner = Owner(Uuid::from_u128(1), None);
        let photo = Uuid::from_u128(2);
        let key = format!("photo:{}", Uuid::from_u128(3));
        let request = Submission {
            job: PhotoJob::Preview,
            owner: &owner,
            photo,
            name: "Été 😀.png",
            key: &key,
            origin: "",
            background: false,
            recipe: None,
            prompt: None,
        };
        assert_eq!(
            fingerprint(&request),
            "20a0d117fa0823304db8a50552ee61681eceee2082a498c8347ac9613ff06376"
        );
        let project = Owner(owner.0, Some(Uuid::from_u128(4)));
        let project_request = Submission {
            owner: &project,
            ..request
        };
        assert_eq!(
            fingerprint(&project_request),
            "aa5dbdba9e0d79121efd39088d1bdd4edac9dbb9b9692f97a1338add52ed0d60"
        );
    }
}
