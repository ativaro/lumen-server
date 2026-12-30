//! Revision-bound Inbox preferences keep the existing defaults and private account bindings.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use caseless::Caseless;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet, HashSet};
use uuid::Uuid;

#[derive(Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
struct Style {
    color: Option<String>,
    labels: Vec<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
struct Calendar {
    event_styles: BTreeMap<Uuid, Option<Style>>,
    view: String,
    visible: Option<Vec<Uuid>>,
    colors: BTreeMap<Uuid, Option<String>>,
}
impl Default for Calendar {
    fn default() -> Self {
        Self {
            event_styles: BTreeMap::new(),
            view: "month".into(),
            visible: None,
            colors: BTreeMap::new(),
        }
    }
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Template {
    name: String,
    body: String,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Group {
    name: String,
    emails: Vec<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Search {
    name: String,
    account_id: Uuid,
    filters: Value,
}
#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
struct Preferences {
    revision: i64,
    saved_searches: Vec<Search>,
    recipient_groups: Vec<Group>,
    templates: Vec<Template>,
    notify_mail: bool,
    mail_notice_mode: String,
    notify_calendar: bool,
    notify_followup: bool,
    shortcuts: bool,
    auto_next: bool,
    auto_analyze: bool,
    load_images: bool,
    poll_minutes: i32,
    week_start: String,
    default_account: Option<Uuid>,
    calendar: Calendar,
    /// Her MCP connection that suggests addresses while she writes (`inbox_recipients`). A column of its own, never
    /// part of the stored payload.
    contact_service_id: Option<Uuid>,
}
impl Default for Preferences {
    fn default() -> Self {
        Self {
            revision: 0,
            saved_searches: vec![],
            recipient_groups: vec![],
            templates: vec![],
            notify_mail: false,
            mail_notice_mode: "all".into(),
            notify_calendar: false,
            notify_followup: false,
            shortcuts: false,
            auto_next: false,
            auto_analyze: false,
            load_images: false,
            poll_minutes: 5,
            week_start: "monday".into(),
            default_account: None,
            calendar: Calendar::default(),
            contact_service_id: None,
        }
    }
}
fn folded(s: &str) -> String {
    s.chars().default_case_fold().collect()
}
fn text(s: &str, max: usize, printable: bool) -> Result<(), ApiError> {
    if s.trim().is_empty()
        || s.chars().count() > max
        || s.contains('\0')
        || printable && s.chars().any(|c| c < ' ')
    {
        return Err(invalid());
    }
    Ok(())
}
fn color(s: &Option<String>) -> Result<(), ApiError> {
    if s.as_deref()
        .is_some_and(|s| !matches!(s, "mint" | "blue" | "amber" | "violet" | "rose"))
    {
        return Err(invalid());
    }
    Ok(())
}
impl Preferences {
    fn parse(value: Value) -> Result<Self, ApiError> {
        let mut value: Self = serde_json::from_value(value).map_err(|_| invalid())?;
        if value.revision < 0
            || value.saved_searches.len() > 30
            || value.recipient_groups.len() > 30
            || value.templates.len() > 30
            || !matches!(value.mail_notice_mode.as_str(), "all" | "relevant")
            || !matches!(value.poll_minutes, 0 | 5 | 15)
            || !matches!(value.week_start.as_str(), "monday" | "sunday")
        {
            return Err(invalid());
        }
        let mut searches = HashSet::new();
        for search in &mut value.saved_searches {
            text(&search.name, 100, true)?;
            if !searches.insert((search.account_id, folded(search.name.trim()))) {
                return Err(invalid());
            }
            if search.filters.get("status").is_some_and(Value::is_null) {
                return Err(invalid());
            }
            let parsed: crate::inbox_search::Search =
                serde_json::from_value(search.filters.clone()).map_err(|_| invalid())?;
            parsed.criteria()?;
            if search
                .filters
                .get("cursor")
                .is_some_and(|v| !v.is_null() && v.as_str() != Some(""))
            {
                return Err(invalid());
            }
            search.filters = serde_json::to_value(parsed).map_err(|_| invalid())?;
            if search.filters["status"].is_null() {
                search.filters["status"] = json!("any");
            }
        }
        for group in &value.recipient_groups {
            text(&group.name, 100, true)?;
            if !(1..=100).contains(&group.emails.len()) {
                return Err(invalid());
            }
            let mut emails = HashSet::new();
            for email in &group.emails {
                crate::inbox_identity::address(email)?;
                if !emails.insert(folded(email)) {
                    return Err(invalid());
                }
            }
        }
        for template in &value.templates {
            text(&template.name, 100, false)?;
            text(&template.body, 6000, false)?;
        }
        let calendar = &mut value.calendar;
        if calendar.event_styles.len() > 2000
            || calendar.colors.len() > 200
            || calendar.visible.as_ref().is_some_and(|v| v.len() > 200)
            || !matches!(calendar.view.as_str(), "month" | "week" | "day" | "agenda")
        {
            return Err(invalid());
        }
        for c in calendar.colors.values() {
            color(c)?;
        }
        for style in calendar.event_styles.values_mut().flatten() {
            color(&style.color)?;
            if style.labels.len() > 10 {
                return Err(invalid());
            }
            let mut labels = HashSet::new();
            let mut normalized = vec![];
            for label in &style.labels {
                let label = label.trim();
                text(label, 50, true)?;
                if labels.insert(folded(label)) {
                    normalized.push(label.to_owned());
                }
            }
            style.labels = normalized;
        }
        Ok(value)
    }
    fn json(self) -> Result<Value, ApiError> {
        serde_json::to_value(self).map_err(|_| invalid())
    }
}
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("inbox")).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    Ok(tx)
}
pub async fn read(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = read_in(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn read_in(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row: Option<(i32, SqlJson<Value>, Option<Uuid>)> = sqlx::query_as(
        "SELECT revision,payload,contact_service_id FROM inbox_preferences WHERE owner_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?;
    let value = if let Some((revision, SqlJson(mut payload), contacts)) = row {
        payload["revision"] = json!(revision);
        payload["contact_service_id"] = json!(contacts);
        Preferences::parse(payload)?
    } else {
        Preferences::default()
    };
    value.json()
}

pub(crate) async fn contact_service(tx: &mut RequestTransaction) -> Result<Option<Uuid>, ApiError> {
    let chosen: Option<Option<Uuid>> = sqlx::query_scalar(
        "SELECT contact_service_id FROM inbox_preferences WHERE owner_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?;
    Ok(chosen.flatten())
}

pub async fn calendar_read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let Json(value) = read(State(db), headers).await?;
    let mut calendar = value["calendar"].clone();
    calendar["week_start"] = value["week_start"].clone();
    calendar["notify_calendar"] = value["notify_calendar"].clone();
    Ok(Json(calendar))
}

pub async fn calendar_save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, changes, slot) = crate::notes::input(
        &db,
        request,
        8 * 1024 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let _: Calendar = serde_json::from_value(changes.clone()).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::PATCH).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("inbox-organize:{}", tx.session.id)).execute(tx.connection()).await?;
        let old: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT payload FROM inbox_preferences WHERE owner_id=lumen_uid()")
            .fetch_optional(tx.connection()).await?;
        let mut payload = old.map_or_else(|| json!({}), |old| old.0);
        let current = payload.get("calendar").cloned().unwrap_or_else(|| json!({}));
        let mut current = Preferences::parse(json!({"calendar":current}))?.json()?["calendar"].clone();
        for (key, value) in changes.as_object().ok_or_else(invalid)? {
            if matches!(key.as_str(), "colors" | "event_styles") {
                let target = current[key].as_object_mut().ok_or_else(invalid)?;
                for (id, value) in value.as_object().ok_or_else(invalid)? {
                    if value.is_null() { target.remove(id); }
                    else { target.insert(id.clone(), value.clone()); }
                }
            } else { current[key] = value.clone(); }
        }
        let current = Preferences::parse(json!({"calendar":current}))?.json()?["calendar"].clone();
        payload["calendar"] = current.clone();
        sqlx::query("INSERT INTO inbox_preferences(owner_id,payload) VALUES(lumen_uid(),$1) ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload,revision=inbox_preferences.revision+1,updated=now()")
            .bind(SqlJson(payload)).execute(tx.connection()).await?;
        tx.commit().await?;
        Ok(current)
    }).await.map(Json)
}

