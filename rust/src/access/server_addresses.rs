//! Installation first, then the administrator's additional addresses. No forwarded host.
pub mod remote;
use super::{Database, Error, RequestTransaction, auth_sessions, single_header};
use crate::api::{ApiError, invalid};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::PgExecutor;
use std::net::{Ipv4Addr, Ipv6Addr, SocketAddr};

// Check the literal before URL parsing could normalize a name, credentials or a path.
fn ip(host: &str) -> bool {
    host.parse::<Ipv4Addr>().is_ok()
        || (!host.contains('%') && host.parse::<SocketAddr>().is_ok())
        || host
            .strip_prefix('[')
            .and_then(|v| v.strip_suffix(']'))
            .is_some_and(|v| v.parse::<Ipv6Addr>().is_ok())
}

/// A Host without its port: a proxy may add or drop it, and cookies do not tell ports apart.
fn name(host: &str) -> &str {
    match host.rsplit_once(':') {
        Some((name, port)) if !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()) => name,
        _ => host,
    }
}

fn ip_address(address: &str) -> bool {
    address.split_once("://").is_some_and(|(_, host)| ip(host))
}

impl Database {
    // The installation or preview configuration can change after an address was added.
    fn eligible(&self, address: &str) -> bool {
        address.split_once("://").is_some_and(|(scheme, host)| {
            (scheme == "https" || scheme == "http" && self.origin().starts_with("http://"))
                && !crate::code_preview::in_zone(self, host)
        })
    }

    pub async fn check_origin(&self, headers: &HeaderMap) -> Result<(), Error> {
        self.check_origin_on(headers, &self.pool).await
    }

    pub(super) async fn check_origin_on<'c>(
        &self,
        headers: &HeaderMap,
        conn: impl PgExecutor<'c>,
    ) -> Result<(), Error> {
        let origin = single_header(headers, "origin").ok_or(Error::Origin)?;
        if origin == self.origin() {
            return Ok(());
        }
        let (scheme, host) = origin.split_once("://").ok_or(Error::Origin)?;
        if !self.eligible(origin) {
            return Err(Error::Origin);
        }
        if self
            .origin()
            .split_once("://")
            .is_some_and(|(s, _)| s == scheme)
            && single_header(headers, "host") == Some(host)
            && ip(host)
        {
            return Ok(());
        }
        if sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM server_addresses WHERE address=$1)")
            .bind(origin)
            .fetch_one(conn)
            .await?
        {
            Ok(())
        } else {
            Err(Error::Origin)
        }
    }

    /// OAuth landing pages must also be on the registered host, even for a GET without Origin.
    pub(crate) fn on_host(headers: &HeaderMap, address: &str) -> bool {
        address
            .split_once("://")
            .is_some_and(|(_, host)| single_header(headers, "host").map(name) == Some(name(host)))
    }

    pub async fn host_address(&self, headers: &HeaderMap) -> Result<Option<String>, Error> {
        let (Some(host), Some((scheme, installation))) = (
            single_header(headers, "host"),
            self.origin().split_once("://"),
        ) else {
            return Ok(None);
        };
        if host == installation {
            return Ok(Some(self.origin().to_owned()));
        }
        if crate::code_preview::in_zone(self, host) {
            return Ok(None);
        }
        Ok(sqlx::query_scalar::<_, String>("SELECT address FROM server_addresses WHERE address IN ($1,$2) ORDER BY address DESC LIMIT 1")
            .bind(format!("https://{host}")).bind(format!("http://{host}"))
            .fetch_optional(&self.pool).await?
            .filter(|address| self.eligible(address))
            // Behind a proxy the Host can be an inner address: only an installation without a name goes by it.
            .or_else(|| (ip(host) && ip(installation)).then(|| format!("{scheme}://{host}"))))
    }

    /// For links only. Session and task proofs keep using origin().
    pub async fn request_address(&self, headers: &HeaderMap) -> Result<String, Error> {
        if let Some(origin) = single_header(headers, "origin") {
            match self.check_origin(headers).await {
                Ok(()) => return Ok(origin.to_owned()),
                Err(Error::Origin) => {}
                Err(error) => return Err(error),
            }
        }
        if let Some(address) = self.host_address(headers).await? {
            return Ok(address);
        }
        self.main_address().await
    }

    pub async fn main_address(&self) -> Result<String, Error> {
        Ok(Self::main_on(&self.pool, self.origin()).await?)
    }

    pub(crate) async fn main_on<'c>(
        conn: impl PgExecutor<'c>,
        installation: &str,
    ) -> Result<String, sqlx::Error> {
        Ok(
            sqlx::query_scalar::<_, String>("SELECT address FROM server_addresses WHERE main")
                .fetch_optional(conn)
                .await?
                // Tool calls and the password-link command hold their own connection.
                // Check the same preview zone without acquiring another one.
                .filter(|address| super::PROCESS.get().is_some_and(|db| db.eligible(address)))
                .unwrap_or_else(|| installation.to_owned()),
        )
    }
}

