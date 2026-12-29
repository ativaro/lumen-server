//! worker: trusted clock/dispatcher transactions. They run as the database owner like the
//! retired Python dispatcher and never execute user content.
use super::{Database, Device, Error, RequestTransaction, Session, SourcePlaces};
use sqlx::{ConnectOptions, Postgres, Transaction, postgres::PgConnectOptions};
use std::{
    collections::HashSet,
    str::FromStr,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::Mutex;
use uuid::Uuid;

/// Session locks by their whole name, on the connection `SourcePlaces` holds them with.
impl SourcePlaces {
    async fn lock(&mut self, name: &str) -> Result<bool, Error> {
        Ok(
            sqlx::query_scalar("SELECT pg_try_advisory_lock(hashtextextended($1,0))")
                .bind(name)
                .fetch_one(&mut self.0)
                .await?,
        )
    }

    async fn unlock(&mut self, name: &str) -> Result<(), Error> {
        sqlx::query("SELECT pg_advisory_unlock(hashtextextended($1,0))")
            .bind(name)
            .execute(&mut self.0)
            .await?;
        Ok(())
    }
}

/// The step locks of this process, all on one connection of their own: with one for each step, enough of them at once
/// used up the database's connections. `held` is what is taken here; the database alone would give it a second time.
pub(super) struct Steps {
    url: String,
    locks: Option<SourcePlaces>,
    held: HashSet<Uuid>,
}

impl Steps {
    pub(super) fn new(url: &str) -> Arc<Mutex<Self>> {
        Arc::new(Mutex::new(Self {
            url: url.to_owned(),
            locks: None,
            held: HashSet::new(),
        }))
    }

    /// Takes (`true`) or frees the lock of `act`. A connection that is gone has lost every lock: the question is asked
    /// again on a new one, which first takes back what is held here, so that no running step looks like a hanging one.
    async fn ask(&mut self, act: Uuid, take: bool) -> Result<bool, Error> {
        match self.ask_once(act, take).await {
            Err(_) => self.ask_once(act, take).await,
            answered => answered,
        }
    }

    async fn ask_once(&mut self, act: Uuid, take: bool) -> Result<bool, Error> {
        let name = |act: Uuid| format!("act:{act}");
        // A connection that no longer answers must not stop every step of the process.
        tokio::time::timeout(Duration::from_secs(5), async {
            // Out of its place while in use: whatever goes wrong, the connection closes with it.
            let mut locks = match self.locks.take() {
                Some(locks) => locks,
                None => {
                    let connection = PgConnectOptions::from_str(&self.url)?
                        .application_name("lumen-step")
                        .options([("idle_session_timeout", "0")])
                        .disable_statement_logging()
                        .connect()
                        .await?;
                    let mut locks = SourcePlaces(connection);
                    // The database may hold them a moment longer for the connection that broke.
                    let until = Instant::now() + Duration::from_secs(1);
                    for held in &self.held {
                        while !locks.lock(&name(*held)).await? && Instant::now() < until {
                            tokio::time::sleep(Duration::from_millis(50)).await;
                        }
                    }
                    locks
                }
            };
            let done = if take {
                locks.lock(&name(act)).await?
            } else {
                locks.unlock(&name(act)).await?;
                true
            };
            self.locks = Some(locks);
            Ok::<_, Error>(done)
        })
        .await
        .unwrap_or(Err(Error::Database))
    }
}

/// A step's lock. It is free once this is dropped, also with a request that ends in the middle.
pub(crate) struct StepLock(Arc<Mutex<Steps>>, Uuid);

impl StepLock {
    /// `None`: held, here or elsewhere.
    pub(super) async fn take(steps: &Arc<Mutex<Steps>>, act: Uuid) -> Result<Option<Self>, Error> {
        let steps = steps.clone();
        // On a task of its own: who gives up while it is asked for leaves a lock nobody takes, which drops it.
        tokio::spawn(async move {
            let mut here = steps.lock().await;
            let free = !here.held.contains(&act) && here.ask(act, true).await?;
            if free {
                here.held.insert(act);
            }
            drop(here);
            Ok::<_, Error>(free.then(|| Self(steps, act)))
        })
        .await
        .map_err(|_| Error::Database)?
    }
}

impl Drop for StepLock {
    fn drop(&mut self) {
        let (steps, act) = (self.0.clone(), self.1);
        // Without a runtime the process is ending, and its connection with it.
        if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(async move {
                let mut steps = steps.lock().await;
                steps.held.remove(&act);
                // Should this fail, the connection is closed and the lock gone with it.
                let _ = steps.ask(act, false).await;
            });
        }
    }
}

impl Database {
    pub(crate) async fn worker_transaction(&self) -> Result<Transaction<'static, Postgres>, Error> {
        self.transaction().await
    }

    /// The advisory lock `key` for as long as the returned transaction lives, also while it stands idle: without this
    /// the pool's 15 s limit on idle transactions ends it and frees the lock. `None`: held elsewhere.
    pub(crate) async fn worker_lock(
        &self,
        key: i64,
    ) -> Result<Option<Transaction<'static, Postgres>>, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(&mut *tx)
            .await?;
        let free: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock($1)")
            .bind(key)
            .fetch_one(&mut *tx)
            .await?;
        Ok(free.then_some(tx))
    }

    /// Held while a held step is made or taken back, outside the pool and any transaction (`Steps`), so no limit on
    /// idle ones lets it go, and the database drops it when the program ends. Whoever gets it for a step that is
    /// `executing` or `undoing` knows that nobody is at it (`acts::tidy`). `None`: held, here or elsewhere.
    pub(crate) async fn step_lock(&self, act: Uuid) -> Result<Option<StepLock>, Error> {
        StepLock::take(&self.steps, act).await
    }

    /// taskexec: settle a task for its actor when the actor's own rights may be gone. The
    /// transaction stays privileged; it writes task state, events and the actor's notice only.
    pub(crate) async fn worker_actor(&self, actor: Uuid) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session: Session {
                id: actor,
                name: String::new(),
                email: String::new(),
                admin: false,
                csrf: String::new(),
                device: Device::Worker,
                capabilities: vec![],
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }
}
