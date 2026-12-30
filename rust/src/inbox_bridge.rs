//! Session-assigned mail/DAV pairs. Neither a domain nor a message authorizes a sender.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_accounts,
    calendar_dav::Client,
    calendar_shared,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use uuid::Uuid;

pub mod contacts;
pub mod pool;
pub mod portal;
use pool::profiles;
#[cfg(test)]
mod tests;

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Für dieses Konto ist keine passende Serververbindung eingerichtet. Bitte die Serververwaltung prüfen lassen.",
);
const CHOOSE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Bitte eine bestätigte Absenderadresse auswählen und erneut prüfen.",
);
pub(crate) const MANAGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Verbindung unter Konten beim zugehörigen Postfach verwalten.",
);

#[derive(Deserialize, Clone, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Profile {
    owner: Uuid,
    id: Uuid,
    address: String,
    senders: Vec<String>,
    imap_target: Uuid,
    smtp_target: Uuid,
    dav_target: Uuid,
    #[serde(default = "calendar_root")]
    calendar_path: String,
    #[serde(default = "contacts_root")]
    contacts_path: String,
    mail_login: String,
    dav_login: String,
}

fn calendar_root() -> String {
    "/caldav/".into()
}
fn contacts_root() -> String {
    "/carddav/".into()
}

impl Profile {
    fn matches(&self, owner: Uuid, id: Uuid) -> bool {
        self.owner == owner && self.id == id
    }
    fn validate(&self) -> Result<(), ApiError> {
        for path in [&self.calendar_path, &self.contacts_path] {
            if !path.starts_with('/')
                || path.starts_with("//")
                || path.contains(['\\', '?', '#', '%'])
                || path.split('/').any(|s| matches!(s, "." | ".."))
                || path.chars().any(|c| c.is_control() || c.is_whitespace())
            {
                return Err(UNAVAILABLE);
            }
        }
        for link in [&self.mail_login, &self.dav_login] {
            let url = reqwest::Url::parse(link).map_err(|_| UNAVAILABLE)?;
            if url.scheme() != "https"
                || url.host().is_none()
                || !url.username().is_empty()
                || url.password().is_some()
                || url.query().is_some()
                || url.fragment().is_some()
            {
                return Err(UNAVAILABLE);
            }
        }
        let mut seen = BTreeSet::new();
        if !self.senders.contains(&self.address)
            || self.senders.iter().any(|a| {
                crate::inbox_identity::address(a).is_err() || !seen.insert(a.to_ascii_lowercase())
            })
        {
            return Err(UNAVAILABLE);
        }
        Ok(())
    }
    fn selection(&self, enabled: &[String], default: &str) -> Result<Value, ApiError> {
        if !enabled.iter().any(|s| s == default)
            || enabled.iter().any(|s| !self.senders.contains(s))
            || enabled.iter().collect::<BTreeSet<_>>().len() != enabled.len()
        {
            return Err(CHOOSE);
        }
        Ok(json!({"profile":self.id,"provider":"proton","senders":enabled,"default":default}))
    }
    fn public(&self, installation: &str, address: &str) -> Value {
        let login = |url: &str| {
            let Some(path) = url.strip_prefix(&format!("{installation}/")) else {
                return url.to_owned();
            };
            if path.starts_with(&format!("api/inbox/bridges/session/{}/", self.id)) {
                format!("{address}/{path}")
            } else {
                url.to_owned()
            }
        };
        json!({"id":self.id,"address":self.address,"senders":self.senders,"mail_login":login(&self.mail_login),"dav_login":login(&self.dav_login)})
    }
    fn bound(&self, account: &Value) -> bool {
        account["address"] == self.address
            && account["user_id"] == self.owner.to_string()
            && account["imap_target"] == self.imap_target.to_string()
            && account["smtp_target"] == self.smtp_target.to_string()
    }
}

fn profile(user: Uuid, id: Uuid) -> Result<Profile, ApiError> {
    profiles()?
        .into_iter()
        .find(|p| p.matches(user, id))
        .ok_or(UNAVAILABLE)
}
pub async fn available(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let address = db.request_address(&headers).await?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::GET).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let entries = profiles()?
        .into_iter()
        .filter(|p| p.owner == tx.session.id)
        .map(|p| p.public(db.origin(), &address))
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(entries)))
}

