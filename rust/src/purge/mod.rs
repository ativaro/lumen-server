//! Deleting for good. The one way for every bin but Drive and Photos (`drive_edit/trash.rs`) and the one at the mail
//! provider (`mail.rs`), which share the device rule and the signature: `POST /api/trash/{kind}` first names exactly what would go and what stays, and why, and
//! signs that set; the same call with those ids and the signature deletes exactly those. It is the person's own act:
//! no tool, run, worker, paired program, bridge route or MCP reaches it (`tests/test_purge.py`).
//!
//! Each kind is a module with `AREA` (the device right its app needs), `find` (the named entries, or all of its bin,
//! locked `FOR UPDATE` in id order; with `wanted.all` everything, else only what lies in the bin among `wanted.ids`)
//! and `remove` (deletes exactly `found.items`). `find` keeps `stamp` different for every state of an entry: a changed
//! or restored one no longer matches the signature.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::hmac;
use serde_json::{Value, json};
use std::collections::HashSet;
use uuid::Uuid;

pub mod audio;
pub mod bookmarks;
pub mod calendar;
pub mod contacts;
pub mod drafts;
pub mod inbox_tasks;
pub mod library;
pub mod locked;
pub mod mail;
pub mod notes;
pub mod project_tasks;
pub mod projects;
pub mod receipts;

pub const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Papierkorb geändert oder leer. Bitte erneut prüfen.",
);
pub const NOT_YET: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Hier lässt sich noch nicht endgültig löschen.",
);
const NO_KEY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Endgültig löschen geht nur mit dem Schlüssel der Person. Bitte die Desktop-Anwendung neu verbinden oder im Browser löschen.",
);

/// What the person asks for: the whole bin or the entries named. A calendar or project narrows the bin.
pub struct Wanted {
    pub all: bool,
    pub ids: Vec<String>,
    pub calendar: Option<Uuid>,
    pub project: Option<Uuid>,
}
pub struct Entry {
    /// The row's id; a cancelled occurrence adds its key.
    pub id: String,
    pub name: String,
    pub stamp: String,
}
/// An entry that stays, with its sentence (`{0}` is the name).
pub struct Stays {
    pub id: String,
    pub name: String,
    pub reason: &'static str,
}
#[derive(Default)]
pub struct Found {
    pub items: Vec<Entry>,
    pub stays: Vec<Stays>,
    /// How many entries go along with `items`, for the dialog; the stamps name them, so a new one voids the answer.
    pub goes: usize,
}

/// Deleting for good is the person's own act: in her browser, on her phone, or in a window of her desktop that was
/// issued with her own key. The device token alone may sit in any program on that computer.
pub async fn person(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    match tx.session.device {
        Device::Browser | Device::Mobile(_) => Ok(()),
        Device::Desktop { .. } => {
            if tx.person_key().await? {
                Ok(())
            } else {
                Err(crate::task_approvals::key_refusal(tx, NO_KEY).await?)
            }
        }
        Device::Worker | Device::Paired(_) => Err(crate::access::Error::Scope.into()),
    }
}

