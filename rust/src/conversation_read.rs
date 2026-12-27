//! Read original conversation turns and receipts under their current source grants.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::BTreeSet;
use uuid::Uuid;

#[derive(Deserialize, Default, PartialEq)]
#[serde(rename_all = "lowercase")]
enum View {
    #[default]
    Turns,
    Turn,
    Calls,
    Call,
    Search,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    #[serde(default)]
    view: View,
    id: Option<Uuid>,
    before: Option<Uuid>,
    #[serde(default)]
    offset: usize,
    /// Another conversation of the person, as `view=search` names it; without it this one.
    conversation: Option<Uuid>,
    query: Option<String>,
    since: Option<String>,
}
/// How many conversations one page of a search names, and how many it opens at most to find them.
const FOUND: usize = 10;
const OPENED: usize = 30;
/// In place of what a call got back where a connected service of its turn is no longer asked the way it was.
pub(crate) const CLOSED: &str = "What came back is not shown: a connected service used in this turn is no longer connected as it was then. The tool, the arguments and the state are as recorded.";
/// A turn of another conversation that a run may be shown (`$1` is what the run writes for): what the task list
/// shows it (`lumen_tasks_list`), and of that the conversations.
macro_rules! elsewhere {
    () => {
        elsewhere!("false")
    };
    // `$also`: what may be opened although the list does not show it.
    ($also:literal) => {
        concat!(
            "t.kind='assistant' AND NOT t.dismissed AND (",
            crate::task_read::listed!("t"),
            " OR ",
            $also,
            ") AND t.data_owner IN ",
            crate::task_read::shown_to!("$1")
        )
    };
}
fn unreadable() -> ApiError {
    ApiError(
        StatusCode::NOT_FOUND,
        "Dieses Gespräch oder dieser Beitrag ist für diesen Auftrag nicht lesbar.",
    )
}
/// Whether a turn of another conversation may be shown to the running task: the same fences and source checks as a
/// quoted turn of its own conversation, each turn for itself. One that was locked or lost a source hides itself alone.
async fn open(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    turn: &Value,
) -> Result<bool, ApiError> {
    let id = uuid(&turn["id"])?;
    // A turn to be shown stands only with every connected service of it asked as ever.
    let mut shown_to = current.clone();
    if shown_to["services"].is_null() {
        shown_to["services"] = json!("asked");
    }
    sqlx::query("SAVEPOINT quoted")
        .execute(tx.connection())
        .await?;
    let checked = async {
        crate::task_control::original(db, tx, id, turn, db.origin(), false).await?;
        crate::proposal_sources::elsewhere(db, tx, &shown_to, turn).await
    }
    .await;
    let shown = match checked {
        Ok(()) => true,
        Err(error) if error.0.is_client_error() && error.0 != StatusCode::TOO_MANY_REQUESTS => {
            sqlx::query("ROLLBACK TO SAVEPOINT quoted")
                .execute(tx.connection())
                .await?;
            false
        }
        Err(error) => return Err(error),
    };
    sqlx::query("RELEASE SAVEPOINT quoted")
        .execute(tx.connection())
        .await?;
    Ok(shown)
}
/// What the person wrote while Lumen worked on a turn (`tasks.said`), as far as Lumen read it: it follows
/// their request wherever a turn is quoted. What was not read may still be sent as a message of its own.
pub(crate) fn added(turn: &Value, limit: usize) -> String {
    turn["said"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|said| said["read"] == true)
        .map(|said| {
            let text = excerpt(&said["text"], limit);
            format!("\nUser, while the assistant was working: {text}")
        })
        .collect()
}

fn evidence_of(turn: &Value) -> Value {
    json!({"id":turn["id"],"revision":turn["context_revision"],"generation":turn["generation"]})
}

