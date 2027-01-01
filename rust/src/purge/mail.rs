//! The trash folder at the mail provider: there is no way back and no copy in Lumen. Only the person's click reaches
//! it, never a run, a rule, the mail check or a tool. It has its own route (`POST /api/trash/mail`) because the
//! common one holds a transaction from looking to deleting, and no transaction may be open while a mail server answers.
//!
//! The question names everything that is in the bin now, in portions, each signed with account, folder, `UIDVALIDITY`
//! and UIDs; the page sends the portions back one by one. What arrives later is in no portion and stays.
use super::{CHANGED, person, sign, signed};
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mail_folders::{self, Principal},
    mail_transport::{self, Bin, Mailbox, Marking},
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const PORTION: usize = 200;
const GMAIL: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Gmail erlaubt Lumen kein endgültiges Löschen. Leere den Papierkorb in Gmail.",
);
const OTHER_BIN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Unter Konten ist ein anderer Ordner als Papierkorb zugeordnet als beim Mailserver. Bitte die Ordnerzuordnung prüfen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Body {
    account: Uuid,
    /// The question about single mails; without it, about the whole bin.
    ids: Option<Vec<Uuid>>,
    // The confirmation of one portion, exactly as the question named it.
    folder: Option<String>,
    validity: Option<u32>,
    uids: Option<Vec<u32>>,
    confirmation: Option<String>,
}

/// The person's own request, and her own mailbox (`mail_folders::account`: the holder only, not revoked).
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    account: Uuid,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    let mut tx = db
        .begin(headers, &Method::POST, Scope::Area("inbox"))
        .await?;
    person(&mut tx).await?;
    let (row, _) = mail_folders::account(&mut tx, account, false).await?;
    if crate::mail_google::connection(&row).is_some() {
        return Err(GMAIL);
    }
    let session = json!([tx.session.id, tx.session.csrf]);
    Ok((tx, row, session))
}

/// A session at the mailbox, in its turn, and the server's bin, which the account's folder for "Papierkorb" has to be.
async fn open(
    db: &Database,
    headers: &HeaderMap,
    account: Uuid,
    row: &Value,
) -> Result<(mail_folders::Turn, Mailbox, String), ApiError> {
    let principal = Principal::Inbox(headers);
    crate::held::network();
    let turn = mail_folders::turn(db, principal, account, "mail").await?;
    let mut session = mail_folders::sign_in(db, principal, account, &turn).await?;
    let folder = mail_transport::bin_folder(&mut session).await?;
    if row["preferences"]["trash_folder"].as_str() != Some(folder.as_str()) {
        return Err(OTHER_BIN);
    }
    Ok((turn, session, folder))
}

pub async fn trash(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Body>,
) -> Result<impl axum::response::IntoResponse, ApiError> {
    let (tx, row, session) = begin(&db, &headers, body.account).await?;
    tx.commit().await?;
    let answer = match (&body.folder, body.validity, &body.uids, &body.confirmation) {
        (None, None, None, None) => question(&db, &headers, &body, &row, &session).await?,
        (Some(folder), Some(validity), Some(uids), Some(confirmation)) if body.ids.is_none() => {
            if uids.is_empty()
                || uids.len() > PORTION
                || uids[0] == 0
                || uids.windows(2).any(|v| v[0] >= v[1])
                || !signed(
                    &message(&session, body.account, folder, validity, uids),
                    confirmation,
                )?
            {
                return Err(CHANGED);
            }
            delete(&db, &headers, body.account, &row, folder, validity, uids).await?
        }
        _ => return Err(invalid()),
    };
    Ok(([("cache-control", "no-store")], Json(answer)))
}

fn message(session: &Value, account: Uuid, folder: &str, validity: u32, uids: &[u32]) -> Vec<u8> {
    format!(
        "lumen-purge-mail\n{}",
        json!([session, account, folder, validity, uids])
    )
    .into_bytes()
}

