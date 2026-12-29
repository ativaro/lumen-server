//! Writing in connected calendars. Her own saving waits in a private, immutable preview until she allows it in the
//! calendar (`approve`); Lumen's tool writes like every other change of hers (`tool`, `acts`). Both end in `send`.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    calendar_events::Event,
    calendar_shared as shared,
    held::Watched as _,
    mail_folders::Principal,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const READ_ONLY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Kalender ist nur zum Ansehen freigegeben.",
);

fn public(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    let mut result = ["id", "account_id", "state", "created", "expires", "detail"]
        .into_iter()
        .map(|key| (key.to_owned(), row[key].clone()))
        .collect::<serde_json::Map<_, _>>();
    for key in ["before", "after"] {
        result.insert(key.into(), row["payload"][key].clone());
    }
    result.insert(
        "source_id".into(),
        row["payload"]
            .get("source_id")
            .filter(|v| !v.is_null())
            .unwrap_or(&row["payload"]["after"]["source_id"])
            .clone(),
    );
    if row["state"] == "conflict"
        && let Some(reference) = row["payload"].get("compare_ref")
    {
        result.insert("compare_ref".into(), reference.clone());
    }
    result.into()
}
async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    Ok(())
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct External {
    id: Uuid,
    account_id: Uuid,
    source_id: Option<Uuid>,
    calendar: String,
    #[serde(default)]
    path: String,
    #[serde(default)]
    etag: String,
    title: String,
    start: Value,
    end: Value,
    // Left out of a change of an event, its value stays.
    description: Option<String>,
    location: Option<String>,
}
impl External {
    fn normalize(mut self) -> Result<Self, ApiError> {
        let (start, _, first, day) = crate::calendar_series::occurrence(&self.start)?;
        let (end, _, last, last_day) = crate::calendar_series::occurrence(&self.end)?;
        // A new event without them has them empty.
        if self.path.is_empty() {
            self.description.get_or_insert_default();
            self.location.get_or_insert_default();
        }
        let description = self.description.as_deref().unwrap_or_default();
        let location = self.location.as_deref().unwrap_or_default();
        if day != last_day
            || last <= first
            || self.calendar.is_empty()
            || self.calendar.chars().count() > 2000
            || self.path.chars().count() > 2000
            || self.etag.chars().count() > 500
            || self.title.is_empty()
            || self.title.chars().count() > 500
            || description.chars().count() > 12000
            || location.chars().count() > 500
            || [self.title.as_str(), description, location]
                .iter()
                .any(|s| s.contains('\0'))
            || !self.path.is_empty()
                && (!(self.etag.starts_with('"') || self.etag.starts_with("W/\""))
                    || !self.etag.ends_with('"')
                    || self.etag.chars().any(|c| c < ' ' || c == '\u{7f}'))
        {
            return Err(invalid());
        }
        self.start = start;
        self.end = end;
        Ok(self)
    }
}
/// The preview of her own saving, kept for her to allow.
async fn prepare_external(
    db: &Database,
    headers: &HeaderMap,
    body: External,
) -> Result<Value, ApiError> {
    let principal = Principal::Inbox(headers);
    let body = body.normalize()?;
    let raw = serde_json::to_value(&body).map_err(|_| invalid())?;
    let digest = Sha256::digest(serde_json::to_vec(&body).map_err(|_| invalid())?)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    // Its failure counts only where the token is used: a proposal already stored is answered without one.
    let store = crate::mail_oauth::Store::Calendar;
    let renewed = crate::mail_oauth::renew(db, principal, store, body.account_id).await;
    let mut tx = principal.begin(db).await?;
    let (account, cfg, target) = crate::calendar_remote::state(&mut tx, body.account_id).await?;
    if let Some(source) = body.source_id {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
    }
    lock(&mut tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Vorschlags-ID wurde bereits anders verwendet.",
            ));
        }
        let value = public(old.0);
        tx.commit().await?;
        return Ok(value);
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let service = crate::calendar_google::service(&account);
    if service.is_some() {
        crate::calendar_google::writable(&mut tx, body.account_id, &body.calendar).await?;
    }
    let token = if target.is_null() && service.is_none() {
        renewed?;
        Some(crate::calendar_oauth::access_token(&mut tx, &account).await?)
    } else {
        None
    };
    let actor = tx.session.id;
    tx.commit().await?;
    let _slot = crate::calendar_remote::slot().await?;
    let _guard = db
        .source_read_guard("calendar", body.account_id)
        .await?
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Kalenderanfrage läuft bereits.",
        ))?;
    let mut payload = look(db, actor, service, token, &target, &cfg, &raw).await?;
    let mut tx = principal.begin(db).await?;
    let (current, _, destination) = crate::calendar_remote::state(&mut tx, body.account_id).await?;
    if current["revision"] != account["revision"]
        || current["config_cipher"] != account["config_cipher"]
        || destination != target
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto inzwischen geändert. Erneut laden.",
        ));
    }
    if let Some(source) = body.source_id {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
        payload["source_id"] = json!(source);
    }
    // Share the opaque identity used by calendar_view. The live event still needs a fresh, authorized read.
    if !target.is_null()
        && !body.path.is_empty()
        && let Some(path) = payload["path"].as_str()
    {
        let calendar_id = Uuid::new_v5(&body.account_id, body.calendar.as_bytes());
        let event_id = Uuid::new_v5(&calendar_id, format!("{path}|").as_bytes());
        payload["compare_ref"] = json!({"calendar_id":calendar_id,"event_id":event_id});
    }
    payload["account_revision"] = current["revision"].clone();
    lock(&mut tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Vorschlags-ID wurde bereits anders verwendet.",
            ));
        }
        let value = public(old.0);
        tx.commit().await?;
        return Ok(value);
    }
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO calendar_proposals(id,user_id,data_owner,account_id,request_hash,payload) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_proposals)")
        .bind(body.id).bind(crate::file_upload::Owner(actor,None).sql()).bind(body.account_id).bind(digest).bind(SqlJson(payload)).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Diese Vorschlags-ID wurde bereits anders verwendet."))?;
    let value = public(row.0);
    tx.commit().await?;
    Ok(value)
}
pub async fn propose_collection(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    Json(mut input): Json<Value>,
) -> Result<Json<Value>, ApiError> {
    let fields = input.as_object_mut().ok_or_else(invalid)?;
    let path = fields.remove("path").unwrap_or(json!(""));
    let etag = fields.remove("etag").unwrap_or(json!(""));
    let event: Event = serde_json::from_value(input).map_err(|_| invalid())?;
    let (id, _, mut values, _, _) = event.payload_with_title_limit(500)?;
    if values["repeat"] != "none"
        || values["reminder_minutes"] != 0
        || values["attendees"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Serien, Einladungen und Anbietererinnerungen im ursprünglichen Kalender bearbeiten.",
        ));
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let selected = crate::calendar_view::collection(&mut tx, calendar)
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Externer Kalender nicht verfügbar.",
        ))?;
    if selected["writable"] != true {
        return Err(READ_ONLY);
    }
    tx.commit().await?;
    let fields = values.as_object_mut().ok_or_else(invalid)?;
    for key in [
        "repeat",
        "recurrence",
        "timezone",
        "reminder_minutes",
        "attendees",
    ] {
        fields.remove(key);
    }
    fields.insert("id".into(), json!(id));
    fields.insert("account_id".into(), selected["account_id"].clone());
    fields.insert("calendar".into(), selected["path"].clone());
    fields.insert("path".into(), path);
    fields.insert("etag".into(), etag);
    let body = serde_json::from_value(values).map_err(|_| invalid())?;
    prepare_external(&db, &headers, body).await.map(Json)
}
pub async fn list(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::GET).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    sqlx::query("UPDATE calendar_proposals SET state='uncertain' WHERE user_id=lumen_uid() AND state='sending' AND started<now()-interval '2 minutes'")
        .execute(tx.connection()).await?;
    // Only her own saving in connected calendars: what a proposal for a calendar of Lumen is left of is not shown.
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE user_id=lumen_uid() AND native_calendar_id IS NULL ORDER BY created DESC LIMIT 100").fetch_all(tx.connection()).await?;
    let proposals: Vec<_> = rows.into_iter().map(|row| public(row.0)).collect();
    tx.commit().await?;
    Ok(Json(json!(proposals)))
}
pub async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    if sqlx::query("UPDATE calendar_proposals SET state='declined' WHERE id=$1 AND user_id=lumen_uid() AND state='pending'").bind(id).execute(tx.connection()).await?.rows_affected() != 1 {
        return Err(ApiError(StatusCode::CONFLICT, "Dieser Vorschlag ist nicht mehr offen."));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
pub async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(approve_action(db, id, headers))
        .await
        .map(Json)
}
async fn approve_action(db: Database, id: Uuid, headers: HeaderMap) -> Result<Value, ApiError> {
    // The account's token first: the transaction below stays open while the calendar is locked.
    let mut first = shared::begin(&db, &headers, &Method::POST).await?;
    let account: Option<Option<Uuid>> = sqlx::query_scalar(
        "SELECT account_id FROM calendar_proposals WHERE id=$1 AND user_id=lumen_uid() AND state='pending'",
    )
    .bind(id)
    .fetch_optional(first.connection())
    .await?;
    let actor = first.session.id;
    first.commit().await?;
    if let Some(Some(account)) = account {
        let person = crate::mail_folders::Principal::Actor(actor);
        crate::mail_oauth::renew(&db, person, crate::mail_oauth::Store::Calendar, account).await?;
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    // The calendar is written in her name: through her desktop only with her key (`task_approvals::needs_key`).
    crate::task_approvals::needs_key(&mut tx).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid() AND native_calendar_id IS NULL AND state='pending' AND expires>now() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist nicht mehr offen.",
        ))?
        .0;
    let account_id = crate::drive_edit::id(&row, "account_id")?.ok_or_else(invalid)?;
    let (account, cfg, target) = crate::calendar_remote::state(&mut tx, account_id).await?;
    if row["payload"]
        .get("account_revision")
        .is_some_and(|v| *v != account["revision"])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto inzwischen geändert. Erneut vorbereiten.",
        ));
    }
    if let Some(source) = crate::drive_edit::id(&row["payload"], "source_id")? {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
    }
    let actor = tx.session.id;
    let service = crate::calendar_google::service(&account);
    let token = if target.is_null() && service.is_none() {
        Some(crate::calendar_oauth::access_token(&mut tx, &account).await?)
    } else {
        None
    };
    let _slot = crate::calendar_remote::slot().await?;
    let _guard = db
        .source_read_guard("calendar", account_id)
        .await?
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Kalenderanfrage läuft bereits.",
        ))?;
    sqlx::query("UPDATE calendar_proposals SET state='sending',started=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let status = send(
        &db,
        shared::begin(&db, &headers, &Method::POST),
        account_id,
        actor,
        (&account, &cfg, &target),
        token,
        &row["payload"],
    )
    .await
    // Not sent at all changed as little as turned down.
    .unwrap_or("conflict");
    db.calendar_outcome(id, actor, status).await?;
    Ok(json!({"id":id,"state":status}))
}

