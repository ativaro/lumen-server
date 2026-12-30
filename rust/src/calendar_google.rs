//! Google Calendar over one of the person's own connections to Google's calendar MCP service (`service_client`). The
//! account names that connection and nothing of a sign-in. Google counts every call: Lumen asks when somebody looks.
use crate::{
    access::{Database, RequestTransaction},
    account_sign_in,
    api::{ApiError, invalid},
    calendar_provider::{self, large},
    calendar_shared,
    mail_oauth::Store,
    service_client::{self, Failed},
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{Timestamp, civil::Date};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const READ_TOOLS: [&str; 2] = ["list_calendars", "list_events"];
const WRITE_TOOLS: [&str; 3] = ["get_event", "create_event", "update_event"];
const NO_READ: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieser Verbindung fehlen die Werkzeuge zum Lesen von Kalendern.",
);
const NO_WRITE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieser Verbindung fehlen die Werkzeuge zum Anlegen und Ändern von Terminen.",
);
const NOT_HERE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Für den Kalender braucht es eine eigene Verbindung zu einem Dienst im Netz, nicht über Lumen Vault.",
);
const CONNECTED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Verbindung ist bereits als Kalender verbunden.",
);

/// The connection of a calendar account that has one.
pub(crate) fn service(account: &Value) -> Option<Uuid> {
    account["service_id"].as_str()?.parse().ok()
}

/// Refuses a calendar that was not writable when the account's calendars were last read.
pub(crate) async fn writable(
    tx: &mut RequestTransaction,
    account: Uuid,
    calendar: &str,
) -> Result<(), ApiError> {
    let writable: Option<bool> = sqlx::query_scalar(
        "SELECT writable FROM calendar_external_collections WHERE account_id=$1 AND path=$2 AND active",
    )
    .bind(account)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    match writable {
        Some(true) => Ok(()),
        _ => Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Anbieter-Kalender erlaubt keine Terminänderungen.",
        )),
    }
}

/// After a write: the stored periods of this account are no longer taken for current.
pub(crate) async fn stale(db: &Database, user: Uuid, account: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    sqlx::query("UPDATE calendar_external_ranges r SET refreshed_at=now()-interval '1 day',refresh_after=now() FROM calendar_external_collections c WHERE c.id=r.collection_id AND c.account_id=$1")
        .bind(account)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(())
}

/// The stored calendar behind an account's calendar path, where the account reads over a connection: whoever looks
/// every few seconds reads it through the cache of the view.
pub(crate) async fn collection(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    chosen: &Value,
) -> Result<Option<Uuid>, ApiError> {
    let (Some(account), Some(calendar)) = (
        chosen["account_id"].as_str().and_then(|v| v.parse().ok()),
        chosen["calendar"].as_str(),
    ) else {
        return Ok(None);
    };
    let mut tx = principal.begin(db).await?;
    let row = crate::calendar_accounts::owned(&mut tx, account).await?;
    tx.commit().await?;
    Ok(service(&row).map(|_| Uuid::new_v5(&account, calendar.as_bytes())))
}