async fn question(
    db: &Database,
    headers: &HeaderMap,
    body: &Body,
    row: &Value,
    session: &Value,
) -> Result<Value, ApiError> {
    let (turn, mut mailbox, folder) = open(db, headers, body.account, row).await?;
    let Bin {
        folder,
        validity,
        mut uids,
        mut names,
    } = mail_transport::bin(&mut mailbox, &folder).await?;
    drop(turn);
    if let Some(ids) = &body.ids {
        if ids.is_empty() || ids.len() > PORTION {
            return Err(invalid());
        }
        let (mut tx, ..) = begin(db, headers, body.account).await?;
        let rows: Vec<(i64, String)> = sqlx::query_as(
            "SELECT uid,coalesce(metadata->>'subject','') FROM inbox_message_states
             WHERE account_id=$1 AND folder=$2 AND validity=$3 AND id=ANY($4) ORDER BY uid DESC",
        )
        .bind(body.account)
        .bind(&folder)
        .bind(i64::from(validity))
        .bind(ids)
        .fetch_all(tx.connection())
        .await?;
        tx.commit().await?;
        let there = uids
            .iter()
            .copied()
            .collect::<std::collections::HashSet<_>>();
        uids = rows
            .iter()
            .filter_map(|(uid, _)| u32::try_from(*uid).ok())
            .filter(|uid| there.contains(uid))
            .collect();
        uids.sort_unstable();
        if uids.len() != ids.len() {
            return Err(CHANGED);
        }
        names = rows.into_iter().take(20).map(|(_, name)| name).collect();
    }
    if uids.is_empty() {
        return Err(CHANGED);
    }
    let portions = uids
        .chunks(PORTION)
        .map(|uids| {
            let confirmation = sign(&message(session, body.account, &folder, validity, uids))?;
            Ok(json!({"uids":uids,"confirmation":confirmation}))
        })
        .collect::<Result<Vec<_>, ApiError>>()?;
    Ok(
        json!({"total":uids.len(),"names":names,"folder":folder,"validity":validity,"portions":portions}),
    )
}