#[derive(serde::Deserialize)]
pub struct Certificate {
    domain: String,
}

#[derive(Default)]
struct CertificateHosts {
    names: Vec<String>,
    extra_ip: String,
}

impl Database {
    /// Caddy needs one IP for clients without SNI. A main IP takes precedence
    /// over the installation IP, which takes precedence over an added IP.
    async fn certificate_hosts(&self) -> Result<CertificateHosts, ApiError> {
        let entries: Vec<(String, bool)> = sqlx::query_as("SELECT address,main FROM server_addresses WHERE address LIKE 'https://%' ORDER BY main DESC, created DESC, address")
            .fetch_all(&self.pool).await?;
        let mut hosts = CertificateHosts::default();
        for (address, main) in entries {
            if !self.eligible(&address) {
                continue;
            }
            let Ok(url) = reqwest::Url::parse(&address) else {
                continue;
            };
            let Some(host) = url.host_str() else { continue };
            if ip(host) {
                if hosts.extra_ip.is_empty() && (main || !ip_address(self.origin())) {
                    hosts.extra_ip = host.trim_matches(['[', ']']).to_owned();
                }
            } else {
                hosts.names.push(host.to_owned());
            }
        }
        Ok(hosts)
    }
}

pub async fn certificate(
    State(db): State<Database>,
    Query(ask): Query<Certificate>,
) -> Result<StatusCode, ApiError> {
    let hosts = db.certificate_hosts().await?;
    let allowed = if let Ok(ip) = ask.domain.parse::<std::net::IpAddr>() {
        if hosts.extra_ip.is_empty() {
            reqwest::Url::parse(db.origin()).is_ok_and(|url| {
                url.scheme() == "https"
                    && url
                        .host_str()
                        .is_some_and(|host| host.trim_matches(['[', ']']) == ip.to_string())
            })
        } else {
            hosts.extra_ip == ip.to_string()
        }
    } else {
        hosts.names.contains(&ask.domain)
    };
    Ok(if allowed {
        StatusCode::NO_CONTENT
    } else {
        StatusCode::FORBIDDEN
    })
}

pub async fn default_ip(State(db): State<Database>) -> Result<String, ApiError> {
    Ok(db.certificate_hosts().await?.extra_ip)
}

const ADDRESS: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Gib eine Adresse wie https://lumen.example.org ein, ohne Pfad und ohne Zugangsdaten.",
);
const HTTPS: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Lumen läuft hier über https. Die Adresse muss mit https:// beginnen.",
);
const PREVIEW: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Diese Adresse gehört zur Vorschau von Projekten. Nimm für Lumen einen anderen Namen.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Adresse ist schon eingetragen oder die Liste hat sich geändert. Bitte lade sie neu.",
);
const ONE_IP: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Mehr als eine IP-Adresse geht nicht. Nimm für die weitere Adresse einen Namen.",
);

/// Reject paths (including ones that URL parsing would erase) and authority
/// tricks before using the same URL serialization as the browser's location.origin.
fn normalized(input: &str) -> Result<String, ApiError> {
    let raw = input.trim();
    let (_, rest) = raw.split_once("://").ok_or(ADDRESS)?;
    let authority = rest.strip_suffix('/').unwrap_or(rest);
    if authority.is_empty()
        || authority.ends_with(':')
        || authority.contains(['/', '\\', '@', '*', '?', '#', '%'])
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return Err(ADDRESS);
    }
    let url = reqwest::Url::parse(raw).map_err(|_| ADDRESS)?;
    let host = url.host_str().ok_or(ADDRESS)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.port() == Some(0)
        || !ip(host)
            && !host.trim_end_matches('.').split('.').all(|part| {
                !part.is_empty()
                    && part
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
            })
    {
        return Err(ADDRESS);
    }
    Ok(url.origin().ascii_serialization())
}

async fn state(db: &Database, mut tx: RequestTransaction) -> Result<Json<Value>, ApiError> {
    let rows: Vec<(String, bool)> =
        sqlx::query_as("SELECT address,main FROM server_addresses ORDER BY created,address")
            .fetch_all(tx.connection())
            .await?;
    tx.commit().await?;
    let main = rows
        .iter()
        .find(|row| row.1 && db.eligible(&row.0))
        .map_or(db.origin(), |row| row.0.as_str());
    let mut addresses = vec![db.origin()];
    addresses.extend(
        rows.iter()
            .map(|row| row.0.as_str())
            .filter(|address| *address != db.origin()),
    );
    Ok(Json(
        json!({"installation":db.origin(),"main":main,"addresses":addresses,
        "services_redirect":crate::mcp_oauth::redirect_uri(main),
        "inbox_redirect":crate::inbox_oauth::callback(main, "microsoft")}),
    ))
}

