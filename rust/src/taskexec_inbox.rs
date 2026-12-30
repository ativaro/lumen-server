//! taskexec: native body of `lumen.inbox.process`. Bounded Inbox work independent of a browser:
//! due scheduled sends (no automatic SMTP replay), opt-in mail notices, automatic analyses,
//! follow-up and calendar reminders. Every effect runs as the account owner under RLS.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_recurrence::iso,
    mail_folders::{Principal, Read},
    notification_delivery::{self, Notice},
};
use axum::http::StatusCode;
use jiff::{SignedDuration, Timestamp, civil::Date, tz::Offset, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::sync::atomic::{AtomicBool, Ordering};
use uuid::Uuid;

/// The stored preference fields this body reads; validation stays with the preference writer.
#[derive(Deserialize)]
#[serde(default)]
struct Preferences {
    #[serde(skip)]
    revision: i32,
    notify_mail: bool,
    mail_notice_mode: String,
    notify_calendar: bool,
    notify_followup: bool,
    auto_analyze: bool,
    poll_minutes: i64,
}
impl Default for Preferences {
    fn default() -> Self {
        Self {
            revision: 0,
            notify_mail: false,
            mail_notice_mode: "all".into(),
            notify_calendar: false,
            notify_followup: false,
            auto_analyze: false,
            poll_minutes: 5,
        }
    }
}
impl Preferences {
    fn parse(revision: i32, payload: Value) -> Result<Self, ApiError> {
        let mut value: Self = serde_json::from_value(payload).map_err(|_| invalid())?;
        value.revision = revision;
        Ok(value)
    }
    fn relevant(&self) -> bool {
        self.notify_mail && self.mail_notice_mode == "relevant"
    }
}

/// The Inbox task fence of a worker transaction (no device: the stored owner acts).
async fn owner(db: &Database, actor: Uuid) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    sqlx::query("SELECT lumen_lock_inbox_task(NULL)")
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, "Die Inbox-Freigabe wurde entzogen."))?;
    Ok(tx)
}

#[allow(clippy::too_many_arguments)]
pub(crate) async fn notify(
    tx: &mut RequestTransaction,
    now: Timestamp,
    title: &str,
    body: &str,
    key: &str,
    origin: Value,
    kind: &str,
) -> Result<i64, ApiError> {
    let delivery = notification_delivery::settings(tx).await?;
    let visible = notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let body = body.chars().take(2000).collect::<String>();
    notification_delivery::publish(
        tx,
        Notice {
            task_id: None,
            title,
            body: &body,
            kind,
            key,
            origin,
            attention: false,
            proactive: false,
            visible,
        },
        &delivery,
    )
    .await
}

fn message_origin(id: &Value) -> Value {
    json!({"kind":"inbox_message","id":id})
}

async fn stored_preferences(tx: &mut RequestTransaction) -> Result<Option<Preferences>, ApiError> {
    let row: Option<(i32, SqlJson<Value>)> =
        sqlx::query_as("SELECT revision,payload FROM inbox_preferences FOR SHARE")
            .fetch_optional(tx.connection())
            .await?;
    row.map(|(revision, payload)| Preferences::parse(revision, payload.0))
        .transpose()
}

async fn notice_problem(
    tx: &mut RequestTransaction,
    pref: &Preferences,
    now: Timestamp,
    account: Uuid,
) -> Result<(), ApiError> {
    let current = stored_preferences(tx).await?;
    if !current.is_some_and(|c| c.revision == pref.revision && c.relevant()) {
        return Ok(());
    }
    notify(
        tx,
        now,
        "Lumen kann neue Mails gerade nicht einordnen",
        "Die Mails bleiben in Inbox verfügbar. Prüfe die KI-Anbindung und die Einstellungen für Mailhinweise.",
        &format!("inbox:notice-problem:{account}"),
        json!({}),
        "problem",
    )
    .await
    .map(|_| ())
}

/// The notice for every new mail. The same words under the same key each time, so it is told once whoever comes first:
/// `monitor`, or `answered` for a reply that may never be new to `monitor`.
async fn new_mail_notice(
    tx: &mut RequestTransaction,
    now: Timestamp,
    mail: &Value,
    reference: Uuid,
) -> Result<(), ApiError> {
    notify(
        tx,
        now,
        "Neue Nachricht",
        mail["subject"].as_str().unwrap_or(""),
        &format!("inbox:mail:{reference}"),
        message_origin(&mail["reference_id"]),
        "message",
    )
    .await
    .map(|_| ())
}

/// Message-IDs as `<…>` tokens of up to 900 visible characters, like the reply matcher before.
fn message_ids(text: &str) -> Vec<String> {
    let chars = text.chars().collect::<Vec<_>>();
    let mut result = Vec::new();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '<' {
            let body = chars[index + 1..]
                .iter()
                .take_while(|c| !c.is_whitespace() && **c != '<' && **c != '>')
                .count();
            let end = index + 1 + body;
            if (1..=900).contains(&body) && chars.get(end) == Some(&'>') {
                result.push(chars[index..=end].iter().collect());
                index = end + 1;
                continue;
            }
        }
        index += 1;
    }
    result
}

fn number(value: &Value) -> Result<u32, ApiError> {
    value
        .as_u64()
        .or_else(|| value.as_str().and_then(|v| v.parse().ok()))
        .and_then(|v| u32::try_from(v).ok())
        .ok_or_else(invalid)
}