/// One portion. An error means that nothing was changed; after the first mark the answer says what became of it.
async fn delete(
    db: &Database,
    headers: &HeaderMap,
    account: Uuid,
    row: &Value,
    folder: &str,
    validity: u32,
    uids: &[u32],
) -> Result<Value, ApiError> {
    // The turn is held until Lumen's own rows are gone too, so that the mail check writes none of them back.
    // one sign-in per portion of 200; keep the session if a provider ever limits sign-ins.
    let (turn, mut mailbox, current) = open(db, headers, account, row).await?;
    if current != folder {
        return Err(CHANGED);
    }
    // Still hers, and still connected as it was signed in to. What is about to go is noted first: if the answer or
    // the forgetting fails, the clock makes it up (`due`).
    let (mut tx, now, _) = begin(db, headers, account).await?;
    if now["config_cipher"] != row["config_cipher"] {
        return Err(CHANGED);
    }
    let shown: Vec<i64> = uids.iter().map(|uid| i64::from(*uid)).collect();
    let noted: Uuid = sqlx::query_scalar(
        "INSERT INTO mail_purge_due(user_id,account_id,folder,validity,uids) VALUES(lumen_uid(),$1,$2,$3,$4) RETURNING id",
    )
    .bind(account)
    .bind(folder)
    .bind(i64::from(validity))
    .bind(&shown)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    let mut marking = Marking::default();
    let outcome = mail_transport::expunge(&mut mailbox, folder, validity, uids, &mut marking).await;
    let (left, unmarked) = match outcome {
        Ok(left) if left.is_empty() => (left, true),
        Err(error) if marking.present.is_empty() => {
            note(db, headers, noted, &[], false).await?;
            return Err(error);
        }
        // Something is left, marked by us: look again and take our marks off. Never expunged a second time.
        Ok(left) => mail_transport::settle(&mut mailbox, folder, validity, &marking)
            .await
            .unwrap_or((left, false)),
        Err(_) => {
            drop(mailbox);
            let settled =
                match mail_folders::sign_in(db, Principal::Inbox(headers), account, &turn).await {
                    Ok(mut again) => {
                        mail_transport::settle(&mut again, folder, validity, &marking).await
                    }
                    Err(error) => Err(error),
                };
            match settled {
                Ok(settled) => settled,
                Err(_) => {
                    // Which are gone, the next listing of the folder says.
                    let marked: Vec<i64> =
                        marking.present.iter().map(|uid| i64::from(*uid)).collect();
                    let _ = note(db, headers, noted, &marked, false).await;
                    return Ok(json!({"unknown":true,"deleted":0,"left":marking.present.len()}));
                }
            }
        }
    };
    // Only what this deleted. A shown mail that was gone before, moved back on the phone for one, is the mail
    // check's to follow.
    let gone = marking
        .present
        .iter()
        .filter(|uid| !left.contains(uid))
        .map(|uid| i64::from(*uid))
        .collect::<Vec<_>>();
    // None of them gone, by us or at all: nothing to forget.
    let _ = note(db, headers, noted, &gone, true).await;
    // The mails are gone by now: a database that is short for a moment is asked again, and a failure is not
    // reported as "nothing happened". The clock finishes what stays noted.
    let forgotten = if gone.is_empty() {
        Ok(vec![])
    } else {
        crate::acts::again(|| async {
            let tx = db
                .begin(headers, &Method::POST, Scope::Area("inbox"))
                .await?;
            forget(tx, noted, account, folder, validity, &gone).await
        })
        .await
    };
    // The receipts apart, so that their failure leaves nothing else of the mails behind.
    if forgotten.is_ok() && !gone.is_empty() {
        let emptied = async {
            let tx = db
                .begin(headers, &Method::POST, Scope::Area("inbox"))
                .await?;
            receipts_of(tx, noted).await
        };
        if let Err(error) = emptied.await {
            eprintln!(
                "{}",
                json!({"event":"purge.mail_receipts_failed","status":error.0.as_u16(),"detail":error.1})
            );
        }
    }
    drop(turn);
    if marking.present.is_empty() {
        // None of them was there any more.
        return Err(CHANGED);
    }
    Ok(json!({
        "deleted":marking.present.len()-left.len(),"left":left.len(),"marked":!unmarked,
        "kept":forgotten.is_err(),"forgotten":forgotten.unwrap_or_default(),
    }))
}

