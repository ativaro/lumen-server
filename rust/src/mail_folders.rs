use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

// Leave database capacity for the authority check after network I/O.
pub(crate) static PROVIDER_IO: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);

pub(crate) async fn account(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<(Value, Value), ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let query = if write {
        "SELECT to_jsonb(a)||jsonb_build_object('data_owner',lumen_data_key(a.data_owner)) FROM mail_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE"
    } else {
        "SELECT to_jsonb(a)||jsonb_build_object('data_owner',lumen_data_key(a.data_owner)) FROM mail_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Mailkonto nicht gefunden."))?
        .0;
    let cfg=service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?).map_err(|_|ApiError(StatusCode::LOCKED,"Der Dienstschlüssel fehlt. Bitte die vollständige Serversicherung wiederherstellen."))?;
    if [
        "id",
        "user_id",
        "data_owner",
        "imap_target",
        "smtp_target",
        "address",
    ]
    .iter()
    .any(|key| cfg[key] != row[key])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Zuordnung dieses Mailkontos ist ungültig.",
        ));
    }
    if cfg["auth_provider"].as_str().unwrap_or("") != row["auth_provider"].as_str().unwrap_or("") {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ungültige Anmeldemethode des Mailkontos.",
        ));
    }
    Ok((row, cfg))
}

pub(crate) async fn state(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Value, Value), ApiError> {
    let (row, cfg) = account(tx, id, false).await?;
    let target = row["imap_target"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let target:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM mail_targets t WHERE id=$1 AND protocol='imap' AND NOT revoked FOR SHARE").bind(target).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok((
        row,
        cfg,
        target
            .ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Mailziel ist nicht freigegeben.",
            ))?
            .0,
    ))
}

pub(crate) async fn folders(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (tx, _, result) = request(&db, &headers, id, Read::Folders).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) enum Read {
    Folders,
    Headers(crate::mail_transport::HeaderPage),
    Search(crate::inbox_search::Search),
    Scan(crate::mail_transport::HeaderScan),
    Message(crate::mail_transport::MessagePage),
    Messages(Vec<crate::mail_transport::MessagePage>),
    Change(crate::mail_transport::Change),
    Attachment(crate::mail_transport::AttachmentPage),
}

pub(crate) async fn request(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
    operation: Read,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    request_as(db, Principal::Inbox(headers), id, operation).await
}

