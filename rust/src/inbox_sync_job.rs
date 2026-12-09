//! One bounded header-sync portion; account and request revisions fence publication.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    mail_folders::{Principal, Read as MailRead},
};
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
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('minutes',coalesce((p.payload->>'poll_minutes')::int,5),'discovering',s.discovered IS NULL OR s.discovered<now()-make_interval(mins=>greatest(1,coalesce((p.payload->>'poll_minutes')::int,5)))) FROM inbox_sync_state s LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE s.account_id=$1").bind(id).fetch_optional(tx.connection()).await?;
    let Some(row) = row else { return Ok(None) };
    if row.0["minutes"] == 0 && row.0["requested"] != true {
        return Ok(None);
    }
    let account: SqlJson<Value> = sqlx::query_scalar(
        "SELECT jsonb_build_object('revision',revision) FROM mail_accounts WHERE id=$1",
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
pub(crate) async fn process(db: &Database, selected: Option<Uuid>) -> Result<bool, ApiError> {
    let Some((id, actor)) = db.inbox_sync_candidate(selected).await? else {
        return Ok(false);
    };
    let Some(_slot) = db.inbox_sync_slot(id).await? else {
        return Ok(false);
    };
    let Some((account, state, pending)) = snapshot(db, actor, id).await? else {
        return Ok(false);
    };
    let folders = state["folders"].as_array().ok_or_else(invalid)?;
    let discovering = state["discovering"] == true;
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
    let response = crate::mail_folders::request_as(db, Principal::Actor(actor), id, read).await;
    let (mut tx, current, mut result) = match response {
        Ok(value) => value,
        Err(error) => {
            failure(db, actor, id, &state, selected.map(|(_, r)| r), &error).await?;
            return Ok(true);
        }
    };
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
    let active = if discovering {
        result["folders"].as_array().ok_or_else(invalid)?.clone()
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
        crate::mail_messages::remember(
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
            }
            sqlx::query("UPDATE inbox_sync_folders SET uids=$3,validity=$4,checked_at=now() WHERE account_id=$1 AND folder=$2").bind(id).bind(folder).bind(SqlJson(Value::Object(uids))).bind(validity).execute(tx.connection()).await?;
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
    sqlx::query("UPDATE inbox_sync_state SET next_due=now()+make_interval(secs=>$2),requested=$3,last_error='',revision=revision+1 WHERE account_id=$1").bind(id).bind(if unfinished {1.0}else{minutes as f64*60.0}).bind(state["requested"]==true&&unfinished).execute(tx.connection()).await?;
    crate::events::account(&mut tx, "inbox.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(true)
}
async fn failure(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    state: &Value,
    folder: Option<&Value>,
    error: &ApiError,
) -> Result<(), ApiError> {
    if matches!(error.0.as_u16(), 401 | 403 | 404) {
        return Ok(());
    }
    let mut tx = db.mcp_actor(actor).await?;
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
        && let Some(folder) = folder
    {
        sqlx::query("UPDATE inbox_sync_folders SET validity=NULL,uids=NULL,checked_at=now(),before_uid=NULL,complete=false WHERE account_id=$1 AND folder=$2").bind(id).bind(folder["folder"].as_str().ok_or_else(invalid)?).execute(tx.connection()).await?;
    }
    let detail = if error.1 == "Der Ordner übersteigt die Abgleichgrenze von 100000 Nachrichten." {
        error.1
    } else {
        "Postfachabgleich vorübergehend nicht möglich. Verbindung prüfen."
    };
    sqlx::query("UPDATE inbox_sync_state SET last_error=$2,next_due=now()+interval '1 minute',revision=revision+1 WHERE account_id=$1").bind(id).bind(detail).execute(tx.connection()).await?;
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