/// Of `inbox_preferences p`: the sync filed new mail for her after the last pass of her notices began, so the next one
/// does not wait out its minute.
macro_rules! new_mail {
    () => {
        "EXISTS(SELECT 1 FROM inbox_account_processing q JOIN inbox_message_states m ON m.account_id=q.account_id AND m.folder='INBOX' AND m.validity=q.validity AND m.uid>q.latest_uid WHERE q.owner_id=p.owner_id AND m.created>p.processed_at)"
    };
}
pub(crate) use new_mail;

async fn monitor(
    db: &Database,
    actor: Uuid,
    account: Uuid,
    pref: &Preferences,
    now: Timestamp,
) -> Result<(), ApiError> {
    if pref.poll_minutes == 0 {
        return Ok(());
    }
    let mut tx = owner(db, actor).await?;
    if !(pref.notify_mail || pref.auto_analyze) {
        // Nothing here reads new mail for her: the place in the mailbox is given up, so that what she switches on
        // later begins with the mail that comes then.
        sqlx::query(
            "UPDATE inbox_account_processing SET latest_uid=NULL,last_error='' WHERE account_id=$1",
        )
        .bind(account)
        .execute(tx.connection())
        .await?;
        return Ok(tx.commit().await?);
    }
    crate::inbox_messages::account(&mut tx, account).await?;
    // A mailbox a connection carries is not read here: the sync says what arrived, and asking costs Google nothing.
    let carried = crate::mail_google::carries(&mut tx, account).await?;
    let prior: Option<(Option<i64>, Option<i64>, bool)> = sqlx::query_as(
        "SELECT latest_uid,validity,coalesce(monitored_at>$2::text::timestamptz-make_interval(mins=>$3::int) AND NOT EXISTS(SELECT 1 FROM inbox_message_states m WHERE m.account_id=p.account_id AND m.folder='INBOX' AND m.validity=p.validity AND m.uid>p.latest_uid AND m.created>p.monitored_at),false) FROM inbox_account_processing p WHERE account_id=$1",
    )
    .bind(account)
    .bind(now.to_string())
    .bind(i32::try_from(pref.poll_minutes).map_err(|_| invalid())?)
    .fetch_optional(tx.connection())
    .await?;
    tx.commit().await?;
    if !carried && prior.is_some_and(|(_, _, recent)| recent) {
        return Ok(());
    }
    let principal = Principal::Actor(actor);
    let (validity, messages) = if carried {
        let after = prior.and_then(|p| p.0);
        let Some(found) = arrivals(db, actor, account, after, now).await? else {
            return Ok(());
        };
        (1, found)
    } else {
        let (Some(after), Some(validity)) = (prior.and_then(|p| p.0), prior.and_then(|p| p.1))
        else {
            // The first pass records the current mailbox head; earlier mail never raises notices.
            let page = crate::mail_transport::HeaderPage {
                folder: "INBOX".into(),
                before: None,
                search: String::new(),
                include_folders: false,
            };
            let (read, _, result) =
                crate::mail_folders::request_as(db, principal, account, Read::Headers(page))
                    .await?;
            read.commit().await?;
            let latest = result["messages"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .map(|m| number(&m["uid"]))
                .collect::<Result<Vec<_>, _>>()?
                .into_iter()
                .max()
                .unwrap_or(0);
            let mut tx = owner(db, actor).await?;
            sqlx::query("INSERT INTO inbox_account_processing(account_id,owner_id,validity,latest_uid,monitored_at) VALUES($1,lumen_uid(),$2,$3,$4::text::timestamptz) ON CONFLICT(account_id) DO UPDATE SET validity=excluded.validity,latest_uid=excluded.latest_uid,monitored_at=excluded.monitored_at")
            .bind(account).bind(i64::from(number(&result["validity"])?)).bind(i64::from(latest)).bind(now.to_string())
            .execute(tx.connection()).await?;
            return Ok(tx.commit().await?);
        };
        let scan = crate::mail_transport::HeaderScan {
            validity: Some(u32::try_from(validity).map_err(|_| invalid())?),
            after: Some(u32::try_from(after).map_err(|_| invalid())?),
            ..crate::mail_transport::HeaderScan::simple(crate::mail_transport::HeaderPage {
                folder: "INBOX".into(),
                before: None,
                search: String::new(),
                include_folders: false,
            })
        };
        let (mut tx, _, mut page) = match crate::mail_folders::request_as(
            db,
            principal,
            account,
            Read::Scan(scan),
        )
        .await
        {
            Ok(value) => value,
            Err(ApiError(StatusCode::CONFLICT, _)) => {
                let mut tx = db.mcp_actor(actor).await?;
                sqlx::query("UPDATE inbox_account_processing SET latest_uid=NULL,last_error='Postfach erneuert. Abgleich beginnt ab neuer Post.',monitored_at=$2::text::timestamptz WHERE account_id=$1")
                .bind(account).bind(now.to_string()).execute(tx.connection()).await?;
                return Ok(tx.commit().await?);
            }
            Err(error) => return Err(error),
        };
        sqlx::query("SELECT lumen_lock_inbox_task(NULL)")
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, "Die Inbox-Freigabe wurde entzogen."))?;
        let validity = i64::from(number(&page["validity"])?);
        let messages = page["messages"].as_array_mut().ok_or_else(invalid)?;
        crate::mail_messages::remember(&mut tx, account, messages).await?;
        tx.commit().await?;
        (validity, std::mem::take(messages))
    };
    let mut busy = false;
    for item in &messages {
        let reference = crate::drive_edit::id(item, "reference_id")?.ok_or_else(invalid)?;
        let mut tx = owner(db, actor).await?;
        let current = stored_preferences(&mut tx).await?.ok_or_else(invalid)?;
        if current.notify_mail && current.mail_notice_mode == "all" {
            new_mail_notice(&mut tx, now, item, reference).await?;
        }
        tx.commit().await?;
        if current.relevant()
            && let Err(error) =
                crate::inbox_calendar::automatic(db, actor, reference, "summary").await
        {
            if error.0 != StatusCode::TOO_MANY_REQUESTS {
                let mut tx = owner(db, actor).await?;
                notice_problem(&mut tx, &current, now, account).await?;
                tx.commit().await?;
            }
            // Keep the cursor before this message so a busy queue cannot drop it.
            busy = true;
            break;
        }
        if current.auto_analyze {
            crate::inbox_calendar::automatic(db, actor, reference, "steps").await?;
        }
        let mut tx = owner(db, actor).await?;
        sqlx::query("UPDATE inbox_account_processing SET latest_uid=$2,validity=$3,monitored_at=$4::text::timestamptz WHERE account_id=$1")
            .bind(account).bind(item["uid"].as_i64().ok_or_else(invalid)?).bind(validity).bind(now.to_string())
            .execute(tx.connection()).await?;
        tx.commit().await?;
    }
    let mut tx = db.mcp_actor(actor).await?;
    // A busy queue waits out the interval: what this pass filed itself does not count as new mail (`new_mail!`).
    sqlx::query("UPDATE inbox_account_processing SET monitored_at=CASE WHEN $3 THEN clock_timestamp() ELSE $2::text::timestamptz END,last_error='' WHERE account_id=$1")
        .bind(account)
        .bind(now.to_string())
        .bind(busy)
        .execute(tx.connection())
        .await?;
    Ok(tx.commit().await?)
}

