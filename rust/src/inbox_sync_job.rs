//! One bounded header-sync portion; account and request revisions fence publication. Of a mailbox a connection carries
//! only the inbox is looked at (`look`): what arrived is kept and told as for any other, nothing is filled in.
use crate::{
    access::{Database, RequestTransaction},
    account_sign_in,
    api::{ApiError, invalid},
    mail_folders::{Principal, Read as MailRead},
    mail_oauth::Store,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

async fn snapshot(
    db: &Database,
    actor: Uuid,
    id: Uuid,
) -> Result<Option<(Value, Value, Vec<Value>)>, ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    crate::inbox_messages::account(&mut tx, id).await?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('minutes',m.minutes,'due',s.next_due<=now(),'stale',s.discovered<now()-make_interval(mins=>greatest(1,m.minutes))) FROM inbox_sync_state s LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id CROSS JOIN LATERAL (SELECT coalesce((p.payload->>'poll_minutes')::int,5) minutes) m WHERE s.account_id=$1").bind(id).fetch_optional(tx.connection()).await?;
    let Some(row) = row else { return Ok(None) };
    if row.0["minutes"] == 0 && row.0["requested"] != true {
        return Ok(None);
    }
    let account: SqlJson<Value> = sqlx::query_scalar(
        "SELECT jsonb_build_object('revision',revision,'service_id',service_id) FROM mail_accounts WHERE id=$1",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    let pending:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM inbox_sync_folders f WHERE account_id=$1 AND NOT complete AND EXISTS(SELECT 1 FROM jsonb_array_elements($2) v WHERE v->>'id'=f.folder)").bind(id).bind(SqlJson(row.0["folders"].clone())).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Some((
        account.0,
        row.0,
        pending.into_iter().map(|v| v.0).collect(),
    )))
}
/// The mail of a fresh look at a folder that really arrived: in the inbox, a number above every one the look before
/// saw, in a mailbox that still numbers the same way. The first filling of a folder (no look before), a new
/// numbering and a later look at the same mail are none. Oldest first: a look lists newest first, but the events
/// have to say in which order the mail came, for a run is told the newest of them (`routine_jobs`).
// the inbox only; a rule of the mail server that delivers straight into another folder tells nobody.
// Add the special use of folders (RFC 6154) if that is needed.
fn arrived<'a>(previous: &Value, validity: i64, mail: &'a Value) -> Vec<&'a Value> {
    let Some(seen) = previous["uids"]
        .as_object()
        .filter(|_| previous["folder"] == "INBOX" && previous["validity"] == validity)
    else {
        return vec![];
    };
    let highest = seen.keys().filter_map(|uid| uid.parse::<i64>().ok()).max();
    let mut new: Vec<&Value> = mail
        .as_array()
        .into_iter()
        .flatten()
        .filter(|mail| mail["uid"].as_i64() > highest.or(Some(0)))
        .collect();
    new.sort_by_key(|mail| mail["uid"].as_i64());
    new
}
/// One portion of one account: its folder list, or one page of one folder. The caller holds the mailbox's place
/// (`crate::due_work`). `false`: nothing changed.
pub(crate) async fn portion(db: &Database, id: Uuid, actor: Uuid) -> Result<bool, ApiError> {
    let Some((account, state, pending)) = snapshot(db, actor, id).await? else {
        return Ok(false);
    };
    if let Some(service) = crate::mail_google::connection(&account) {
        return look(db, actor, id, service, &account, &state).await;
    }
    let folders = state["folders"].as_array().ok_or_else(invalid)?;
    // A round looks at every folder once. The next one begins when that is done and the account is due; and also once
    // the interval has passed while older mail is still being filled in or a folder keeps failing, so that neither
    // keeps the inbox from being looked at again.
    let waiting = pending.iter().any(|row| row["before_uid"].is_null());
    let discovering = state["discovered"].is_null()
        || pending.is_empty() && state["due"] == true
        || state["stale"] == true && (!waiting || state["last_error"] != "");
    let selected = if discovering {
        None
    } else {
        let candidates = folders
            .iter()
            .enumerate()
            .filter_map(|(index, folder)| {
                pending
                    .iter()
                    .find(|v| v["folder"] == folder["id"])
                    .map(|row| (index, row))
            })
            .collect::<Vec<_>>();
        if candidates.is_empty() {
            return Ok(false);
        }
        let cursor = state["cursor"].as_u64().unwrap_or(0) as usize;
        Some(
            *candidates
                .iter()
                .find(|(i, _)| *i >= cursor)
                .unwrap_or(&candidates[0]),
        )
    };
    match publish(db, actor, id, &account, &state, selected).await {
        Err(error) => {
            failure(db, actor, id, &state, selected, &error, 1).await?;
            Ok(true)
        }
        done => done,
    }
}

