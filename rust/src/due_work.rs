//! Due account work in the background, mail and calendars alike: several accounts at once, each at most once, one
//! portion at a time, until nothing is due.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    drive_edit::id,
};
use serde_json::Value;
use std::{
    collections::HashMap,
    sync::atomic::{AtomicBool, Ordering},
    time::Duration,
};
use tokio::{task::JoinSet, time::Instant};
use uuid::Uuid;

/// Accounts read at once. One whose server has not answered after `SLOW` no longer counts, up to `MOST` in all: a
/// server that says nothing takes nobody's place.
// Fewer than the worker's database pool holds (8): storing what was read leaves connections for its other jobs.
const PLACES: usize = 5;
const MOST: usize = 64;
const SLOW: Duration = Duration::from_secs(3);
/// Between two portions of one account, so that what somebody asks for in the app (tried every 200 ms) gets in.
const GAP: Duration = Duration::from_millis(250);
/// The longest rest of an account whose portions change nothing.
const REST: Duration = Duration::from_secs(60);

#[derive(Clone, Copy)]
pub(crate) enum Work {
    Mail,
    Calendar,
}

/// One portion that is due.
struct Due {
    account: Uuid,
    actor: Uuid,
    work: Value,
}

impl Work {
    /// The name of the account's place, the same a read for the app takes.
    fn source(self) -> &'static str {
        match self {
            Self::Mail => "mail",
            Self::Calendar => "calendar",
        }
    }

    async fn next(
        self,
        db: &Database,
        selected: Option<Uuid>,
        skip: &[Uuid],
    ) -> Result<Option<Due>, ApiError> {
        let work = match self {
            Self::Mail => db.inbox_sync_candidate(selected, skip).await?,
            Self::Calendar => db.calendar_sync_candidate(selected, skip).await?,
        };
        work.map(|work| {
            Ok(Due {
                account: id(&work, "account")?.ok_or_else(invalid)?,
                actor: id(&work, "actor")?.ok_or_else(invalid)?,
                work,
            })
        })
        .transpose()
    }

    /// `false`: nothing changed.
    async fn portion(self, db: &Database, due: &Due) -> Result<bool, ApiError> {
        match self {
            Self::Mail => crate::inbox_sync_job::portion(db, due.account, due.actor).await,
            Self::Calendar => crate::calendar_sync::portion(db, due.actor, &due.work).await,
        }
    }
}

/// One portion, of the given account even before it is due (`worker --once`).
pub(crate) async fn one(
    db: &Database,
    work: Work,
    selected: Option<Uuid>,
) -> Result<bool, ApiError> {
    let Some(due) = work.next(db, selected, &[]).await? else {
        return Ok(false);
    };
    let mut places = db.source_places().await?;
    if !places.take(work.source(), due.account).await? {
        return Ok(false);
    }
    let done = work.portion(db, &due).await;
    places.free(work.source(), due.account).await?;
    done
}

/// The job: everything that is due, and what becomes due while it runs, until the worker stops.
pub(crate) async fn all(db: &Database, work: Work, stop: &AtomicBool) -> Result<(), ApiError> {
    let mut places = db.source_places().await?;
    let mut running = JoinSet::new();
    // Since when each account is being read, until when it rests, and how long it rested after changing nothing.
    let mut reading = HashMap::<Uuid, Instant>::new();
    let mut resting = HashMap::<Uuid, Instant>::new();
    let mut unchanged = HashMap::<Uuid, Duration>::new();
    while !stop.load(Ordering::Relaxed) {
        resting.retain(|_, until| *until > Instant::now());
        while reading.len() < MOST
            && reading
                .values()
                .filter(|since| since.elapsed() < SLOW)
                .count()
                < PLACES
        {
            let skip = reading
                .keys()
                .chain(resting.keys())
                .copied()
                .collect::<Vec<_>>();
            let Some(due) = work.next(db, None, &skip).await? else {
                break;
            };
            if !places.take(work.source(), due.account).await? {
                resting.insert(due.account, Instant::now() + GAP);
                continue;
            }
            reading.insert(due.account, Instant::now());
            let db = db.clone();
            running.spawn(async move {
                let done = work.portion(&db, &due).await;
                (due.account, done)
            });
        }
        if running.is_empty() {
            // What rests for a moment may be due again right after; what rests longer waits for the next job.
            if !resting.values().any(|until| *until <= Instant::now() + GAP) {
                break;
            }
            tokio::time::sleep(GAP).await;
            continue;
        }
        tokio::select! {
            Some(ended) = running.join_next() => {
                let (account, done) = ended.map_err(|_| invalid())?;
                reading.remove(&account);
                places.free(work.source(), account).await?;
                let rest = if matches!(done, Ok(true)) {
                    unchanged.remove(&account);
                    GAP
                } else {
                    if let Err(error) = done {
                        crate::worker::log("sync.portion_failed", &error.0.as_u16().to_string());
                    }
                    let rest = unchanged.get(&account).map_or(GAP, |last| (*last * 2).min(REST));
                    unchanged.insert(account, rest);
                    rest
                };
                resting.insert(account, Instant::now() + rest);
            }
            // Accounts become due while others are still read.
            _ = tokio::time::sleep(GAP) => {}
        }
    }
    // A stopping worker drops what is still being read: nothing of it has been published.
    Ok(())
}
