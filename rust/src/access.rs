//! Existing sessions and paired devices. Object policies remain the caller's responsibility.
use std::{str::FromStr, time::Duration};

use axum::http::{HeaderMap, Method, StatusCode};
use sha2::{Digest, Sha256};
use sqlx::{
    ConnectOptions, PgConnection, PgPool, Postgres, Row, Transaction, postgres::PgPoolOptions,
};
use subtle::ConstantTimeEq;
use uuid::Uuid;

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Login,
    Origin,
    Csrf,
    Device,
    Desktop,
    Scope,
    MissingDeviceToken,
    InvalidDeviceToken,
    RevokedDeviceToken,
    DeviceCapability,
    Database,
}

impl Error {
    pub fn response(&self) -> (StatusCode, &'static str) {
        match self {
            Self::Login => (StatusCode::UNAUTHORIZED, "Bitte anmelden."),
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
            Self::Database => (
                StatusCode::SERVICE_UNAVAILABLE,
                "Der Dienst ist vorübergehend nicht verfügbar.",
            ),
        }
    }
}

impl From<sqlx::Error> for Error {
    fn from(_: sqlx::Error) -> Self {
        // SQL errors can contain credentials, statements and personal values.
        Self::Database
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Device {
    Browser,
    Mobile(Uuid),
    Desktop { id: Uuid, app: String },
    Paired(Uuid),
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

/// Profile is only for identity/logout; it is not authorization to read app data.
#[derive(Clone, Copy)]
pub enum Scope<'a> {
    Profile,
    Area(&'a str),
}

pub struct RequestTransaction {
    pub session: Session,
    transaction: Transaction<'static, Postgres>,
}

impl RequestTransaction {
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

    pub async fn commit(self) -> Result<(), Error> {
        self.transaction.commit().await.map_err(Into::into)
    }
}

#[derive(Clone)]
pub struct Database {
    pool: PgPool,
    origin: String,
}

async fn reset(connection: &mut PgConnection) -> Result<(), sqlx::Error> {
    sqlx::raw_sql("RESET ROLE; RESET ALL; SET statement_timeout='5s'; SET lock_timeout='2s'; SET idle_in_transaction_session_timeout='15s'")
        .execute(connection).await?;
    Ok(())
}

impl Database {
    /// Bearer credentials are accepted only by explicitly registered bridge routes.
    pub async fn begin_device(
        &self,
        headers: &HeaderMap,
        capability: &str,
    ) -> Result<RequestTransaction, Error> {
        let value = single_header(headers, "authorization").ok_or(Error::MissingDeviceToken)?;
        let (scheme, token) = value.split_once(' ').unwrap_or((value, ""));
        if !scheme.eq_ignore_ascii_case("bearer") {
            return Err(Error::MissingDeviceToken);
        }
        if token.is_empty() || token.chars().count() > 200 {
            return Err(Error::InvalidDeviceToken);
        }
        let hash = digest(token);
        let mut tx = self.pool.begin().await?;
        let user = sqlx::query("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND d.token_hash=$1) FOR SHARE OF u")
            .bind(&hash).fetch_optional(&mut *tx).await?.ok_or(Error::RevokedDeviceToken)?;
        let id: Uuid = user.try_get("id")?;
        let device = sqlx::query("SELECT id,kind,capabilities FROM devices WHERE user_id=$1 AND NOT revoked AND token_hash=$2 FOR UPDATE")
            .bind(id).bind(&hash).fetch_optional(&mut *tx).await?.ok_or(Error::RevokedDeviceToken)?;
        let device_id: Uuid = device.try_get("id")?;
        let capabilities: Vec<String> = device.try_get("capabilities")?;
        if !capabilities.iter().any(|value| value == capability) {
            return Err(Error::DeviceCapability);
        }
        if device.try_get::<&str, _>("kind")? == "mobile" {
            let live: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM sessions WHERE device_id=$1 AND expires>clock_timestamp())")
                .bind(device_id).fetch_one(&mut *tx).await?;
            if !live {
                return Err(Error::DeviceCapability);
            }
        }
        sqlx::query("UPDATE devices SET last_seen=now() WHERE id=$1")
            .bind(device_id)
            .execute(&mut *tx)
            .await?;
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
        Ok(RequestTransaction {
            session,
            transaction: tx,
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

    pub async fn connect(url: &str, origin: &str) -> Result<Self, Error> {
        Self::connect_with_limit(url, origin, 8).await
    }

    async fn connect_with_limit(url: &str, origin: &str, limit: u32) -> Result<Self, Error> {
        let options = sqlx::postgres::PgConnectOptions::from_str(url)?.disable_statement_logging();
        let pool = PgPoolOptions::new()
            .max_connections(limit)
            .acquire_timeout(Duration::from_secs(2))
            .after_connect(|connection, _| Box::pin(async move {
                reset(connection).await?;
                let safe: bool = sqlx::query_scalar("SELECT NOT (rolsuper OR rolbypassrls OR rolcanlogin) AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relowner=r.oid AND n.nspname='public') FROM pg_roles r WHERE rolname='lumen_app'")
                    .fetch_one(connection).await?;
                if !safe {
                    return Err(sqlx::Error::Protocol("lumen_app must be a non-owner RLS role".into()));
                }
                Ok(())
            }))
            .after_release(|connection, _| Box::pin(async move {
                reset(connection).await?;
                let clear: bool = sqlx::query_scalar("SELECT nullif(current_setting('lumen.user_id',true),'') IS NULL AND current_user=session_user")
                    .fetch_one(connection).await?;
                Ok(clear)
            }))
            .connect_with(options).await?;
        Ok(Self {
            pool,
            origin: origin.to_owned(),
        })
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
        if write && single_header(headers, "origin") != Some(self.origin.as_str()) {
            return Err(Error::Origin);
        }
        let hash = digest(session_cookie(headers)?);
        let mut tx = self.pool.begin().await?;
        let row = sqlx::query("SELECT u.id,u.name,u.email,u.admin,s.csrf,s.device_id FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=$1 AND s.expires>clock_timestamp() AND u.active FOR SHARE OF u,s")
            .bind(&hash).fetch_optional(&mut *tx).await?.ok_or(Error::Login)?;
        let csrf: String = row.try_get("csrf")?;
        if write
            && !bool::from(
                single_header(headers, "x-lumen-csrf")
                    .unwrap_or("")
                    .as_bytes()
                    .ct_eq(csrf.as_bytes()),
            )
        {
            return Err(Error::Csrf);
        }
        let id: Uuid = row.try_get("id")?;
        let mut session = Session {
            id,
            name: row.try_get("name")?,
            email: row.try_get("email")?,
            admin: row.try_get("admin")?,
            csrf,
            device: Device::Browser,
            capabilities: Vec::new(),
        };
        if let Some(device_id) = row.try_get::<Option<Uuid>, _>("device_id")? {
            let device = sqlx::query("SELECT kind,capabilities,permissions_revision FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
                .bind(device_id).bind(id).fetch_optional(&mut *tx).await?.ok_or(Error::Login)?;
            session.admin = false;
            session.capabilities = device.try_get("capabilities")?;
            match device.try_get::<&str, _>("kind")? {
                "mobile" => session.device = Device::Mobile(device_id),
                "desktop" => {
                    let app: String = sqlx::query_scalar("SELECT app FROM desktop_app_logins WHERE session_hash=$1 AND user_id=$2 AND device_id=$3 AND consumed AND origin=$4 AND permissions_revision=$5 FOR SHARE")
                        .bind(&hash).bind(id).bind(device_id).bind(&self.origin)
                        .bind(device.try_get::<i32, _>("permissions_revision")?)
                        .fetch_optional(&mut *tx).await?.ok_or(Error::Desktop)?;
                    let area = desktop_area(&app).ok_or(Error::Desktop)?;
                    if !session.capabilities.iter().any(|value| value == area) {
                        return Err(Error::Desktop);
                    }
                    session.capabilities = vec![area.to_owned()];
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
        // Row locking can wait across expiry; check the clock again after all fences.
        let live: bool = sqlx::query_scalar(
            "SELECT expires>clock_timestamp() FROM sessions WHERE token_hash=$1",
        )
        .bind(&hash)
        .fetch_one(&mut *tx)
        .await?;
        if !live {
            return Err(Error::Login);
        }
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(id.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session,
            transaction: tx,
        })
    }

    pub async fn close(&self) {
        self.pool.close().await;
    }
}

fn single_header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let value = values.next()?.to_str().ok()?;
    if values.next().is_some() {
        None
    } else {
        Some(value)
    }
}

fn digest(token: &str) -> String {
    Sha256::digest(token.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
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
];

fn desktop_area(app: &str) -> Option<&str> {
    match app {
        "notes" | "projects" | "code" | "inbox" => Some(app),
        "compose" => Some("translate"),
        "audio" => Some("media"),
        "vault" => Some("vault_sync"),
        _ => None,
    }
}

#[cfg(test)]
mod tests;
