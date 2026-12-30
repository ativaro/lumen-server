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

// A read inside an open transaction keeps a database connection while a provider answers and takes one of these, so
// that a silent provider leaves the pool the rest. A plain mail or calendar read keeps none and takes none; mail
// changes have their own bound.
pub(crate) static PROVIDER_IO: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);
tokio::task_local! {
    /// Set for the run of one tool: the seconds a read in it waits for a busy mailbox. Most tools end after 20 s
    /// (`tool_dispatch::mode`) and wait half of that (`tool::execute_with`), so that the run hears that it is busy; a
    /// draft has its own process and time (`inbox_draft_tool::run`).
    pub(crate) static IN_TOOL_RUN: u64;
}

/// Lumen's own limits, not the provider's: the mailbox is being read, or every place is taken. Nothing was asked.
pub(crate) const RUNNING: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Eine Postfachanfrage läuft bereits.",
);
const CROWDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Postfächer sind gerade ausgelastet. Bitte erneut versuchen.",
);

pub(crate) fn own_limit(error: &ApiError) -> bool {
    error.1 == RUNNING.1 || error.1 == CROWDED.1
}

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
        "service_id",
    ]
    .iter()
    .any(|key| cfg[key] != row[key])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Zuordnung dieses Mailkontos ist ungültig.",
        ));
    }
    if crate::inbox_bridge::is_managed(&row) {
        crate::inbox_bridge::binding(&row)?;
    }
    if cfg.get("bridge") != row["preferences"].get("bridge") {
        return Err(crate::inbox_bridge::MANAGED);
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
    if crate::mail_google::connection(&row).is_some() {
        return Ok((row, cfg, Value::Null));
    }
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

pub async fn folders(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (tx, _, result) = request(&db, &headers, id, Read::Folders).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub enum Read {
    Folders,
    Headers(crate::mail_transport::HeaderPage),
    Search(crate::inbox_search::Search),
    Scan(crate::mail_transport::HeaderScan),
    Message(crate::mail_transport::MessagePage),
    /// The whole conversation of one mail, asked only of a mailbox a connection carries.
    Thread(crate::mail_transport::MessagePage),
    /// The look Lumen takes on its own, asked only of a mailbox a connection carries.
    Recent(crate::mail_google::Recent),
    Messages(Vec<crate::mail_transport::MessagePage>),
    Attachment(crate::mail_transport::AttachmentPage),
    /// Whether the sender of one mail is checked (`mail_sender`): needs the original.
    Original(crate::mail_transport::MessagePage),
}

pub async fn request(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
    operation: Read,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    request_as(db, Principal::Inbox(headers), id, operation).await
}

#[derive(Clone, Copy)]
pub enum Principal<'a> {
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
    /// An actor whose caller keeps a transaction open while this is read: it waits only a few seconds for its turn,
    /// since an open transaction may only idle for 15 seconds.
    Held(Uuid),
    /// The background sync acting as the account itself (`crate::due_work`): it holds the mailbox's place already
    /// and bounds how many it reads at once.
    Sync(Uuid),
    /// A task-bound or paired tool call; every transaction proves its receipt and grant again.
    Tool(&'a [u8]),
    /// A paired device with its bearer token; every transaction proves its `inbox` grant again.
    Paired(crate::access::McpIdentity),
    /// A tool call whose own transaction has ended: it is proven again before every transaction,
    /// which then reads as the call's owner and holds no lock on its task.
    Call(&'a [u8]),
}
impl Principal<'_> {
    pub async fn begin(&self, db: &Database) -> Result<RequestTransaction, ApiError> {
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
                call.pause().await?;
                Ok(db.mcp_actor(actor).await?)
            }
            Self::Actor(actor) | Self::Held(actor) | Self::Sync(actor) => {
                Ok(db.mcp_actor(*actor).await?)
            }
        }
    }
}

/// The turn of one read of a mailbox: its provider place, the guard, and the account as it stood when both were taken.
pub(crate) struct Turn {
    _slot: Option<tokio::sync::SemaphorePermit<'static>>,
    _guard: Option<crate::access::ReadGuard>,
    actor: Uuid,
    row: Value,
    cfg: Value,
    target: Value,
}

impl Turn {
    /// The person and her connection, where a connection carries this mailbox.
    pub(crate) fn connected(&self) -> Option<(Uuid, Uuid)> {
        crate::mail_google::connection(&self.row).map(|service| (self.actor, service))
    }
}

pub async fn request_as(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    let channel = match &operation {
        Read::Attachment(_) => "mail-attachment",
        // Its own turn: a large original must not keep the person's next click waiting.
        Read::Original(_) => "mail-check",
        _ => "mail",
    };
    crate::held::network();
    let turn = turn(db, principal, id, channel).await?;
    request_in(db, principal, id, operation, &turn).await
}