/// The From of a mail, as `mail_headers` and `mail_google` write it (`Name <address>` or the address alone), is the
/// mailbox's own address: she follows up herself, with a copy to herself. Other addresses of hers are not known here.
macro_rules! own_mail {
    ($sender:literal, $address:literal) => {
        concat!(
            "lower(coalesce(substring(",
            $sender,
            " FROM '<([^<>]*)>$'),",
            $sender,
            ",''))=lower(",
            $address,
            ")"
        )
    };
}

/// A mail that has arrived (`inbox_sync_job`) ends the waiting of the mails it answers, for everyone and without a
/// switch: over IMAP by the Message-IDs it names, unless it says it was sent by itself (`Auto-Submitted`, RFC 3834).
/// Google names neither, so where a connection carries the mailbox she is told, and takes the waiting and its date
/// away herself. Where every new mail is told, the reply is told as that: `monitor` alone would miss it where it begins
/// anew (first switched on, after a restore).
pub(crate) async fn answered(
    tx: &mut RequestTransaction,
    account: Uuid,
    carried: bool,
    mail: &Value,
) -> Result<(), ApiError> {
    let reference = crate::drive_edit::id(mail, "reference_id")?.ok_or_else(invalid)?;
    let own: bool = sqlx::query_scalar(concat!(
        "SELECT ",
        own_mail!("$2::text", "address"),
        " FROM mail_accounts WHERE id=$1"
    ))
    .bind(account)
    .bind(mail["sender"].as_str())
    .fetch_one(tx.connection())
    .await?;
    if own {
        return Ok(());
    }
    let replied: Vec<Uuid> = if carried {
        crate::mail_google::answered(tx, account, reference).await?
    } else {
        let auto = mail["auto_submitted"].as_str().unwrap_or("");
        let kind = auto.split(';').next().unwrap_or("").trim();
        let ids = message_ids(&format!(
            "{} {}",
            mail["in_reply_to"].as_str().unwrap_or(""),
            mail["references"].as_str().unwrap_or("")
        ));
        if ids.is_empty() || !(kind.is_empty() || kind.eq_ignore_ascii_case("no")) {
            return Ok(());
        }
        sqlx::query_scalar("UPDATE inbox_message_states SET wait_for_reply=false,followup_at=NULL,revision=revision+1,updated=now() WHERE account_id=$1 AND wait_for_reply AND metadata->>'message_id'=ANY($2::text[]) RETURNING id")
            .bind(account)
            .bind(&ids)
            .fetch_all(tx.connection())
            .await?
    };
    if replied.is_empty() {
        return Ok(());
    }
    let pref = stored_preferences(tx).await?.unwrap_or_default();
    if pref.notify_mail && pref.mail_notice_mode == "all" && pref.poll_minutes > 0 {
        return new_mail_notice(tx, Timestamp::now(), mail, reference).await;
    }
    for row in replied {
        notify(
            tx,
            Timestamp::now(),
            "Eine Antwort ist eingetroffen",
            mail["subject"].as_str().unwrap_or(""),
            &format!("inbox:reply:{row}:{reference}"),
            message_origin(&json!(row)),
            "message",
        )
        .await?;
    }
    Ok(())
}