/// The person's other conversations, one row each: with words those whose turns hold any of them, the one with
/// more and longer words first; without words the newest. Text search in the database; the word's first six
/// letters count, so that an ending does not hide it.
// reads every turn the run may see; add a trigram index if a long history makes this slow.
async fn search(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    args: &Arguments,
) -> Result<Value, ApiError> {
    let query = args
        .query
        .as_deref()
        .unwrap_or_default()
        .trim()
        .to_lowercase();
    if query.chars().count() > 500 {
        return Err(invalid());
    }
    let mut words: BTreeSet<String> = query
        .split(|c: char| !c.is_alphanumeric())
        .filter(|word| word.chars().count() > 1)
        .map(|word| word.chars().take(6).collect())
        .collect();
    if words.is_empty() && !query.is_empty() {
        words.insert(query);
    }
    if let Some(since) = &args.since
        && since.parse::<jiff::Timestamp>().is_err()
        && since.parse::<jiff::civil::Date>().is_err()
    {
        return Err(invalid());
    }
    let destination = crate::photo_publish::owner(current)?.sql();
    let rows: Vec<Json<Value>> = sqlx::query_scalar(concat!(
        "WITH hits AS (SELECT t.id,t.conversation_id,t.created,(SELECT coalesce(sum(length(w)),0) FROM unnest($3::text[]) w WHERE strpos(lower(concat_ws(' ',t.title,t.prompt,t.result,(SELECT string_agg(s->>'text',' ') FROM jsonb_array_elements(t.said) s WHERE s->>'read'='true'))),w)>0) AS score FROM tasks t WHERE ",
        elsewhere!(),
        " AND t.conversation_id<>$2 AND ($4::text IS NULL OR t.created>=$4::text::timestamptz)),",
        " best AS (SELECT DISTINCT ON(conversation_id) id,created,score FROM hits WHERE score>0 OR cardinality($3::text[])=0 ORDER BY conversation_id,score DESC,created DESC,id DESC)",
        " SELECT to_jsonb(t) FROM best b JOIN tasks t ON t.id=b.id ORDER BY b.score DESC,b.created DESC,b.id DESC OFFSET $5 LIMIT $6"
    ))
    .bind(destination)
    .bind(uuid(&current["conversation_id"])?)
    .bind(words.into_iter().take(20).collect::<Vec<_>>())
    .bind(args.since.as_deref())
    .bind(args.offset as i64)
    .bind(OPENED as i64 + 1)
    .fetch_all(tx.connection())
    .await?;
    let (mut items, mut evidence, mut looked, mut holds) = (Vec::new(), Vec::new(), 0, false);
    for Json(turn) in rows.iter().take(OPENED) {
        if items.len() == FOUND {
            break;
        }
        looked += 1;
        if !open(db, tx, current, turn).await? {
            continue;
        }
        evidence.push(evidence_of(turn));
        holds = holds || elsewhere_foreign(tx, uuid(&turn["id"])?).await?;
        let prompt = excerpt(&turn["prompt"], 300) + &added(turn, 300);
        items.push(json!({"conversation":turn["conversation_id"],"id":turn["id"],"title":turn["title"],"created":turn["created"],"prompt":prompt,"result":excerpt(&turn["result"],500)}));
    }
    let next = (rows.len() > looked).then(|| args.offset + looked);
    Ok(json!({"items":items,"next":next,"holds_foreign":holds,"evidence":{"turns":evidence}}))
}

/// Whether another conversation of the person holds what is not hers, over the turns of its family (decision 10): a
/// run there read it, another person wrote there, or nothing proves what an answered turn read. No proof: a receipt
/// from before origin was tracked says nothing, a turn without receipts that ran before runs were marked
/// (`origin_tracked`), the text of a routine, which no mark covers, a turn of the Code app (its engine reads without
/// a receipt), a task handed to a computer (which delivers any result) and a task Lumen began on its own, whose order
/// it put together (a flow step, an automatic check). A turn an external event started before its run was marked
/// (`routine_jobs::publish`) counts by the text of the event, which stays when the row of the event is gone.
pub(crate) async fn elsewhere_foreign(
    tx: &mut RequestTransaction,
    turn: Uuid,
) -> Result<bool, ApiError> {
    if crate::outflow::foreign(tx, turn).await?
        || crate::tool_dispatch::bestand_only(tx, turn).await?
    {
        return Ok(true);
    }
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t WHERE t.id IN (SELECT lumen_family($1)) AND (
        t.actor_id<>lumen_uid() OR t.initiator_id<>t.actor_id
        OR (t.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (t.data_owner).project_id IS NOT NULL
        OR EXISTS(SELECT 1 FROM chat_runs c WHERE c.task_id=t.id AND c.message_id IS NOT NULL)
        OR EXISTS(SELECT 1 FROM project_chat_contexts p WHERE p.task_id=t.id)
        OR EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id)
        OR t.handoff_hops>0
        OR NOT t.asked AND NOT lumen_wrote_text(t)
        OR strpos(t.prompt,$2)>0
        OR (t.routine_id IS NOT NULL OR jsonb_exists(coalesce(t.engine_trace,'{}'),'automation_origin')) AND NOT jsonb_exists(coalesce(t.engine_trace,'{}'),'woken')
        OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.delivered_foreign IS NULL)
        OR t.result<>'' AND NOT jsonb_exists(coalesce(t.engine_trace,'{}'),'origin_tracked')
           AND NOT EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id)))")
        .bind(turn)
        .bind(crate::routine_events::EVENT)
        .fetch_one(tx.connection())
        .await?)
}