/// Waits for the turn with nothing held. A caller that keeps a transaction across the read takes it first.
pub(crate) async fn turn(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    channel: &str,
) -> Result<Turn, ApiError> {
    let tx = principal.begin(db).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    // One request per mailbox at a time, and one download per person. A read waits its turn behind the background
    // sync or an earlier read, as long as one read may take: from the app, a device, a tool or a job alike. A second
    // download hears it at once. The sync holds the mailbox's place itself and reads within its own bound.
    let place = if channel == "mail-attachment" {
        actor
    } else {
        id
    };
    let sync = matches!(principal, Principal::Sync(_));
    let seconds = match principal {
        Principal::Held(_) => 5,
        _ if channel == "mail" && !sync => IN_TOOL_RUN.try_with(|s| *s).unwrap_or(30),
        _ if channel == "mail-check" => 10,
        _ => 0,
    };
    let until = tokio::time::Instant::now() + Duration::from_secs(seconds);
    loop {
        let slot = if !matches!(principal, Principal::Held(_)) {
            None
        } else {
            let slot = tokio::time::timeout(Duration::from_secs(5), PROVIDER_IO.acquire())
                .await
                .map_err(|_| CROWDED)?
                .map_err(|_| invalid())?;
            Some(slot)
        };
        let mut tx = principal.begin(db).await?;
        let (row, cfg, target) = state(&mut tx, id).await?;
        if crate::account_sign_in::moved(&row) {
            return Err(crate::account_sign_in::MOVED);
        }
        tx.commit().await?;
        let guard = if sync {
            None
        } else {
            db.source_read_guard(channel, place).await?
        };
        if sync || guard.is_some() {
            return Ok(Turn {
                _slot: slot,
                _guard: guard,
                actor,
                row,
                cfg,
                target,
            });
        }
        if tokio::time::Instant::now() >= until {
            return Err(RUNNING);
        }
        drop(slot);
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

/// The password or token of the account of this turn, read with nothing left open.
async fn secret(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    turn: &Turn,
) -> Result<String, ApiError> {
    let Turn {
        actor,
        row,
        cfg,
        target,
        ..
    } = turn;
    let provider = cfg["auth_provider"].as_str().unwrap_or("");
    if provider.is_empty() {
        // A password the server turned down is not sent again until she gives a new one or checks the connection.
        let mut tx = Principal::Actor(*actor).begin(db).await?;
        crate::account_sign_in::check(&mut tx, crate::mail_oauth::Store::Mail, id).await?;
        tx.commit().await?;
        return Ok(cfg["password"].as_str().ok_or_else(invalid)?.to_owned());
    }
    // As the account's owner, whom the turn has proven: the principal's own check follows, before the token is used.
    let owner = Principal::Actor(*actor);
    crate::mail_oauth::renew(db, owner, crate::mail_oauth::Store::Mail, id).await?;
    let mut tx = principal.begin(db).await?;
    let (current, _, current_target) = state(&mut tx, id).await?;
    if current["config_cipher"] != row["config_cipher"] || current_target != *target {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
        ));
    }
    let token = crate::mail_oauth::access_token(&mut tx, id, provider, target).await?;
    tx.commit().await?;
    Ok(token)
}

/// The mail server turned the password down: the account is marked. Not one over the local Proton bridge, which
/// refuses too while it is signed out or starting.
async fn refused(db: &Database, id: Uuid, turn: &Turn, error: ApiError) -> ApiError {
    if !crate::account_sign_in::is_ended(&error) {
        return error;
    }
    if !turn.row["preferences"]["bridge"].is_null() {
        return ApiError(
            StatusCode::BAD_GATEWAY,
            "Das Postfach konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit.",
        );
    }
    crate::account_sign_in::ended(
        db,
        turn.actor,
        crate::mail_oauth::Store::Mail,
        id,
        turn.row["config_cipher"].as_str().unwrap_or_default(),
    )
    .await;
    error
}

/// The signed-in session of one change. Signing in waits for the server with nothing held.
pub(crate) async fn sign_in(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    turn: &Turn,
) -> Result<crate::mail_transport::Mailbox, ApiError> {
    match connect(db, principal, id, turn).await {
        Ok(session) => Ok(session),
        Err(error) => Err(refused(db, id, turn, error).await),
    }
}

/// The session of a watch (`worker::mail_watch`). A refusal is not judged here: a server may turn a further connection
/// down. The sync reads the mailbox and judges.
pub(crate) async fn watching(
    db: &Database,
    actor: Uuid,
    id: Uuid,
) -> Result<crate::mail_transport::Mailbox, ApiError> {
    let principal = Principal::Sync(actor);
    let turn = turn(db, principal, id, "mail").await?;
    connect(db, principal, id, &turn).await
}

async fn connect(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    turn: &Turn,
) -> Result<crate::mail_transport::Mailbox, ApiError> {
    let password = secret(db, principal, id, turn).await?;
    let username = turn.cfg["username"].as_str().ok_or_else(invalid)?;
    let oauth = !turn.cfg["auth_provider"].as_str().unwrap_or("").is_empty();
    crate::mail_transport::sign_in(&turn.target, username, &password, oauth).await
}