pub(crate) fn is_managed(row: &Value) -> bool {
    row["preferences"]["bridge"].is_object()
}
pub(crate) fn binding(row: &Value) -> Result<Profile, ApiError> {
    let id = crate::drive_edit::id(&row["preferences"]["bridge"], "profile")?.ok_or(UNAVAILABLE)?;
    let user = crate::drive_edit::id(row, "user_id")?.ok_or(UNAVAILABLE)?;
    let p = profile(user, id)?;
    if !p.bound(row) {
        return Err(UNAVAILABLE);
    }
    Ok(p)
}
fn sender_for<'a>(row: &'a Value, requested: Option<&'a str>) -> Result<&'a str, ApiError> {
    let primary = row["address"].as_str().ok_or_else(invalid)?;
    let Some(bridge) = row["preferences"].get("bridge") else {
        return if requested.is_none_or(|r| r == primary) {
            Ok(primary)
        } else {
            Err(CHOOSE)
        };
    };
    let from = requested.ok_or(CHOOSE)?;
    if bridge["senders"]
        .as_array()
        .is_some_and(|list| list.iter().any(|s| s == from))
    {
        Ok(from)
    } else {
        Err(CHOOSE)
    }
}
pub(crate) fn sender<'a>(row: &'a Value, requested: Option<&'a str>) -> Result<&'a str, ApiError> {
    let address = sender_for(row, requested)?;
    if is_managed(row) && !binding(row)?.senders.iter().any(|s| s == address) {
        return Err(CHOOSE);
    }
    Ok(address)
}
pub(crate) fn reply_sender(enabled: &[String], to: &str, cc: &str) -> String {
    let Ok(addresses) = crate::code_mail::recipients(&format!("{to},{cc}"), "") else {
        return String::new();
    };
    let mut matches = enabled
        .iter()
        .filter(|s| addresses.iter().any(|a| a.eq_ignore_ascii_case(s)));
    match (matches.next(), matches.next()) {
        (Some(first), None) => first.clone(),
        _ => String::new(),
    }
}
pub(crate) fn reply(
    row: &Value,
    to: &str,
    cc: &str,
    forward: bool,
    recipients: &mut Vec<String>,
    copies: &mut Vec<String>,
) -> Result<Option<String>, ApiError> {
    if !is_managed(row) {
        return Ok(None);
    }
    let p = binding(row)?;
    let other = |v: &String| !p.senders.iter().any(|s| s.eq_ignore_ascii_case(v));
    recipients.retain(other);
    copies.retain(other);
    let settings = &row["preferences"]["bridge"];
    let active = p
        .senders
        .into_iter()
        .filter(|a| {
            settings["senders"]
                .as_array()
                .is_some_and(|list| list.iter().any(|s| s == a))
        })
        .collect::<Vec<_>>();
    Ok(Some(if forward {
        settings["default"].as_str().unwrap_or("").to_owned()
    } else {
        reply_sender(&active, to, cc)
    }))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Connect {
    profile: Uuid,
    id: Uuid,
    #[serde(default)]
    revision: i64,
    #[serde(default)]
    senders: Vec<String>,
    #[serde(default)]
    default: String,
    #[serde(default)]
    consent: bool,
    #[serde(default)]
    experimental: bool,
    action: String,
}
fn password(s: &str) -> Result<(), ApiError> {
    if s.is_empty() || s.len() > 4000 || s.contains(['\r', '\n', '\0']) {
        return Err(invalid());
    }
    Ok(())
}

#[derive(PartialEq)]
struct Targets {
    imap: Value,
    smtp: Value,
    dav: Value,
}
async fn targets(tx: &mut RequestTransaction, p: &Profile) -> Result<Targets, ApiError> {
    let imap = crate::inbox_accounts::target(tx, p.imap_target, "imap").await?;
    let smtp = crate::inbox_accounts::target(tx, p.smtp_target, "smtp").await?;
    let dav = calendar_accounts::target(tx, p.dav_target).await?;
    let ends = Targets { imap, smtp, dav };
    pool::get(p.id)?.check(p, &ends)?;
    Ok(ends)
}
pub async fn connect(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        100000,
        Some(crate::access::Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let body: Connect = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    let p = profile(tx.session.id, body.profile)?;
    let ends = targets(&mut tx, &p).await?;
    let saving = body.action == "save";
    let checking = body.action == "check" && body.revision > 0;
    let mail = body.action == "mail" || saving || checking;
    let dav = body.action == "dav" || saving || checking;
    if !mail && !dav || dav && !body.experimental || saving && !body.consent || body.revision < 0 {
        return Err(invalid());
    }
    if body.revision > 0 {
        let (row, _) = crate::mail_folders::account(&mut tx, body.id, false).await?;
        if !is_managed(&row) || binding(&row)? != p || row["revision"] != body.revision {
            return Err(MANAGED);
        }
    }
    tx.commit().await?;
    let slot = pool::get(p.id)?;
    let mut active = p.clone();
    let mut mail_key = Value::Null;
    let mut dav_key = Value::Null;
    if mail {
        mail_key = slot.identity(p.owner, "mail").await?;
        let senders: Vec<String> =
            serde_json::from_value(mail_key["senders"].clone()).map_err(|_| UNAVAILABLE)?;
        let first = senders.first().ok_or(UNAVAILABLE)?;
        if !p.address.is_empty() && *first != p.address {
            return Err(MANAGED);
        }
        active.address = first.clone();
        active.senders = senders;
        active.validate()?;
    }
    if dav {
        if active.address.is_empty() {
            return Err(CHOOSE);
        }
        dav_key = slot.identity(p.owner, "dav").await?;
    }
    let mail_secret = mail_key["password"].as_str().unwrap_or_default();
    let dav_secret = dav_key["password"].as_str().unwrap_or_default();
    probe(
        &active,
        &ends,
        mail.then_some(mail_secret),
        dav.then_some(dav_secret),
    )
    .await?;
    if !saving {
        let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
        crate::inbox_metadata::lock(&mut tx).await?;
        crate::task_approvals::needs_key(&mut tx).await?;
        pool::lock(&mut tx).await?;
        if profile(tx.session.id, p.id)? != p || targets(&mut tx, &p).await? != ends {
            return Err(UNAVAILABLE);
        }
        if mail && !checking {
            active = pool::confirm(&p, active.senders)?;
        }
        tx.commit().await?;
        return Ok(Json(
            json!({"verified":true,"profile":active.public(db.origin(), &db.request_address(&headers).await?)}),
        ));
    }
    if active != p {
        return Err(CHOOSE);
    }
    let chosen = p.selection(&body.senders, &body.default)?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    if profile(tx.session.id, body.profile)? != p || targets(&mut tx, &p).await? != ends {
        return Err(UNAVAILABLE);
    }
    let result = crate::inbox_accounts::connect_pair(
        &mut tx,
        body.id,
        body.revision,
        &p.address,
        (p.imap_target, p.smtp_target),
        mail_secret,
        chosen,
    )
    .await?;
    calendar_accounts::connect_pair(
        &mut tx,
        body.id,
        p.dav_target,
        &p.address,
        dav_secret,
        (p.id, &p.calendar_path),
        body.revision > 0,
    )
    .await?;
    use crate::mail_oauth::Store;
    crate::account_read::start(
        &db,
        tx,
        &[(Store::Mail, body.id), (Store::Calendar, body.id)],
    )
    .await?;
    Ok(Json(result))
}
pub(crate) fn validate_calendar(cfg: &Value) -> Result<(), ApiError> {
    let owner = crate::drive_edit::id(cfg, "user_id")?.ok_or(UNAVAILABLE)?;
    let p = profile(
        owner,
        crate::drive_edit::id(cfg, "bridge")?.ok_or(UNAVAILABLE)?,
    )?;
    if cfg["username"] != p.address
        || cfg["target_id"] != p.dav_target.to_string()
        || cfg["path"] != p.calendar_path
    {
        return Err(MANAGED);
    }
    Ok(())
}
pub(crate) fn calendar_config(p: &Profile, row: &Value) -> Result<Value, ApiError> {
    let cfg = calendar_accounts::credentials(row)?;
    if cfg["bridge"] != p.id.to_string()
        || cfg["username"] != p.address
        || cfg["target_id"] != p.dav_target.to_string()
        || cfg["path"] != p.calendar_path
    {
        return Err(MANAGED);
    }
    Ok(cfg)
}

async fn probe(
    p: &Profile,
    ends: &Targets,
    mail: Option<&str>,
    dav: Option<&str>,
) -> Result<(), ApiError> {
    let _permit = crate::mail_folders::PROVIDER_IO
        .acquire()
        .await
        .map_err(|_| UNAVAILABLE)?;
    if let Some(mail_secret) = mail {
        password(mail_secret)?;
        let (incoming, outgoing) = tokio::join!(
            crate::mail_transport::folders(&ends.imap, &p.address, mail_secret, false),
            crate::mail_smtp::verify(&ends.smtp, &p.address, mail_secret, false)
        );
        if incoming.is_err() || outgoing.is_err() {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Mailverbindung fehlgeschlagen. Bitte die Anmeldung in der Mail Bridge prüfen.",
            ));
        }
    }
    if let Some(dav_secret) = dav {
        password(dav_secret)?;
        let client = Client::new(
            &ends.dav,
            &json!({"username":p.address,"password":dav_secret}),
        )
        .await?;
        let (calendars, contacts) = tokio::join!(client.collections(&p.calendar_path), async {
            client.addressbook(&p.contacts_path).await?.cards().await
        });
        if !calendars.is_ok_and(|entries| entries.iter().any(|e| e["writable"] != false))
            || contacts.is_err()
        {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Kalender oder Kontakte nicht erreichbar. Bitte dasselbe Proton-Konto in Carbonate anmelden.",
            ));
        }
    }
    Ok(())
}
mod update;
pub(crate) use update::check as update_check;