pub async fn save(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        8 * 1024 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let value = Preferences::parse(value)?;
    crate::telemetry::owned_request(async move{
        let _slot=slot;
        if let Some(service)=value.contact_service_id {
            let mut tx=begin(&db,&headers,&Method::PUT).await?;
            let user=tx.session.id;
            let before=contact_service(&mut tx).await?;
            tx.commit().await?;
            // Only a connection she newly chose is asked what it offers, with no transaction open.
            if before!=Some(service) {crate::inbox_recipients::searches(&db,user,service).await?;}
        }
        let mut tx=begin(&db,&headers,&Method::PUT).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("inbox-organize:{}",tx.session.id)).execute(tx.connection()).await?;
        let accounts=value.saved_searches.iter().map(|s|s.account_id).chain(value.default_account).collect::<BTreeSet<_>>();
        if !accounts.is_empty(){
            let found:Vec<Uuid>=sqlx::query_scalar("SELECT id FROM mail_accounts WHERE id=ANY($1) AND user_id=lumen_uid() AND NOT revoked ORDER BY id FOR SHARE").bind(accounts.iter().copied().collect::<Vec<_>>()).fetch_all(tx.connection()).await?;
            if found.len()!=accounts.len(){return Err(ApiError(StatusCode::NOT_FOUND,"Mailkonto nicht gefunden."));}
        }
        let before:Option<i32>=sqlx::query_scalar("SELECT revision FROM inbox_preferences WHERE owner_id=lumen_uid()").fetch_optional(tx.connection()).await?;
        if i64::from(before.unwrap_or(0))!=value.revision{return Err(ApiError(StatusCode::CONFLICT,"Einstellungen inzwischen geändert. Bitte neu laden."));}
        let chosen=value.contact_service_id;
        let before=contact_service(&mut tx).await?;
        // What was noted about an ended sign-in goes with the choice it belonged to.
        if before!=chosen {
            sqlx::query("UPDATE inbox_preferences SET read_check=NULL WHERE owner_id=lumen_uid()").execute(tx.connection()).await?;
            for service in before.into_iter().chain(chosen) {crate::account_sign_in::clear(&mut tx,crate::mail_oauth::Store::Contacts,service).await?;}
        }
        let mut payload=value.json()?;let fields=payload.as_object_mut().ok_or_else(invalid)?;fields.remove("revision");fields.remove("contact_service_id");
        let revision:i32=sqlx::query_scalar("INSERT INTO inbox_preferences(owner_id,payload,contact_service_id) VALUES(lumen_uid(),$1,$2) ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload,contact_service_id=excluded.contact_service_id,revision=inbox_preferences.revision+1,updated=now() RETURNING revision").bind(SqlJson(&payload)).bind(chosen).fetch_one(tx.connection()).await?;
        crate::events::account(&mut tx,"inbox.settings",json!({})).await?;payload["revision"]=json!(revision);payload["contact_service_id"]=json!(chosen);
        if before!=chosen && let Some(id)=chosen {
            crate::account_read::start(&db,tx,&[(crate::mail_oauth::Store::Contacts,id)]).await?;
        } else {tx.commit().await?;}
        Ok(payload)
    }).await.map(Json)
}
