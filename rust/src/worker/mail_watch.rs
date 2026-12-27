//! New mail in seconds. The worker that keeps the clock holds one IMAP `IDLE` connection for each mailbox the sync
//! reads over IMAP. A watch only marks the inbox due (`inbox_sync_job::due`): reading, filing and telling stay with
//! the sync. The interval stays as it is, for what a watch misses and for servers without `IDLE`.
use super::{clock, log};
use crate::{access::Database, account_sign_in, api::ApiError};
use async_imap::{
    extensions::idle::IdleResponse,
    imap_proto::{MailboxDatum, Response, Status},
    types::UnsolicitedResponse,
};
use std::{collections::HashMap, future::Future, time::Duration};
use tokio::{
    task::JoinHandle,
    time::{Instant, sleep, sleep_until, timeout, timeout_at},
};
use uuid::Uuid;

/// The pause before signing in again grows from `FIRST` to `LONGEST`, so that no provider shuts us out.
const FIRST: Duration = Duration::from_secs(1);
const LONGEST: Duration = Duration::from_secs(300);
/// A connection that held this long was a good one: the next pause is short again.
const HELD: Duration = Duration::from_secs(60);
/// `IDLE` is ended and begun again: the standard asks for it within 29 minutes, routers often cut sooner.
const RENEW: Duration = Duration::from_secs(540);
/// What one command of a watch may take.
const ANSWER: Duration = Duration::from_secs(30);
/// New watches begin this far apart, and all within a minute, as after a restart of the worker.
const APART: Duration = Duration::from_millis(500);

fn lost() -> ApiError {
    ApiError(
        axum::http::StatusCode::BAD_GATEWAY,
        "Das Postfach konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit.",
    )
}

/// The running watches by account, with how each account is signed in to. Dropping it ends them all.
#[derive(Default)]
pub(crate) struct Watches(HashMap<Uuid, (String, JoinHandle<()>)>);

impl Drop for Watches {
    fn drop(&mut self) {
        self.stop();
    }
}

impl Watches {
    pub(crate) fn stop(&mut self) {
        for (_, (_, watch)) in self.0.drain() {
            watch.abort();
        }
    }

    /// One watch for each mailbox that wants one and none besides. A mailbox that is signed in to differently gets
    /// a new one. One that ended (the server has no `IDLE`) stays listed, so that the server is not asked again.
    pub(crate) async fn keep(&mut self, db: &Database) -> Result<(), ApiError> {
        let wanted = db.watched_mailboxes().await?;
        let as_it_is: HashMap<Uuid, &str> = wanted.iter().map(|w| (w.0, w.2.as_str())).collect();
        self.0.retain(|account, (seen, watch)| {
            let kept = as_it_is.get(account) == Some(&seen.as_str());
            if !kept {
                watch.abort();
            }
            kept
        });
        let new: Vec<_> = wanted
            .into_iter()
            .filter(|w| !self.0.contains_key(&w.0))
            .collect();
        let apart = APART
            .min(Duration::from_secs(60) / u32::try_from(new.len().max(1)).unwrap_or(u32::MAX));
        for (place, (account, actor, seen)) in (0u32..).zip(new) {
            let watch = tokio::spawn(watch(db.clone(), account, actor, apart * place));
            self.0.insert(account, (seen, watch));
        }
        Ok(())
    }
}

async fn watch(db: Database, account: Uuid, actor: Uuid, delay: Duration) {
    sleep(delay).await;
    let mut pause = FIRST;
    loop {
        let mut since = None;
        let Err(error) = listen(&db, account, actor, &mut since).await else {
            return;
        };
        log("mail.watch_failed", &error.0.as_u16().to_string());
        if account_sign_in::is_ended(&error) {
            // The server turned the password down: not again soon. The sync looks, judges and tells.
            if let Err(error) = mark(&db, account, actor, false).await {
                log("mail.watch_failed", &error.0.as_u16().to_string());
            }
            pause = LONGEST;
        } else if since.is_some_and(|at: Instant| at.elapsed() > HELD) {
            pause = FIRST;
        }
        // Up to a quarter more, so that the mailboxes of one provider do not all come back at once.
        sleep(pause + pause.mul_f32(f32::from(Uuid::new_v4().as_bytes()[0]) / 1024.0)).await;
        pause = (pause * 2).min(LONGEST);
    }
}

/// The inbox is due, and the sync is queued for it at once. `anyway`: also where a failed read waits out its pause.
async fn mark(db: &Database, account: Uuid, actor: Uuid, anyway: bool) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    if !crate::inbox_sync_job::due(&mut tx, account, anyway).await? {
        return Ok(());
    }
    tx.commit().await?;
    clock::mail_due(db).await
}

async fn answered<T, E>(command: impl Future<Output = Result<T, E>>) -> Result<T, ApiError> {
    timeout(ANSWER, command)
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(lost)
}

/// One connection until it breaks (`Err`). `Ok`: this server cannot tell (no `IDLE`).
async fn listen(
    db: &Database,
    account: Uuid,
    actor: Uuid,
    since: &mut Option<Instant>,
) -> Result<(), ApiError> {
    let mut session = crate::mail_folders::watching(db, actor, account).await?;
    if !answered(session.capabilities()).await?.has_str("IDLE") {
        // How it takes the goodbye does not matter: it is not asked again either way.
        let _ = timeout(ANSWER, session.logout()).await;
        return Ok(());
    }
    answered(session.examine("INBOX")).await?;
    // What the server says beside an answer, between two `IDLE`, lands here.
    let aside = session.unsolicited_responses.clone();
    let (mut news, mut marked) = (false, None);
    loop {
        crate::mail_transport::refill(&mut session);
        let mut idle = session.idle();
        answered(idle.init()).await?;
        // What came while nobody listened is looked for once.
        news |= since.is_none();
        since.get_or_insert_with(Instant::now);
        while let Ok(said) = aside.try_recv() {
            news |= matches!(said, UnsolicitedResponse::Exists(_));
        }
        let renew = Instant::now() + RENEW;
        loop {
            if std::mem::take(&mut news) {
                // At most once a second, however much the server says.
                if let Some(at) = marked {
                    sleep_until(at + Duration::from_secs(1)).await;
                }
                // The first of a connection: the server has just answered, whatever a read before it met.
                mark(db, account, actor, marked.is_none()).await?;
                marked = Some(Instant::now());
            }
            // Dropping `_stop` would end the wait at once.
            let (told, _stop) = idle.wait_with_timeout(RENEW);
            let Ok(told) = timeout_at(renew, told).await else {
                break;
            };
            match told.map_err(|_| lost())? {
                IdleResponse::NewData(data) => match data.parsed() {
                    Response::MailboxData(MailboxDatum::Exists(_)) => news = true,
                    Response::Data {
                        status: Status::Bye,
                        ..
                    } => return Err(lost()),
                    _ => {}
                },
                IdleResponse::Timeout => break,
                // The end of the stream comes out like this: the connection is gone.
                IdleResponse::ManualInterrupt => return Err(lost()),
            }
        }
        session = answered(idle.done()).await?;
    }
}
