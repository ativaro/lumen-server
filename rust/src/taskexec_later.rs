//! A model provider that takes no request for now (HTTP 429, 5xx) ends no run with tools. The run gives up its place
//! and goes on later in the same engine session, with everything it already has: queued again in its next generation
//! and due at `engine_trace.waited.until` (`worker::clock::PENDING_TASKS`). One rule for every run with a folder of
//! its own, however it was started. An empty balance or a refused key is no wait and ends the run as before.
//!
//! Where the person chose a replacement model (`providers.config_cipher.fallback`), it takes over in that same session
//! instead: the run is due at once, and `engine_trace.fallback` says which model works and why
//! (`taskexec_engine::hand_over`). It is the same change of model as hers during a wait, only by itself.

use crate::access::Database;
use crate::access::RequestTransaction;
use crate::taskexec_engine::Failure;
use axum::http::Method;
use jiff::Timestamp;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

/// Told to the run when it goes on.
pub(crate) const NOTICE: &str = "Lumen server notice, not a message from the person: the model provider took no requests for a while, and the run now continues in this session. Everything above is your own earlier work. Do not start over and do not repeat finished steps.";

/// The wait has reached the seven days a run waits, or the provider names a longer one.
pub(crate) const OVER: &str = "Der Modellanbieter nimmt länger als sieben Tage keine Anfragen an. Was der Lauf bis dahin gespeichert hat, bleibt erhalten. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen anderen Modellanbieter wählen.";

/// The engine's own quick retries come first. The run gives up its place once they would leave it standing this long.
pub(crate) fn patience() -> Duration {
    #[cfg(debug_assertions)]
    if let Some(seconds) = std::env::var("LUMEN_TEST_PROVIDER_PATIENCE")
        .ok()
        .and_then(|value| value.parse().ok())
    {
        return Duration::from_secs(seconds);
    }
    Duration::from_secs(60)
}

/// The engine's own pauses stay around ten seconds: a next attempt at least this far ahead is one the provider named,
/// and it holds as it is.
const NAMED_FROM: i64 = 30;

/// The pause before the next attempt where the provider names none: 1, 2, 4 … 32, then 60 minutes.
/// a named wait below `NAMED_FROM` cannot be told from the engine's own; the engine has honored it already.
fn pause(attempt: u64) -> Duration {
    Duration::from_secs((60 << attempt.saturating_sub(1).min(6)).min(3600))
}

/// The engine's next attempt and the provider's words, where the newest row of the session is a retry after the
/// provider's own failure (5xx). The shared engine client, a pinned copy of the desktop's, reports this only for 429,
/// and as V2 client it takes no route of the engine as it is: `engine` is one without that translation.
/// one more small request with every poll of a run with tools; it goes once the client reports 5xx itself.
pub(crate) async fn failing(engine: &lumen_engine::Client, session: &str) -> Option<(i64, String)> {
    failure(&newest(engine, session).await?)
}

/// Whether the engine gave up on such a failure: the newest row then ends the turn with its status.
pub(crate) async fn down(engine: &lumen_engine::Client, session: &str) -> bool {
    newest(engine, session)
        .await
        .is_some_and(|row| ended_down(&row))
}

async fn newest(engine: &lumen_engine::Client, session: &str) -> Option<Value> {
    let path = format!("/api/session/{session}/message?order=desc&limit=1");
    let mut rows: Value = engine
        .setup_call(Method::GET, &path, None)
        .await
        .ok()?
        .json()
        .ok()?;
    rows.get_mut("data")?.get_mut(0).map(Value::take)
}

/// The provider's 5xx, or a connection to it that broke in the middle of an answer.
fn providers_own(error: &Value) -> bool {
    error["type"] == "provider.transport"
        || error["status"]
            .as_u64()
            .is_some_and(|status| (500..600).contains(&status))
}

fn ended_down(row: &Value) -> bool {
    row["type"] == "idle" && row["outcome"] != "succeeded" && providers_own(&row["error"])
}

