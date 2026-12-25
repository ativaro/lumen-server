//! The sign-in of a connected account: ended for good (a provider's `invalid_grant`, or a mail or calendar server that
//! turns the password down), or only failing for now. One place for mail, calendar, contacts and all that uses them.
//! An ended sign-in is told to the person once and nothing tries it again until she signs in anew. A failing one is
//! tried again after a pause that grows with the outage, at most an hour.
use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
    mail_oauth::Store,
    notification_delivery::{self, Notice},
};
use axum::http::StatusCode;
use jiff::Timestamp;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// What anything answers that needs an ended sign-in. Not 409: the mail sync reads that as a renumbered folder.
pub(crate) const ENDED: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Die Anmeldung wurde beendet. Unter Inbox → Konten neu anmelden.",
);

/// Google is reached over the person's own service connections only. What still hangs on Lumen's former Google sign-in
/// rests: nothing asks Google, and nothing stored is changed (the version before finds it as it was), so this is read
/// from the row alone. Not `ENDED`'s text: no mark is written for it.
pub(crate) const MOVED: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Google wird jetzt anders verbunden. Unter Inbox → Konten neu verbinden.",
);

/// A mail or calendar account of that former sign-in.
pub(crate) fn moved(account: &Value) -> bool {
    account["auth_provider"] == "google"
        || account["provider"] == "google" && account["service_id"].is_null()
}

pub(crate) fn is_ended(error: &ApiError) -> bool {
    error.1 == ENDED.1
}

/// Refuses where the sign-in has ended.
pub(crate) async fn check(
    tx: &mut RequestTransaction,
    store: Store,
    account: Uuid,
) -> Result<(), ApiError> {
    let ended: bool = sqlx::query_scalar("SELECT lumen_sign_in_ended($1,$2)")
        .bind(account)
        .bind(store.name())
        .fetch_one(tx.connection())
        .await?;
    if ended { Err(ENDED) } else { Ok(()) }
}

/// Notes a try that did not get through: the pause before the next one grows from here.
pub(crate) async fn failing(
    tx: &mut RequestTransaction,
    store: Store,
    account: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO account_sign_ins(account_id,store,user_id,failing_since) VALUES($1,$2,lumen_uid(),now()) ON CONFLICT(account_id,store) DO UPDATE SET failing_since=coalesce(account_sign_ins.failing_since,now())")
        .bind(account)
        .bind(store.name())
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The provider turned the sign-in down for good. `tried` is the stored credential that was refused: one that was
/// replaced meanwhile is not marked. A mark that cannot be written now is written at the next try.
pub(crate) async fn ended(db: &Database, actor: Uuid, store: Store, account: Uuid, tried: &str) {
    if let Err(error) = mark(db, actor, store, account, tried).await {
        crate::worker::log("sign_in.mark_failed", &error.0.as_u16().to_string());
    }
}

async fn mark(
    db: &Database,
    actor: Uuid,
    store: Store,
    account: Uuid,
    tried: &str,
) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    let query = match store {
        Store::Mail => {
            "SELECT auth_provider,title FROM mail_accounts a WHERE id=$1 AND NOT revoked AND (config_cipher=$2 OR EXISTS(SELECT 1 FROM inbox_oauth_tokens t WHERE t.account_id=a.id AND t.config_cipher=$2))"
        }
        Store::Calendar => {
            "SELECT coalesce(provider,''),title FROM calendar_accounts a WHERE id=$1 AND NOT revoked AND (config_cipher=$2 OR EXISTS(SELECT 1 FROM calendar_oauth_tokens t WHERE t.account_id=a.id AND t.config_cipher=$2))"
        }
        // Contacts have no account of their own: the mark stands on the connection chosen for them.
        Store::Contacts => {
            "SELECT 'google',s.title FROM service_access s JOIN inbox_preferences p ON p.contact_service_id=s.id AND p.owner_id=s.user_id WHERE s.id=$1 AND s.user_id=lumen_uid() AND NOT s.revoked AND s.config_cipher=$2"
        }
    };
    let Some((provider, name)): Option<(String, String)> = sqlx::query_as(query)
        .bind(account)
        .bind(tried)
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(());
    };
    // No row where it is marked already: she was told then.
    let Some(since): Option<i64> = sqlx::query_scalar("INSERT INTO account_sign_ins(account_id,store,user_id,ended) VALUES($1,$2,lumen_uid(),now()) ON CONFLICT(account_id,store) DO UPDATE SET ended=now() WHERE account_sign_ins.ended IS NULL RETURNING extract(epoch FROM ended)::bigint")
        .bind(account)
        .bind(store.name())
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(());
    };
    let title = match (store, provider.as_str()) {
        (Store::Mail, "microsoft") => "Dein Microsoft-Postfach braucht eine neue Anmeldung",
        (Store::Mail, _) => "Dein Postfach braucht eine neue Anmeldung",
        (Store::Calendar, "google") => "Dein Google-Kalender braucht eine neue Anmeldung",
        (Store::Calendar, "microsoft") => "Dein Microsoft-Kalender braucht eine neue Anmeldung",
        (Store::Calendar, _) => "Dein Kalender braucht eine neue Anmeldung",
        (Store::Contacts, _) => "Deine Google-Kontakte brauchen eine neue Anmeldung",
    };
    let body = match store {
        Store::Contacts => format!(
            "„{name}“ liefert erst nach einer neuen Anmeldung wieder Vorschläge. Alles Bisherige bleibt erhalten."
        ),
        Store::Mail | Store::Calendar => format!(
            "„{name}“ wird erst nach einer neuen Anmeldung wieder abgeglichen. Alles Bisherige bleibt erhalten."
        ),
    };
    tell(
        &mut tx,
        title,
        &body,
        &key(store, account, since),
        store.name(),
        account,
    )
    .await?;
    Ok(tx.commit().await?)
}