/// The note of what is being deleted, narrowed to `uids`; none left, it goes. `gone`: proven not to be there.
async fn note(
    db: &Database,
    headers: &HeaderMap,
    noted: Uuid,
    uids: &[i64],
    gone: bool,
) -> Result<(), ApiError> {
    let mut tx = db
        .begin(headers, &Method::POST, Scope::Area("inbox"))
        .await?;
    if uids.is_empty() {
        sqlx::query("DELETE FROM mail_purge_due WHERE id=$1")
            .bind(noted)
            .execute(tx.connection())
            .await?;
    } else {
        sqlx::query("UPDATE mail_purge_due SET uids=$2,gone=$3 WHERE id=$1")
            .bind(noted)
            .bind(uids)
            .bind(gone)
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(())
}

async fn receipts_of(mut tx: RequestTransaction, noted: Uuid) -> Result<(), ApiError> {
    let messages: Option<Vec<Uuid>> =
        sqlx::query_scalar("DELETE FROM mail_purge_due WHERE id=$1 RETURNING messages")
            .bind(noted)
            .fetch_optional(tx.connection())
            .await?
            .flatten();
    super::receipts::blank(&mut tx, &messages.unwrap_or_default()).await?;
    tx.commit().await?;
    Ok(())
}

/// The clock's part: what a deletion could not finish. Mails proven gone at once; those whose fate was unknown (a lost
/// connection, a stopped server) once every folder has been listed again, or after a day with the bin and what could
/// be listed: a folder that never can (too large, refused) must not keep words of deleted mails for ever. Of those only what is neither in the bin nor,
/// brought back, anywhere else counts as deleted; where the bin was numbered anew, nothing does.
pub(crate) async fn due(db: &Database) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    type Due = (Uuid, Uuid, Uuid, String, i64, Vec<i64>, bool);
    // A deletion still under way has two minutes.
    let open: Vec<Due> = sqlx::query_as(
        "SELECT d.id,d.user_id,d.account_id,d.folder,d.validity,
           CASE WHEN d.messages IS NOT NULL OR d.gone THEN d.uids ELSE ARRAY(SELECT u FROM unnest(d.uids) u
             WHERE f.uids IS NOT NULL AND f.validity=d.validity AND NOT f.uids ? u::text AND NOT EXISTS(
               SELECT 1 FROM inbox_message_states t
               JOIN inbox_message_states o ON o.account_id=t.account_id AND o.folder<>t.folder AND o.metadata->>'message_id'=t.metadata->>'message_id'
               JOIN inbox_sync_folders g ON g.account_id=o.account_id AND g.folder=o.folder AND g.validity=o.validity AND g.uids ? o.uid::text
               WHERE t.account_id=d.account_id AND t.folder=d.folder AND t.validity=d.validity AND t.uid=u AND t.metadata->>'message_id'<>'')) END,
           d.messages IS NOT NULL
         FROM mail_purge_due d JOIN users a ON a.id=d.user_id AND a.active
         LEFT JOIN inbox_sync_folders f ON f.account_id=d.account_id AND f.folder=d.folder AND f.checked_at>d.created
         WHERE d.created<now()-interval '2 minutes' AND (d.messages IS NOT NULL OR d.gone OR f.uids IS NOT NULL
           AND (d.created<now()-interval '1 day' OR NOT EXISTS(SELECT 1 FROM inbox_sync_state s CROSS JOIN LATERAL jsonb_array_elements(s.folders) v
             LEFT JOIN inbox_sync_folders h ON h.account_id=s.account_id AND h.folder=v->>'id'
             WHERE s.account_id=d.account_id AND (h.checked_at IS NULL OR h.checked_at<=d.created))))
         ORDER BY d.tries,d.created LIMIT 20",
    )
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    for (noted, user, account, folder, validity, uids, forgotten) in open {
        let done = async {
            if !forgotten {
                let validity = u32::try_from(validity).map_err(|_| invalid())?;
                let tx = db.mcp_actor(user).await?;
                forget(tx, noted, account, &folder, validity, &uids).await?;
            }
            receipts_of(db.mcp_actor(user).await?, noted).await
        };
        if let Err(error) = done.await {
            let mut tx = db.worker_transaction().await?;
            sqlx::query("UPDATE mail_purge_due SET tries=tries+1 WHERE id=$1")
                .bind(noted)
                .execute(&mut *tx)
                .await?;
            tx.commit().await?;
            eprintln!(
                "{}",
                json!({"event":"purge.mail_due_failed","status":error.0.as_u16(),"detail":error.1})
            );
        }
    }
    Ok(())
}

