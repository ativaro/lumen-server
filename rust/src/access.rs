//! Existing sessions and paired devices. Object policies remain the caller's responsibility.
use std::{str::FromStr, time::Duration};

use axum::http::{HeaderMap, Method, StatusCode};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, PgPool, Postgres, Row, Transaction, postgres::PgPoolOptions};
use subtle::ConstantTimeEq;
use uuid::Uuid;

use crate::database_budget::{API_POOL, HELPER_POOL, RUNS, WORKER_POOL, WRITER_PLACES, WRITERS};

// backups-admin
mod backups_admin;
pub(crate) use backups_admin::{BackupStore, CatalogueFilter, Principal, Report, Snapshot, Target};
// auth: session creation, renewal, revocation, pairing, desktop apps and second factor.
pub mod auth_desktop;
pub mod auth_mobile;
pub mod auth_pairing;
pub mod auth_security;
pub mod auth_sessions;
pub use auth_security::password_link;
pub(crate) use auth_sessions::token as secret; // taskexec: bearer of a task-bound tool listener
pub use auth_sessions::trust_forwarding_proxy; // auth: login budget behind the gateway
mod calendar_sync;
pub(crate) mod chat_said; // chat_said: what waits for the words of a voice message
mod compose_pdf;
// devices: registry reads and capability-free paired routes.
mod devices;
mod document_index;
mod guests;
mod inbox_oauth;
mod inbox_sync;
mod mcp_paired;
pub(crate) mod meetings; // chat_meetings: guests and ended meetings // chat_guests: a guest's requests under their own role
pub use mcp_paired::{McpIdentity, PROGRAM_PREFIX};
mod photo_import;
mod photo_locked;
mod photo_producer;
mod photo_publish;
mod project;
mod push;
pub use push::hang_up;
pub(crate) use push::heard;
mod routine_jobs;
pub mod server_addresses;
mod share;
mod tool;
pub(crate) use tool::{
    ToolCall, Yes, confirmation_authority, current_routine, leased, outlives, unstopped,
};
pub(crate) use worker::StepLock;
mod transfer;
mod upload;
pub use upload::{Arriving, Room};
// vault: privileged Vault storage metadata
pub(crate) mod vault;
mod worker; // worker
// vault2: storage administration
mod storage_admin;

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Login,
    AccountChanged,
    Origin,
    Csrf,
    Device,
    Desktop,
    Scope,
    FileScope,
    MissingDeviceToken,
    InvalidDeviceToken,
    RevokedDeviceToken,
    DeviceCapability,
    Database,
    DatabaseFull,
}

impl Error {
    pub fn response(&self) -> (StatusCode, &'static str) {
        match self {
            Self::Login => (StatusCode::UNAUTHORIZED, "Bitte anmelden."),
            Self::AccountChanged => (
                StatusCode::PRECONDITION_FAILED,
                "Das Konto hat sich geändert. Bitte neu laden.",
            ),
            Self::Origin => (StatusCode::FORBIDDEN, "Ungültiger Ursprung."),
            Self::Csrf => (
                StatusCode::FORBIDDEN,
                "Ungültige Sitzungsbestätigung. Bitte neu laden.",
            ),
            Self::Device => (StatusCode::FORBIDDEN, "Die Gerätefreigabe wurde entzogen."),
            Self::Desktop => (
                StatusCode::FORBIDDEN,
                "Die App-Sitzung ist nicht mehr freigegeben.",
            ),
            Self::Scope => (
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für diese Sitzung nicht freigegeben.",
            ),
            Self::FileScope => (
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ),
            Self::MissingDeviceToken => (StatusCode::UNAUTHORIZED, "Geräteschlüssel fehlt."),
            Self::InvalidDeviceToken => (StatusCode::UNAUTHORIZED, "Gerät nicht verbunden."),
            Self::RevokedDeviceToken => (
                StatusCode::UNAUTHORIZED,
                "Gerät nicht verbunden oder Zugriff beendet.",
            ),
            Self::DeviceCapability => (
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ),
            // 503 like any database trouble: installed apps ask again only after it.
            Self::DatabaseFull => (
                StatusCode::SERVICE_UNAVAILABLE,
                "Auf dem Server ist kein Speicherplatz mehr frei. Die Serververwaltung muss Platz schaffen, dann bitte erneut versuchen.",
            ),
            Self::Database => (
                StatusCode::SERVICE_UNAVAILABLE,
                "Der Dienst ist vorübergehend nicht verfügbar.",
            ),
        }
    }
}