/// The notice about an account, after the quiet hours.
async fn tell(
    tx: &mut RequestTransaction,
    title: &str,
    body: &str,
    key: &str,
    store: &str,
    account: Uuid,
) -> Result<(), ApiError> {
    let now = Timestamp::now();
    let delivery = notification_delivery::settings(tx).await?;
    let visible = notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    notification_delivery::publish(
        tx,
        Notice {
            task_id: None,
            title,
            body,
            kind: "problem",
            key,
            origin: json!({"kind":"inbox_account","id":account,"item_ref":store}),
            attention: false,
            proactive: false,
            visible,
        },
        &delivery,
    )
    .await?;
    crate::events::account(tx, "inbox.changed", json!({"id":account})).await
}

/// The one key of the notice about the former Google sign-in: she hears of it once.
pub(crate) const MOVED_NOTICE: &str = "account-sign-in:google-moved";

/// The clock's part: each person with a resting account hears once what rests and how to connect anew, and what she
/// had released on such a mailbox is a draft again.
pub(crate) async fn tell_moved(db: &Database) -> Result<(), ApiError> {
    for actor in db.moved_people(MOVED_NOTICE).await? {
        // One person's trouble holds up nobody else's clock.
        if let Err(error) = hand_back(db, actor).await {
            crate::worker::log("sign_in.moved_failed", &error.0.as_u16().to_string());
        }
    }
    Ok(())
}

async fn hand_back(db: &Database, actor: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    let back: Vec<String> = sqlx::query_scalar("UPDATE mail_drafts d SET state='pending',detail=$1,approved_revision=NULL,scheduled_at=NULL,revision=d.revision+1,expires=greatest(d.expires,now()+interval '24 hours') FROM mail_accounts a WHERE a.id=d.account_id AND a.auth_provider='google' AND d.state IN ('queued','scheduled') RETURNING d.subject")
        .bind(MOVED.1)
        .fetch_all(tx.connection())
        .await?;
    let accounts: Vec<(Uuid, String, String)> = sqlx::query_as("SELECT id,title,'mail' FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked AND auth_provider='google' UNION ALL SELECT id,title,'calendar' FROM calendar_accounts WHERE user_id=lumen_uid() AND NOT revoked AND provider='google' AND service_id IS NULL ORDER BY 3 DESC,2")
        .fetch_all(tx.connection())
        .await?;
    let Some((first, _, store)) = accounts.first() else {
        return Ok(());
    };
    let names = listed(accounts.iter().map(|(_, title, _)| title.as_str()));
    let mut body = format!(
        "Betroffen: {names}. Lumen holt dort nichts mehr ab. Alles Gespeicherte bleibt erhalten. So verbindest du neu: Inbox → Konten → „Neu verbinden“, mit demselben Google-Konto. Google-Kontakte wählst du danach unter Inbox → Einstellungen. Regeln und Routinen für das alte Postfach stellst du auf das neue um."
    );
    if !back.is_empty() {
        let subjects = listed(back.iter().map(String::as_str));
        body = format!("{body} Nicht gesendet und wieder ein Entwurf: {subjects}.");
    }
    let title = "Google wird jetzt anders verbunden";
    tell(&mut tx, title, &body, MOVED_NOTICE, store, *first).await?;
    Ok(tx.commit().await?)
}