/// What Lumen kept of mails that are gone. A row that a task, an analysis or a handed-over note points at stays as a
/// bare reference, dated 1970: no reader takes it for a mail any more (`inbox_sync::valid_reference`). What was made
/// from the mail stays.
async fn forget(
    mut tx: RequestTransaction,
    noted: Uuid,
    account: Uuid,
    folder: &str,
    validity: u32,
    uids: &[i64],
) -> Result<Vec<Uuid>, ApiError> {
    // Before the rows: a mail check that read the bin earlier is turned away (`inbox_sync_job`).
    sqlx::query("UPDATE inbox_sync_state SET revision=revision+1 WHERE account_id=$1")
        .bind(account)
        .execute(tx.connection())
        .await?;
    let listed = uids.iter().map(i64::to_string).collect::<Vec<_>>();
    sqlx::query(
        "UPDATE inbox_sync_folders SET uids=uids-$3::text[] WHERE account_id=$1 AND folder=$2",
    )
    .bind(account)
    .bind(folder)
    .bind(&listed)
    .execute(tx.connection())
    .await?;
    let mut ids: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM inbox_message_states WHERE account_id=$1 AND folder=$2 AND validity=$3 AND uid=ANY($4)
         ORDER BY id FOR UPDATE",
    )
    .bind(account)
    .bind(folder)
    .bind(i64::from(validity))
    .bind(uids)
    .fetch_all(tx.connection())
    .await?;
    // The same mail as it was listed elsewhere before another program moved it here: only where the folder's own
    // list says that it is not there any more. A copy that still is stays.
    let stale: Vec<Uuid> = sqlx::query_scalar(
        "SELECT m.id FROM inbox_message_states m JOIN inbox_sync_folders f ON f.account_id=m.account_id AND f.folder=m.folder
         WHERE m.account_id=$1 AND m.folder<>$2 AND m.metadata->>'message_id' IN (SELECT t.metadata->>'message_id'
             FROM inbox_message_states t WHERE t.id=ANY($3) AND t.metadata->>'message_id'<>'')
           AND f.checked_at IS NOT NULL AND m.updated<=f.checked_at AND f.uids IS NOT NULL
           AND (f.validity IS DISTINCT FROM m.validity OR NOT f.uids ? m.uid::text)
         ORDER BY m.id FOR UPDATE OF m",
    )
    .bind(account)
    .bind(folder)
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    ids.extend(stale);
    // Its notices and short analyses are about the mail and carry its words.
    let names = ids.iter().map(Uuid::to_string).collect::<Vec<_>>();
    sqlx::query(
        "UPDATE notifications SET body='',resolved=true,attention=false,push_pending=false,updated=clock_timestamp()
         WHERE user_id=lumen_uid() AND origin->>'kind'='inbox_message' AND origin->>'id'=ANY($1)",
    )
    .bind(&names)
    .execute(tx.connection())
    .await?;
    sqlx::query(
        "UPDATE tasks SET title='—',prompt='—',result='',error='',
           state=CASE WHEN state IN ('completed','failed','cancelled') THEN state ELSE 'cancelled' END,
           revision=revision+1,updated=now()
         WHERE id IN (SELECT task_id FROM inbox_mail_analyses WHERE message_id=ANY($1))",
    )
    .bind(&ids)
    .execute(tx.connection())
    .await?;
    // The receipts of her own moves carry the headers.
    sqlx::query(
        "UPDATE inbox_mail_operations o SET results=(SELECT jsonb_agg(CASE WHEN v->>'reference_id'=ANY($1)
           THEN jsonb_build_object('reference_id',v->'reference_id') ELSE v END) FROM jsonb_array_elements(o.results) v)
         WHERE EXISTS(SELECT 1 FROM jsonb_array_elements(o.results) v WHERE v->>'reference_id'=ANY($1))",
    )
    .bind(&names)
    .execute(tx.connection())
    .await?;
    sqlx::query(
        "DELETE FROM inbox_message_states m WHERE id=ANY($1)
           AND NOT EXISTS(SELECT 1 FROM inbox_tasks t WHERE t.source_id=m.id)
           AND NOT EXISTS(SELECT 1 FROM inbox_mail_analyses a WHERE a.message_id=m.id)
           AND NOT EXISTS(SELECT 1 FROM inbox_handoff_receipts h WHERE h.message_id=m.id)",
    )
    .bind(&ids)
    .execute(tx.connection())
    .await?;
    sqlx::query(
        "UPDATE inbox_message_states SET metadata=$2,favorite=false,snoozed_until=NULL,followup_at=NULL,
           wait_for_reply=false,revision=revision+1,updated=to_timestamp(0) WHERE id=ANY($1)",
    )
    .bind(&ids)
    .bind(SqlJson(json!({})))
    .execute(tx.connection())
    .await?;
    // What runs and steps kept of them is the next step's.
    sqlx::query("UPDATE mail_purge_due SET messages=$2,gone=true WHERE id=$1")
        .bind(noted)
        .bind(&ids)
        .execute(tx.connection())
        .await?;
    crate::events::account(&mut tx, "inbox.changed", json!({"id":account})).await?;
    tx.commit().await?;
    Ok(ids)
}