pub(crate) struct Client(service_client::Service);
impl Client {
    /// One per piece of work; no database transaction may be open.
    pub(crate) async fn new(db: &Database, user: Uuid, service: Uuid) -> Result<Self, ApiError> {
        service_client::connect(db, user, service)
            .await
            .map(Self)
            .map_err(|error| {
                if crate::mcp_oauth_tokens::refused(&error) {
                    account_sign_in::ENDED
                } else {
                    error
                }
            })
    }
    async fn ask(&mut self, tool: &str, arguments: Value) -> Result<Value, Failed> {
        let answer = self.0.ask(tool, arguments).await?;
        // A service without a structured answer says the same as JSON text.
        let text = answer.text();
        answer
            .data
            .or_else(|| serde_json::from_str(&text).ok())
            .filter(Value::is_object)
            .ok_or_else(|| Failed {
                error: calendar_provider::invalid(),
                unclear: true,
            })
    }
    /// Every entry of a paged list, within the bounds of the other calendar sources.
    async fn all(
        &mut self,
        tool: &str,
        key: &str,
        mut arguments: Value,
    ) -> Result<Vec<Value>, ApiError> {
        let (mut rows, mut bytes) = (Vec::new(), 0);
        for _ in 0..25 {
            let mut page = self.ask(tool, arguments.clone()).await?;
            bytes += page.to_string().len();
            let items = match page[key].take() {
                Value::Array(items) => items,
                Value::Null => Vec::new(),
                _ => return Err(calendar_provider::invalid()),
            };
            if bytes > 8 * 1024 * 1024 || rows.len() + items.len() > 5000 {
                return Err(large());
            }
            rows.extend(items);
            match page["nextPageToken"].as_str() {
                Some(next) if !next.is_empty() && next.len() <= 4000 => {
                    arguments["pageToken"] = json!(next);
                }
                _ => return Ok(rows),
            }
        }
        Err(large())
    }
    pub(crate) async fn collections(&mut self) -> Result<Vec<Value>, ApiError> {
        let rows = self
            .all("list_calendars", "calendars", json!({"pageSize":250}))
            .await?;
        if rows.len() > 500 {
            return Err(large());
        }
        let mut result = Vec::new();
        for row in &rows {
            let id = calendar_provider::identity(row)?;
            // Only a look into the calendar says what she may do there.
            let role = match self
                .ask("list_events", json!({"calendarId":id,"pageSize":1}))
                .await
            {
                Ok(page) => page["accessRole"]
                    .as_str()
                    .map(|role| matches!(role, "owner" | "writer" | "writerWithoutPrivateAccess")),
                // A calendar that refuses the look: its rights stay unknown.
                Err(failed) if failed.error.0 == StatusCode::UNPROCESSABLE_ENTITY => None,
                Err(failed) => return Err(failed.error),
            };
            result.push(json!({"path":id,
                "name":calendar_provider::text(row,"summary","Kalender",200),"writable":role}));
        }
        Ok(result)
    }
    pub(crate) async fn events(
        &mut self,
        calendar: &str,
        start: Date,
        end: Date,
        skipped: &mut u64,
    ) -> Result<Vec<Value>, ApiError> {
        self.all(
            "list_events",
            "events",
            json!({"calendarId":calendar,"startTime":format!("{start}T00:00:00"),
                "endTime":format!("{end}T00:00:00"),"timeZone":"UTC","pageSize":250,
                // Left out, the service would leave out birthdays and working places.
                "eventType":["DEFAULT","OUT_OF_OFFICE","FOCUS_TIME","FROM_GMAIL","BIRTHDAY","WORKING_LOCATION"]}),
        )
        .await?
        .iter()
        .filter(|row| row["status"] != "cancelled")
        .map(event)
        .filter(|item| calendar_provider::readable(item, skipped))
        .collect()
    }
    async fn get(&mut self, calendar: &str, id: &str) -> Result<Value, ApiError> {
        let row = self
            .ask("get_event", json!({"calendarId":calendar,"eventId":id}))
            .await?;
        if row["status"] == "cancelled" {
            return Err(calendar_provider::conflict());
        }
        event(&row)
    }
    /// What a proposal changes, against the event as it stands now.
    pub(crate) async fn prepare(&mut self, values: &Value) -> Result<Value, ApiError> {
        let calendar = values["calendar"].as_str().ok_or_else(invalid)?;
        let path = values["path"].as_str().ok_or_else(invalid)?;
        let mut before = Value::Null;
        if !path.is_empty() {
            before = self.get(calendar, path).await?;
            if before["etag"] != values["etag"]
                || before["recurring"] == true
                || before["invited"] == true
                || before["truncated"] == true
            {
                return Err(calendar_provider::conflict());
            }
        }
        let values = &calendar_provider::unnamed_stay(values, &before);
        let after = ["title", "start", "end", "description", "location"]
            .into_iter()
            .map(|key| (key.to_owned(), values[key].clone()))
            .collect::<serde_json::Map<_, _>>();
        Ok(
            json!({"before":before,"after":after,"calendar":calendar,"path":path,"etag":values["etag"],
            "content":content(values, &before)?,"provider":"google"}),
        )
    }
    /// Carries an approved proposal out: 200 done, 409 or 412 nothing was changed, an error where the service may
    /// have done it. The event is read again first, and nothing is sent twice.
    /// The half of a write that changes nothing: whether an event to be changed still stands as the card read it.
    pub(crate) async fn stands(&mut self, payload: &Value) -> bool {
        match (payload["calendar"].as_str(), payload["path"].as_str()) {
            _ if payload["provider"] != "google" => false,
            (Some(_), Some("")) => true,
            (Some(calendar), Some(path)) => self
                .get(calendar, path)
                .await
                .is_ok_and(|now| now["etag"] == payload["etag"]),
            _ => false,
        }
    }
    /// The write itself, after `stands`.
    pub(crate) async fn apply(&mut self, payload: &Value) -> Result<u16, ApiError> {
        let path = payload["path"].as_str().ok_or_else(invalid)?;
        let tool = if path.is_empty() {
            "create_event"
        } else {
            "update_event"
        };
        match self.0.ask(tool, payload["content"].clone()).await {
            Ok(_) => Ok(200),
            Err(failed) if !failed.unclear => Ok(409),
            Err(_) => Err(calendar_provider::invalid()),
        }
    }
}