fn failure(row: &Value) -> Option<(i64, String)> {
    let (retry, error) = (&row["retry"], &row["retry"]["error"]);
    if row["type"] != "assistant" || !providers_own(error) {
        return None;
    }
    let at = retry["at"].as_i64().filter(|at| *at > 0)?;
    // The engine caps its own pause; what the provider named is never earlier than that.
    let named = row["time"]["created"]
        .as_i64()
        .zip(error["retryAfterMs"].as_i64())
        .and_then(|(start, delay)| start.checked_add(delay));
    // What the engine says about a broken connection is not the provider's words.
    let said = error["message"]
        .as_str()
        .filter(|_| error["type"] != "provider.transport")
        .unwrap_or_default();
    Some((
        named.map_or(at, |named| at.max(named)),
        said.chars().take(2048).collect(),
    ))
}

/// One wait, as the task keeps it in `engine_trace.waited`.
#[derive(Debug, PartialEq)]
pub(crate) struct Plan {
    until: Timestamp,
    since: Timestamp,
    attempt: u64,
    /// Tokens of the answered requests at this refusal: more at the next one means the run got somewhere in between.
    tokens: u64,
    quote: Option<String>,
    /// Her replacement takes over: nothing of the run waits.
    switching: bool,
    /// What the task keeps of her replacement from now on (`engine_trace.fallback`); null: nothing.
    fallback: Value,
    /// Another model goes on than worked until here: what this one used is counted now (`token_usage::part`).
    pub(crate) part: bool,
}

impl Plan {
    pub(crate) fn with(mut self, fallback: Value, part: bool) -> Self {
        (self.fallback, self.part) = (fallback, part);
        self
    }
    fn new(
        until: Timestamp,
        since: Timestamp,
        attempt: u64,
        tokens: u64,
        quote: Option<String>,
    ) -> Self {
        Self {
            until,
            since,
            attempt,
            tokens,
            quote,
            switching: false,
            fallback: Value::Null,
            part: false,
        }
    }
}

/// What the run goes on with.
pub(crate) enum Turn {
    /// The model it has.
    Wait,
    /// The connection the person has chosen meanwhile, which has refused nothing yet: due at once.
    Chosen,
    /// Her replacement: due at once, and the waits and seven days of the main model go on.
    Switch,
}

pub(crate) enum Next {
    Later(Plan),
    /// Waiting would reach past the seven days (`service_calls::RUN_WAITS_DAYS`).
    Over,
    /// A tool call is open, so what it did is not known: the run is handled as without waiting.
    Open,
}

/// Since when the run has waited, if it got nothing done after the refusal `before` records.
fn standing(before: &Value, tokens: u64) -> Option<Timestamp> {
    before["since"]
        .as_str()
        .and_then(|since| since.parse::<Timestamp>().ok())
        .filter(|_| before["tokens"].as_u64().is_some_and(|last| tokens <= last))
}

/// `at` is the engine's next attempt (ms since the epoch), never earlier than what the provider named.
fn plan(
    before: &Value,
    tokens: u64,
    at: Option<i64>,
    quote: Option<String>,
    now: Timestamp,
) -> Next {
    // Refusals with nothing done in between count as one wait: its pauses grow, its seven days run.
    let standing = standing(before, tokens);
    let attempt = match standing {
        Some(_) => before["attempt"].as_u64().unwrap_or(0) + 1,
        None => 1,
    };
    let since = standing.unwrap_or(now);
    let until = at
        .and_then(|at| Timestamp::from_millisecond(at).ok())
        .filter(|at| at.duration_since(now).as_secs() >= NAMED_FROM)
        .unwrap_or_else(|| now.checked_add(pause(attempt)).unwrap_or(Timestamp::MAX));
    let days = Duration::from_secs(crate::service_calls::RUN_WAITS_DAYS as u64 * 86_400);
    if until > since.checked_add(days).unwrap_or(Timestamp::MAX) {
        return Next::Over;
    }
    Next::Later(Plan::new(until, since, attempt, tokens, quote))
}

/// What the task keeps of its waits, the tokens of its answered requests so far, and whether a tool call is open. What
/// broke off (`engine_trace.torn`) is spent but got the run nowhere.
async fn kept(db: &Database, actor: Uuid, task: Uuid) -> Result<(Value, u64, bool), Failure> {
    let mut tx = db.mcp_actor(actor).await?;
    let (before, tokens, open): (Option<SqlJson<Value>>, i64, bool) = sqlx::query_as(
        "SELECT engine_trace->'waited',coalesce((engine_trace#>>'{spent,tokens}')::bigint,0)-coalesce((engine_trace#>>'{torn,tokens}')::bigint,0),
         EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=tasks.id AND state='started') FROM tasks WHERE id=$1",
    )
    .bind(task)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    let before = before.map(|before| before.0).unwrap_or_default();
    Ok((before, u64::try_from(tokens).unwrap_or(0), open))
}