#[derive(Clone, Copy)]
pub(crate) enum Principal<'a> {
    Inbox(&'a HeaderMap),
    InboxProject(&'a HeaderMap, Uuid),
    Code(&'a HeaderMap, crate::project_code::ActionSource),
    /// The native clock acting as a background run's owner and stored device grant.
    CodeClock(
        Uuid,
        Option<(Uuid, bool)>,
        crate::project_code::ActionSource,
    ),
    /// A background reader acting as the account itself.
    Actor(Uuid),
    /// A task-bound or paired tool call; every transaction proves its receipt and grant again.
    Tool(&'a [u8]),
    /// A paired device with its bearer token; every transaction proves its `inbox` grant again.
    Paired(crate::access::McpIdentity),
    /// A tool call whose own transaction has ended: it is proven again before every transaction,
    /// which then reads as the call's owner and holds no lock on its task.
    Call(&'a [u8]),
}
impl Principal<'_> {
    pub(crate) async fn begin(&self, db: &Database) -> Result<RequestTransaction, ApiError> {
        match self {
            Self::Code(headers, source) => {
                let scope = if source.project.is_some() {
                    Scope::Area("projects")
                } else {
                    Scope::Profile
                };
                let mut tx = db.begin(headers, &Method::GET, scope).await?;
                source.check(&mut tx).await?;
                Ok(tx)
            }
            Self::CodeClock(owner, device, source) => {
                let mut tx = db.mcp_actor(*owner).await?;
                if let Some((device, bound)) = device {
                    tx.clock_device(*device, *bound).await?;
                }
                source.check(&mut tx).await?;
                Ok(tx)
            }
            Self::Inbox(headers) => Ok(db
                .begin(headers, &Method::GET, Scope::Area("inbox"))
                .await?),
            Self::InboxProject(headers, project) => {
                let mut tx = db
                    .begin(headers, &Method::GET, Scope::Area("inbox"))
                    .await?;
                crate::mail_copy::project(&mut tx, *project).await?;
                Ok(tx)
            }
            Self::Paired(caller) => Ok(caller.begin(db, Some("inbox")).await?),
            Self::Tool(proof) => {
                let (mut call, _) = crate::tool::authorize(db, proof).await?;
                // Boxed: the workflow fence may itself read mail for a saved Code step.
                Box::pin(call.workflow(db)).await?;
                Ok(call.request)
            }
            Self::Call(proof) => {
                let (call, _) = crate::tool::authorize(db, proof).await?;
                let actor = call.request.session.id;
                call.finish().await?;
                Ok(db.mcp_actor(actor).await?)
            }
            Self::Actor(actor) => Ok(db.mcp_actor(*actor).await?),
        }
    }
}

pub(crate) async fn request_as(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    let tx = principal.begin(db).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    let channel = if matches!(&operation, Read::Attachment(_)) {
        "mail-attachment"
    } else {
        "mail"
    };
    // One mailbox request per person at a time. What they ask for in the app waits its turn behind the background
    // sync or their previous click, as long as one read may take; tools, jobs and a second download hear it at once.
    let waits =
        channel == "mail" && matches!(principal, Principal::Inbox(_) | Principal::InboxProject(..));
    let until = tokio::time::Instant::now() + Duration::from_secs(if waits { 30 } else { 0 });
    let (_slot, _guard, row, cfg, target) = loop {
        let slot = tokio::time::timeout(Duration::from_secs(5), PROVIDER_IO.acquire())
            .await
            .map_err(|_| {
                ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Die Postfächer sind gerade ausgelastet. Bitte erneut versuchen.",
                )
            })?
            .map_err(|_| invalid())?;
        let mut tx = principal.begin(db).await?;
        let (row, cfg, target) = state(&mut tx, id).await?;
        tx.commit().await?;
        if let Some(guard) = db.source_read_guard(channel, actor).await? {
            break (slot, guard, row, cfg, target);
        }
        if tokio::time::Instant::now() >= until {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Eine Postfachanfrage läuft bereits.",
            ));
        }
        drop(slot);
        tokio::time::sleep(Duration::from_millis(200)).await;
    };
    let provider = cfg["auth_provider"].as_str().unwrap_or("");
    let password = if provider.is_empty() {
        cfg["password"].as_str().ok_or_else(invalid)?.to_owned()
    } else {
        let mut tx = principal.begin(db).await?;
        let (current, _, current_target) = state(&mut tx, id).await?;
        if current["config_cipher"] != row["config_cipher"] || current_target != target {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
            ));
        }
        let token = crate::mail_oauth::access_token(&mut tx, id, provider, &target).await?;
        tx.commit().await?;
        token
    };
    let username = cfg["username"].as_str().ok_or_else(invalid)?;
    let mut held = if matches!(&operation, Read::Change(_)) {
        Some(principal.begin(db).await?)
    } else {
        None
    };
    if let Some(tx) = held.as_mut() {
        let (current, _, current_target) = state(tx, id).await?;
        if current["config_cipher"] != row["config_cipher"] || current_target != target {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
            ));
        }
    }
    let result = match operation {
        Read::Folders => {
            crate::mail_transport::folders(&target, username, &password, !provider.is_empty())
                .await?
        }
        Read::Search(options) => {
            crate::mail_transport::search(
                &target,
                username,
                &password,
                !provider.is_empty(),
                options,
            )
            .await?
        }
        Read::Scan(options) => {
            crate::mail_transport::scan(&target, username, &password, !provider.is_empty(), options)
                .await?
        }
        Read::Headers(page) => {
            crate::mail_transport::headers(&target, username, &password, !provider.is_empty(), page)
                .await?
        }
        Read::Attachment(page) => {
            let check = || async {
                let mut tx = principal.begin(db).await?;
                let (current, _, current_target) = state(&mut tx, id).await?;
                if current["config_cipher"] != row["config_cipher"] || current_target != target {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die Kontoanbindung wurde geändert.",
                    ));
                }
                tx.commit().await?;
                Ok(())
            };
            crate::mail_transport::attachment(
                &target,
                username,
                &password,
                !provider.is_empty(),
                page,
                check,
            )
            .await?
        }
        Read::Change(value) => {
            crate::mail_transport::change(&target, username, &password, !provider.is_empty(), value)
                .await?
        }
        Read::Message(page) => {
            crate::mail_transport::message(&target, username, &password, !provider.is_empty(), page)
                .await?
        }
        Read::Messages(pages) => Value::Array(
            crate::mail_transport::messages(
                &target,
                username,
                &password,
                !provider.is_empty(),
                &pages,
            )
            .await?,
        ),
    };
    let mut tx = match held {
        Some(tx) => tx,
        None => principal.begin(db).await?,
    };
    let (current, _, current_target) = state(&mut tx, id).await?;
    if current["config_cipher"] != row["config_cipher"] || current_target != target {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
        ));
    }
    Ok((tx, current, result))
}

/// A read whose messages are remembered for later reference.
pub(crate) async fn fetch(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
) -> Result<(Value, Value), ApiError> {
    let (mut tx, row, mut result) = request_as(db, principal, id, operation).await?;
    if result["messages"].is_array() {
        crate::mail_messages::remember(
            &mut tx,
            id,
            result["messages"].as_array_mut().ok_or_else(invalid)?,
        )
        .await?;
    } else {
        let proof = crate::mail_messages::remember_source(&mut tx, id, &mut result).await?;
        result["reference_metadata_sha256"] = json!(proof);
    }
    tx.commit().await?;
    Ok((row, result))
}