/// The event at the calendar's server as it stands, with the version the write names, and what is to be sent for `raw`.
async fn look(
    db: &Database,
    actor: Uuid,
    service: Option<Uuid>,
    token: Option<String>,
    target: &Value,
    cfg: &Value,
    raw: &Value,
) -> Result<Value, ApiError> {
    tokio::time::timeout(std::time::Duration::from_secs(35), async {
        if let Some(service) = service {
            crate::calendar_google::Client::new(db, actor, service)
                .await?
                .prepare(raw)
                .await
        } else if let Some(token) = token {
            crate::calendar_provider::Client::new(token)
                .await?
                .prepare(raw)
                .await
        } else {
            crate::calendar_dav::Client::new(target, cfg)
                .await?
                .prepare(cfg["path"].as_str().ok_or_else(invalid)?, raw)
                .await
        }
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender antwortet nicht rechtzeitig.",
        )
    })?
}

/// What is ready to be sent to a calendar's server.
enum Write {
    Request(Box<reqwest::RequestBuilder>),
    /// With whether the event still stood as the card read it.
    Connection(Box<crate::calendar_google::Client>, bool),
}

/// The one write at a calendar's server and what came of it: `accepted`, `conflict` (turned down, nothing was changed)
/// or `uncertain`; an error where it was not sent at all. Never sent again. `proof` proves the write once more; `seen`
/// is the account as it was looked at (`calendar_remote::state`).
async fn send(
    db: &Database,
    proof: impl std::future::Future<Output = Result<RequestTransaction, ApiError>>,
    account_id: Uuid,
    actor: Uuid,
    seen: (&Value, &Value, &Value),
    token: Option<String>,
    payload: &Value,
) -> Result<&'static str, ApiError> {
    let (account, cfg, target) = seen;
    let service = crate::calendar_google::service(account);
    let until = tokio::time::Instant::now() + std::time::Duration::from_secs(35);
    // Everything before the write: what fails here, or takes too long, has changed nothing.
    let ready = async {
        let mut proof = proof.await?;
        let (current, _, destination) =
            crate::calendar_remote::state(&mut proof, account_id).await?;
        if current["revision"] != account["revision"]
            || current["config_cipher"] != account["config_cipher"]
            || destination != *target
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Kalenderkonto inzwischen geändert. Erneut laden.",
            ));
        }
        if let Some(source) = crate::drive_edit::id(payload, "source_id")? {
            crate::inbox_messages::reference(&mut proof, source, false).await?;
        }
        // Proven: no transaction stays open while the calendar's server is asked.
        proof.commit().await?;
        Ok::<_, ApiError>(if let Some(service) = service {
            let mut client = crate::calendar_google::Client::new(db, actor, service).await?;
            let stands = client.stands(payload).await;
            Write::Connection(Box::new(client), stands)
        } else if let Some(token) = token {
            let client = crate::calendar_provider::Client::new(token).await?;
            Write::Request(Box::new(client.write(payload).await?))
        } else {
            let client = crate::calendar_dav::Client::new(target, cfg).await?;
            let root = cfg["path"].as_str().ok_or_else(invalid)?;
            Write::Request(Box::new(client.write(root, payload).await?))
        })
    };
    let write = tokio::time::timeout_at(until, ready).await.map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Der Kalender antwortet nicht rechtzeitig.",
        )
    })??;
    // The answer's code; none where it got lost.
    let answer = async {
        match write {
            Write::Request(request) => request
                .watched()
                .send()
                .await
                .ok()
                .map(|response| response.status().as_u16()),
            Write::Connection(mut client, true) => client.apply(payload).await.ok(),
            Write::Connection(_, false) => Some(412),
        }
    };
    let status = match tokio::time::timeout_at(until, answer).await {
        Ok(Some(200 | 201 | 204)) => "accepted",
        // Turned down. After another server error, a time-out or no answer it may have been written.
        Ok(Some(400..=407 | 409..=499 | 507)) => "conflict",
        _ => "uncertain",
    };
    // The write and its outcome stand; a cache that stays for five minutes is no reason to say otherwise.
    if service.is_some()
        && let Err(error) = crate::calendar_google::stale(db, actor, account_id).await
    {
        crate::worker::log("sync.calendar_failed", &error.0.as_u16().to_string());
    }
    Ok(status)
}