/// Read what was chosen from the mail server and store it, if the account and the request are still the same.
async fn publish(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    account: &Value,
    state: &Value,
    selected: Option<(usize, &Value)>,
) -> Result<bool, ApiError> {
    let folders = state["folders"].as_array().ok_or_else(invalid)?;
    let discovering = selected.is_none();
    let read = match selected {
        None => MailRead::Folders,
        Some((_, row)) => {
            let before = row["before_uid"]
                .as_u64()
                .map(|v| u32::try_from(v).map_err(|_| invalid()))
                .transpose()?;
            MailRead::Scan(crate::mail_transport::HeaderScan {
                page: crate::mail_transport::HeaderPage {
                    folder: row["folder"].as_str().ok_or_else(invalid)?.to_owned(),
                    before,
                    search: String::new(),
                    include_folders: false,
                },
                validity: if before.is_some() {
                    row["validity"]
                        .as_u64()
                        .map(|v| u32::try_from(v).map_err(|_| invalid()))
                        .transpose()?
                } else {
                    None
                },
                batch_size: 200,
                inventory: before.is_none(),
                after: None,
                criteria: String::new(),
                ahead: 0,
            })
        }
    };
    let (mut tx, current, mut result) =
        crate::mail_folders::request_as(db, Principal::Sync(actor), id, read).await?;
    if current["revision"] != account["revision"] {
        return Ok(false);
    }
    // `marked`: a watch marked the inbox due (`due`) while this was read.
    let now: Option<(i64, bool)> = sqlx::query_as("SELECT revision,next_due IS DISTINCT FROM $2::text::timestamptz FROM inbox_sync_state WHERE account_id=$1 FOR UPDATE")
        .bind(id)
        .bind(state["next_due"].as_str())
        .fetch_optional(tx.connection())
        .await?;
    let Some((_, marked)) = now.filter(|now| Some(now.0) == state["revision"].as_i64()) else {
        return Ok(false);
    };
    let active = if discovering {
        let mut listed = result["folders"].as_array().ok_or_else(invalid)?.clone();
        // The inbox comes first in every round.
        listed.sort_by_key(|folder| folder["id"] != "INBOX");
        listed
    } else {
        folders.clone()
    };
    let names = active
        .iter()
        .map(|f| f["id"].as_str().map(str::to_owned).ok_or_else(invalid))
        .collect::<Result<Vec<_>, _>>()?;
    if discovering {
        if result["truncated"] != true {
            sqlx::query(
                "DELETE FROM inbox_sync_folders WHERE account_id=$1 AND NOT(folder=ANY($2))",
            )
            .bind(id)
            .bind(&names)
            .execute(tx.connection())
            .await?;
        }
        sqlx::query("INSERT INTO inbox_sync_folders(account_id,user_id,folder) SELECT $1,lumen_uid(),value FROM jsonb_array_elements_text($2) ON CONFLICT(account_id,folder) DO UPDATE SET before_uid=NULL,complete=false,lowest_missing=NULL").bind(id).bind(SqlJson(json!(names))).execute(tx.connection()).await?;
        sqlx::query("UPDATE inbox_sync_state SET folders=$2,discovered=now(),cursor=0,folders_truncated=$3 WHERE account_id=$1").bind(id).bind(SqlJson(json!(active))).bind(result["truncated"]==true).execute(tx.connection()).await?;
    } else if let Some((index, previous)) = selected {
        crate::mail_messages::remember_changes(
            &mut tx,
            id,
            result["messages"].as_array_mut().ok_or_else(invalid)?,
        )
        .await?;
        let folder = previous["folder"].as_str().ok_or_else(invalid)?;
        let (next_before, lowest) = if previous["before_uid"].is_null() {
            let uids = result["inventory_uids"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .map(|v| Ok((v.as_str().ok_or_else(invalid)?.to_owned(), json!(true))))
                .collect::<Result<serde_json::Map<_, _>, ApiError>>()?;
            if uids.len() > 100000 {
                return Err(invalid());
            }
            let validity = result["validity"]
                .as_str()
                .and_then(|v| v.parse::<i64>().ok())
                .ok_or_else(invalid)?;
            for mail in arrived(previous, validity, &result["messages"]) {
                crate::events::account(
                    &mut tx,
                    "mail.received",
                    json!({"id":mail["reference_id"],"account":id}),
                )
                .await?;
                crate::taskexec_inbox::answered(&mut tx, id, false, mail).await?;
            }
            sqlx::query("UPDATE inbox_sync_folders SET uids=CASE WHEN uids=$3 THEN uids ELSE $3 END,validity=$4,checked_at=now() WHERE account_id=$1 AND folder=$2").bind(id).bind(folder).bind(SqlJson(Value::Object(uids))).bind(validity).execute(tx.connection()).await?;
            let missing:(Option<i64>,Option<i64>)=sqlx::query_as("SELECT min(k.uid::bigint),max(k.uid::bigint) FROM inbox_sync_folders f CROSS JOIN LATERAL jsonb_object_keys(f.uids) k(uid) LEFT JOIN inbox_message_states m ON m.account_id=f.account_id AND m.folder=f.folder AND m.validity=f.validity AND m.uid=k.uid::bigint WHERE f.account_id=$1 AND f.folder=$2 AND m.id IS NULL").bind(id).bind(folder).fetch_one(tx.connection()).await?;
            (missing.1.map(|v| v + 1), missing.0)
        } else {
            let lowest = previous["lowest_missing"].as_i64();
            let minimum = result["messages"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .filter_map(|m| m["uid"].as_i64())
                .min();
            (
                if minimum.is_none() || lowest.is_some_and(|n| minimum.is_some_and(|m| m <= n)) {
                    None
                } else {
                    result["before"].as_i64()
                },
                lowest,
            )
        };
        sqlx::query("UPDATE inbox_sync_folders SET before_uid=$3,lowest_missing=$4,complete=$5 WHERE account_id=$1 AND folder=$2").bind(id).bind(folder).bind(next_before).bind(lowest).bind(next_before.is_none()).execute(tx.connection()).await?;
        sqlx::query("UPDATE inbox_sync_state SET cursor=$2 WHERE account_id=$1")
            .bind(id)
            .bind(((index + 1) % folders.len().max(1)) as i32)
            .execute(tx.connection())
            .await?;
    }
    let unfinished:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_sync_folders WHERE account_id=$1 AND folder=ANY($2) AND NOT complete)").bind(id).bind(&names).fetch_one(tx.connection()).await?;
    let minutes = state["minutes"].as_i64().unwrap_or(5).max(1);
    // A finished round: the next begins one interval after this one began, also where only the inbox was looked at
    // since (a watch), so that new mail does not push the other folders back.
    sqlx::query("UPDATE inbox_sync_state SET next_due=CASE WHEN discovered+make_interval(secs=>$2)>now() THEN discovered+make_interval(secs=>$2) ELSE now()+make_interval(secs=>$2) END,requested=$3,last_error='',revision=revision+1 WHERE account_id=$1").bind(id).bind(if unfinished {0.0}else{minutes as f64*60.0}).bind(state["requested"]==true&&unfinished).execute(tx.connection()).await?;
    if marked {
        due(&mut tx, id, false).await?;
    }
    account_sign_in::clear(&mut tx, Store::Mail, id).await?;
    crate::events::account(&mut tx, "inbox.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(true)
}
/// New mail may be there: the inbox is read next. `false`: not now, because she fetches by hand only, or a failed
/// read waits out its pause (`failure`). `anyway` ends that pause: a watch has just reached the server again.
pub(crate) async fn due(
    tx: &mut RequestTransaction,
    id: Uuid,
    anyway: bool,
) -> Result<bool, ApiError> {
    let minutes: Option<i32> = sqlx::query_scalar("UPDATE inbox_sync_state s SET next_due=now(),cursor=0 FROM (SELECT coalesce((SELECT (payload->>'poll_minutes')::int FROM inbox_preferences WHERE owner_id=lumen_uid()),5) AS minutes) p WHERE s.account_id=$1 AND (s.last_error='' OR $2) AND p.minutes>0 RETURNING p.minutes")
        .bind(id)
        .bind(anyway)
        .fetch_optional(tx.connection())
        .await?;
    let Some(minutes) = minutes else {
        return Ok(false);
    };
    // Where the round is old anyway, a new one begins and reads the inbox first by itself.
    sqlx::query("UPDATE inbox_sync_folders f SET before_uid=NULL,complete=false,lowest_missing=NULL FROM inbox_sync_state s WHERE s.account_id=f.account_id AND f.account_id=$1 AND f.folder='INBOX' AND (s.discovered>now()-make_interval(mins=>$2) OR EXISTS(SELECT 1 FROM inbox_sync_folders o WHERE o.account_id=f.account_id AND NOT o.complete AND o.before_uid IS NULL))")
        .bind(id)
        .bind(minutes)
        .execute(tx.connection())
        .await?;
    Ok(true)
}
/// Days a look reaches back at most. After a longer pause the person is told.
const REACH: i64 = 30;
/// The row of `inbox_sync_folders` that keeps what the looks found. No folder a mail stands in has this name, so no
/// reader takes it for the list of what a folder holds: such a mailbox is read live.
const SEEN: &str = "google:seen";

/// The one look at a mailbox a connection carries: the mails of its inbox that no look before found have arrived.
async fn look(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    service: Uuid,
    account: &Value,
    state: &Value,
) -> Result<bool, ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    let before: Option<(SqlJson<Value>, i64)> = sqlx::query_as("SELECT coalesce(uids,'{}'),extract(epoch FROM now()-checked_at)::bigint FROM inbox_sync_folders WHERE account_id=$1 AND folder=$2 AND checked_at IS NOT NULL")
        .bind(id)
        .bind(SEEN)
        .fetch_optional(tx.connection())
        .await?;
    let every =
        crate::mail_google::every(&mut tx, service, state["minutes"].as_i64().unwrap_or(5)).await?;
    tx.commit().await?;
    match found(db, actor, id, account, state, before, every).await {
        Err(error) => {
            // Too much for Google: the next try waits an hour, not one interval.
            let pause = if error.0 == StatusCode::TOO_MANY_REQUESTS {
                every.max(60)
            } else {
                every
            };
            failure(db, actor, id, state, None, &error, pause).await?;
            Ok(true)
        }
        done => done,
    }
}

/// Ask Google and keep what arrived, in one transaction with the events that tell it: two workers or a restart in
/// the middle tell each mail once.
async fn found(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    account: &Value,
    state: &Value,
    before: Option<(SqlJson<Value>, i64)>,
    every: i64,
) -> Result<bool, ApiError> {
    let first = before.is_none();
    // Two days, or as far as it takes to leave no gap since the last look.
    let age = before.as_ref().map_or(0, |(_, age)| *age);
    let days = ((age + 86_399) / 86_400 + 1).max(2);
    let mut seen = before
        .and_then(|(seen, _)| seen.0.as_object().cloned())
        .unwrap_or_default();
    let read = MailRead::Recent(crate::mail_google::Recent {
        days: days.min(REACH),
        seen: (!first).then(|| seen.clone()),
    });
    let (mut tx, current, result) =
        crate::mail_folders::request_as(db, Principal::Sync(actor), id, read).await?;
    if current["revision"] != account["revision"] {
        return Ok(false);
    }
    let revision: Option<i64> =
        sqlx::query_scalar("SELECT revision FROM inbox_sync_state WHERE account_id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if revision != state["revision"].as_i64() {
        return Ok(false);
    }
    let mails = result["messages"].as_array().ok_or_else(invalid)?;
    // The first look only notes what is there.
    let mut new: Vec<Value> = mails
        .iter()
        .filter(|mail| !first && !seen.contains_key(mail["id"].as_str().unwrap_or_default()))
        .cloned()
        .collect();
    // Oldest first, as the events have to say in which order the mail came.
    new.sort_by_key(crate::mail_google::when);
    if !new.is_empty() {
        let mut rows = crate::mail_google::arrivals(&mut tx, id, &new).await?;
        crate::mail_messages::remember_changes(&mut tx, id, &mut rows).await?;
        for row in &rows {
            crate::events::account(
                &mut tx,
                "mail.received",
                json!({"id":row["reference_id"],"account":id}),
            )
            .await?;
            crate::taskexec_inbox::answered(&mut tx, id, true, row).await?;
        }
        crate::events::account(&mut tx, "inbox.changed", json!({"id":id})).await?;
    }
    // By Google's id, with the time a look last found it. A later look reaches back three days at most: what none
    // found for four cannot come back as new.
    let now = jiff::Timestamp::now().as_second();
    for mail in mails {
        let name = mail["id"].as_str().ok_or_else(invalid)?;
        seen.insert(name.into(), json!([now, mail["threadId"], mail["count"]]));
    }
    seen.retain(|_, v| v[0].as_i64().is_some_and(|at| at >= now - 4 * 86_400));
    sqlx::query("INSERT INTO inbox_sync_folders(account_id,user_id,folder,uids,checked_at,complete) VALUES($1,lumen_uid(),$2,$3,now(),true) ON CONFLICT(account_id,folder) DO UPDATE SET uids=excluded.uids,checked_at=now(),complete=true")
        .bind(id)
        .bind(SEEN)
        .bind(SqlJson(Value::Object(seen)))
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE inbox_sync_state SET next_due=now()+make_interval(mins=>$2::int),requested=false,last_error='',revision=revision+1 WHERE account_id=$1")
        .bind(id)
        .bind(every)
        .execute(tx.connection())
        .await?;
    // What lay further back, or on pages left unread, was not looked at: say so instead of losing it quietly.
    if age > REACH * 86_400 || !first && result["more"] == true {
        let now = jiff::Timestamp::now();
        crate::taskexec_inbox::notify(
            &mut tx,
            now,
            "Nicht alle neuen Mails geprüft",
            &format!(
                "In „{}“ kam seit dem letzten Abruf mehr an, als Lumen nachholen kann. Für die ältesten Mails gab es keinen Hinweis und keine Regel; in Inbox sind sie da.",
                current["title"].as_str().unwrap_or_default()
            ),
            &format!("inbox:gap:{id}:{}", now.as_second()),
            json!({"kind":"inbox_account","id":id,"item_ref":"mail"}),
            "problem",
        )
        .await?;
    }
    tx.commit().await?;
    Ok(true)
}

/// The try did not get through: the next one comes after a pause that grows with the outage, from `pause` minutes up
/// to an hour (or `pause`, where that is more).
async fn failure(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    state: &Value,
    selected: Option<(usize, &Value)>,
    error: &ApiError,
    pause: i64,
) -> Result<(), ApiError> {
    crate::worker::log("sync.mail_failed", &error.0.as_u16().to_string());
    let mut tx = db.mcp_actor(actor).await?;
    // A withdrawn permission is nothing to report, but the account waits like any other that failed. A removed account
    // is left as it is: its rows may not be written any more.
    if matches!(error.0.as_u16(), 401 | 403 | 404) {
        sqlx::query(
            "UPDATE inbox_sync_state SET next_due=now()+interval '1 minute' WHERE account_id=$1 AND EXISTS(SELECT 1 FROM mail_accounts WHERE id=$1 AND NOT revoked)",
        )
        .bind(id)
        .execute(tx.connection())
        .await?;
        tx.commit().await?;
        return Ok(());
    }
    crate::inbox_messages::account(&mut tx, id).await?;
    let revision: Option<i64> =
        sqlx::query_scalar("SELECT revision FROM inbox_sync_state WHERE account_id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if revision != state["revision"].as_i64() {
        return Ok(());
    }
    if error.0.as_u16() == 409
        && let Some((_, folder)) = selected
    {
        sqlx::query("UPDATE inbox_sync_folders SET validity=NULL,uids=NULL,checked_at=now(),before_uid=NULL,complete=false WHERE account_id=$1 AND folder=$2").bind(id).bind(folder["folder"].as_str().ok_or_else(invalid)?).execute(tx.connection()).await?;
    }
    let detail = if error.1 == "Der Ordner übersteigt die Abgleichgrenze von 100000 Nachrichten."
        || account_sign_in::is_ended(error)
        || crate::mail_oauth::lasting(error)
    {
        error.1
    } else {
        "Postfachabgleich vorübergehend nicht möglich. Verbindung prüfen."
    };
    // The other folders get their turn: one that keeps failing holds back none of them.
    let folders = state["folders"]
        .as_array()
        .ok_or_else(invalid)?
        .len()
        .max(1);
    let cursor = selected.map(|(index, _)| ((index + 1) % folders) as i32);
    // The pause grows while nothing gets through.
    account_sign_in::failing(&mut tx, Store::Mail, id).await?;
    sqlx::query("UPDATE inbox_sync_state SET last_error=$2,next_due=now()+(SELECT least(greatest(now()-failing_since,make_interval(mins=>$4::int)),greatest(interval '1 hour',make_interval(mins=>$4::int))) FROM account_sign_ins WHERE account_id=$1 AND store='mail'),cursor=coalesce($3,cursor),revision=revision+1 WHERE account_id=$1").bind(id).bind(detail).bind(cursor).bind(pause).execute(tx.connection()).await?;
    crate::events::account(&mut tx, "inbox.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_higher_number_in_the_same_inbox_arrived() {
        let mail = json!([{"uid":6},{"uid":4},{"uid":3}]);
        let looked = json!({"folder":"INBOX","validity":7,"uids":{"2":true,"4":true}});
        let numbers = |previous: &Value, validity| {
            arrived(previous, validity, &mail)
                .iter()
                .map(|mail| mail["uid"].as_i64().unwrap_or(0))
                .collect::<Vec<_>>()
        };
        assert_eq!(numbers(&looked, 7), [6]);
        // A new numbering, another folder and the first filling tell nothing; an empty inbox before tells all.
        assert!(numbers(&looked, 8).is_empty());
        assert!(numbers(&json!({"folder":"Archive","validity":7,"uids":{}}), 7).is_empty());
        assert!(numbers(&json!({"folder":"INBOX","validity":null,"uids":null}), 7).is_empty());
        assert_eq!(
            numbers(&json!({"folder":"INBOX","validity":7,"uids":{}}), 7),
            [3, 4, 6]
        );
    }
}
