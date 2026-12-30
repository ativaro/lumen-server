//! Procrastinate 3.10.0 transport. Domain authorization and replay policy belong to handlers.
use std::{str::FromStr, time::Duration};

use serde_json::Value;
use sqlx::{
    ConnectOptions, PgConnection, PgPool, Postgres, Row, Transaction, postgres::PgPoolOptions,
};

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Database,
    LostOwnership,
    UnsupportedTask,
    Cancelled,
}

impl From<sqlx::Error> for Error {
    fn from(_: sqlx::Error) -> Self {
        Self::Database
    }
}

/// The next job, as `procrastinate_fetch_job_v2` picks it, and one rule more: of the jobs that name their person in the
/// lock (`person:<id>:<task>:<generation>`, `worker::clock`) no person has more than `$3` in work. The next place goes to another.
const FETCH: &str = "WITH candidate AS (
    SELECT jobs.id FROM procrastinate_jobs AS jobs
     WHERE jobs.status='todo' AND jobs.queue_name=$1 AND (jobs.scheduled_at IS NULL OR jobs.scheduled_at<=now())
       AND NOT EXISTS(SELECT 1 FROM procrastinate_jobs AS other
             WHERE jobs.lock IS NOT NULL AND other.lock=jobs.lock
               AND (other.status='doing' OR (other.status='todo'
                    AND (other.priority>jobs.priority OR (other.priority=jobs.priority AND other.id<jobs.id)))))
       AND (jobs.lock IS NULL OR jobs.lock NOT LIKE 'person:%' OR (SELECT count(*) FROM procrastinate_jobs AS held
             WHERE held.status='doing' AND held.lock LIKE left(jobs.lock,44)||'%') < $3)
     ORDER BY jobs.priority DESC, jobs.id ASC LIMIT 1
     FOR UPDATE OF jobs SKIP LOCKED)
UPDATE procrastinate_jobs AS job SET status='doing', worker_id=$2 FROM candidate WHERE job.id=candidate.id
RETURNING job.id, job.task_name, job.attempts, job.args";

pub struct Queue {
    pool: PgPool,
    name: String,
    tasks: Vec<String>,
    worker: i64,
    share: i64,
}

#[derive(Debug)]
pub struct Claim {
    id: i64,
    attempt: i32,
    worker: i64,
    task: String,
    args: Value,
}

impl Claim {
    pub fn args(&self) -> &Value {
        &self.args
    }

    pub fn task(&self) -> &str {
        &self.task
    }

    /// Attempts already finished before this claim; the first claim reads 0.
    pub fn attempt(&self) -> i32 {
        self.attempt
    }
}

/// Only short DB checkpoints belong here; never hold this lock over a remote effect.
pub struct Checkpoint {
    transaction: Transaction<'static, Postgres>,
    id: i64,
    cancelled: bool,
}

#[derive(Clone, Copy)]
pub enum Outcome {
    Succeeded,
    Failed,
    Aborted,
}

impl Queue {
    /// One explicitly assigned task/queue pair; an unknown task is rolled back, never consumed.
    pub async fn connect(url: &str, name: &str, task: &str) -> Result<Self, Error> {
        Self::connect_tasks(url, name, &[task], 2).await
    }

    /// One queue with its explicitly assigned task names; concurrent claimers share the pool.
    pub async fn connect_tasks(
        url: &str,
        name: &str,
        tasks: &[&str],
        connections: u32,
    ) -> Result<Self, Error> {
        if tasks.is_empty()
            || std::iter::once(&name)
                .chain(tasks)
                .any(|s| s.is_empty() || s.len() > 128)
        {
            return Err(Error::UnsupportedTask);
        }
        let options = sqlx::postgres::PgConnectOptions::from_str(url)?
            .disable_statement_logging()
            .application_name("lumen-rust-queue");
        let pool = PgPoolOptions::new()
            .max_connections(connections.clamp(2, 6))
            // Like the worker's own pool. A job retains its lock until its finish is acknowledged.
            .acquire_timeout(Duration::from_secs(30))
            .after_connect(|connection, _| Box::pin(async move {
                sqlx::raw_sql("SET statement_timeout='3s'; SET lock_timeout='2s'; SET idle_in_transaction_session_timeout='5s'")
                    .execute(connection).await?;
                Ok(())
            }))
            .connect_with(options).await?;
        let worker = sqlx::query_scalar("SELECT worker_id FROM procrastinate_register_worker_v1()")
            .fetch_one(&pool)
            .await?;
        Ok(Self {
            pool,
            name: name.into(),
            tasks: tasks.iter().map(|&t| t.into()).collect(),
            worker,
            share: i64::MAX,
        })
    }

    /// The most jobs of one person this claimer lets into work (`FETCH`).
    pub fn per_person(mut self, share: usize) -> Self {
        self.share = i64::try_from(share).unwrap_or(i64::MAX);
        self
    }