/// What a write of Lumen's is checked on without asking the calendar's server: this is also what is tried before a
/// card (`acts::staged`).
pub(crate) struct Plan {
    body: External,
    account: Value,
    cfg: Value,
    target: Value,
}
pub(crate) async fn plan(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Plan, ApiError> {
    call.workflow(db).await?;
    let mut given = call.arguments.clone();
    given
        .as_object_mut()
        .ok_or_else(invalid)?
        .insert("id".into(), json!(operation.ok_or_else(invalid)?));
    let body = serde_json::from_value::<External>(given)
        .map_err(|_| invalid())?
        .normalize()?;
    let tx = &mut call.request;
    let (account, cfg, target) = crate::calendar_remote::state(tx, body.account_id).await?;
    if crate::calendar_google::service(&account).is_some() {
        crate::calendar_google::writable(tx, body.account_id, &body.calendar).await?;
    } else {
        // Refused only where the last reading of the account's calendars says so; the write asks its server again.
        let writable: Option<bool> = sqlx::query_scalar("SELECT writable FROM calendar_external_collections WHERE account_id=$1 AND path=$2 AND active")
            .bind(body.account_id)
            .bind(&body.calendar)
            .fetch_optional(tx.connection())
            .await?;
        if writable == Some(false) {
            return Err(READ_ONLY);
        }
    }
    Ok(Plan {
        body,
        account,
        cfg,
        target,
    })
}

/// `lumen_calendar_propose`: one appointment written in a connected calendar, at once in a conversation the person
/// watches, else on her yes (`acts`). Nothing takes it back.
pub(crate) async fn tool(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    crate::acts::staged(
        db,
        call,
        operation,
        |db, call| Box::pin(plan(db, call, operation)),
        |call, plan| deliver(db, call, proof, plan),
    )
    .await
}

const UNCHANGED: &str = "Der Kalender hat das nicht angenommen, etwa weil der Termin inzwischen geändert ist oder der Kalender gerade nichts annimmt. Nichts wurde geändert.";
const UNCLEAR: &str = "Der Kalender hat nicht eindeutig geantwortet. Ob der Termin gespeichert ist, ist unklar; Lumen versucht es nicht noch einmal.";

async fn deliver(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    plan: Plan,
) -> Result<Value, ApiError> {
    let Plan {
        body,
        account,
        cfg,
        target,
    } = plan;
    let allowed = call.allowed();
    let actor = call.request.session.id;
    // From here the calendar's server may have it: the receipt stands first.
    call.release().await?;
    let who = Principal::Call(proof);
    let service = crate::calendar_google::service(&account);
    let looked = async {
        crate::mail_oauth::renew(db, who, crate::mail_oauth::Store::Calendar, body.account_id)
            .await?;
        let token = if target.is_null() && service.is_none() {
            let mut tx = who.begin(db).await?;
            let token = crate::calendar_oauth::access_token(&mut tx, &account).await?;
            tx.commit().await?;
            Some(token)
        } else {
            None
        };
        // Behind a read or the sync of this account, as long as a read waits for its own turn: her yes is
        // not spent on a busy moment.
        let until = tokio::time::Instant::now() + crate::calendar_remote::TURN;
        let guard = loop {
            if let Some(guard) = db.source_read_guard("calendar", body.account_id).await? {
                break guard;
            }
            if tokio::time::Instant::now() >= until {
                return Err(ApiError(
                    StatusCode::TOO_MANY_REQUESTS,
                    "Eine Kalenderanfrage läuft bereits.",
                ));
            }
            tokio::time::sleep(std::time::Duration::from_millis(200)).await;
        };
        let slot = crate::calendar_remote::slot().await?;
        let raw = serde_json::to_value(&body).map_err(|_| invalid())?;
        let payload = look(db, actor, service, token.clone(), &target, &cfg, &raw).await?;
        Ok::<_, ApiError>((token, payload, slot, guard))
    };
    // Nothing was sent yet, so what fails here is no unclear outcome, which a 5xx on her yes would say.
    let (token, payload, _slot, _guard) = looked.await.map_err(|error| {
        if error.0.is_server_error() {
            ApiError(StatusCode::FAILED_DEPENDENCY, error.1)
        } else {
            error
        }
    })?;
    let seen = (&account, &cfg, &target);
    match send(
        db,
        who.begin(db),
        body.account_id,
        actor,
        seen,
        token,
        &payload,
    )
    .await
    {
        Ok("accepted") => Ok(
            json!({"state":"accepted","title":body.title,"start":body.start,"end":body.end,
            "note":"Der Termin steht im verbundenen Kalender. Lumen kann das nicht zurücknehmen."}),
        ),
        // Not sent, and the reason says itself what to do.
        Err(error) if error.0.is_client_error() => Err(error),
        Ok("conflict") | Err(_) => Err(ApiError(StatusCode::CONFLICT, UNCHANGED)),
        // Unclear whether it is saved: her yes ends so (5xx), and a watched run's receipt says it.
        _ if allowed => Err(ApiError(StatusCode::BAD_GATEWAY, UNCLEAR)),
        _ => Ok(json!({"state":"uncertain","uncertain":true,"note":UNCLEAR})),
    }
}