/// Whether the run has waited for the provider and has had no answer since.
pub(crate) async fn unanswered(db: &Database, actor: Uuid, task: Uuid) -> Result<bool, Failure> {
    let (before, tokens, _) = kept(db, actor, task).await?;
    // A connection just chosen has refused nothing yet (`attempt` 0).
    Ok(before["attempt"].as_u64().is_some_and(|made| made > 0)
        && standing(&before, tokens).is_some())
}

/// What the refusal means for this run.
pub(crate) async fn next(
    db: &Database,
    actor: Uuid,
    task: Uuid,
    at: Option<i64>,
    quote: Option<String>,
    turn: Turn,
) -> Result<Next, Failure> {
    let (before, tokens, open) = kept(db, actor, task).await?;
    if open {
        return Ok(Next::Open);
    }
    let now = Timestamp::now();
    Ok(match turn {
        Turn::Wait => plan(&before, tokens, at, quote, now),
        Turn::Chosen => Next::Later(Plan::new(now, now, 0, tokens, quote)),
        Turn::Switch => {
            let standing = standing(&before, tokens);
            let attempt = standing.and(before["attempt"].as_u64()).unwrap_or(0);
            let mut next = Plan::new(now, standing.unwrap_or(now), attempt, tokens, None);
            next.switching = true;
            Next::Later(next)
        }
    })
}