fn missing() -> ApiError {
    ApiError(
        StatusCode::NOT_FOUND,
        "Dieser Beitrag gehört nicht zum aktuellen Gespräch.",
    )
}
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)
}
pub(crate) fn excerpt(value: &Value, limit: usize) -> String {
    let text = value.as_str().unwrap_or_default();
    if text.chars().count() <= limit {
        return text.to_owned();
    }
    format!(
        "{}\n[... omitted; read the original turn ...]\n{}",
        text.chars().take(limit / 2).collect::<String>(),
        text.chars()
            .rev()
            .take(limit / 2)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<String>()
    )
}
/// The size of one part of a text, in characters of the JSON string it is written into, so that
/// an answer made of one part stays within the result limit (`tool_dispatch::RESULT_LIMIT`)
/// with room for the fields around it.
const PART: usize = crate::tool_dispatch::RESULT_LIMIT / 4 * 3;

/// Image data is no text: a result's pictures reach the model as images, never as text parts.
/// The result without their data, as a receipt's text shows it.
pub(crate) fn bare(result: &Value) -> Value {
    let mut bare = result.clone();
    if let Some(fields) = bare.as_object_mut() {
        fields.remove("_confirm_computers");
    }
    let hide = |image: &mut Value| {
        if let Some(fields) = image.as_object_mut()
            && fields.remove("data").is_some()
        {
            fields.insert("data_omitted".into(), json!(true));
        }
    };
    if let Some(image) = bare.get_mut("_image") {
        hide(image);
    }
    for item in bare
        .get_mut("content")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
        .filter(|item| item["type"] == "image")
    {
        hide(item);
    }
    bare
}

/// A receipt as `lumen_conversation_read` reads it (`view=call`): its arguments and its result
/// as one JSON text, and the character where the result begins in it.
pub(crate) fn receipt(arguments: &Value, result: &Value) -> (String, usize) {
    let start = format!("{{\"arguments\":{arguments},\"result\":");
    let text = format!("{start}{}}}", bare(result));
    (text, start.chars().count())
}

/// The part of a text that begins at character `offset`: as many characters as fit `PART` once
/// written into a JSON string. The offset of the next part, if the text goes on.
pub(crate) fn part(text: &str, offset: usize) -> (String, Option<usize>) {
    let (mut part, mut room) = (String::new(), PART);
    let mut rest = text.chars().skip(offset).peekable();
    while let Some(&c) = rest.peek() {
        let width = match c {
            '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
            c if c < ' ' => 6,
            _ => 1,
        };
        if width > room {
            break;
        }
        room -= width;
        part.push(c);
        rest.next();
    }
    let next = rest.peek().is_some().then(|| offset + part.chars().count());
    (part, next)
}

fn uncertain(row: &Value) -> bool {
    row["state"] == "started" || row["result"]["uncertain"] == true
}

/// The turns a call reads: this conversation up to the running turn, or another one up to its newest listed turn.
struct Span {
    conversation: Uuid,
    destination: String,
    created: String,
    task: Uuid,
    own: bool,
}
fn span(turn: &Value, own: bool) -> Result<Span, ApiError> {
    Ok(Span {
        conversation: uuid(&turn["conversation_id"])?,
        destination: crate::photo_publish::owner(turn)?.sql(),
        created: turn["created"].as_str().ok_or_else(invalid)?.to_owned(),
        task: uuid(&turn["id"])?,
        own,
    })
}

