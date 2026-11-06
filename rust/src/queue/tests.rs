use super::*;
use std::{env, fs, path::Path};
use uuid::Uuid;

fn fixture() -> Value {
    let path = env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated DB fixture required");
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

async fn start(f: &Value) -> Queue {
    Queue::connect(
        f["url"].as_str().unwrap(),
        "rust-contract",
        "lumen.rust.contract",
    )
    .await
    .unwrap()
}

#[tokio::test]
#[ignore = "requires isolated PostgreSQL and Python-issued jobs"]
async fn postgres_queue_contract() {
    let f = fixture();
    let first = start(&f).await;
    let second = start(&f).await;
    let (a, b) = tokio::join!(first.claim(), second.claim());
    assert_eq!(
        usize::from(a.as_ref().unwrap().is_some()) + usize::from(b.as_ref().unwrap().is_some()),
        1
    );
    let (owner, other, claim) = if let Some(claim) = a.unwrap() {
        (&first, &second, claim)
    } else {
        (&second, &first, b.unwrap().unwrap())
    };
    assert!(matches!(
        other.checkpoint(&claim).await,
        Err(Error::LostOwnership)
    ));
    owner.heartbeat().await.unwrap();
    let fresh: bool = sqlx::query_scalar(
        "SELECT last_heartbeat>now()-interval '2 seconds' FROM procrastinate_workers WHERE id=$1",
    )
    .bind(owner.worker)
    .fetch_one(&owner.pool)
    .await
    .unwrap();
    assert!(fresh);
    // A safe retry is an explicit handler choice; it changes the attempt fence.
    owner
        .checkpoint(&claim)
        .await
        .unwrap()
        .retry()
        .await
        .unwrap();
    let retry = owner.claim().await.unwrap().unwrap();
    assert_eq!(retry.id, claim.id);
    assert_eq!(retry.attempt, claim.attempt + 1);
    assert!(matches!(
        owner.checkpoint(&claim).await,
        Err(Error::LostOwnership)
    ));
    // A domain write rolled back by cancellation must not leak before acknowledgment.
    sqlx::query("SELECT procrastinate_cancel_job_v1($1,true,false)")
        .bind(retry.id)
        .execute(&owner.pool)
        .await
        .unwrap();
    let mut checkpoint = owner.checkpoint(&retry).await.unwrap();
    assert!(checkpoint.cancelled());
    sqlx::query("UPDATE tasks SET result='must roll back' WHERE id=$1")
        .bind(Uuid::parse_str(f["task_id"].as_str().unwrap()).unwrap())
        .execute(checkpoint.connection())
        .await
        .unwrap();
    assert_eq!(
        checkpoint.finish(Outcome::Succeeded).await,
        Err(Error::Cancelled)
    );
    owner
        .checkpoint(&retry)
        .await
        .unwrap()
        .finish(Outcome::Aborted)
        .await
        .unwrap();
    assert!(matches!(
        owner.checkpoint(&retry).await,
        Err(Error::LostOwnership)
    ));
    // Wrong task in our queue is not acknowledged, even if it prevents further fetching.
    sqlx::query("UPDATE procrastinate_jobs SET queue_name='rust-contract' WHERE id=$1")
        .bind(f["unknown_job"].as_i64().unwrap())
        .execute(&owner.pool)
        .await
        .unwrap();
    assert!(matches!(owner.claim().await, Err(Error::UnsupportedTask)));
    let status: String =
        sqlx::query_scalar("SELECT status::text FROM procrastinate_jobs WHERE id=$1")
            .bind(f["unknown_job"].as_i64().unwrap())
            .fetch_one(&owner.pool)
            .await
            .unwrap();
    assert_eq!(status, "todo");
    // Pruned workers cannot resurrect their identity or publish after reconnect.
    sqlx::query("SELECT procrastinate_unregister_worker_v1($1)")
        .bind(owner.worker)
        .execute(&owner.pool)
        .await
        .unwrap();
    assert_eq!(owner.heartbeat().await, Err(Error::LostOwnership));
    assert!(matches!(owner.claim().await, Err(Error::LostOwnership)));
    first.close().await.unwrap();
    second.close().await.unwrap();
}

async fn pause(f: &Value, phase: &str) {
    if f["pause"].as_str() != Some(phase) {
        return;
    }
    fs::write(Path::new(f["marker"].as_str().unwrap()), phase).unwrap();
    // Parent SIGKILLs this *Rust process*, not cargo. No test switch exists in the shipped binary.
    while !Path::new(f["marker"].as_str().unwrap())
        .with_extension("resume")
        .exists()
    {
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

#[tokio::test]
#[ignore = "synthetic process handler; only run by isolated queue tests"]
async fn process_probe() {
    let f = fixture();
    let queue = start(&f).await;
    pause(&f, "before_claim").await;
    let Some(claim) = queue.claim().await.unwrap() else {
        queue.close().await.unwrap();
        return;
    };
    pause(&f, "claimed").await;
    let id = Uuid::parse_str(claim.args()["task_id"].as_str().unwrap()).unwrap();
    let generation = i32::try_from(claim.args()["generation"].as_i64().unwrap()).unwrap();
    let mut checkpoint = queue.checkpoint(&claim).await.unwrap();
    if checkpoint.cancelled() {
        checkpoint.finish(Outcome::Aborted).await.unwrap();
        queue.close().await.unwrap();
        return;
    }
    let started = sqlx::query("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=$1 AND generation=$2 AND state='queued' RETURNING id")
        .bind(id).bind(generation).fetch_optional(checkpoint.connection()).await.unwrap().is_some();
    if !started {
        checkpoint.finish(Outcome::Succeeded).await.unwrap();
        queue.close().await.unwrap();
        return;
    }
    checkpoint.commit().await.unwrap();
    pause(&f, "started").await;
    let mut checkpoint = queue.checkpoint(&claim).await.unwrap();
    sqlx::query("UPDATE tasks SET result='Synthetic progress',updated=now() WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>now()")
        .bind(id).bind(generation).execute(checkpoint.connection()).await.unwrap();
    checkpoint.commit().await.unwrap();
    pause(&f, "progress").await;
    let mut checkpoint = queue.checkpoint(&claim).await.unwrap();
    sqlx::query("WITH done AS (UPDATE tasks SET state='completed',result='Synthetic result',revision=revision+1,lease_until=NULL WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>now() RETURNING id,data_owner) INSERT INTO events(data_owner,kind,payload) SELECT data_owner,'task.changed',jsonb_build_object('id',id,'state','completed') FROM done")
        .bind(id).bind(generation).execute(checkpoint.connection()).await.unwrap();
    pause(&f, "before_commit").await;
    checkpoint.finish(Outcome::Succeeded).await.unwrap();
    pause(&f, "committed").await;
    queue.close().await.unwrap();
}