/// The person saved another connection or replacement: what waits for the provider is due at once, its pauses and seven
/// days start anew, and it starts again with her main model. A run with a model of its own (a program's order) does not
/// follow her choice.
pub(crate) async fn wake(tx: &mut RequestTransaction) -> Result<(), sqlx::Error> {
    sqlx::query(
        "UPDATE tasks SET revision=revision+1,updated=now(),engine_trace=(engine_trace-'provider'-'fallback')
         ||jsonb_build_object('waited',((engine_trace->'waited')-'since')||jsonb_build_object('until',now()))
         WHERE actor_id=lumen_uid() AND state='queued'
           AND (engine_trace#>>'{provider,state}'='waiting' OR jsonb_exists(engine_trace,'fallback'))
           AND coalesce(model,'')=''",
    )
    .execute(tx.connection())
    .await?;
    // A run that waits for her own answer keeps its place; only the note of a replacement that is no longer chosen goes.
    sqlx::query(
        "UPDATE tasks SET engine_trace=engine_trace-'fallback' WHERE actor_id=lumen_uid()
           AND state IN ('waiting_approval','waiting_device','paused') AND jsonb_exists(engine_trace,'fallback')
           AND coalesce(model,'')=''",
    )
    .execute(tx.connection())
    .await?;
    Ok(())
}

/// Puts the task back into the queue, due later. Only while it still runs in this generation with no open tool call: a
/// cancel or a pause of the person comes first. `false` if nothing was changed.
pub(crate) async fn postpone(
    db: &Database,
    actor: Uuid,
    task: Uuid,
    generation: i32,
    plan: &Plan,
) -> Result<bool, Failure> {
    let until = plan.until.to_string();
    let mut added = json!({"waited":{"until":until,"since":plan.since.to_string(),"attempt":plan.attempt,
        "tokens":plan.tokens,"generation":generation}});
    if !plan.switching {
        added["provider"] = json!({"state":"waiting","until":until,"quote":plan.quote});
    }
    if !plan.fallback.is_null() {
        added["fallback"] = plan.fallback.clone();
    }
    let mut tx = db.mcp_actor(actor).await?;
    // Three restarts in a row hold a run (`taskexec_resume::RESTARTS`); one that got as far as this answer is not in a row.
    let task_owner: Option<SqlJson<Value>> = sqlx::query_scalar(
        "UPDATE tasks SET state='queued',generation=generation+1,revision=revision+1,lease_until=NULL,updated=now(),
         engine_trace=((CASE WHEN engine_trace->'resume' IS NULL THEN coalesce(engine_trace,'{}'::jsonb) ELSE jsonb_set(engine_trace,'{resume,count}','0') END)
           -'provider'-'fallback')||$3::jsonb
         WHERE id=$1 AND state='running' AND generation=$2
           AND NOT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND state='started')
         RETURNING jsonb_build_object('data_owner',to_jsonb(data_owner))",
    )
    .bind(task)
    .bind(generation)
    .bind(SqlJson(added))
    .fetch_optional(tx.connection())
    .await?;
    let Some(SqlJson(task_owner)) = task_owner else {
        return Ok(false);
    };
    let owner = crate::photo_publish::owner(&task_owner).map_err(|_| Failure::Other)?;
    sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
        .bind(task)
        .execute(tx.connection())
        .await?;
    // What holds for this generation only goes on with the run: a single permission of the person not used yet
    // (`tool_approval::repeat`) and a result the run has handed in already (`lumen_output_submit`).
    sqlx::query(
        "UPDATE assistant_tool_calls SET decision_generation=decision_generation+1 WHERE task_id=$1
         AND actor_id=lumen_uid() AND decision_state='queued' AND decision_generation=$2-1 AND NOT jsonb_exists(confirmation,'used')",
    )
    .bind(task)
    .bind(generation)
    .execute(tx.connection())
    .await?;
    sqlx::query(
        "UPDATE assistant_tool_calls SET result=jsonb_set(result,'{generation}',to_jsonb($2+1)) WHERE task_id=$1
         AND actor_id=lumen_uid() AND name='lumen_output_submit' AND result->'generation'=to_jsonb($2)",
    )
    .bind(task)
    .bind(generation)
    .execute(tx.connection())
    .await?;
    crate::drive_edit::event(&mut tx, &owner, "task.changed", json!({"id":task}))
        .await
        .map_err(|_| Failure::Other)?;
    tx.commit().await?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn later(next: Next) -> Plan {
        match next {
            Next::Later(plan) => plan,
            _ => panic!("expected a wait"),
        }
    }

    #[test]
    fn only_the_providers_own_failure_is_read_from_the_row() {
        let row = |status: u64, delay: Value| {
            json!({"type":"assistant","time":{"created":1000},
                "retry":{"at":3000,"error":{"status":status,"message":"Down","retryAfterMs":delay}}})
        };
        assert_eq!(failure(&row(503, Value::Null)), Some((3000, "Down".into())));
        assert_eq!(
            failure(&row(529, json!(90_000))),
            Some((91_000, "Down".into()))
        );
        assert_eq!(failure(&row(429, Value::Null)), None);
        assert_eq!(failure(&json!({"type":"assistant"})), None);
        let end = |status: u64| json!({"type":"idle","outcome":"failed","error":{"status":status}});
        assert!(ended_down(&end(503)));
        assert!(!ended_down(&end(400)));
    }

    #[test]
    fn pauses_grow_while_nothing_is_done_and_the_wait_ends_after_seven_days() {
        let now: Timestamp = "2026-01-01T00:00:00Z".parse().unwrap();
        let in_seconds = |plan: &Plan| plan.until.duration_since(now).as_secs();
        let first = later(plan(&Value::Null, 10, None, None, now));
        assert_eq!((first.attempt, in_seconds(&first)), (1, 60));
        let kept = |plan: &Plan| json!({"since":plan.since.to_string(),"attempt":plan.attempt,"tokens":plan.tokens});
        let second = later(plan(&kept(&first), 10, None, None, now));
        assert_eq!((second.attempt, in_seconds(&second)), (2, 120));
        // Something was done in between: a new wait.
        assert_eq!(later(plan(&kept(&second), 11, None, None, now)).attempt, 1);
        assert_eq!(pause(20), Duration::from_secs(3600));
        // What the provider names holds, however far the own pauses have grown; the engine's few seconds are none.
        let named = |seconds: i64| Some(now.as_millisecond() + seconds * 1000);
        assert_eq!(
            in_seconds(&later(plan(&Value::Null, 0, named(7200), None, now))),
            7200
        );
        assert_eq!(
            in_seconds(&later(plan(&Value::Null, 0, named(3), None, now))),
            60
        );
        let tenth = json!({"since":now.to_string(),"attempt":9,"tokens":10});
        assert_eq!(
            in_seconds(&later(plan(&tenth, 10, named(90), None, now))),
            90
        );
        assert!(matches!(
            plan(&Value::Null, 0, named(8 * 86_400), None, now),
            Next::Over
        ));
        let old = json!({"since":"2025-12-25T00:00:00Z","attempt":9,"tokens":10});
        assert!(matches!(plan(&old, 10, None, None, now), Next::Over));
    }
}