fn query(calls: bool, span: &Span) -> sqlx::QueryBuilder<sqlx::Postgres> {
    let mut query = sqlx::QueryBuilder::new(if calls {
        "SELECT to_jsonb(c) FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id"
    } else {
        "SELECT to_jsonb(t) FROM tasks t"
    });
    query.push(" WHERE t.conversation_id=").push_bind(span.conversation)
        .push(" AND t.data_owner=").push_bind(span.destination.clone()).push("::text::lumen_data_owner AND NOT t.dismissed AND t.kind='assistant' AND (t.created,t.id)<=(")
        .push_bind(span.created.clone()).push("::text::timestamptz,").push_bind(span.task).push(")");
    query
}
/// A row lock needs the right to write, which a reader of another conversation need not have.
fn locked(span: &Span, calls: bool) -> &'static str {
    match (span.own, calls) {
        (false, _) => "",
        (true, true) => " FOR SHARE OF c,t",
        (true, false) => " FOR SHARE OF t",
    }
}

pub(crate) async fn execute(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    arguments: Value,
) -> Result<Value, ApiError> {
    let args: Arguments = serde_json::from_value(arguments).map_err(|_| invalid())?;
    let detail = matches!(args.view, View::Turn | View::Call);
    let calls = matches!(args.view, View::Calls | View::Call);
    let searching = args.view == View::Search;
    if detail != args.id.is_some()
        || (detail || searching) && args.before.is_some()
        || !detail && !searching && args.offset != 0
        || searching && args.conversation.is_some()
        || !searching && (args.query.is_some() || args.since.is_some())
        || args.offset > 4 * 1024 * 1024
    {
        return Err(invalid());
    }
    if current["kind"] != "assistant" {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Auftrag ist kein Gespräch.",
        ));
    }
    // Her calls stay hers to read when a connected service is no longer asked the way it was: what Lumen wrote into
    // them needs no word of the service (`mcp_tasks::receipt`). What came back is judged whole below, as every turn
    // that is shown.
    let mut judging = current.clone();
    judging["services"] = json!(if calls { "unasked" } else { "asked" });
    // The running task's own conversation is never ended by such a service: what a turn said then stays closed.
    let mut own = current.clone();
    own["services"] = json!("unasked");
    let alias = if calls { "c" } else { "t" };
    let other = args
        .conversation
        .filter(|id| current["conversation_id"] != id.to_string());
    if (searching || other.is_some())
        && (crate::tool_dispatch::bestand_only(tx, uuid(&current["id"])?).await?
            || crate::project_chat::shared(tx, uuid(&current["id"])?).await?)
    {
        // As the task list: a conversation others read shows nothing of other conversations. A member's
        // button run in a shared Bestand runs as its owner, whose conversations are not the member's.
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Ein Gespräch, das andere mitlesen, durchsucht und öffnet keine anderen Gespräche.",
        ));
    }
    if searching || other.is_some() {
        // The running task's own sources first: what fails below is then the other conversation's.
        crate::proposal_sources::conversation(db, tx, &own, &[]).await?;
    }
    if searching {
        return search(db, tx, current, &args).await;
    }
    // Work the running one goes on from is hers to read where its notice names it, also a finished subtask or a
    // completed try, which the list leaves out.
    let mut earlier = Vec::new();
    if let Some(conversation) = other {
        earlier = crate::taskexec_resume::earlier_runs(tx, uuid(&current["id"])?).await?;
        earlier.retain(|run| run.1 == conversation);
    }
    let earlier: Vec<Uuid> = earlier.into_iter().map(|run| run.0).collect();
    let span = match other {
        None => span(current, true)?,
        Some(conversation) => {
            let newest: Json<Value> = sqlx::query_scalar(concat!(
                "SELECT to_jsonb(t) FROM tasks t WHERE ",
                elsewhere!("t.id=ANY($3)"),
                " AND t.conversation_id=$2 ORDER BY t.created DESC,t.id DESC LIMIT 1"
            ))
            .bind(crate::photo_publish::owner(current)?.sql())
            .bind(conversation)
            .bind(&earlier)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(unreadable)?;
            span(&newest.0, false)?
        }
    };
    let gone = if span.own { missing } else { unreadable };
    // Her own conversation and that of an earlier try at what this run is asked mark it only where a run there read
    // what is not hers; any other one of hers also where `elsewhere_foreign` says so.
    let holds = if span.own || !earlier.is_empty() {
        crate::outflow::foreign(tx, span.task).await?
    } else {
        elsewhere_foreign(tx, span.task).await?
    };
    let cursor = if let Some(before) = args.before {
        let mut query = query(calls, &span);
        query
            .push(" AND ")
            .push(alias)
            .push(".id=")
            .push_bind(before)
            .push(locked(&span, calls));
        let row: Json<Value> = query
            .build_query_scalar()
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(gone)?;
        Some(row.0)
    } else {
        None
    };
    let limit: i64 = if calls { 20 } else { 10 };
    let mut query = query(calls, &span);
    if let Some(id) = args.id {
        query.push(" AND ").push(alias).push(".id=").push_bind(id);
    }
    if let Some(cursor) = cursor.as_ref() {
        query
            .push(" AND (")
            .push(alias)
            .push(".created,")
            .push(alias)
            .push(".id)<(")
            .push_bind(cursor["created"].as_str().ok_or_else(invalid)?)
            .push("::text::timestamptz,")
            .push_bind(args.before)
            .push(")");
    }
    query
        .push(" ORDER BY ")
        .push(alias)
        .push(".created DESC,")
        .push(alias)
        .push(".id DESC LIMIT ")
        .push_bind(if detail { 1 } else { limit + 1 });
    query.push(locked(&span, calls));
    let mut rows: Vec<Json<Value>> = query
        .build_query_scalar()
        .fetch_all(tx.connection())
        .await?;
    if detail && rows.is_empty() {
        return Err(gone());
    }
    let more = rows.len() > limit as usize;
    rows.truncate(limit as usize);
    // A receipt says what held when the call was made; her yes or a later step may have changed it.
    let ids = rows
        .iter()
        .filter(|_| calls)
        .map(|r| uuid(&r.0["id"]))
        .collect::<Result<Vec<_>, _>>()?;
    let now = crate::taskexec_resume::since_then(tx, &ids).await?;
    let identities = rows
        .iter()
        .map(|r| uuid(&r.0[if calls { "task_id" } else { "id" }]))
        .collect::<Result<Vec<_>, _>>()?;
    let turns: Vec<Json<Value>> = if calls {
        sqlx::query_scalar(if span.own {
            "SELECT to_jsonb(t) FROM tasks t WHERE id=ANY($1) ORDER BY created,id FOR SHARE"
        } else {
            "SELECT to_jsonb(t) FROM tasks t WHERE id=ANY($1) ORDER BY created,id"
        })
        .bind(&identities)
        .fetch_all(tx.connection())
        .await?
    } else {
        rows.clone()
    };
    let mut readable = BTreeSet::new();
    let mut evidence = Vec::new();
    let mut boundary = None;
    let mut shut = BTreeSet::new();
    if span.own {
        let selection = crate::conversation_context::load(tx, current).await?;
        let selected = selection
            .rows
            .iter()
            .map(|r| uuid(&r["id"]))
            .collect::<Result<BTreeSet<_>, _>>()?;
        let mut quoted = Vec::new();
        for Json(turn) in &turns {
            let id = uuid(&turn["id"])?;
            crate::task_control::original(db, tx, id, turn, db.origin(), false).await?;
            if detail || selection.boundary.is_none() || selected.contains(&id) {
                readable.insert(id);
                evidence.push(evidence_of(turn));
                if !selected.contains(&id) {
                    quoted.push(turn.clone());
                }
            }
        }
        if !readable.is_empty() {
            crate::proposal_sources::conversation(db, tx, &own, &quoted).await?;
        }
        let ids = selected
            .iter()
            .chain(&readable)
            .copied()
            .collect::<Vec<_>>();
        shut = crate::proposal_sources::closed(db, tx, current, &ids).await?;
        boundary = selection.boundary;
    } else {
        for Json(turn) in &turns {
            if open(db, tx, &judging, turn).await? {
                readable.insert(uuid(&turn["id"])?);
                evidence.push(evidence_of(turn));
            }
        }
        if detail && readable.is_empty() {
            return Err(unreadable());
        }
    }
    if !detail {
        let mut items = Vec::with_capacity(rows.len());
        for Json(row) in &rows {
            if calls {
                if !span.own && !readable.contains(&uuid(&row["task_id"])?) {
                    continue;
                }
                if row["source_revisions"].get("_remote_mcp").is_some() {
                    crate::mcp_tasks::receipt(db, tx, current, row, &mut Default::default())
                        .await?;
                }
                let mut item = json!({"id":row["id"],"task_id":row["task_id"],"name":row["name"],"state":row["state"],"created":row["created"],"finished":row["finished"],"uncertain":uncertain(row),"this_run":row["task_id"]==current["id"]});
                if let Some(now) = now.get(&uuid(&row["id"])?) {
                    item["now"] = json!(now);
                }
                items.push(item);
            } else if readable.contains(&uuid(&row["id"])?) {
                let prompt = excerpt(&row["prompt"], 400) + &added(row, 400);
                let result = if shut.contains(&uuid(&row["id"])?) {
                    CLOSED.to_owned()
                } else {
                    excerpt(&row["result"], 600)
                };
                items.push(json!({"id":row["id"],"parent_id":row["parent_id"],"state":row["state"],"prompt":prompt,"result":result}));
            } else {
                let reason = if span.own {
                    "Earlier source context was replaced."
                } else {
                    "What this turn read is no longer released."
                };
                items.push(json!({"id":row["id"],"parent_id":row["parent_id"],"state":row["state"],"content_available":false,"reason":reason}));
            }
        }
        return Ok(
            json!({"items":items,"next":if more {rows.last().map(|r|r.0["id"].clone())} else {None},"evidence":{"turns":evidence},"source_boundary":boundary,"holds_foreign":holds}),
        );
    }
    let row = &rows[0].0;
    let mut computers = Vec::new();
    let text = if calls {
        let mut result = row["result"].clone();
        // Only a turn that stands whole, its connected services asked as ever, shows what came back.
        let Json(turn) = turns.first().ok_or_else(gone)?;
        let shut = if span.own {
            shut.contains(&uuid(&turn["id"])?)
        } else {
            !open(db, tx, current, turn).await?
        };
        if row["source_revisions"].get("_remote_mcp").is_some() {
            let mut public = serde_json::Map::new();
            for key in [
                "status",
                "uncertain",
                "truncated",
                "content_bytes",
                "omitted",
            ] {
                if let Some(v) = result.get(key) {
                    public.insert(key.into(), v.clone());
                }
            }
            if let Some(cipher) = result["content_cipher"].as_str()
                && !shut
            {
                let content = crate::file_storage::config(Some(cipher))?;
                if serde_json::to_vec(&content).map_err(|_| invalid())?.len() > 65536 {
                    return Err(invalid());
                }
                public.insert("content".into(), content);
                public.insert("untrusted_source".into(), json!(true));
            }
            result = Value::Object(public);
        } else if shut {
            // An own call may hold the service's words, read or handed on.
            result = json!({});
        } else if row["name"] == "lumen_conversation_read"
            && let Some(cipher) = result["_conversation_cipher"].as_str()
        {
            result = crate::file_storage::config(Some(cipher))?;
        }
        computers = crate::tool_contract::computers(
            row["name"].as_str().ok_or_else(invalid)?,
            &row["arguments"],
            &result,
        )?;
        if shut {
            result["closed"] = json!(CLOSED);
        }
        let mut arguments = row["arguments"].clone();
        if let Some(fields) = arguments.as_object_mut() {
            fields.remove("quellen");
        }
        receipt(&arguments, &result).0
    } else {
        format!(
            "User:\n{}{}\n\nEarlier assistant answer (not execution proof):\n{}",
            row["prompt"].as_str().unwrap_or_default(),
            added(row, usize::MAX),
            if shut.contains(&uuid(&row["id"])?) {
                CLOSED
            } else {
                row["result"].as_str().unwrap_or_default()
            }
        )
    };
    let (text, next_offset) = part(&text, args.offset);
    let mut page = json!({"id":row["id"],"state":row["state"],"uncertain":calls && uncertain(row),"text":text,"next_offset":next_offset,"evidence":{"turns":evidence},"holds_foreign":holds});
    // Which tool of which connection a call went to, without listing the conversation first.
    if calls {
        page["name"] = row["name"].clone();
    }
    if let Some(now) = now.get(&uuid(&row["id"])?) {
        page["now"] = json!(format!(
            "{now} The result above is what held when the call was made."
        ));
    }
    if !computers.is_empty() {
        page["_confirm_computers"] = json!(computers);
    }
    Ok(page)
}