pub async fn list(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let tx = auth_sessions::admin(&db, &headers, &Method::GET).await?;
    state(&db, tx).await
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    action: String,
    address: String,
}

pub async fn edit(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let edit: Edit =
        serde_json::from_value(Value::Object(auth_sessions::object(request, false).await?))
            .map_err(|_| invalid())?;
    let (mut tx, here) = editing(&db, &headers).await?;
    apply(&db, &mut tx, here, edit).await?;
    state(&db, tx).await
}

async fn editing<'a>(
    db: &Database,
    headers: &'a HeaderMap,
) -> Result<(RequestTransaction, &'a str), ApiError> {
    // Uses the same admin lock as role changes. A waiting writer must still be on an accepted address.
    let mut tx = auth_sessions::admin(db, headers, &Method::POST).await?;
    db.check_origin_on(headers, tx.connection()).await?;
    let here = single_header(headers, "origin").ok_or(Error::Origin)?;
    if !Database::on_host(headers, here) {
        return Err(Error::Origin.into());
    }
    Ok((tx, here))
}

async fn apply(
    db: &Database,
    tx: &mut RequestTransaction,
    here: &str,
    edit: Edit,
) -> Result<(), ApiError> {
    // A saved entry has to remain removable even if it would be rejected now.
    let address = if edit.action == "remove" {
        edit.address
    } else {
        normalized(&edit.address)?
    };
    let installation = address == db.origin();
    let main = edit.action == "main";
    if main && address != here {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Öffne Lumen zuerst unter dieser Adresse.",
        ));
    }
    if !installation && (main || edit.action == "add") {
        if !db.eligible(&address) {
            let plain = address.starts_with("http://") && !db.origin().starts_with("http://");
            return Err(if plain { HTTPS } else { PREVIEW });
        }
        if ip_address(&address) {
            let mut others = sqlx::query_scalar::<_, String>(
                "SELECT address FROM server_addresses WHERE address<>$1",
            )
            .bind(&address)
            .fetch_all(tx.connection())
            .await?;
            others.retain(|other| ip_address(other));
            if !main && (ip_address(db.origin()) || !others.is_empty()) {
                return Err(ONE_IP);
            }
            if main && !others.is_empty() {
                sqlx::query("DELETE FROM server_addresses WHERE address=ANY($1)")
                    .bind(&others)
                    .execute(tx.connection())
                    .await?;
            }
        }
    }
    match edit.action.as_str() {
        "add" => {
            let actor = tx.session.id;
            if installation {
                return Err(CHANGED);
            }
            let added = sqlx::query("INSERT INTO server_addresses(address,created_by) VALUES($1,$2) ON CONFLICT DO NOTHING")
                .bind(&address).bind(actor).execute(tx.connection()).await?;
            if added.rows_affected() != 1 {
                return Err(CHANGED);
            }
        }
        "main" => {
            sqlx::query("UPDATE server_addresses SET main=false WHERE main")
                .execute(tx.connection())
                .await?;
            if !installation && ip_address(&address) {
                let actor = tx.session.id;
                sqlx::query("INSERT INTO server_addresses(address,main,created_by) VALUES($1,true,$2) ON CONFLICT(address) DO UPDATE SET main=true")
                    .bind(&address).bind(actor).execute(tx.connection()).await?;
            } else if !installation
                && sqlx::query("UPDATE server_addresses SET main=true WHERE address=$1")
                    .bind(&address)
                    .execute(tx.connection())
                    .await?
                    .rows_affected()
                    != 1
            {
                return Err(CHANGED);
            }
        }
        "remove" => {
            if installation
                || address == here
                || sqlx::query("DELETE FROM server_addresses WHERE address=$1")
                    .bind(&address)
                    .execute(tx.connection())
                    .await?
                    .rows_affected()
                    != 1
            {
                return Err(CHANGED);
            }
        }
        _ => return Err(invalid()),
    }
    // A restore asked every administrator about the main address: choosing one, or removing it, answers that.
    sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE source_key='server-restored:address' AND NOT resolved AND ($1 OR NOT EXISTS(SELECT 1 FROM server_addresses WHERE main))")
        .bind(main)
        .execute(tx.connection())
        .await?;
    Ok(())
}