    pub async fn heartbeat(&self) -> Result<(), Error> {
        let mut transaction = self.pool.begin().await?;
        self.worker_lock(&mut transaction).await?;
        sqlx::query("SELECT procrastinate_update_heartbeat_v1($1)")
            .bind(self.worker)
            .execute(&mut *transaction)
            .await?;
        transaction.commit().await?;
        Ok(())
    }

    async fn worker_lock(&self, connection: &mut PgConnection) -> Result<(), Error> {
        // KEY SHARE fences deletion/pruning without blocking a concurrent heartbeat update.
        let present = sqlx::query("SELECT id FROM procrastinate_workers WHERE id=$1 FOR KEY SHARE")
            .bind(self.worker)
            .fetch_optional(connection)
            .await?
            .is_some();
        if present {
            Ok(())
        } else {
            Err(Error::LostOwnership)
        }
    }

    pub async fn claim(&self) -> Result<Option<Claim>, Error> {
        let mut transaction = self.pool.begin().await?;
        self.worker_lock(&mut transaction).await?;
        let Some(row) = sqlx::query(FETCH)
            .bind(&self.name)
            .bind(self.worker)
            .bind(self.share)
            .fetch_optional(&mut *transaction)
            .await?
        else {
            return Ok(None);
        };
        let id: i64 = row.try_get("id")?;
        let task: String = row.try_get("task_name")?;
        if !self.tasks.contains(&task) {
            return Err(Error::UnsupportedTask);
        }
        let claim = Claim {
            id,
            attempt: row.try_get("attempts")?,
            worker: self.worker,
            task,
            args: row.try_get("args")?,
        };
        transaction.commit().await?;
        Ok(Some(claim))
    }

    pub async fn checkpoint(&self, claim: &Claim) -> Result<Checkpoint, Error> {
        if claim.worker != self.worker {
            return Err(Error::LostOwnership);
        }
        let mut transaction = self.pool.begin().await?;
        self.worker_lock(&mut transaction).await?;
        let cancelled = sqlx::query_scalar("SELECT abort_requested FROM procrastinate_jobs WHERE id=$1 AND worker_id=$2 AND attempts=$3 AND status='doing' AND queue_name=$4 AND task_name=$5 FOR UPDATE")
            .bind(claim.id).bind(self.worker).bind(claim.attempt).bind(&self.name).bind(&claim.task)
            .fetch_optional(&mut *transaction).await?.ok_or(Error::LostOwnership)?;
        Ok(Checkpoint {
            transaction,
            id: claim.id,
            cancelled,
        })
    }

    /// Call only after draining handlers. Abrupt exit leaves jobs visible as stalled.
    pub async fn close(self) -> Result<(), Error> {
        sqlx::query("SELECT procrastinate_unregister_worker_v1($1)")
            .bind(self.worker)
            .execute(&self.pool)
            .await?;
        self.pool.close().await;
        Ok(())
    }
}

impl Checkpoint {
    pub fn cancelled(&self) -> bool {
        self.cancelled
    }

    /// Handler writes and queue acknowledgement can share this same transaction.
    pub fn connection(&mut self) -> &mut PgConnection {
        &mut self.transaction
    }

    pub async fn commit(self) -> Result<(), Error> {
        self.transaction.commit().await?;
        Ok(())
    }

    pub async fn finish(self, outcome: Outcome) -> Result<(), Error> {
        self.finish_with(outcome, false).await
    }

    /// `delete` drops the row instead of keeping its terminal status (housekeeping queues).
    pub async fn finish_with(mut self, outcome: Outcome, delete: bool) -> Result<(), Error> {
        let status = match outcome {
            Outcome::Succeeded if self.cancelled => return Err(Error::Cancelled),
            Outcome::Succeeded => "succeeded",
            Outcome::Failed => "failed",
            Outcome::Aborted => "aborted",
        };
        sqlx::query("SELECT procrastinate_finish_job_v1($1,$2::text::procrastinate_job_status,$3)")
            .bind(self.id)
            .bind(status)
            .bind(delete)
            .execute(&mut *self.transaction)
            .await?;
        self.commit().await
    }

    /// Explicit handler decision only; unknown remote outcomes must never call this.
    pub async fn retry(self) -> Result<(), Error> {
        self.retry_after(0).await
    }

    /// Explicit retry no earlier than `seconds` from now.
    pub async fn retry_after(mut self, seconds: i32) -> Result<(), Error> {
        sqlx::query("SELECT procrastinate_retry_job_v2($1,CASE WHEN $2::int>0 THEN now()+make_interval(secs=>$2::int::float8) END,NULL,NULL,NULL)")
            .bind(self.id)
            .bind(seconds)
            .execute(&mut *self.transaction)
            .await?;
        self.commit().await
    }
}

#[cfg(test)]
mod tests;
