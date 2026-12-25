//! Token usage of the engine per account, provider, model and month (`token_usage`, one row per
//! engine session). Written when a session ends; deleting a task or a conversation keeps it. An
//! answer that broke off (`torn_answer`) has a row of its own beside it (`{session}#…`), written at
//! once, and counts with its session. Where a session goes on with another model (the person's replacement,
//! `taskexec_later`), what each model used has a row of its own too (`{session}#was:…`), which the session's end takes off
//! its total.
use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
};
use axum::{Json, extract::State, http::HeaderMap, http::Method};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const COUNTERS: [&str; 5] = ["input", "output", "reasoning", "cache_read", "cache_write"];

/// "provider/model" as the run asked for it; an ID without a provider keeps the provider empty.
fn split(model: &str) -> (&str, &str) {
    model.split_once('/').unwrap_or(("", model))
}

/// The counters as stored; `None` (no valid report of the engine) counts the session unmeasured, as
/// do numbers that are partly an estimate (`estimated`).
fn counters(usage: Option<&Value>) -> (bool, [i64; 5]) {
    let mut values = [0; 5];
    let Some(usage) = usage else {
        return (false, values);
    };
    for (slot, name) in values.iter_mut().zip(COUNTERS) {
        *slot = usage[name]
            .as_u64()
            .and_then(|v| i64::try_from(v).ok())
            .unwrap_or(0);
    }
    (usage["estimated"] != true, values)
}

/// The row `row` of the engine session `session`: its total without what `part` has counted of it already.
async fn insert(
    tx: &mut RequestTransaction,
    row: &str,
    session: &str,
    model: &str,
    usage: Option<&Value>,
) -> Result<(), sqlx::Error> {
    let (provider, model) = split(model);
    let (measured, [input, output, reasoning, cache_read, cache_write]) = counters(usage);
    sqlx::query("INSERT INTO token_usage(user_id,session,month,provider,model,measured,input,output,reasoning,cache_read,cache_write) SELECT lumen_uid(),$1,date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC')::date,$2,$3,$4,greatest($5-coalesce(sum(input),0),0),greatest($6-coalesce(sum(output),0),0),greatest($7-coalesce(sum(reasoning),0),0),greatest($8-coalesce(sum(cache_read),0),0),greatest($9-coalesce(sum(cache_write),0),0) FROM token_usage WHERE user_id=lumen_uid() AND starts_with(session,$10||'#was:') ON CONFLICT DO NOTHING")
        .bind(row).bind(provider).bind(model).bind(measured).bind(input).bind(output).bind(reasoning).bind(cache_read).bind(cache_write).bind(session)
        .execute(tx.connection()).await?;
    Ok(())
}

/// Counts an answer of `session` that broke off, at once: a row of its own, and the run's counter (`engine_trace.spent`,
/// whose part from such answers is also kept in `torn`).
pub(crate) async fn torn(
    db: &Database,
    user: Uuid,
    task: Uuid,
    session: &str,
    model: &str,
    lost: &Value,
) -> Result<(), ApiError> {
    let (_, values) = counters(Some(lost));
    let mut tx = db.mcp_actor(user).await?;
    let session = format!("{session}#{}", Uuid::new_v4());
    insert(&mut tx, &session, &session, model, Some(lost)).await?;
    sqlx::query("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}'::jsonb)||(SELECT jsonb_object_agg(total,jsonb_build_object(
            'steps',coalesce((engine_trace->total->>'steps')::bigint,0)+1,
            'tokens',coalesce((engine_trace->total->>'tokens')::bigint,0)+$2,
            'cached',coalesce((engine_trace->total->>'cached')::bigint,0)+$3)) FROM unnest(ARRAY['spent','torn']) total)
            WHERE id=$1 AND actor_id=lumen_uid()")
        .bind(task)
        .bind(values.iter().sum::<i64>())
        .bind(values[3])
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(())
}

/// Counts one ended engine session of `user` once; a repeated report of the same session is ignored.
pub(crate) async fn record(
    db: &Database,
    user: Uuid,
    session: &str,
    model: &str,
    usage: Option<&Value>,
) {
    write(db, user, session, session, model, usage).await;
}

/// Counts what `model` used of a session that now goes on with another one.
pub(crate) async fn part(db: &Database, user: Uuid, session: &str, model: &str, usage: &Value) {
    let row = format!("{session}#was:{}", Uuid::new_v4());
    write(db, user, &row, session, model, Some(usage)).await;
}

async fn write(
    db: &Database,
    user: Uuid,
    row: &str,
    session: &str,
    model: &str,
    usage: Option<&Value>,
) {
    let written = async {
        let mut tx = db.mcp_actor(user).await?;
        insert(&mut tx, row, session, model, usage).await?;
        tx.commit().await?;
        Ok::<_, ApiError>(())
    }
    .await;
    if written.is_err() {
        crate::worker::log("engine.usage.failed", "");
    }
}

/// The signed-in person's own usage: the current UTC month and the twelve before it.
pub(crate) async fn get(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::provider::browser(&db, &headers, &Method::GET).await?;
    let (current, rows): (String, SqlJson<Value>) = sqlx::query_as("WITH now AS (SELECT date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC')::date AS month) SELECT to_char((SELECT month FROM now),'YYYY-MM'),coalesce(jsonb_agg(jsonb_build_object('month',to_char(month,'YYYY-MM'),'provider',provider,'model',model,'sessions',sessions,'measured',measured,'input',input,'output',output,'reasoning',reasoning,'cache_read',cache_read,'cache_write',cache_write) ORDER BY month DESC,input+output+reasoning+cache_read+cache_write DESC,provider,model),'[]') FROM (SELECT month,provider,model,count(*) AS sessions,count(*) FILTER (WHERE measured) AS measured,sum(input) AS input,sum(output) AS output,sum(reasoning) AS reasoning,sum(cache_read) AS cache_read,sum(cache_write) AS cache_write FROM (SELECT month,provider,model,bool_and(measured) AS measured,sum(input) AS input,sum(output) AS output,sum(reasoning) AS reasoning,sum(cache_read) AS cache_read,sum(cache_write) AS cache_write FROM token_usage WHERE user_id=lumen_uid() AND month>=(SELECT month FROM now)-interval '12 months' GROUP BY month,provider,model,split_part(session,'#',1)) sessions GROUP BY month,provider,model) rows")
        .fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!({"current": current, "rows": rows.0})))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn model_ids_split_at_the_first_slash() {
        assert_eq!(split("opencode/claude-x"), ("opencode", "claude-x"));
        assert_eq!(split("openrouter/meta/llama"), ("openrouter", "meta/llama"));
        assert_eq!(split("local"), ("", "local"));
    }

    #[test]
    fn missing_report_counts_unmeasured_and_known_counters_exactly() {
        assert_eq!(counters(None), (false, [0; 5]));
        let usage = json!({"input":6,"output":1,"reasoning":2,"cache_read":3,"cache_write":4});
        assert_eq!(counters(Some(&usage)), (true, [6, 1, 2, 3, 4]));
        // A refused (429) session the engine reported with zero counters still counts as measured.
        let refused = json!({"input":0,"output":0,"reasoning":0,"cache_read":0,"cache_write":0});
        assert_eq!(counters(Some(&refused)), (true, [0; 5]));
        let estimate = json!({"input":6,"output":1,"estimated":true});
        assert_eq!(counters(Some(&estimate)), (false, [6, 1, 0, 0, 0]));
    }
}