/// What the sync found in a connected mailbox since the last pass (`inbox_sync_job`), oldest first. The cursor is the
/// event that told of the mail. `None` on the first pass, which only records the newest event.
// reads the events since the last mail of this mailbox; an index on their account if that shows up.
async fn arrivals(
    db: &Database,
    actor: Uuid,
    account: Uuid,
    after: Option<i64>,
    now: Timestamp,
) -> Result<Option<Vec<Value>>, ApiError> {
    let mut tx = owner(db, actor).await?;
    let Some(after) = after else {
        sqlx::query("INSERT INTO inbox_account_processing(account_id,owner_id,validity,latest_uid,monitored_at) SELECT $1,lumen_uid(),1,coalesce(max(id),0),$2::text::timestamptz FROM events ON CONFLICT(account_id) DO UPDATE SET validity=1,latest_uid=excluded.latest_uid,monitored_at=excluded.monitored_at")
            .bind(account)
            .bind(now.to_string())
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        return Ok(None);
    };
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('reference_id',m.id,'subject',m.metadata->>'subject','uid',e.id) FROM events e JOIN inbox_message_states m ON m.id=(e.payload->>'id')::uuid AND m.account_id=$1 WHERE e.id>$2 AND e.kind='mail.received' AND e.payload->>'account'=$1::text ORDER BY e.id LIMIT 100")
        .bind(account)
        .bind(after)
        .fetch_all(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Some(rows.into_iter().map(|row| row.0).collect()))
}

async fn analysis_notices(
    db: &Database,
    actor: Uuid,
    pref: &Preferences,
    now: Timestamp,
) -> Result<(), ApiError> {
    let mut tx = owner(db, actor).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('result',t.result,'state',t.state,'account_id',m.account_id) FROM inbox_mail_analyses a JOIN tasks t ON t.id=a.task_id JOIN inbox_message_states m ON m.id=a.message_id WHERE a.automatic AND NOT a.notified AND t.state IN ('completed','failed','cancelled') ORDER BY a.created LIMIT 50 FOR UPDATE OF a")
        .fetch_all(tx.connection()).await?;
    for SqlJson(row) in rows {
        sqlx::query("SAVEPOINT analysis_notice")
            .execute(tx.connection())
            .await?;
        let outcome = async {
            let task: Option<SqlJson<Value>> =
                sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
                    .bind(crate::drive_edit::id(&row, "task_id")?.ok_or_else(invalid)?)
                    .fetch_optional(tx.connection())
                    .await?;
            let task = task.map(|v| v.0).ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Die Mailanalyse ist nicht mehr auf ihren Text beschränkt.",
            ))?;
            crate::task_control::inbox_analysis(&mut tx, &task, true).await?;
            let account = crate::drive_edit::id(&row, "account_id")?.ok_or_else(invalid)?;
            let completed = row["state"] == "completed";
            if row["purpose"] == "summary" {
                let parsed = completed
                    .then(|| {
                        row["result"]
                            .as_str()
                            .and_then(crate::inbox_calendar::notice)
                    })
                    .flatten();
                match parsed {
                    None => notice_problem(&mut tx, pref, now, account).await?,
                    Some(value) if value.notify => {
                        notify(
                            &mut tx,
                            now,
                            value.title.trim(),
                            value.summary.trim(),
                            &format!("inbox:mail:{}", row["message_id"].as_str().unwrap_or("")),
                            message_origin(&row["message_id"]),
                            "message",
                        )
                        .await?;
                    }
                    Some(_) => {}
                }
            } else if completed && !pref.relevant() {
                notify(
                    &mut tx,
                    now,
                    "Lumen hat nächste Schritte vorbereitet",
                    row["result"].as_str().unwrap_or(""),
                    &format!("inbox:analysis:{}", row["id"].as_str().unwrap_or("")),
                    message_origin(&row["message_id"]),
                    "suggestion",
                )
                .await?;
            }
            Ok::<_, ApiError>(())
        }
        .await;
        match outcome {
            Ok(()) => {}
            Err(ApiError(status, _)) if matches!(status.as_u16(), 403 | 404 | 409) => {
                sqlx::query("ROLLBACK TO SAVEPOINT analysis_notice")
                    .execute(tx.connection())
                    .await?;
            }
            Err(error) => return Err(error),
        }
        sqlx::query("RELEASE SAVEPOINT analysis_notice")
            .execute(tx.connection())
            .await?;
        sqlx::query("UPDATE inbox_mail_analyses SET notified=true WHERE id=$1")
            .bind(crate::drive_edit::id(&row, "id")?.ok_or_else(invalid)?)
            .execute(tx.connection())
            .await?;
    }
    Ok(tx.commit().await?)
}

/// `datetime.isoformat()` of a UTC instant, the established reminder key format.
fn python_iso(value: Timestamp) -> String {
    iso(
        value.round(jiff::Unit::Microsecond).unwrap_or(value),
        Offset::UTC,
    )
}