/// The change in that session. The account stays as it was signed in to until the caller commits.
pub(crate) async fn change_in(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    turn: &Turn,
    session: crate::mail_transport::Mailbox,
    change: crate::mail_transport::Change,
) -> Result<(RequestTransaction, Value), ApiError> {
    crate::held::network();
    let mut tx = principal.begin(db).await?;
    let (current, _, current_target) = state(&mut tx, id).await?;
    if current["config_cipher"] != turn.row["config_cipher"] || current_target != turn.target {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
        ));
    }
    let result = crate::mail_transport::change(session, change).await?;
    Ok((tx, result))
}

/// `request_as` in a turn already taken.
pub(crate) async fn request_in(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
    turn: &Turn,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    use crate::{account_read, mail_oauth::Store};
    let page = match &operation {
        Read::Scan(scan) => Some(&scan.page),
        Read::Headers(page) => Some(page),
        _ => None,
    };
    let first =
        page.is_some_and(|v| v.before.is_none() && v.search.is_empty() && v.folder == "INBOX");
    let list = page.is_some() || matches!(operation, Read::Recent(_));
    // Only what concerns the whole mailbox says how it stands: one folder that is gone does not.
    let report = first || matches!(operation, Read::Recent(_) | Read::Folders);
    let previous = &turn.row["read_check"];
    match read_in(db, principal, id, operation, turn).await {
        Ok((mut tx, row, value)) => {
            if list {
                let summary = if first {
                    account_read::headers(&value).ok()
                } else {
                    None
                };
                account_read::recovered(&mut tx, Store::Mail, id, previous, summary).await?;
            }
            Ok((tx, row, value))
        }
        Err(error) => {
            let error = refused(db, id, turn, error).await;
            if report {
                account_read::failed(db, turn.actor, Store::Mail, id, previous, &error).await;
            }
            Err(error)
        }
    }
}

async fn read_in(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
    turn: &Turn,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    // A connection carries this mailbox: Gmail answers in the same shapes.
    if let Some(service) = crate::mail_google::connection(&turn.row) {
        // It hands out ready text, never the original: nothing to check.
        if matches!(operation, Read::Original(_)) {
            let mut tx = principal.begin(db).await?;
            let (row, _, _) = state(&mut tx, id).await?;
            return Ok((tx, row, json!({"sender":null,"provider":true})));
        }
        return crate::mail_google::read(
            db, principal, id, operation, &turn.row, turn.actor, service,
        )
        .await;
    }
    let password = secret(db, principal, id, turn).await?;
    let Turn {
        row, cfg, target, ..
    } = turn;
    let provider = cfg["auth_provider"].as_str().unwrap_or("");
    let username = cfg["username"].as_str().ok_or_else(invalid)?;
    let result = match operation {
        Read::Folders => {
            crate::mail_transport::folders(target, username, &password, !provider.is_empty())
                .await?
        }
        Read::Search(options) => {
            crate::mail_transport::search(
                target,
                username,
                &password,
                !provider.is_empty(),
                options,
            )
            .await?
        }
        Read::Scan(options) => {
            crate::mail_transport::scan(target, username, &password, !provider.is_empty(), options)
                .await?
        }
        Read::Headers(page) => {
            crate::mail_transport::headers(target, username, &password, !provider.is_empty(), page)
                .await?
        }
        Read::Attachment(page) => {
            let check = || async {
                let mut tx = principal.begin(db).await?;
                let (current, _, current_target) = state(&mut tx, id).await?;
                if current["config_cipher"] != row["config_cipher"] || current_target != *target {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die Kontoanbindung wurde geändert.",
                    ));
                }
                tx.commit().await?;
                Ok(())
            };
            crate::mail_transport::attachment(
                target,
                username,
                &password,
                !provider.is_empty(),
                page,
                check,
            )
            .await?
        }
        Read::Message(page) => {
            crate::mail_transport::message(target, username, &password, !provider.is_empty(), page)
                .await?
        }
        Read::Original(page) => {
            let own: Vec<String> = [row["address"].as_str(), Some(username)]
                .into_iter()
                .flatten()
                .map(str::to_owned)
                .collect();
            match crate::mail_transport::original(
                target,
                username,
                &password,
                !provider.is_empty(),
                page,
            )
            .await?
            {
                // Asked and answered before the transaction below: the DNS is the network too.
                Some((raw, arrived)) => crate::mail_sender::check(&raw, arrived, &own).await,
                None => json!({"sender":null}),
            }
        }
        // Lumen links the conversation of an IMAP mail from its own records; its new mail the sync sees by number.
        Read::Thread(_) | Read::Recent(_) => return Err(invalid()),
        Read::Messages(pages) => Value::Array(
            crate::mail_transport::messages(
                target,
                username,
                &password,
                !provider.is_empty(),
                &pages,
            )
            .await?,
        ),
    };
    let mut tx = principal.begin(db).await?;
    let (current, _, current_target) = state(&mut tx, id).await?;
    if current["config_cipher"] != row["config_cipher"] || current_target != *target {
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