fn key() -> Result<hmac::Key, ApiError> {
    let secret = std::env::var("LUMEN_SECRET_KEY")
        .ok()
        .filter(|s| s.len() >= 32)
        .ok_or(crate::access::Error::Database)?;
    Ok(hmac::Key::new(hmac::HMAC_SHA256, secret.as_bytes()))
}
/// The confirmation of one exact set. `message` starts with its own word per use and names account and session.
pub(crate) fn sign(message: &[u8]) -> Result<String, ApiError> {
    Ok(URL_SAFE_NO_PAD.encode(hmac::sign(&key()?, message).as_ref()))
}
pub(crate) fn signed(message: &[u8], confirmation: &str) -> Result<bool, ApiError> {
    let key = key()?;
    Ok(URL_SAFE_NO_PAD
        .decode(confirmation)
        .is_ok_and(|tag| hmac::verify(&key, message, &tag).is_ok()))
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Body {
    all: Option<bool>,
    ids: Option<Vec<String>>,
    calendar: Option<Uuid>,
    project: Option<Uuid>,
    confirmation: Option<String>,
}

fn wanted(body: &Body) -> Result<Wanted, ApiError> {
    let ids = body.ids.clone().unwrap_or_default();
    let named = ids.iter().collect::<HashSet<_>>().len();
    match (body.all, &body.ids) {
        // A confirmation deletes only what it names.
        (Some(true), None) if body.confirmation.is_none() => (),
        (None, Some(_)) if named > 0 && named == ids.len() => (),
        _ => return Err(invalid()),
    }
    Ok(Wanted {
        all: body.all == Some(true),
        ids,
        calendar: body.calendar,
        project: body.project,
    })
}

macro_rules! kinds {
    ($($name:literal => $module:ident),+) => {
        fn area(kind: &str) -> Result<&'static str, ApiError> {
            match kind { $($name => Ok($module::AREA),)+ _ => Err(NOT_YET) }
        }
        async fn find(tx: &mut RequestTransaction, kind: &str, wanted: &Wanted) -> Result<Found, ApiError> {
            match kind { $($name => $module::find(tx, kind, wanted).await,)+ _ => Err(NOT_YET) }
        }
        async fn remove(tx: &mut RequestTransaction, kind: &str, found: &Found) -> Result<(), ApiError> {
            match kind { $($name => $module::remove(tx, kind, found).await,)+ _ => Err(NOT_YET) }
        }
    };
}
kinds!(
    "bookmarks" => bookmarks,
    "notes" => notes,
    "calendar" => calendar,
    "contacts" => contacts,
    "drafts" => drafts,
    "tasks" => inbox_tasks,
    "rules" => library,
    "library" => library,
    "projects" => projects,
    "project-tasks" => project_tasks,
    "audio" => audio,
    "locked" => locked
);

pub async fn trash(
    State(database): State<Database>,
    Path(kind): Path<String>,
    headers: HeaderMap,
    Json(body): Json<Body>,
) -> Result<impl axum::response::IntoResponse, ApiError> {
    // One module serves two apps: a window of Inbox holds "inbox", not "code" (`find` still asks for the Code right).
    let area = if kind == "rules" {
        "inbox"
    } else {
        area(&kind)?
    };
    let mut tx = database
        .begin(&headers, &Method::POST, Scope::Area(area))
        .await?;
    person(&mut tx).await?;
    let wanted = wanted(&body)?;
    let mut found = find(&mut tx, &kind, &wanted).await?;
    found.items.sort_by(|a, b| a.id.cmp(&b.id));
    let there = found.items.len() + found.stays.len();
    if there == 0
        || (!wanted.all && there != wanted.ids.len())
        || (body.confirmation.is_some() && !found.stays.is_empty())
    {
        return Err(CHANGED);
    }
    let set: Vec<_> = found.items.iter().map(|e| (&e.id, &e.stamp)).collect();
    let message = format!(
        "lumen-purge\n{}",
        json!([
            tx.session.id,
            tx.session.csrf,
            kind,
            wanted.calendar,
            wanted.project,
            set
        ])
    );
    let answer = if let Some(confirmation) = &body.confirmation {
        if !signed(message.as_bytes(), confirmation)? {
            return Err(CHANGED);
        }
        remove(&mut tx, &kind, &found).await?;
        json!({"deleted": found.items.len()})
    } else {
        let language = crate::english::chosen(&mut tx).await?;
        let items: Vec<Value> = found
            .items
            .iter()
            .map(|e| json!({"id": e.id, "name": e.name}))
            .collect();
        let stays: Vec<Value> = found
            .stays
            .iter()
            .map(|s| json!({"id": s.id, "name": s.name, "reason": crate::english::say(language, s.reason).replace("{0}", &s.name)}))
            .collect();
        let confirmation = (!items.is_empty())
            .then(|| sign(message.as_bytes()))
            .transpose()?;
        json!({"items": items, "stays": stays, "confirmation": confirmation, "goes": found.goes})
    };
    tx.commit().await?;
    Ok(([("cache-control", "no-store")], Json(answer)))
}