/// A few names for a notice, whose body has a limit.
fn listed<'a>(names: impl Iterator<Item = &'a str>) -> String {
    let mut all: Vec<String> = names
        .take(7)
        .map(|name| format!("„{}“", name.chars().take(80).collect::<String>()))
        .collect();
    if all.len() > 6 {
        all[6] = "…".into();
    }
    all.join(", ")
}

/// One notice for each outage.
fn key(store: Store, account: Uuid, since: i64) -> String {
    format!("account-sign-in:{}:{account}:{since}", store.name())
}

/// The account was reached again, or newly signed in, or is gone: the mark goes. After an end its notice is done and
/// the account is read at once.
pub(crate) async fn clear(
    tx: &mut RequestTransaction,
    store: Store,
    account: Uuid,
) -> Result<(), ApiError> {
    let row: Option<Option<i64>> = sqlx::query_scalar("DELETE FROM account_sign_ins WHERE account_id=$1 AND store=$2 RETURNING extract(epoch FROM ended)::bigint")
        .bind(account)
        .bind(store.name())
        .fetch_optional(tx.connection())
        .await?;
    let Some(Some(since)) = row else {
        return Ok(());
    };
    let done = sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved")
        .bind(key(store, account, since))
        .execute(tx.connection())
        .await?
        .rows_affected();
    if done > 0 {
        crate::events::account(tx, "notification.changed", json!({})).await?;
    }
    let wake = match store {
        Store::Mail => {
            "UPDATE inbox_sync_state SET next_due=now(),last_error='',revision=revision+1 WHERE account_id=$1"
        }
        Store::Calendar => {
            "UPDATE calendar_accounts SET checked_at=NULL,connection_error='' WHERE id=$1 AND NOT revoked"
        }
        // Contacts are asked while the person writes.
        Store::Contacts => return Ok(()),
    };
    sqlx::query(wake)
        .bind(account)
        .execute(tx.connection())
        .await?;
    crate::events::account(tx, "inbox.changed", json!({"id":account})).await
}

/// The same account signed in anew: what she had approved for it until now stays approved. `account` is its row after
/// that change, which raised the revision by one. What did not match the account before stays behind, and so does a
/// mail whose time passed while the sign-in was ended: it never goes out late. Call before `clear`.
pub(crate) async fn keep_approved(
    tx: &mut RequestTransaction,
    store: Store,
    account: &Value,
) -> Result<(), ApiError> {
    let sql = match store {
        Store::Mail => {
            "UPDATE mail_drafts SET account_revision=($1->>'revision')::int WHERE account_id=($1->>'id')::uuid AND state IN ('queued','scheduled') AND account_revision=($1->>'revision')::int-1 AND (scheduled_at>now() OR NOT lumen_sign_in_ended(account_id,'mail'))"
        }
        Store::Calendar => {
            "UPDATE calendar_proposals SET payload=jsonb_set(payload,'{account_revision}',$1->'revision') WHERE account_id=($1->>'id')::uuid AND state='pending' AND (payload->>'account_revision')::int=($1->>'revision')::int-1"
        }
        // Nothing is approved for contacts.
        Store::Contacts => return Ok(()),
    };
    sqlx::query(sql)
        .bind(SqlJson(account))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// What a reader of stored mail has to say where the sign-in ended.
fn note(synced: Option<&str>) -> String {
    synced.map_or_else(
        || "Die Anmeldung wurde beendet; der Stand ist alt. Unter Inbox → Konten neu anmelden.".into(),
        |at| format!("Die Anmeldung wurde beendet; der Stand ist alt, zuletzt abgeglichen am {at} UTC. Unter Inbox → Konten neu anmelden."),
    )
}

/// The mailboxes whose stored mail is old because their sign-in ended or rests, `account` alone or all of hers. Empty
/// where every one is in order.
pub(crate) async fn stale(
    tx: &mut RequestTransaction,
    account: Option<Uuid>,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<(Uuid, String, bool, Option<String>)> = sqlx::query_as("SELECT a.id,a.address,a.auth_provider='google',(SELECT to_char(max(f.checked_at) AT TIME ZONE 'UTC','DD.MM.YYYY HH24:MI') FROM inbox_sync_folders f WHERE f.account_id=a.id) FROM mail_accounts a WHERE a.user_id=lumen_uid() AND NOT a.revoked AND ($1::uuid IS NULL OR a.id=$1) AND (a.auth_provider='google' OR lumen_sign_in_ended(a.id,'mail')) ORDER BY a.created")
        .bind(account)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows
        .into_iter()
        .map(|(id, address, moved, synced)| {
            let note = if moved {
                MOVED.1.to_owned()
            } else {
                note(synced.as_deref())
            };
            json!({"account_id":id,"address":address,"note":note})
        })
        .collect())
}