async fn calendar(
    tx: &mut RequestTransaction,
    now: Timestamp,
    restored: Option<Timestamp>,
) -> Result<(), ApiError> {
    let delivery = notification_delivery::settings(tx).await?;
    let actor = tx.session.id;
    let mut cursor: Option<Uuid> = None;
    loop {
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE NOT coalesce((payload->>'_trashed')::boolean,false) AND NOT coalesce((payload->>'_closed')::boolean,false) AND ((payload->>'reminder_minutes')::int>0 OR EXISTS(SELECT 1 FROM jsonb_each(coalesce(payload->'_exceptions','{}'::jsonb)) x WHERE (x.value->'event'->>'reminder_minutes')::int>0)) AND ($1::uuid IS NULL OR id>$1) ORDER BY id LIMIT 200")
            .bind(cursor).fetch_all(tx.connection()).await?;
        let Some(last) = rows.last() else {
            return Ok(());
        };
        cursor = crate::drive_edit::id(&last.0, "id")?;
        for SqlJson(row) in rows {
            let calendar = crate::drive_edit::id(&row, "calendar_id")?.ok_or_else(invalid)?;
            match crate::calendar_shared::guard(
                tx,
                calendar,
                crate::calendar_shared::Access::Read,
                false,
            )
            .await
            {
                Ok(_) => {}
                Err(ApiError(status, _)) if matches!(status.as_u16(), 403 | 404) => continue,
                Err(error) => return Err(error),
            }
            let maximum = std::iter::once(&row["payload"]["reminder_minutes"])
                .chain(
                    row["payload"]["_exceptions"]
                        .as_object()
                        .into_iter()
                        .flat_map(|v| v.values())
                        .map(|change| &change["event"]["reminder_minutes"]),
                )
                .filter_map(Value::as_i64)
                .max()
                .unwrap_or(0);
            let day = |point: Timestamp| point.to_zoned_datetime(TimeZone::UTC).date();
            let first: Date = day(now
                .checked_sub(SignedDuration::from_hours(24))
                .map_err(|_| invalid())?);
            let last: Date = day(now
                .checked_add(SignedDuration::from_hours(48) + SignedDuration::from_mins(maximum))
                .map_err(|_| invalid())?);
            let horizon = now
                .checked_add(SignedDuration::from_hours(24))
                .map_err(|_| invalid())?;
            for appointment in
                crate::calendar_read::occurrences(&row, actor, first, last, &TimeZone::UTC)?
            {
                let Some((due, start)) = crate::notification_sources::timing(&appointment) else {
                    continue;
                };
                if start <= now || due > horizon || restored.is_some_and(|cut| due <= cut) {
                    continue;
                }
                let occurrence = appointment["occurrence_key"].as_str().ok_or_else(invalid)?;
                let item = row["id"].as_str().ok_or_else(invalid)?;
                let key = format!("inbox:event:{item}:{occurrence}:{}", python_iso(due));
                let zulu = |value: Timestamp| python_iso(value).replace("+00:00", "Z");
                let origin = json!({"kind":"calendar_event","id":calendar,"item_id":item,"occurrence":occurrence,"due":zulu(due),"event_revision":row["revision"],"starts_at":zulu(start)});
                let title = appointment["title"].as_str().unwrap_or("");
                let at = now.max(due);
                let ready = notification_delivery::after_quiet(tx, at)
                    .await?
                    .unwrap_or(at);
                let existing: Option<(i64, bool, bool)> = sqlx::query_as("SELECT id,push_pending,visible_after>$3::text::timestamptz FROM notifications WHERE user_id=$1 AND source_key=$2 FOR UPDATE")
                    .bind(actor).bind(&key).bind(now.to_string()).fetch_optional(tx.connection()).await?;
                if let Some((id, pending, later)) = existing {
                    let visible = if later { Some(ready.to_string()) } else { None };
                    let updated: Option<Timestamp> = sqlx::query_scalar::<_, String>("UPDATE notifications SET body=$2,origin=$3,visible_after=coalesce($4::text::timestamptz,visible_after),updated=clock_timestamp() WHERE id=$1 AND ROW(body,origin,visible_after) IS DISTINCT FROM ROW($2,$3,coalesce($4::text::timestamptz,visible_after)) RETURNING to_char(visible_after AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')")
                        .bind(id).bind(title).bind(SqlJson(&origin)).bind(visible)
                        .fetch_optional(tx.connection()).await?
                        .map(|v| v.parse().map_err(|_| invalid())).transpose()?;
                    if let Some(visible) = updated {
                        if pending {
                            notification_delivery::schedule(tx, id, "reminder", visible, &delivery)
                                .await?;
                        }
                        let owner = crate::file_upload::Owner(actor, None);
                        crate::drive_edit::event(
                            tx,
                            &owner,
                            "notification.created",
                            json!({"id":id}),
                        )
                        .await?;
                    }
                } else {
                    notification_delivery::publish(
                        tx,
                        Notice {
                            task_id: None,
                            title: "Deine Terminerinnerung",
                            body: title,
                            kind: "reminder",
                            key: &key,
                            origin,
                            attention: false,
                            proactive: false,
                            visible: ready,
                        },
                        &delivery,
                    )
                    .await?;
                }
            }
        }
    }
}