impl From<sqlx::Error> for Error {
    fn from(error: sqlx::Error) -> Self {
        crate::telemetry::database_failure(&error);
        // SQL errors can contain credentials, statements and personal values.
        match error.as_database_error() {
            // PostgreSQL says 53100 too where /dev/shm is too small for a parallel query: no disk is full then.
            Some(e)
                if e.code().as_deref() == Some("53100")
                    && !e.message().contains("shared memory segment") =>
            {
                Self::DatabaseFull
            }
            _ => Self::Database,
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Device {
    Browser,
    /// Local receipt-bound worker; never produced by an HTTP identity extractor.
    Worker,
    Mobile(Uuid),
    Desktop {
        id: Uuid,
        app: String,
    },
    Paired(Uuid),
}

impl Device {
    /// A window of one app of her desktop, which holds that app's area and nothing else. The chat window is none of
    /// these: it holds what its device holds, as her phone does, and passes where her phone passes.
    pub(crate) fn app_window(&self) -> Option<(Uuid, &str)> {
        match self {
            Self::Desktop { id, app } if app != "chat" => Some((*id, app)),
            _ => None,
        }
    }

    /// Her phone, or the chat window of her desktop: it holds what its device holds and passes where her phone
    /// passes, never further. Whatever keeps the phone out asks this, not `Mobile` alone
    /// (`tests/test_chat_window_like_phone.py`).
    pub fn phone_like(&self) -> bool {
        matches!(self, Self::Mobile(_))
            || matches!(self, Self::Desktop { app, .. } if app == "chat")
    }
}

pub struct Session {
    pub id: Uuid,
    pub name: String,
    pub email: String,
    pub admin: bool,
    pub csrf: String,
    pub device: Device,
    pub capabilities: Vec<String>,
}

/// Profile authenticates only; each caller must separately authorize access to app data.
#[derive(Clone, Copy)]
pub enum Scope<'a> {
    Profile,
    Area(&'a str),
    /// The file reader applies its object-specific Mobile/Inbox grant before returning data.
    File {
        inbox_copy: bool,
    },
}

pub struct RequestTransaction {
    pub session: Session,
    transaction: Transaction<'static, Postgres>,
    automation_origin: Vec<String>,
    pub(crate) tool_scope: Option<crate::subtask::ToolScope>,
    /// Turns elsewhere whose last open step this transaction closed along with another one
    /// (`acts::decline_dependents`): their conversations are woken once it is committed.
    pub(crate) closed: std::collections::HashSet<Uuid>,
    _held: crate::held::Held,
}

impl RequestTransaction {
    /// Whether this transaction is the person's own at her desktop: it began with her own key of the device
    /// (`Database::begin_seat`), or in an app session issued with it, within 30 days of her last confirmation of the
    /// device (`devices.confirmed_until`). The device token alone, which every program on the computer may hold,
    /// never is. `task_create::mark` and the decisions of approvals read it.
    pub async fn person_key(&mut self) -> Result<bool, Error> {
        Ok(self.seat().await? == "on")
    }

    /// What the mark of this transaction says: `on` (her own), `lapsed` (her key, but the confirmation is over),
    /// `off` (a desktop without a key) or empty.
    pub(crate) async fn seat(&mut self) -> Result<String, Error> {
        Ok(
            sqlx::query_scalar("SELECT coalesce(current_setting('lumen.seat',true),'')")
                .fetch_one(self.connection())
                .await?,
        )
    }

    /// Only metadata of the device bound to this actor's visible stored task.
    pub(crate) async fn task_device(
        &mut self,
        task: Uuid,
    ) -> Result<Option<serde_json::Value>, Error> {
        let device: Option<Option<Uuid>> = sqlx::query_scalar(
            "SELECT tool_device_id FROM tasks WHERE id=$1 AND actor_id=lumen_uid()",
        )
        .bind(task)
        .fetch_optional(self.connection())
        .await?;
        let Some(device) = device.ok_or(Error::Scope)? else {
            return Ok(None);
        };
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let result:Result<Option<sqlx::types::Json<serde_json::Value>>,sqlx::Error>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind',kind,'capabilities',capabilities,'revision',permissions_revision) FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
            .bind(device).bind(actor).fetch_optional(self.connection()).await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(Some(result?.ok_or(Error::Device)?.0))
    }

    /// The rights of the device a stored task of this actor is bound to, `None` without one: a plain read for what a
    /// card says. A revoked device holds none.
    pub(crate) async fn task_device_rights(
        &mut self,
        task: Uuid,
    ) -> Result<Option<Vec<String>>, Error> {
        let device = sqlx::query_scalar::<_, Option<Uuid>>(
            "SELECT tool_device_id FROM tasks WHERE id=$1 AND actor_id=lumen_uid()",
        )
        .bind(task)
        .fetch_optional(self.connection())
        .await?
        .flatten();
        let Some(device) = device else {
            return Ok(None);
        };
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rights = sqlx::query_scalar::<_, Vec<String>>(
            "SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked",
        )
        .bind(device)
        .bind(actor)
        .fetch_optional(self.connection())
        .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(Some(rights?.unwrap_or_default()))
    }

    /// Read only the revision of the authenticated device already locked by begin_device.
    pub async fn paired_revision(&mut self) -> Result<i32, Error> {
        let Device::Paired(device) = self.session.device else {
            return Err(Error::Device);
        };
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let revision = sqlx::query_scalar(
            "SELECT permissions_revision FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked",
        )
        .bind(device)
        .bind(actor)
        .fetch_optional(self.connection())
        .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        revision?.ok_or(Error::Device)
    }

    /// Read only the name of the storage already bound to an RLS-visible photo import.
    pub(crate) async fn photo_import_storage_name(
        &mut self,
        identity: Uuid,
    ) -> Result<String, Error> {
        let target: String =
            sqlx::query_scalar("SELECT storage_target FROM photo_imports WHERE id=$1")
                .bind(identity)
                .fetch_one(self.connection())
                .await?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let name = sqlx::query_scalar("SELECT name FROM storage_targets WHERE id=$1")
            .bind(target)
            .fetch_one(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(name)
    }
    pub fn event_payload(&self, mut payload: serde_json::Value) -> serde_json::Value {
        if let Some(object) = payload.as_object_mut() {
            object.remove("automation_origin");
            if !self.automation_origin.is_empty() {
                object.insert(
                    "automation_origin".into(),
                    serde_json::json!(self.automation_origin),
                );
            }
        }
        payload
    }
    /// Resolve only a file already visible to this actor; never accept caller-chosen storage locators.
    pub async fn file_storage(
        &mut self,
        identity: Uuid,
    ) -> Result<crate::file_storage::Location, Error> {
        let locator = sqlx::query(
            "SELECT storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=$1",
        )
        .bind(identity)
        .fetch_one(self.connection())
        .await?;
        let target: String = locator.try_get("storage_target")?;
        let key: String = locator.try_get("key")?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let row = sqlx::query("SELECT t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM storage_targets t LEFT JOIN storage_objects o ON o.target_id=t.id AND o.key=$2 WHERE t.id=$1")
            .bind(&target).bind(&key).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(crate::file_storage::Location {
            target,
            key,
            kind: row.try_get("kind")?,
            checked: row.try_get("checked")?,
            config: row.try_get("config_cipher")?,
            header: row.try_get("header")?,
        })
    }
    /// Resolve backend headers for the RLS-visible variant IDs, not client-provided paths.
    pub async fn photo_locations(
        &mut self,
        ids: &[Uuid],
    ) -> Result<std::collections::HashMap<Uuid, crate::file_storage::Location>, Error> {
        if ids.len() > 32 {
            return Err(Error::Scope);
        }
        let locators=sqlx::query("SELECT id,storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=ANY($1) AND purpose='photo_preview'").bind(ids).fetch_all(self.connection()).await?;
        let mut files = Vec::<Uuid>::new();
        let mut targets = Vec::<String>::new();
        let mut keys = Vec::<String>::new();
        for r in locators {
            files.push(r.try_get("id")?);
            targets.push(r.try_get("storage_target")?);
            keys.push(r.try_get("key")?);
        }
        if files.len() != ids.len() {
            return Err(Error::FileScope);
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rows=sqlx::query("SELECT a.*,t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM unnest($1::uuid[],$2::text[],$3::text[]) a(id,target,key) JOIN storage_targets t ON t.id=a.target LEFT JOIN storage_objects o ON o.target_id=a.target AND o.key=a.key")
          .bind(&files).bind(&targets).bind(&keys).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        rows.into_iter()
            .map(|r| {
                Ok((
                    r.try_get("id")?,
                    crate::file_storage::Location {
                        target: r.try_get("target")?,
                        key: r.try_get("key")?,
                        kind: r.try_get("kind")?,
                        checked: r.try_get("checked")?,
                        config: r.try_get("config_cipher")?,
                        header: r.try_get("header")?,
                    },
                ))
            })
            .collect()
    }
    /// Resolve names only for membership and share IDs obtained under this actor's RLS.
    pub(crate) async fn file_people(
        &mut self,
        identity: Uuid,
    ) -> Result<Vec<serde_json::Value>, Error> {
        use serde_json::json;
        let members = sqlx::query("SELECT m.user_id,m.role FROM files f,LATERAL lumen_data_members(f.data_owner) m WHERE f.id=$1")
            .bind(identity).fetch_all(&mut *self.transaction).await?;
        let file = sqlx::query("SELECT (data_owner).user_id AS owner,purpose='user' AND NOT trashed AS shared FROM files WHERE id=$1")
            .bind(identity).fetch_one(&mut *self.transaction).await?;
        let mut ids: Vec<Uuid> = members
            .iter()
            .map(|r| r.try_get("user_id"))
            .collect::<Result<_, _>>()?;
        let mut grants = Vec::new();
        let owner: Option<Uuid> = file.try_get("owner")?;
        if file.try_get::<bool, _>("shared")? {
            if let Some(owner) = owner {
                grants.push((owner, "manager".to_owned()));
            }
            grants.extend(sqlx::query("WITH RECURSIVE parents AS (SELECT d.id,d.parent_id,ARRAY[d.id] AS path FROM files f JOIN file_folders d ON d.id=f.folder_id WHERE f.id=$1 AND NOT d.trashed UNION ALL SELECT f.id,f.parent_id,p.path||f.id FROM file_folders f JOIN parents p ON f.id=p.parent_id WHERE NOT f.trashed AND cardinality(p.path)<32 AND NOT f.id=ANY(p.path)), grants AS (SELECT s.recipient_id,s.role,s.created,s.id,0 AS rank FROM files f JOIN drive_shares s ON s.resource_kind='file' AND s.resource_id=f.family WHERE f.id=$1 UNION ALL SELECT s.recipient_id,s.role,s.created,s.id,1 AS rank FROM parents p JOIN drive_shares s ON s.resource_kind='folder' AND s.resource_id=p.id) SELECT recipient_id,role FROM grants ORDER BY rank,created,id")
                .bind(identity).fetch_all(&mut *self.transaction).await?.iter()
                .map(|r| Ok((r.try_get::<Uuid,_>("recipient_id")?,r.try_get::<String,_>("role")?))).collect::<Result<Vec<_>,sqlx::Error>>()?);
            ids.extend(grants.iter().map(|r| r.0));
        }
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let names = sqlx::query("SELECT id,name FROM users WHERE id=ANY($1) ORDER BY name,id")
            .bind(ids)
            .fetch_all(&mut *self.transaction)
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        let mut people = Vec::new();
        for row in &names {
            let id: Uuid = row.try_get("id")?;
            if let Some(member) = members.iter().find(|m| m.get::<Uuid, _>("user_id") == id) {
                people.push(json!({"id":id,"name":row.try_get::<String,_>("name")?,"role":member.try_get::<String,_>("role")?}));
            }
        }
        for (id, role) in grants {
            if let Some(name) = names.iter().find(|n| n.get::<Uuid, _>("id") == id) {
                if let Some(old) = people.iter_mut().find(|p| p["id"] == id.to_string()) {
                    if old["role"] == "reader" && role == "editor" {
                        old["role"] = json!(role);
                    }
                } else {
                    people.push(
                        json!({"id":id,"name":name.try_get::<String,_>("name")?,"role":role}),
                    );
                }
            }
        }
        Ok(people)
    }

    /// Backup metadata has no lumen_app grant; expose only this actor's aggregate.
    pub(crate) async fn backup_usage(&mut self) -> Result<(i64, bool), Error> {
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let row = sqlx::query("SELECT (SELECT coalesce(sum(b.size),0)::bigint FROM storage_backup_objects b JOIN devices d ON d.id=b.device_id WHERE d.user_id=lumen_uid()) AS size, NOT EXISTS(SELECT 1 FROM devices WHERE user_id=lumen_uid() AND backup_target='local-backup') AS complete")
            .fetch_one(&mut *self.transaction).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        Ok((row.try_get("size")?, row.try_get("complete")?))
    }

    /// Only RLS-protected application queries belong here, never identity/admin SQL.
    pub fn connection(&mut self) -> &mut PgConnection {
        &mut self.transaction
    }

    /// Only for incidental writes after authorization. Where the database has no room, roll back the entire mark
    /// (including role changes and notifications) and go on without it. Every other failure, and every read and
    /// authority check, still fails closed.
    pub(crate) async fn record_if_possible<T>(
        &mut self,
        record: impl AsyncFnOnce(&mut Self) -> Result<T, crate::api::ApiError>,
    ) -> Result<Option<T>, crate::api::ApiError> {
        sqlx::query("SAVEPOINT read_mark")
            .execute(self.connection())
            .await?;
        let result = match record(self).await {
            Ok(value) => Some(value),
            Err(error) if error.1 == Error::DatabaseFull.response().1 => {
                sqlx::query("ROLLBACK TO SAVEPOINT read_mark")
                    .execute(self.connection())
                    .await?;
                None
            }
            Err(error) => return Err(error),
        };
        sqlx::query("RELEASE SAVEPOINT read_mark")
            .execute(self.connection())
            .await?;
        Ok(result)
    }

    pub async fn commit(self) -> Result<(), Error> {
        let Self {
            session,
            transaction,
            closed,
            _held,
            ..
        } = self;
        transaction.commit().await?;
        drop(_held);
        if let Some(db) = Database::process() {
            for turn in closed {
                crate::acts::wake_turn(&db, session.id, turn, serde_json::Value::Null).await;
            }
        }
        Ok(())
    }

    pub(crate) async fn rollback(self) -> Result<(), Error> {
        self.transaction.rollback().await.map_err(Into::into)
    }
}

static PROCESS: std::sync::OnceLock<Database> = std::sync::OnceLock::new();

#[derive(Clone)]
pub struct Database {
    pool: PgPool,
    origin: String,
    storage_url: String,
    steps: std::sync::Arc<tokio::sync::Mutex<worker::Steps>>,
    previews: std::sync::Arc<tokio::sync::Mutex<(crate::worker::clock::Pace, bool)>>,
    upload_slots: std::sync::Arc<tokio::sync::Semaphore>,
    finish_slots: std::sync::Arc<tokio::sync::Semaphore>,
    part_slots: std::sync::Arc<tokio::sync::Semaphore>,
    arriving_uploads: std::sync::Arc<tokio::sync::Semaphore>,
    live: std::sync::Arc<std::sync::OnceLock<crate::events::Live>>,
    reads: std::sync::Arc<tokio::sync::Mutex<Reads>>,
}

/// Two places each for what needs the decoder or scratch room on the whole server: reading what is in a document, which
/// may take minutes, and handing out or copying a file, which is short. Neither waits behind the other.
const READING: [i64; 2] = [86249067, 86249068];
const COPYING: [i64; 2] = [86249070, 86249071];
/// Shared by a newcomer who just looked for a place to read and found none: who reads at length sees it and lends hers.
const WANTED: i64 = 86249072;
/// Longer than the pause between two looks: whoever waits takes a place just given up before its holder looks again.
const LEND: Duration = Duration::from_millis(200);

/// Who of this process waits for one of them stands in line, in the order of arrival (`tokio`'s mutex is fair), and only
/// the one in front asks the database. Each kind has a line of its own, so that none holds up another.
// a line per process; between processes a freed place goes to whoever looks first. A line kept in the database
// if somebody still starves.
static READERS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static GOING_ON: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static COPIERS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

/// One of those places, held until it is dropped.
pub struct DocumentPlace {
    database: Database,
    /// As `read_in_line`.
    first_only: bool,
    /// `None` only while the place is lent.
    transaction: Option<Transaction<'static, Postgres>>,
}

impl DocumentPlace {
    /// Whether somebody stands in line for a place to read, in this process or another.
    pub(crate) async fn wanted(&mut self) -> bool {
        let Some(transaction) = &mut self.transaction else {
            return false;
        };
        // Twice: between two looks the one in front shows nothing for a moment.
        for _ in 0..2 {
            let seen = sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND classid=0 AND objid::bigint=$1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))")
                .bind(WANTED)
                .fetch_one(&mut **transaction)
                .await;
            if seen.unwrap_or(false) {
                return true;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        false
    }

    /// Gives the place to whoever waits for one and takes one again within `wait`. `false`: none came free in time,
    /// and this one holds none.
    pub(crate) async fn lend(&mut self, wait: Duration) -> bool {
        if let Some(transaction) = self.transaction.take()
            && transaction.rollback().await.is_err()
        {
            return false;
        }
        tokio::time::sleep(LEND).await;
        let again = self
            .database
            .read_in_line(self.first_only, wait.saturating_sub(LEND));
        match again.await {
            Ok(Some(place)) => {
                *self = place;
                true
            }
            _ => false,
        }
    }
}

// A cancelled BEGIN may reach PostgreSQL before SQLx records its depth; clear it in the same reset round trip.
// JIT off: row security inflates plan costs past jit_above_cost, and compiling then took 0.97 of 1.1 s.
macro_rules! reset_sql {
    () => {
        "BEGIN; ROLLBACK; RESET ROLE; RESET ALL; SET statement_timeout='5s'; SET lock_timeout='2s'; SET idle_in_transaction_session_timeout='15s'; SET jit=off"
    };
}

async fn reset(connection: &mut PgConnection) -> Result<(), sqlx::Error> {
    sqlx::raw_sql(reset_sql!()).execute(connection).await?;
    Ok(())
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum PairedCredential {
    Device,
    DeviceOrSeat,
    McpDevice,
    McpProgram,
}

pub(crate) struct SourcePlaces(PgConnection);

/// A half-open connection answers nothing: without a bound it would hold up every read behind the one lock.
async fn answered<T>(query: impl Future<Output = Result<T, sqlx::Error>>) -> Result<T, Error> {
    match tokio::time::timeout(Duration::from_secs(5), query).await {
        Ok(answer) => Ok(answer?),
        Err(_) => Err(Error::Database),
    }
}

impl SourcePlaces {
    pub(crate) async fn take(&mut self, source: &str, id: Uuid) -> Result<bool, Error> {
        answered(
            sqlx::query_scalar("SELECT pg_try_advisory_lock(hashtextextended($1,0))")
                .bind(format!("{source}-read:{id}"))
                .fetch_one(&mut self.0),
        )
        .await
    }

    pub(crate) async fn free(&mut self, source: &str, id: Uuid) -> Result<(), Error> {
        answered(
            sqlx::query("SELECT pg_advisory_unlock(hashtextextended($1,0))")
                .bind(format!("{source}-read:{id}"))
                .execute(&mut self.0),
        )
        .await?;
        Ok(())
    }
}

/// The read locks of this process: the connection that holds them and what they are.
#[derive(Default)]
struct Reads {
    places: Option<SourcePlaces>,
    held: std::collections::HashSet<(String, Uuid)>,
}

/// Lets go of its lock when dropped, also when the request it belongs to is given up.
pub(crate) struct ReadGuard {
    reads: std::sync::Arc<tokio::sync::Mutex<Reads>>,
    key: (String, Uuid),
}

impl Drop for ReadGuard {
    fn drop(&mut self) {
        let reads = self.reads.clone();
        let (source, id) = std::mem::take(&mut self.key);
        tokio::spawn(async move {
            let mut reads = reads.lock().await;
            reads.held.remove(&(source.clone(), id));
            if let Some(places) = reads.places.as_mut()
                && places.free(&source, id).await.is_err()
            {
                reads.places = None;
            }
        });
    }
}

async fn device_seen(tx: &mut Transaction<'_, Postgres>, device_id: Uuid) -> Result<(), Error> {
    // The device and its grants are already locked. Only this timestamp is optional.
    let mut seen = sqlx::Acquire::begin(tx).await?;
    match sqlx::query("UPDATE devices SET last_seen=now() WHERE id=$1")
        .bind(device_id)
        .execute(&mut *seen)
        .await
    {
        Ok(_) => seen.commit().await?,
        Err(error) => {
            crate::telemetry::database_failure(&error);
            seen.rollback().await?;
        }
    }
    Ok(())
}

/// How the sessions of the API, the worker and their helpers ask PostgreSQL to watch for a peer that went silent. A
/// machine that dies hard closes nothing: its sessions stay, and with them their advisory locks (the worker clock's
/// above all), by default for over two hours. So asked, the database ends such a session after about a minute. The
/// peer's kernel answers the probes, so a process that is only slow or stopped keeps its session. `tcp_user_timeout`
/// also bounds what was sent and never confirmed; on Linux it decides in place of the number of probes, so both come to
/// the same minute.
pub(crate) fn connect_options(url: &str) -> Result<sqlx::postgres::PgConnectOptions, sqlx::Error> {
    Ok(sqlx::postgres::PgConnectOptions::from_str(url)?.options([
        ("tcp_keepalives_idle", "30"),
        ("tcp_keepalives_interval", "10"),
        ("tcp_keepalives_count", "3"),
        ("tcp_user_timeout", "60000"),
    ]))
}

impl Database {
    /// Settle only an already reserved action, including after its receiving device was revoked.
    ///
    /// The service has been written to by now. A settlement that fails for the database being
    /// unavailable for a moment (a lock that timed out, a deadlock) is tried again a few times; left
    /// as it is, the request would stay `executing` until the clock closes it as unclear.
    pub(crate) async fn settle_service_call(
        &self,
        actor: Uuid,
        call: Uuid,
        task: Option<Uuid>,
        state: &str,
        status: Option<i32>,
        result: serde_json::Value,
    ) -> Result<serde_json::Value, crate::api::ApiError> {
        let mut attempt = 0;
        loop {
            match self
                .settle_once(actor, call, task, state, status, &result)
                .await
            {
                Err(error)
                    if error.0 == axum::http::StatusCode::SERVICE_UNAVAILABLE && attempt < 4 =>
                {
                    attempt += 1;
                    tokio::time::sleep(std::time::Duration::from_millis(100 * attempt)).await;
                }
                other => return other,
            }
        }
    }

    async fn settle_once(
        &self,
        actor: Uuid,
        call: Uuid,
        task: Option<Uuid>,
        state: &str,
        status: Option<i32>,
        result: &serde_json::Value,
    ) -> Result<serde_json::Value, crate::api::ApiError> {
        use sqlx::types::Json;
        if !matches!(state, "completed" | "failed" | "uncertain") {
            return Err(crate::api::invalid());
        }
        let mut tx = self.transaction().await?;
        // The request row first, then the task row (`service_decision::resume` names the order).
        sqlx::query("SELECT 1 FROM service_calls WHERE id=$1 FOR UPDATE")
            .bind(call)
            .execute(&mut *tx)
            .await?;
        if let Some(task) = task {
            // Whether another request of the task is open is decided with the task row held: two answers
            // at the same moment would each see the other's request still open and never wake the run.
            // The second one looks again after the first is committed. Only a task that waits is held:
            // a task that runs holds no such lock open for its calls here, and none is waited for.
            sqlx::query("SELECT 1 FROM tasks WHERE id=$1 AND state='waiting_approval' FOR UPDATE")
                .bind(task)
                .execute(&mut *tx)
                .await?;
        }
        let row:Option<Json<serde_json::Value>>=sqlx::query_scalar("WITH finished AS (UPDATE service_calls SET state=$4,status_code=$5,result=$6 WHERE id=$1 AND user_id=$2 AND task_id IS NOT DISTINCT FROM $3 AND state='executing' RETURNING *), resumed AS (UPDATE tasks t SET state='queued',generation=t.generation+1,revision=t.revision+1,lease_until=NULL,updated=now() FROM finished c WHERE t.id=c.task_id AND t.actor_id=c.user_id AND t.state='waiting_approval' AND t.generation=c.task_generation AND NOT lumen_run_blocked(t.id,c.id) RETURNING t.id,t.data_owner), unqueued AS (UPDATE outbox o SET queued=false FROM resumed t WHERE o.task_id=t.id), notified AS (INSERT INTO events(data_owner,kind,payload) SELECT data_owner,'task.changed',jsonb_build_object('id',id) FROM resumed) SELECT to_jsonb(finished) FROM finished")
            .bind(call).bind(actor).bind(task).bind(state).bind(status).bind(Json(result)).fetch_optional(&mut *tx).await?;
        let row = row
            .ok_or(crate::api::ApiError(
                axum::http::StatusCode::CONFLICT,
                "Die Dienstanfrage wurde bereits abgeschlossen.",
            ))?
            .0;
        tx.commit().await?;
        Ok(row)
    }

    /// A place to read what is in a document: at once, or as soon as one is free within `wait`. A run and the job that
    /// `goes_on` with a long file only ever take the first, so that their long readings leave the other one free. Who
    /// starts anew, and a person or a program on her device (`waiting::WAIT`) also to read on, takes the second first,
    /// else whichever is free. Whoever reads at length lends the place between two pages to a newcomer who waits
    /// (`DocumentPlace::lend`).
    pub(crate) async fn reading_place(
        &self,
        goes_on: bool,
        wait: Duration,
    ) -> Result<Option<DocumentPlace>, Error> {
        self.read_in_line(goes_on && wait != crate::waiting::WAIT, wait)
            .await
    }
    /// `first_only`: a run or the job that goes on. It shows nothing while it waits: two such readings would else
    /// keep taking the place from each other.
    async fn read_in_line(
        &self,
        first_only: bool,
        wait: Duration,
    ) -> Result<Option<DocumentPlace>, Error> {
        let place = if first_only {
            self.document_place(&READING[..1], None, &GOING_ON, wait)
                .await?
        } else {
            self.document_place(&[READING[1], READING[0]], Some(WANTED), &READERS, wait)
                .await?
        };
        Ok(place.map(|place| DocumentPlace {
            first_only,
            ..place
        }))
    }
    /// A place to hand out, copy or check a file, as `reading_place`.
    pub async fn copying_place(&self, wait: Duration) -> Result<Option<DocumentPlace>, Error> {
        self.document_place(&COPYING, None, &COPIERS, wait).await
    }
    /// Who stands behind in line holds no database connection; the one in front holds one for each look and, where the
    /// holders lend (`wanted`), the pause after it. Callers that will open a transaction take their place first.
    async fn document_place(
        &self,
        keys: &[i64],
        wanted: Option<i64>,
        line: &tokio::sync::Mutex<()>,
        wait: Duration,
    ) -> Result<Option<DocumentPlace>, Error> {
        // One wait for the line and the place together. A free line is taken also when there is no time to wait.
        let until = tokio::time::Instant::now() + wait;
        let Ok(_front) = tokio::time::timeout_at(until, line.lock()).await else {
            return Ok(None);
        };
        loop {
            let mut tx = self.transaction().await?;
            for &key in keys {
                if sqlx::query_scalar::<_, bool>("SELECT pg_try_advisory_xact_lock($1)")
                    .bind(key)
                    .fetch_one(&mut *tx)
                    .await?
                {
                    // The holder owns this place also while it waits on its reader or on the page.
                    sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
                        .execute(&mut *tx)
                        .await?;
                    return Ok(Some(DocumentPlace {
                        database: self.clone(),
                        first_only: false,
                        transaction: Some(tx),
                    }));
                }
            }
            if tokio::time::Instant::now() >= until {
                return Ok(None);
            }
            if let Some(key) = wanted {
                sqlx::query("SELECT pg_advisory_xact_lock_shared($1)")
                    .bind(key)
                    .execute(&mut *tx)
                    .await?;
            }
            // Often: only the one in front looks, and a freed place stands empty until it does.
            tokio::time::sleep(Duration::from_millis(50)).await;
            tx.rollback().await?;
        }
    }
    pub fn origin(&self) -> &str {
        &self.origin
    }
    /// Bearer credentials are accepted only by explicitly registered bridge routes.
    pub async fn begin_device(
        &self,
        headers: &HeaderMap,
        capability: &str,
    ) -> Result<RequestTransaction, Error> {
        self.begin_paired(headers, Some(capability)).await
    }

    /// devices: `None` only for bridge routes that historically checked no capability.
    pub async fn begin_paired(
        &self,
        headers: &HeaderMap,
        capability: Option<&str>,
    ) -> Result<RequestTransaction, Error> {
        self.begin_bearer(headers, capability, false).await
    }

    /// The conversation of the desktop application, where the person types: the device token as for every
    /// paired route, or the person's own key of that desktop (`devices.seat_hash`, issued only when she pairs).
    /// Only the route that creates a task asks for it, and the desktop's line, which looks it up itself
    /// (`desktop_line`); every other route, MCP included, takes the token alone.
    /// The key gives the rights of the device and nothing more. It marks the transaction for
    /// `task_create::mark` (`lumen.seat`, local to the transaction: `on` with the key, `lapsed` with the key once her
    /// confirmation of the desktop is over, `off` with the device token of a desktop that has no key yet), which is
    /// the one place that reads it, and for the decisions of approvals (`person_key`). An app session issued with the
    /// key (`auth_desktop::ticket`) marks its transactions the same way.
    pub(crate) async fn begin_seat(
        &self,
        headers: &HeaderMap,
        capability: &str,
    ) -> Result<RequestTransaction, Error> {
        self.begin_bearer(headers, Some(capability), true).await
    }

    /// The person and device of a paired desktop's bearer, and whether it is her own key of it (`seat_hash`) rather
    /// than the device token; `None` for a paired device that is no desktop. For the desktop's line (`mcp_desktop`)
    /// alone, which takes the key too and asks up to four times a second: nothing is held, so it never waits behind
    /// what else that desktop does (an upload holds its device row while it publishes). That the desktop is there
    /// (`last_seen`) is only noted while the row is free.
    pub(crate) async fn desktop_line(
        &self,
        headers: &HeaderMap,
    ) -> Result<Option<(Uuid, Uuid, bool)>, Error> {
        let row = sqlx::query("WITH who AS (SELECT d.user_id,d.id,d.kind='desktop' AS desktop,coalesce(d.kind='desktop' AND d.seat_hash=$1 AND d.token_hash<>$1,false) AS seated FROM devices d JOIN users u ON u.id=d.user_id WHERE u.active AND NOT d.revoked AND (d.token_hash=$1 OR (d.kind='desktop' AND d.seat_hash=$1))), seen AS (UPDATE devices SET last_seen=now() WHERE id=(SELECT id FROM devices WHERE id=(SELECT id FROM who) FOR NO KEY UPDATE SKIP LOCKED)) SELECT user_id,id,desktop,seated FROM who")
            .bind(paired_hash(headers)?)
            .fetch_optional(&self.pool)
            .await?
            .ok_or(Error::RevokedDeviceToken)?;
        if !row.try_get::<bool, _>("desktop")? {
            return Ok(None);
        }
        Ok(Some((
            row.try_get("user_id")?,
            row.try_get("id")?,
            row.try_get("seated")?,
        )))
    }

    async fn begin_bearer(
        &self,
        headers: &HeaderMap,
        capability: Option<&str>,
        seat: bool,
    ) -> Result<RequestTransaction, Error> {
        let credential = if seat {
            PairedCredential::DeviceOrSeat
        } else {
            PairedCredential::Device
        };
        self.begin_paired_hash(&paired_hash(headers)?, capability, credential)
            .await
    }

    async fn begin_paired_hash(
        &self,
        hash: &str,
        capability: Option<&str>,
        credential: PairedCredential,
    ) -> Result<RequestTransaction, Error> {
        let seat = credential == PairedCredential::DeviceOrSeat;
        let program = credential == PairedCredential::McpProgram;
        let mut tx = self.transaction().await?;
        let user_query = if program {
            sqlx::query("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND d.kind='desktop' AND NOT d.revoked AND d.program_hash=$1) FOR SHARE OF u").bind(hash)
        } else {
            sqlx::query("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND (d.token_hash=$1 OR ($2 AND d.kind='desktop' AND d.seat_hash=$1))) FOR SHARE OF u").bind(hash).bind(seat)
        };
        let user = user_query
            .fetch_optional(&mut *tx)
            .await?
            .ok_or(Error::RevokedDeviceToken)?;
        let id: Uuid = user.try_get("id")?;
        let device_query = if program {
            sqlx::query("SELECT id,kind,capabilities,false AS seated,false AS keyed,false AS confirmed FROM devices WHERE user_id=$1 AND NOT revoked AND kind='desktop' AND program_hash=$2 FOR UPDATE").bind(id).bind(hash)
        } else {
            sqlx::query("SELECT id,kind,capabilities,($3 AND kind='desktop' AND seat_hash=$2 AND token_hash<>$2) AS seated,seat_hash IS NOT NULL AS keyed,confirmed_until>clock_timestamp() AS confirmed FROM devices WHERE user_id=$1 AND NOT revoked AND (token_hash=$2 OR ($3 AND kind='desktop' AND seat_hash=$2)) FOR UPDATE").bind(id).bind(hash).bind(seat)
        };
        let device = device_query
            .fetch_optional(&mut *tx)
            .await?
            .ok_or(Error::RevokedDeviceToken)?;
        let seated: bool = device
            .try_get::<Option<bool>, _>("seated")?
            .unwrap_or(false);
        let device_id: Uuid = device.try_get("id")?;
        let capabilities: Vec<String> = device.try_get("capabilities")?;
        if let Some(capability) = capability
            && !capabilities.iter().any(|value| value == capability)
        {
            return Err(Error::DeviceCapability);
        }
        if (capability.is_some() || credential == PairedCredential::McpDevice)
            && device.try_get::<&str, _>("kind")? == "mobile"
        {
            let live: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM sessions WHERE device_id=$1 AND expires>clock_timestamp() AND (NOT $2 OR (user_id=$3 AND mobile_id IS NOT NULL)))")
                .bind(device_id).bind(credential == PairedCredential::McpDevice).bind(id).fetch_one(&mut *tx).await?;
            if !live {
                return Err(Error::DeviceCapability);
            }
        }
        device_seen(&mut tx, device_id).await?;
        let session = Session {
            id,
            name: user.try_get("name")?,
            email: String::new(),
            csrf: String::new(),
            admin: false,
            device: Device::Paired(device_id),
            capabilities,
        };
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(id.to_string())
            .execute(&mut *tx)
            .await?;
        // `on`: the person's own key. `lapsed`: her key, but her last confirmation of the desktop is over, so it does
        // not count as her. `off`: a route that offers the key was shown the device token only by a
        // desktop that has no key yet, which `task_create::mark` reads as "her desktop is not connected once more".
        // A desktop that has a key sends it from her conversation; the token alone on such a route is a program on
        // her computer (the command line `task`), and connecting once more would change nothing for it. That, and a
        // route that offers no key (`begin_device`, MCP), sets nothing: nobody sat there to show it.
        let keyed: bool = device.try_get("keyed")?;
        if seated || (seat && !keyed) {
            let mark = match seated {
                true => seat_mark(device.try_get("confirmed")?),
                false => "off",
            };
            sqlx::query("SELECT set_config('lumen.seat',$1,true)")
                .bind(mark)
                .execute(&mut *tx)
                .await?;
        }
        Ok(RequestTransaction {
            session,
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }

    pub async fn ready(&self) -> Result<(), Error> {
        tokio::time::timeout(
            Duration::from_secs(1),
            sqlx::query("SELECT 1").execute(&self.pool),
        )
        .await
        .map_err(|_| Error::Database)??;
        Ok(())
    }

    /// The listener of this database's open event streams, started with the first of them.
    pub(crate) fn live(&self) -> &crate::events::Live {
        self.live
            .get_or_init(|| crate::events::Live::start(self.clone()))
    }

    /// The pool of a helper process and of a health check (`database_budget`).
    pub async fn connect(url: &str, origin: &str) -> Result<Self, Error> {
        Self::connect_with(url, origin, HELPER_POOL, Duration::from_secs(2)).await
    }

    /// The API server's pool: requests queue for at most 2 s, so eight connections shed load at about ten
    /// parallel list reads. fixed; a setting once one cluster hosts several.
    pub async fn connect_server(url: &str, origin: &str) -> Result<Self, Error> {
        let database = Self::connect_with(url, origin, API_POOL, Duration::from_secs(2)).await?;
        // Only now: the API tries again until it has a connection.
        WRITER_PLACES.add_permits(WRITERS - 1);
        Ok(database)
    }

    /// The worker's pool: a connection for each of its runs and eight for everything else. What works in the background
    /// waits for one; giving up after the API's 2 s failed the runs of a busy moment.
    pub async fn connect_worker(url: &str, origin: &str, runs: usize) -> Result<Self, Error> {
        WRITER_PLACES.add_permits(WRITERS - 1);
        let runs = u32::try_from(runs).map_or(RUNS, |runs| runs.min(RUNS));
        Self::connect_with(url, origin, WORKER_POOL + runs, Duration::from_secs(30)).await
    }

    async fn transaction(&self) -> Result<Transaction<'static, Postgres>, Error> {
        self.begin_with(None).await
    }

    async fn begin_with(
        &self,
        statement: Option<sqlx::SqlStr>,
    ) -> Result<Transaction<'static, Postgres>, Error> {
        let started = std::time::Instant::now();
        let connection = self.pool.acquire().await;
        crate::telemetry::pool_acquired(started.elapsed());
        // Same owned-connection transaction as PgPool::begin, with acquisition measured separately.
        Ok(Transaction::begin(connection?, statement).await?)
    }

    /// One reader at a time: of a mail or calendar account, or of what belongs to a person (`id`). The lock has the
    /// name the background sync takes (`source_places`), and all readers of this process share one connection for
    /// theirs, so that no read keeps a pooled one while a provider answers.
    pub(crate) async fn source_read_guard(
        &self,
        source: &str,
        id: Uuid,
    ) -> Result<Option<ReadGuard>, Error> {
        let (database, source) = (self.clone(), source.to_owned());
        // A task of its own: a caller that goes away does not stop the take halfway, and a guard nobody picks up
        // frees itself.
        tokio::spawn(async move { database.take_read((source, id)).await })
            .await
            .map_err(|_| Error::Database)?
    }

    async fn take_read(&self, key: (String, Uuid)) -> Result<Option<ReadGuard>, Error> {
        let mut reads = self.reads.lock().await;
        // A session is granted its own lock again: what this process holds it has to know itself.
        if reads.held.contains(&key) {
            return Ok(None);
        }
        let taken = match reads.places.as_mut() {
            Some(places) => places.take(&key.0, key.1).await.ok(),
            None => None,
        };
        let taken = match taken {
            Some(taken) => taken,
            // No connection yet, or a lost one, whose locks the server has let go of: a new one.
            None => {
                let mut places = self.source_places().await?;
                let taken = places.take(&key.0, key.1).await?;
                reads.places = Some(places);
                taken
            }
        };
        if !taken {
            return Ok(None);
        }
        reads.held.insert(key.clone());
        Ok(Some(ReadGuard {
            reads: self.reads.clone(),
            key,
        }))
    }

    /// The places the background sync holds while it reads a mail or calendar server, under the names
    /// `source_read_guard` takes: session locks of one connection of its own, so that no read keeps a pooled
    /// transaction open while it waits. Dropping it closes the connection and with it every place.
    pub(crate) async fn source_places(&self) -> Result<SourcePlaces, Error> {
        Ok(SourcePlaces(self.pool.acquire().await?.detach()))
    }

    /// Finish only an already claimed calendar effect after its browser disconnects.
    pub(crate) async fn calendar_outcome(
        &self,
        id: Uuid,
        actor: Uuid,
        state: &str,
    ) -> Result<(), crate::api::ApiError> {
        if !matches!(state, "accepted" | "conflict" | "uncertain") {
            return Err(crate::api::invalid());
        }
        let mut tx = self.transaction().await?;
        let changed = sqlx::query(
            "UPDATE calendar_proposals SET state=$3 WHERE id=$1 AND user_id=$2 AND state='sending'",
        )
        .bind(id)
        .bind(actor)
        .bind(state)
        .execute(&mut *tx)
        .await?
        .rows_affected();
        if changed != 1 {
            return Err(crate::api::ApiError(
                axum::http::StatusCode::CONFLICT,
                "Das Kalenderergebnis wurde inzwischen geändert.",
            ));
        }
        tx.commit().await?;
        Ok(())
    }

    /// For the contract test of the routes in the program: it looks at the one socket after each request.
    #[cfg(debug_assertions)]
    pub fn contract_pool(&self) -> &PgPool {
        &self.pool
    }

    /// For the same test: a database with one socket. `connect_with` itself stays private.
    #[cfg(debug_assertions)]
    pub async fn contract_connect(url: &str, origin: &str) -> Result<Self, Error> {
        Self::connect_with(url, origin, 1, Duration::from_secs(2)).await
    }

    async fn connect_with(
        url: &str,
        origin: &str,
        limit: u32,
        patience: Duration,
    ) -> Result<Self, Error> {
        let options = connect_options(url)?;
        // Debug builds report each statement to the round-trip counter; release builds stay silent.
        #[cfg(not(debug_assertions))]
        let options = sqlx::ConnectOptions::disable_statement_logging(options);
        let pool = PgPoolOptions::new()
            .max_connections(limit)
            .acquire_timeout(patience)
            .after_connect(|connection, _| Box::pin(crate::telemetry::uncounted(async move {
                reset(connection).await?;
                // A guest's role that existed before migration 360 must be as narrow as the one it creates.
                let safe: bool = sqlx::query_scalar("SELECT NOT (rolsuper OR rolbypassrls OR rolcanlogin) AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relowner=r.oid AND n.nspname='public') AND NOT EXISTS (SELECT 1 FROM pg_roles g WHERE g.rolname='lumen_guest' AND (g.rolsuper OR g.rolbypassrls OR g.rolcanlogin OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=g.oid))) FROM pg_roles r WHERE rolname='lumen_app'")
                    .fetch_one(connection).await?;
                if !safe {
                    eprintln!("lumen-backend: lumen_app must be a non-owner RLS role");
                    return Err(sqlx::Error::Protocol("lumen_app must be a non-owner RLS role".into()));
                }
                Ok(())
            })))
            .after_release(|connection, _| Box::pin(async move {
                // Reset and its proof in one round trip; a connection that still carries a user
                // or role is closed instead of reused.
                let row = sqlx::raw_sql(concat!(reset_sql!(), "; SELECT nullif(current_setting('lumen.user_id',true),'') IS NULL AND current_user=session_user"))
                    .fetch_one(connection).await?;
                row.try_get::<bool, _>(0)
            }))
            .connect_with(options).await?;
        let database = Self {
            pool,
            origin: origin.to_owned(),
            storage_url: url.to_owned(),
            steps: worker::Steps::new(url),
            previews: Default::default(),
            upload_slots: std::sync::Arc::new(tokio::sync::Semaphore::new(2)),
            finish_slots: std::sync::Arc::new(tokio::sync::Semaphore::new(4)),
            part_slots: std::sync::Arc::new(tokio::sync::Semaphore::new(2)),
            arriving_uploads: std::sync::Arc::new(tokio::sync::Semaphore::new(48)),
            live: Default::default(),
            reads: Default::default(),
        };
        let _ = PROCESS.set(database.clone());
        Ok(database)
    }

    /// The database of this process, for the job mailbox of an Außenposten: a run reaches it after
    /// its own transaction ended. Set once when the process connects.
    // one handle per process; pass the Database with a ToolCall if more code needs one.
    pub(crate) fn process() -> Option<Database> {
        PROCESS.get().cloned()
    }

    /// An Außenposten that asks for jobs or answers one, with its token as bearer only: the
    /// transaction then acts for the person it belongs to. A revoked outpost or a disabled
    /// person is refused like a wrong token.
    pub(crate) async fn infrastructure_outpost(
        &self,
        outpost: Uuid,
        token: &str,
    ) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        let row = sqlx::query("SELECT o.user_id,o.token_hash FROM infrastructure_outposts o JOIN users u ON u.id=o.user_id WHERE o.id=$1 AND o.revoked IS NULL AND u.active")
            .bind(outpost).fetch_optional(&mut *tx).await?.ok_or(Error::InvalidDeviceToken)?;
        let hash: String = row.try_get("token_hash")?;
        if !bool::from(hash.as_bytes().ct_eq(digest(token).as_bytes())) {
            return Err(Error::InvalidDeviceToken);
        }
        tx.commit().await?;
        self.mcp_actor(row.try_get("user_id")?).await
    }

    /// Checks the live session on every request and holds revocation fences until
    /// commit/drop. The privileged pool never leaves this module.
    pub async fn begin(
        &self,
        headers: &HeaderMap,
        method: &Method,
        scope: Scope<'_>,
    ) -> Result<RequestTransaction, Error> {
        let write = !matches!(*method, Method::GET | Method::HEAD | Method::OPTIONS);
        if write {
            self.check_origin(headers).await?;
        }
        let hash = digest(session_cookie(headers)?);
        self.session(&hash, Some((headers, write)), scope).await
    }

    /// A RAM-only Vault grant holds a digest of an already authenticated session, never its cookie.
    pub(crate) async fn grant_session(
        &self,
        hash: &str,
        user: Uuid,
    ) -> Result<RequestTransaction, Error> {
        if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(Error::Login);
        }
        let tx = self.session(hash, None, Scope::Area("vault_sync")).await?;
        if tx.session.id != user {
            return Err(Error::Login);
        }
        Ok(tx)
    }

    // code-preview: a preview window holds only the issuing session's digest, never its cookie.
    pub(crate) async fn preview_session(&self, hash: &str) -> Result<RequestTransaction, Error> {
        self.session(hash, None, Scope::Profile).await
    }

    /// A configured service may only deliver to its own current input; it never gains a session.
    pub async fn service_event(
        &self,
        service: Uuid,
        token: &str,
    ) -> Result<(RequestTransaction, String), Error> {
        let mut tx = self.transaction().await?;
        let row = sqlx::query("SELECT i.owner_id,i.token_hash FROM code_service_inputs i JOIN service_access s ON s.id=i.service_id JOIN users u ON u.id=i.owner_id WHERE i.service_id=$1 AND NOT s.revoked AND u.active AND i.service_revision=s.revision")
            .bind(service).fetch_optional(&mut *tx).await?.ok_or(Error::InvalidDeviceToken)?;
        let hash: String = row.try_get("token_hash")?;
        if !bool::from(hash.as_bytes().ct_eq(digest(token).as_bytes())) {
            return Err(Error::InvalidDeviceToken);
        }
        tx.commit().await?;
        let owner: Uuid = row.try_get("owner_id")?;
        Ok((self.mcp_actor(owner).await?, hash))
    }

    /// The key of a routine's event input starts that routine as its owner; it never gains a session.
    pub(crate) async fn routine_event(
        &self,
        routine: Uuid,
        token: &str,
    ) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        let row = sqlx::query("SELECT r.user_id,i.token_hash FROM routine_event_inputs i JOIN routines r ON r.id=i.routine_id JOIN users u ON u.id=r.user_id WHERE i.routine_id=$1 AND u.active")
            .bind(routine).fetch_optional(&mut *tx).await?.ok_or(Error::InvalidDeviceToken)?;
        let hash: String = row.try_get("token_hash")?;
        if !bool::from(hash.as_bytes().ct_eq(digest(token).as_bytes())) {
            return Err(Error::InvalidDeviceToken);
        }
        tx.commit().await?;
        self.mcp_actor(row.try_get("user_id")?).await
    }

    /// The key of a system's event input acts as the system's owner; it never gains a session.
    pub(crate) async fn infrastructure_event(
        &self,
        system: Uuid,
        token: &str,
    ) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        let row = sqlx::query("SELECT i.user_id,i.token_hash FROM infrastructure_event_inputs i JOIN infrastructure_systems s ON s.id=i.system_id AND s.user_id=i.user_id JOIN users u ON u.id=i.user_id WHERE i.system_id=$1 AND u.active")
            .bind(system).fetch_optional(&mut *tx).await?.ok_or(Error::InvalidDeviceToken)?;
        let hash: String = row.try_get("token_hash")?;
        if !bool::from(hash.as_bytes().ct_eq(digest(token).as_bytes())) {
            return Err(Error::InvalidDeviceToken);
        }
        tx.commit().await?;
        self.mcp_actor(row.try_get("user_id")?).await
    }

    /// A background owner acting as the account itself; callers hold a signed internal ticket or a claimed job.
    pub(crate) async fn mcp_actor(&self, actor: Uuid) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        let name: String =
            sqlx::query_scalar("SELECT name FROM users WHERE id=$1 AND active FOR SHARE")
                .bind(actor)
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(Error::Login)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session: Session {
                id: actor,
                name,
                email: String::new(),
                admin: false,
                csrf: String::new(),
                device: Device::Worker,
                capabilities: vec![],
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }

    async fn session(
        &self,
        hash: &str,
        request: Option<(&HeaderMap, bool)>,
        scope: Scope<'_>,
    ) -> Result<RequestTransaction, Error> {
        // The pool role is restored in the same round trip as BEGIN.
        use sqlx::SqlSafeStr;
        let tx = self
            .begin_with(Some("BEGIN; RESET ROLE".into_sql_str()))
            .await?;
        self.session_transaction(tx, hash, request, scope, false)
            .await
    }

    /// Reauthenticate on an existing transaction without waiting for another pool slot/user lock.
    pub(crate) async fn refresh_browser(
        &self,
        mut request: RequestTransaction,
        headers: &HeaderMap,
    ) -> Result<RequestTransaction, Error> {
        self.check_origin_on(headers, request.connection()).await?;
        let actor = request.session.id;
        let hash = session_hash(headers)?;
        let automation_origin = request.automation_origin;
        let mut checked = self
            .session_transaction(
                request.transaction,
                &hash,
                Some((headers, true)),
                Scope::Profile,
                true,
            )
            .await?;
        if checked.session.id != actor {
            return Err(Error::Scope);
        }
        checked.automation_origin = automation_origin;
        Ok(checked)
    }

    async fn session_transaction(
        &self,
        mut tx: Transaction<'static, Postgres>,
        hash: &str,
        request: Option<(&HeaderMap, bool)>,
        scope: Scope<'_>,
        scoped: bool,
    ) -> Result<RequestTransaction, Error> {
        // A fresh transaction already reset the role together with BEGIN.
        if scoped {
            sqlx::query("RESET ROLE").execute(&mut *tx).await?;
        }
        // A session the person sits at (a browser, the phone, a session of her desktop application issued with her own
        // key) writes what is hers (`lumen.origin` `person`, read by the triggers that mark foreign content); a session
        // of the desktop application issued without the key, a bearer of a paired program (`begin_bearer`), a worker
        // (`mcp_actor`) and any path that never says write as foreign. Where her yes applies what a run proposed, the writer declares
        // the origin of the run instead (`outflow::stamp`).
        //
        // The inner query locks the session and user; the outer projection runs only after those
        // locks are held, so its clock check sees any expiry that passed during a lock wait (a
        // row marked FOR SHARE keeps the subquery from being flattened). A browser session takes
        // no further fences and is scoped to its user in this same statement; device sessions
        // are scoped after their fences below.
        let row = sqlx::query("SELECT l.id,l.name,l.email,l.admin,l.csrf,l.device_id,CASE WHEN l.device_id IS NULL AND l.expires>clock_timestamp() THEN set_config('lumen.user_id',l.id::text,true)||set_config('role','lumen_app',true)||set_config('lumen.origin','person',true)||set_config('lumen.session',$1,true) END AS scoped FROM (SELECT u.id,u.name,u.email,u.admin,s.csrf,s.device_id,s.expires FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=$1 AND s.expires>clock_timestamp() AND u.active FOR SHARE OF u,s) l")
            .bind(hash).fetch_optional(&mut *tx).await?.ok_or(Error::Login)?;
        let browser_scoped = row.try_get::<Option<String>, _>("scoped")?.is_some();
        let csrf: String = row.try_get("csrf")?;
        let id: Uuid = row.try_get("id")?;
        if let Some((headers, write)) = request {
            // The cookie can change in another tab. The page may narrow its session, never select a user.
            if headers.contains_key("x-lumen-account")
                && single_header(headers, "x-lumen-account").and_then(|s| s.parse().ok())
                    != Some(id)
            {
                return Err(Error::AccountChanged);
            }
            if write {
                let supplied = single_header(headers, "x-lumen-csrf").unwrap_or("");
                if !bool::from(supplied.as_bytes().ct_eq(csrf.as_bytes())) {
                    return Err(Error::Csrf);
                }
            }
        }
        let mut session = Session {
            id,
            name: row.try_get("name")?,
            email: row.try_get("email")?,
            admin: row.try_get("admin")?,
            csrf,
            device: Device::Browser,
            capabilities: Vec::new(),
        };
        let device_id = row.try_get::<Option<Uuid>, _>("device_id")?;
        // An app session of a desktop issued with the person's own key of it (`auth_desktop::ticket`): its mark,
        // judged by her last confirmation of that desktop at each use, not when the session was issued.
        let mut seated = None;
        // Fail closed: a browser session whose clock check failed after the lock is not scoped.
        if device_id.is_none() && !browser_scoped {
            return Err(Error::Login);
        }
        if let Some(device_id) = device_id {
            let device = sqlx::query("SELECT kind,capabilities,permissions_revision,confirmed_until>clock_timestamp() AS confirmed FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
                .bind(device_id).bind(id).fetch_optional(&mut *tx).await?.ok_or(Error::Login)?;
            session.admin = false;
            session.capabilities = device.try_get("capabilities")?;
            match device.try_get::<&str, _>("kind")? {
                "mobile" => session.device = Device::Mobile(device_id),
                "desktop" => {
                    let (app, seat): (String, bool) = sqlx::query_as("SELECT app,seated FROM desktop_app_logins WHERE session_hash=$1 AND user_id=$2 AND device_id=$3 AND consumed AND origin=$4 AND permissions_revision=$5 FOR SHARE")
                        .bind(hash).bind(id).bind(device_id).bind(&self.origin)
                        .bind(device.try_get::<i32, _>("permissions_revision")?)
                        .fetch_optional(&mut *tx).await?.ok_or(Error::Desktop)?;
                    if seat {
                        seated = Some(seat_mark(device.try_get("confirmed")?));
                    }
                    let area = desktop_area(&app).ok_or(Error::Desktop)?;
                    if !session.capabilities.iter().any(|value| value == area) {
                        return Err(Error::Desktop);
                    }
                    if let Scope::File { inbox_copy } = scope {
                        if app != "photos" && (app != "inbox" || !inbox_copy) {
                            return Err(Error::FileScope);
                        }
                        if app == "inbox"
                            && !session.capabilities.iter().any(|value| value == "drive")
                        {
                            return Err(Error::DeviceCapability);
                        }
                    }
                    // An app window holds its app's area alone; the chat window what its device holds, as her phone does
                    // (`Device::app_window`). What only a desktop's own program may do (`wake`, `approvals`, `manage` …) is
                    // no area: no phone holds it, and the page signs out when it differs from the areas of its stream.
                    if app == "chat" {
                        session
                            .capabilities
                            .retain(|value| AREAS.contains(&value.as_str()));
                    } else {
                        session.capabilities = vec![area.to_owned()];
                    }
                    session.device = Device::Desktop { id: device_id, app };
                }
                _ => return Err(Error::Device),
            }
        }
        if let Scope::Area(area) = scope
            && (!AREAS.contains(&area)
                || (session.device != Device::Browser
                    && !session.capabilities.iter().any(|value| value == area)))
        {
            return Err(Error::Scope);
        }
        // Device fences can wait across expiry: check the clock again after them, and only then
        // drop to the RLS role for this user. No row means the session ended while waiting, and
        // the transaction is dropped unscoped.
        if session.device != Device::Browser {
            // The phone is the person's own sign-in; a session of the desktop application only if it was issued with her own
            // key of that desktop and the confirmation is current: one issued with the device token alone, which every program may
            // hold, writes as foreign, like the token itself.
            let origin = if matches!(session.device, Device::Mobile(_)) || seated == Some("on") {
                "person"
            } else {
                "foreign"
            };
            let scoped = sqlx::query("SELECT set_config('lumen.user_id',$2,true), set_config('role','lumen_app',true), set_config('lumen.origin',$3,true) FROM sessions WHERE token_hash=$1 AND expires>clock_timestamp()")
            .bind(hash)
            .bind(id.to_string())
            .bind(origin)
            .fetch_optional(&mut *tx)
            .await?;
            if scoped.is_none() {
                return Err(Error::Login);
            }
        }
        if let Some(mark) = seated {
            sqlx::query("SELECT set_config('lumen.seat',$1,true)")
                .bind(mark)
                .execute(&mut *tx)
                .await?;
        }
        Ok(RequestTransaction {
            session,
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }

    pub async fn close(&self) {
        self.pool.close().await;
    }
}

/// The mark of a transaction that was shown the person's own key of a desktop.
fn seat_mark(confirmed: bool) -> &'static str {
    if confirmed { "on" } else { "lapsed" }
}

/// The hash of the one bearer of a request to a paired route.
pub(crate) fn paired_hash(headers: &HeaderMap) -> Result<String, Error> {
    let value = single_header(headers, "authorization").ok_or(Error::MissingDeviceToken)?;
    let (scheme, token) = value.split_once(' ').unwrap_or((value, ""));
    if !scheme.eq_ignore_ascii_case("bearer") {
        return Err(Error::MissingDeviceToken);
    }
    if token.is_empty() || token.chars().count() > 200 {
        return Err(Error::InvalidDeviceToken);
    }
    Ok(digest(token))
}

pub fn single_header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let value = values.next()?.to_str().ok()?;
    if values.next().is_some() {
        None
    } else {
        Some(value)
    }
}

pub(crate) fn digest(token: &str) -> String {
    digest_text(&Sha256::digest(token.as_bytes()))
}

fn digest_text(proof: &[u8]) -> String {
    proof.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub fn session_hash(headers: &HeaderMap) -> Result<String, Error> {
    Ok(digest(session_cookie(headers)?))
}

fn session_cookie(headers: &HeaderMap) -> Result<&str, Error> {
    let mut token = None;
    for header in headers.get_all("cookie") {
        for pair in header.to_str().map_err(|_| Error::Login)?.split(';') {
            if let Some(("lumen_session", value)) = pair.trim().split_once('=') {
                if token.is_some()
                    || value.is_empty()
                    || value.len() > 512
                    || !value
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
                {
                    return Err(Error::Login);
                }
                token = Some(value);
            }
        }
    }
    token.ok_or(Error::Login)
}

const AREAS: &[&str] = &[
    "notes",
    "memory",
    "memory_sync",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "tasks",
    "artifacts",
    "projects",
    "code",
    "notifications",
    "translate",
    "media",
    "services",
    "inbox",
    "household",
    "backup",
    "device_control",
    "chat",
];

fn desktop_area(app: &str) -> Option<&str> {
    match app {
        "notes" | "projects" | "code" | "inbox" | "photos" | "chat" => Some(app),
        "compose" => Some("translate"),
        "audio" => Some("media"),
        "vault" => Some("vault_sync"),
        _ => None,
    }
}

#[cfg(test)]
mod tests;