/// The arguments of the writing tool: of a change only what differs, and guests get no mail.
fn content(values: &Value, before: &Value) -> Result<Value, ApiError> {
    let mut content = json!({"calendarId":values["calendar"],"notificationLevel":"NONE"});
    if !before.is_null() {
        content["eventId"] = values["path"].clone();
    }
    for (local, remote) in [
        ("title", "summary"),
        ("description", "description"),
        ("location", "location"),
    ] {
        if before[local] != values[local] {
            content[remote] = values[local].clone();
        }
    }
    if !calendar_provider::same_time(&before["start"], &values["start"])
        || !calendar_provider::same_time(&before["end"], &values["end"])
    {
        // A date stands for its midnight; a moved start alone would keep the old length.
        let all_day = values["start"].as_str().is_some_and(|v| v.len() == 10);
        for (local, remote) in [("start", "startTime"), ("end", "endTime")] {
            let time = values[local].as_str().ok_or_else(invalid)?;
            content[remote] = json!(if all_day {
                format!("{time}T00:00:00")
            } else {
                time.to_owned()
            });
        }
        content["allDay"] = json!(all_day);
    }
    Ok(content)
}

/// An event of the service as the other calendar sources give one. The tools name no version of an event: one is
/// made of when it changed and of what a change must not overwrite.
fn event(row: &Value) -> Result<Value, ApiError> {
    if !row.is_object() {
        return Err(calendar_provider::invalid());
    }
    let mut row = row.clone();
    if row["availability"] == "AVAILABILITY_FREE" {
        row["transparency"] = json!("transparent");
    }
    row["iCalUID"] = row["id"].clone();
    let mut event = calendar_provider::fields(true, &row)?;
    // Moments, not their spelling: two tools may name one in two offsets.
    let instant = |value: &Value| {
        value
            .as_str()
            .and_then(|v| v.parse::<Timestamp>().ok())
            .map_or_else(|| value.clone(), |v| json!(v.as_second()))
    };
    let seen = json!([
        row["updated"],
        event["title"],
        event["description"],
        event["location"],
        instant(&event["start"]),
        instant(&event["end"])
    ]);
    event["etag"] = json!(format!(
        "\"{}\"",
        crate::file_upload::python_digest(&seen.to_string())
    ));
    Ok(event)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Connect {
    id: Uuid,
    service_id: Uuid,
    title: String,
}
/// A calendar account over one of her connections: it must offer what reading and writing take. The connection stays as it is.
pub async fn connect(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Connect>,
) -> Result<Json<Value>, ApiError> {
    let title = body.title.trim();
    if title.is_empty() || title.chars().count() > 100 || title.contains('\0') {
        return Err(invalid());
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    let user = tx.session.id;
    let (_, cfg) = crate::mcp_grants::service(&mut tx, body.service_id, false).await?;
    tx.commit().await?;
    // Vault lends its connections to a session only; the background sync could not use one.
    if cfg["vault_ref"].is_object() || !cfg["program"].is_null() {
        return Err(NOT_HERE);
    }
    let tools = Client::new(&db, user, body.service_id)
        .await?
        .0
        .tools()
        .await?;
    let offers = |names: &[&str]| {
        names
            .iter()
            .all(|name| tools.iter().any(|tool| tool["name"] == *name))
    };
    if !offers(&READ_TOOLS) {
        return Err(NO_READ);
    }
    if !offers(&WRITE_TOOLS) {
        return Err(NO_WRITE);
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar:{user}"))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(crate::file_upload::Owner(user, None).sql())
        .execute(tx.connection())
        .await?;
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(a) FROM calendar_accounts a WHERE id=$1")
            .bind(body.id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(SqlJson(old)) = old {
        if old["revoked"] == true || service(&old) != Some(body.service_id) {
            return Err(CONNECTED);
        }
        return Ok(Json(crate::calendar_accounts::public(old)));
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM calendar_accounts WHERE user_id=lumen_uid() AND NOT revoked",
    )
    .fetch_one(tx.connection())
    .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Kalenderkonten.",
        ));
    }
    // The connection is the account's identity at the provider: one calendar account for each.
    let subject = body.service_id.to_string();
    let config = json!({"id":body.id,"user_id":user,"data_owner":user,"target_id":null,"path":"",
        "provider":"google","subject":subject,"service_id":subject});
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher,provider,oauth_subject,service_id) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,NULL,'',$3,'google',$4,$5) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_accounts)")
        .bind(body.id)
        .bind(title)
        .bind(crate::service_config::encrypt(&config)?)
        .bind(&subject)
        .bind(body.service_id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(CONNECTED)?;
    crate::account_read::start(&db, tx, &[(Store::Calendar, body.id)]).await?;
    Ok(Json(crate::calendar_accounts::public(row.0)))
}

/// The person signed the connection in anew: the calendars over it are read again at once.
pub(crate) async fn signed_in(db: &Database, user: Uuid, service: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let accounts: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM calendar_accounts WHERE user_id=lumen_uid() AND service_id=$1 AND NOT revoked",
    )
    .bind(service)
    .fetch_all(tx.connection())
    .await?;
    let mut checks = Vec::new();
    for account in accounts {
        checks.push((crate::mail_oauth::Store::Calendar, account));
        account_sign_in::clear(&mut tx, Store::Calendar, account).await?;
        sqlx::query("UPDATE calendar_accounts SET checked_at=NULL,connection_error='' WHERE id=$1")
            .bind(account)
            .execute(tx.connection())
            .await?;
    }
    crate::account_read::start(db, tx, &checks).await
}