async fn reminders(
    db: &Database,
    actor: Uuid,
    now: Timestamp,
    restored: Option<Timestamp>,
) -> Result<(), ApiError> {
    let mut tx = owner(db, actor).await?;
    let Some(pref) = stored_preferences(&mut tx).await? else {
        return Ok(tx.commit().await?);
    };
    if pref.notify_followup {
        let rows:Vec<(Uuid,SqlJson<Value>,String)>=sqlx::query_as(r#"SELECT m.id,m.metadata,
            'inbox:snoozed_until:'||m.id::text||':'||to_char(m.snoozed_until AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US') AS notice_key
            FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id
            WHERE NOT a.revoked AND m.snoozed_until<=$1::text::timestamptz AND NOT EXISTS(
              SELECT 1 FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key=
                'inbox:snoozed_until:'||m.id::text||':'||to_char(m.snoozed_until AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'))
            ORDER BY m.snoozed_until LIMIT 200"#)
            .bind(now.to_string()).fetch_all(tx.connection()).await?;
        for (id, metadata, key) in rows {
            notify(
                &mut tx,
                now,
                "Zurückgestellte Nachricht",
                metadata.0["subject"].as_str().unwrap_or(""),
                &key,
                message_origin(&json!(id)),
                "reminder",
            )
            .await?;
        }
    }
    if pref.notify_calendar {
        calendar(&mut tx, now, restored).await?;
    }
    Ok(tx.commit().await?)
}

/// A date tells of itself, without a model and without a set-up Inbox: an entry of „Geräte & Verträge“ as many days
/// before its date as it says, a personal task on its day; by the person's own calendar and only outside her quiet
/// time, so that what she does until then still counts. An entry not told on that day (it was past when the entry was
/// saved or the update came, or the server stood still) tells on the date itself instead; a date that has passed is not
/// caught up. On the day the server was put back from a backup nothing rings: the backup knows neither the notice given
/// nor what was ticked off since. One notice for each thing and date; an archived entry and a done or thrown away task
/// never ring.
pub(crate) async fn dates(db: &Database, now: Timestamp) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    // A person's day is within one of the day by UTC in every time zone.
    type Dated = (Uuid, String, Uuid, String, String, String, String);
    let near: Vec<Dated> = sqlx::query_as(
        r#"SELECT d.owner,d.kind,d.id,d.title,to_char(d.due,'DD.MM.YYYY'),d.day::text,d.due::text
        FROM (SELECT owner_user_id AS owner,'household' AS kind,id,title,due,due-remind_days AS day FROM household WHERE NOT archived
          UNION ALL SELECT owner_id,'inbox_task',id,title,due,due FROM inbox_tasks WHERE state='ready' AND NOT done AND NOT trashed) d
        JOIN users u ON u.id=d.owner AND u.active
        CROSS JOIN (SELECT ($1::text::timestamptz AT TIME ZONE 'UTC')::date AS utc) t
        WHERE (d.day BETWEEN t.utc-1 AND t.utc+1 OR d.due BETWEEN t.utc-1 AND t.utc+1)
          AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.user_id=d.owner AND n.source_key='due:'||d.kind||':'||d.id||':'||to_char(d.due,'DD.MM.YYYY'))"#,
    )
    .bind(now.to_string())
    .fetch_all(&mut *tx)
    .await?;
    let cut = restored(&mut tx).await?;
    tx.commit().await?;
    let mut all = Ok(());
    for (actor, kind, id, title, due, day, date) in near {
        let told = async {
            let mut tx = db.mcp_actor(actor).await?;
            let settings = notification_delivery::settings(&mut tx).await?;
            let zone = TimeZone::get(settings.quiet().2).map_err(|_| invalid())?;
            let day_of = |at: Timestamp| at.to_zoned_datetime(zone.clone()).date().to_string();
            let today = day_of(now);
            // Its day, or else the date itself (the key of the notice keeps it to one).
            if (today == day || today == date)
                && cut.is_none_or(|cut| day_of(cut) != today)
                && notification_delivery::after_quiet(&mut tx, now)
                    .await?
                    .is_none()
            {
                notify(
                    &mut tx,
                    now,
                    &format!("Fällig am {due}"),
                    &title,
                    &format!("due:{kind}:{id}:{due}"),
                    json!({"kind":kind,"id":id}),
                    "reminder",
                )
                .await?;
            }
            Ok::<_, ApiError>(tx.commit().await?)
        };
        // One person's broken setting holds up nobody else's date.
        all = told.await.and(all);
    }
    all.and(follow_ups(db, now).await)
}

/// „Nachfassen am“ is such a date too: told once without a switch and made only outside her quiet time, so that what
/// she moves or takes away until then never rings. Nothing old rings: only what became due after the first pass over
/// these dates on this server (`followup-since`, laid by it) and after the last restore. Who had the switch on when
/// that pass came was told until then, so the minutes of an update lose her nothing. Says so where newer mail of the
/// conversation is in the inbox (by Message-ID, for a mailbox a connection carries by Google's conversation).
// looks through all mail rows once a minute, `followup_at` has no index; a partial one if that shows up.
async fn follow_ups(db: &Database, now: Timestamp) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    sqlx::query(
        "INSERT INTO service_health(name) VALUES ('followup-since') ON CONFLICT DO NOTHING",
    )
    .execute(&mut *tx)
    .await?;
    let cut = restored(&mut tx).await?;
    let due: Vec<(Uuid, Uuid, String, String, bool)> = sqlx::query_as(concat!(
        r#"SELECT m.owner_id,m.id,coalesce(m.metadata->>'subject',''),
          'inbox:followup_at:'||m.id::text||':'||to_char(m.followup_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'),
          EXISTS(SELECT 1 FROM inbox_message_states n WHERE n.account_id=m.account_id AND n.folder='INBOX'
              AND NOT "#,
        own_mail!("n.metadata->>'sender'", "a.address"),
        r#"
              AND strpos(concat_ws(' ',n.metadata->>'in_reply_to',n.metadata->>'references'),nullif(m.metadata->>'message_id',''))>0)
            OR EXISTS(SELECT 1 FROM inbox_message_states n
              JOIN mail_gmail_messages theirs ON theirs.account_id=n.account_id AND theirs.uid=n.uid
              JOIN mail_gmail_messages hers ON hers.account_id=theirs.account_id AND hers.thread=theirs.thread AND hers.uid=m.uid
              WHERE n.account_id=m.account_id AND n.folder='INBOX' AND n.metadata->>'sent'>(m.metadata->>'sent') COLLATE "C"
              AND NOT "#,
        own_mail!("n.metadata->>'sender'", "a.address"),
        r#")
        FROM inbox_message_states m
        JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked
        JOIN users u ON u.id=m.owner_id AND u.active
        JOIN service_health first ON first.name='followup-since'
        LEFT JOIN inbox_preferences p ON p.owner_id=m.owner_id
        WHERE m.followup_at<=$1::text::timestamptz
          AND ($2::text IS NULL OR m.followup_at>$2::text::timestamptz)
          AND (m.followup_at>first.seen
            OR p.updated<=first.seen AND coalesce((p.payload->>'notify_followup')::boolean,false))
          AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.user_id=m.owner_id AND n.source_key=
            'inbox:followup_at:'||m.id::text||':'||to_char(m.followup_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'))
        ORDER BY m.followup_at"#
    ))
    .bind(now.to_string())
    .bind(cut.map(|cut| cut.to_string()))
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    let mut all = Ok(());
    for (actor, id, subject, key, newer) in due {
        let told = async {
            let mut tx = db.mcp_actor(actor).await?;
            if notification_delivery::after_quiet(&mut tx, now)
                .await?
                .is_none()
            {
                let news = newer.then_some("Im Verlauf ist inzwischen neue Post.");
                let body = [Some(subject.as_str()).filter(|s| !s.is_empty()), news]
                    .into_iter()
                    .flatten()
                    .collect::<Vec<_>>()
                    .join(" · ");
                notify(
                    &mut tx,
                    now,
                    "Zeit zum Nachfassen",
                    &body,
                    &key,
                    message_origin(&json!(id)),
                    "reminder",
                )
                .await?;
            }
            Ok::<_, ApiError>(tx.commit().await?)
        };
        all = told.await.and(all);
    }
    all
}

async fn account_owner(
    db: &Database,
    actor: Uuid,
    pref: &Preferences,
    now: Timestamp,
    restored: Option<Timestamp>,
) -> Result<(), ApiError> {
    let mut tx = owner(db, actor).await?;
    let accounts: Vec<Uuid> =
        // A mailbox whose sign-in ended, or that waits after failed tries, is left to the mail sync.
        sqlx::query_scalar("SELECT id FROM mail_accounts a WHERE NOT revoked AND auth_provider<>'google' AND NOT EXISTS(SELECT 1 FROM account_sign_ins g LEFT JOIN inbox_sync_state s ON s.account_id=g.account_id WHERE g.account_id=a.id AND g.store='mail' AND (g.ended IS NOT NULL OR s.next_due>now())) ORDER BY id")
            .fetch_all(tx.connection())
            .await?;
    tx.commit().await?;
    for account in accounts {
        if monitor(db, actor, account, pref, now).await.is_err() {
            let mut tx = db.mcp_actor(actor).await?;
            sqlx::query("INSERT INTO inbox_account_processing(account_id,owner_id,last_error) VALUES($1,lumen_uid(),'Inbox-Abgleich nicht abgeschlossen. Konto und Lumen-Konfiguration prüfen.') ON CONFLICT(account_id) DO UPDATE SET last_error=excluded.last_error")
                .bind(account).execute(tx.connection()).await?;
            tx.commit().await?;
        }
    }
    reminders(db, actor, now, restored).await?;
    if pref.auto_analyze || pref.relevant() {
        analysis_notices(db, actor, pref, now).await?;
    }
    Ok(())
}

/// When this server was last put back from a backup (`updater/src/sql/stop-delivery.sql`).
async fn restored(tx: &mut sqlx::PgConnection) -> Result<Option<Timestamp>, ApiError> {
    sqlx::query_scalar::<_,String>(r#"SELECT to_char(seen AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"') FROM service_health WHERE name='server-restored'"#)
        .fetch_optional(tx)
        .await?
        .map(|t| t.parse().map_err(|_| invalid()))
        .transpose()
}

async fn notices(db: &Database, now: Timestamp) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let users: Vec<(Uuid, SqlJson<Value>, i32)> = sqlx::query_as(concat!("SELECT p.owner_id,p.payload,p.revision FROM inbox_preferences p JOIN users u ON u.id=p.owner_id WHERE u.active AND (p.processed_at IS NULL OR p.processed_at<$1::text::timestamptz-interval '1 minute' OR ", new_mail!(), ") AND (coalesce((p.payload->>'notify_mail')::boolean,false) OR coalesce((p.payload->>'notify_calendar')::boolean,false) OR coalesce((p.payload->>'notify_followup')::boolean,false) OR coalesce((p.payload->>'auto_analyze')::boolean,false)) ORDER BY p.processed_at NULLS FIRST,p.owner_id LIMIT 20"))
        .bind(now.to_string()).fetch_all(&mut *tx).await?;
    // Read once under the clock's role. Neither the private calendar nor its
    // exceptions need rewriting, and each future occurrence keeps its own key.
    let restored = if users.is_empty() {
        None
    } else {
        restored(&mut tx).await?
    };
    tx.commit().await?;
    for (actor, payload, revision) in users {
        let result = match Preferences::parse(revision, payload.0) {
            Ok(pref) => account_owner(db, actor, &pref, now, restored).await,
            Err(error) => Err(error),
        };
        let mut tx = db.mcp_actor(actor).await?;
        sqlx::query(
            "UPDATE inbox_preferences SET processed_at=$2::text::timestamptz WHERE owner_id=$1",
        )
        .bind(actor)
        .bind(now.to_string())
        .execute(tx.connection())
        .await?;
        tx.commit().await?;
        result?;
    }
    Ok(())
}

/// One run; a second worker replica skips while another holds the run lock. `stopping` is the worker's.
pub(crate) async fn process(db: &Database, stopping: &AtomicBool) -> Result<(), ApiError> {
    let mut slot = db.worker_transaction().await?;
    let acquired: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86341179)")
        .fetch_one(&mut *slot)
        .await?;
    if !acquired {
        return Ok(());
    }
    // The run lock spans provider I/O; it is released with this transaction.
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
        .execute(&mut *slot)
        .await?;
    // Notices and sends go on side by side: a run lasts as long as an outbox hangs, and no notice waits for that.
    let delivering = AtomicBool::new(true);
    let (sent, noticed) = tokio::join!(
        async {
            let sent = deliver(db, stopping).await;
            delivering.store(false, Ordering::Relaxed);
            sent
        },
        async {
            loop {
                notices(db, Timestamp::now()).await?;
                if !delivering.load(Ordering::Relaxed) {
                    return Ok::<_, ApiError>(());
                }
                tokio::time::sleep(std::time::Duration::from_secs(1)).await;
            }
        }
    );
    sent.and(noticed)?;
    Ok(slot.commit().await?)
}

/// Persons whose scheduled mail is on its way at once; each one's mails go one after the other. While an outbox takes a
/// mail, its send holds a connection of the worker's pool and now and then a second one; with one for the run lock and
/// one for the notices beside them, these are the eight the pool keeps beside its runs (`database_budget`).
/// fixed; three outboxes that hang at once still hold up the others.
const SENDING: usize = 3;

/// Hands over what is due until nothing is due or on its way. Persons go beside each other, so that a hanging outbox
/// holds up only its own person's mail, also against mail that becomes due meanwhile. A stopping worker takes no
/// further mail: what stays due goes with the next run.
async fn deliver(db: &Database, stopping: &AtomicBool) -> Result<(), ApiError> {
    let mut sending = tokio::task::JoinSet::new();
    let (mut busy, mut broken, mut failed) = (Vec::new(), Vec::new(), None);
    loop {
        while failed.is_none() && sending.len() < SENDING && !stopping.load(Ordering::Relaxed) {
            match next(db, &busy, &broken).await {
                Ok(Some((id, actor, revision))) => {
                    busy.push(actor);
                    let db = db.clone();
                    sending.spawn(async move { (id, actor, send(&db, actor, id, revision).await) });
                }
                Ok(None) => break,
                Err(error) => failed = Some(error),
            }
        }
        // An error ends the run only after what is on its way: dropping a send would leave its mail unclear.
        if sending.is_empty() {
            return failed.map_or(Ok(()), Err);
        }
        tokio::select! {
            Some(ended) = sending.join_next() => match ended {
                Ok((id, actor, sent)) => {
                    busy.retain(|other| *other != actor);
                    match sent {
                        // Still due: the next run tries it again.
                        Ok(false) => broken.push(id),
                        Ok(true) => {}
                        Err(error) => failed = Some(error),
                    }
                }
                Err(_) => failed = Some(invalid()),
            },
            // What becomes due meanwhile does not wait for what is on its way.
            () = tokio::time::sleep(std::time::Duration::from_secs(1)) => {}
        }
    }
}

/// The oldest due mail of a person none of whose mails is on its way. Asked in a transaction of its own: in the one of
/// the run lock `now()` stands still.
async fn next(
    db: &Database,
    busy: &[Uuid],
    broken: &[Uuid],
) -> Result<Option<(Uuid, Uuid, i32)>, ApiError> {
    let mut tx = db.worker_transaction().await?;
    let mail = sqlx::query_as(concat!(
        "SELECT d.id,d.user_id,d.revision FROM mail_drafts d JOIN users u ON u.id=d.user_id WHERE u.active AND ",
        crate::inbox_send::due!(),
        " AND d.user_id<>ALL($1) AND d.id<>ALL($2) ORDER BY d.scheduled_at LIMIT 1"
    ))
    .bind(busy)
    .bind(broken)
    .fetch_optional(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(mail)
}

/// One due mail; what needs her look is told to her. `false`: the try failed and left the mail as it was.
async fn send(db: &Database, actor: Uuid, id: Uuid, revision: i32) -> Result<bool, ApiError> {
    let Ok(result) = crate::inbox_send::dispatch(db, actor, id, revision).await else {
        return Ok(false);
    };
    if matches!(result["state"].as_str(), Some("pending" | "uncertain")) {
        let mut tx = db.mcp_actor(actor).await?;
        let delivery = notification_delivery::settings(&mut tx).await?;
        let body = format!(
            "{} Öffne Inbox → Versandverlauf oder Entwürfe.",
            result["detail"].as_str().unwrap_or("")
        );
        notification_delivery::publish(
            &mut tx,
            Notice {
                task_id: None,
                title: "Mailversand bitte prüfen",
                body: &body,
                kind: "problem",
                key: &format!("inbox-send:{id}:{revision}"),
                origin: json!({}),
                attention: false,
                proactive: false,
                visible: Timestamp::now(),
            },
            &delivery,
        )
        .await?;
        tx.commit().await?;
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reply_tokens_match_the_established_pattern() {
        assert_eq!(
            message_ids("<a@b> x<c@d>\t<bad id> <<e@f>> <>"),
            ["<a@b>", "<c@d>", "<e@f>"]
        );
        let long = format!("<{}>", "x".repeat(901));
        assert!(message_ids(&long).is_empty());
        assert_eq!(message_ids(&format!("<{}>", "x".repeat(900))).len(), 1);
    }

    #[test]
    fn reminder_keys_keep_the_python_isoformat() {
        let whole: Timestamp = "2026-11-13T10:00:00Z".parse().unwrap();
        assert_eq!(python_iso(whole), "2026-11-13T10:00:00+00:00");
        let fraction: Timestamp = "2026-11-13T10:00:00.12345Z".parse().unwrap();
        assert_eq!(python_iso(fraction), "2026-11-13T10:00:00.123450+00:00");
    }
}
