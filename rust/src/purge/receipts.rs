//! What is kept besides a thing deleted for good: the receipts of runs (`assistant_tool_calls`) and `acts` with their
//! notices. Every kind calls `blank` from its `remove`, with the ids of exactly what goes: never the id of something
//! that lives on (a series of which only one occurrence is deleted).
//!
//! Only the rows of the person who deletes are reached, unless the thing was shared (`blank_shared`, `Who`). An id is
//! chosen by a client, so of another person only what the tools of that kind of thing stored is touched.
//!
//! Rows are found by the ids they name (index of migration 567), and only then read.
//! A row that is about such an id (its call names it, or answered with it) loses every word; elsewhere (a list, a
//! search) only the objects carrying the id do. Ids, numbers, states, kinds and times stay: `proposal_sources.rs`
//! reads them, and the hold on repeating a call (`tool_approval::repeat`) goes by tool and state; an answer she gave
//! for a repetition no longer matches emptied arguments, so nothing runs twice.
//!
//! One time of a series that lives on goes by `blank_times`, with its `occurrence_key`: only what names both.
//!
//! Not reached: a conversation's own text (also as `lumen_conversation_read` keeps it, encrypted) and what a script or
//! command printed.
use crate::{access::RequestTransaction, api::ApiError};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::collections::HashSet;
use uuid::Uuid;

const GONE: &str = "—";
/// What a run is told of a question that ended because its thing is gone; it reads it as the answer.
const CLOSED: &str = "the question was closed: what it was about has been deleted for good. Nothing was carried out. Do not make that call again";
/// Under one of these an object, or a call, says which thing it is about.
const SUBJECT: [&str; 13] = [
    "id",
    "resource_id",
    "note",
    "document_id",
    "event_id",
    "contact_id",
    "draft_id",
    "item_id",
    "entry_id",
    "task",
    "resource",
    "reference_id",
    "file_id",
];
/// Calls that name their thing under a key that elsewhere names only the source of something that lives on.
const NAMES: [(&str, &str); 3] = [
    ("lumen_inbox_attachment_read", "message_id"),
    ("lumen_inbox_change", "message_id"),
    ("lumen_inbox_organize", "message_id"),
];
/// Where a call or a step names its thing one level down.
const WRAPPERS: [&str; 7] = [
    "arguments",
    "entry",
    "contact",
    "change",
    "changes",
    "event",
    "made",
];

type Ids = HashSet<String>;

/// Whose rows besides the deleter's own, and through which tools: those who shared the thing.
#[derive(Default)]
pub struct Who {
    pub people: Vec<Uuid>,
    /// Beginnings of tool names that name or read this kind of thing.
    pub tools: &'static [&'static str],
}

/// What lists things of every kind.
macro_rules! tools {
    ($($own:literal),+) => {
        &["lumen_news_since", "lumen_notifications_list", "lumen_chat_read", "lumen_subtask", "lumen_trash", $($own),+]
    };
}

impl Who {
    pub fn notes(people: Vec<Uuid>) -> Self {
        let tools = tools!(
            "lumen_notes_",
            "lumen_project_source_",
            "lumen_project_resources",
            "lumen_project_read",
            "lumen_project_link",
            "lumen_project_unlink"
        );
        Self { people, tools }
    }

    pub fn calendar(people: Vec<Uuid>) -> Self {
        let tools = tools!(
            "lumen_inbox_calendar_",
            "lumen_inbox_read",
            "lumen_calendar_"
        );
        Self { people, tools }
    }

    /// A project, its entries.
    pub fn projects(people: Vec<Uuid>) -> Self {
        let tools = tools!("lumen_project");
        Self { people, tools }
    }

    /// A row of another person: only one a tool of this kind of thing stored.
    fn reaches(&self, mine: bool, tool: &str, arguments: &Value) -> bool {
        mine || self.tools.iter().any(|start| tool.starts_with(start))
            // One tool reads every kind; its call says which.
            && (tool != "lumen_inbox_read" || arguments["area"] == "calendar")
    }
}

/// What goes: whole things by id, single times of a living series by its id and their key.
#[derive(Default)]
struct Gone {
    ids: Ids,
    times: Vec<(String, String)>,
    /// Every row looked at names one of `ids`, if only among its sources (they were found by them).
    found: bool,
}

fn named(value: &Value, ids: &Ids) -> bool {
    value.as_str().is_some_and(|text| ids.contains(text))
}

/// Whether this object itself is one of them.
fn is(value: &Value, gone: &Gone) -> bool {
    let ids = &gone.ids;
    SUBJECT.iter().chain(&["target"]).any(|key| named(&value[*key], ids))
        // A project's id stands on everything in it; only where nothing closer is named is the object the project.
        || named(&value["project_id"], ids)
            && ["id", "item_id", "resource_id"].iter().all(|key| value[*key].is_null())
        || named(&value["origin"]["id"], ids)
        // A step as `lumen_news_since` lists it.
        || value["things"]
            .as_array()
            .is_some_and(|things| things.iter().any(|thing| named(thing, ids)))
        || gone.times.iter().any(|(series, time)| {
            (value["occurrence"] == **time || value["occurrence_key"] == **time)
                && (SUBJECT.iter().chain(&["target", "resource"]).any(|key| value[*key] == **series)
                    || value["event"]["id"] == **series)
        })
}

/// The ids of the thing a stored step (`acts`: step, undo, result) is about: not where it came from.
pub(crate) fn things(made: &[Value]) -> Vec<Value> {
    let mut out = Vec::new();
    made.iter().for_each(|value| subjects(value, &mut out));
    let step = made.first().unwrap_or(&Value::Null);
    for (name, key) in NAMES {
        if step["tool"] == name && step["arguments"][key].is_string() {
            out.push(step["arguments"][key].clone());
        }
    }
    out
}

/// By the same keys as `is` and `about`.
fn subjects(value: &Value, out: &mut Vec<Value>) {
    for key in SUBJECT.iter().chain(&["target"]) {
        if value[*key].is_string() {
            out.push(value[*key].clone());
        }
    }
    if ["id", "item_id", "resource_id"]
        .iter()
        .all(|key| value[*key].is_null())
        && value["project_id"].is_string()
    {
        out.push(value["project_id"].clone());
    }
    for key in WRAPPERS {
        if value[key].is_object() {
            subjects(&value[key], out);
        }
    }
}

/// Whether the whole call is about one of them.
fn about(value: &Value, gone: &Gone) -> bool {
    value.is_object() && (is(value, gone) || WRAPPERS.iter().any(|key| about(&value[*key], gone)))
}

/// A date or a clock time by its shape: a phone number of digits and dashes is neither.
fn time(text: &str) -> bool {
    let shape: String = text
        .chars()
        .map(|c| if c.is_ascii_digit() { '0' } else { c })
        .collect();
    text.len() <= 40
        && (shape.starts_with("0000-00-00") || shape.starts_with("00:00"))
        && text
            .chars()
            .all(|c| c.is_ascii_digit() || "-:+.TZ ".contains(c))
}

fn stays(key: &str, text: &str) -> bool {
    if text.is_empty() {
        return true;
    }
    match key {
        "title" | "name" | "subject" | "body" | "text" => false,
        "state" | "status" | "kind" | "action" | "type" | "op" | "tool" | "mode" | "area"
        | "error_code" | "role" | "scope" | "timezone" | "occurrence" | "occurrence_key" | "id"
        | "sha256" | "etag" | "version" => true,
        _ => {
            key.ends_with("_id")
                || key.ends_with("_ids")
                || Uuid::parse_str(text).is_ok()
                || time(text)
        }
    }
}

/// Every word goes; the shape stays.
fn scrub(key: &str, value: &mut Value) {
    match value {
        Value::String(text) if !stays(key, text) => *text = GONE.into(),
        Value::Array(items) => items.iter_mut().for_each(|item| scrub(key, item)),
        Value::Object(map) => map.iter_mut().for_each(|(key, item)| scrub(key, item)),
        _ => {}
    }
}

/// Whether one of them stands anywhere in here.
fn touches(value: &Value, gone: &Gone) -> bool {
    is(value, gone)
        || match value {
            Value::String(text) => gone.ids.contains(text.as_str()) || mentions(text, gone),
            Value::Array(items) => items.iter().any(|item| touches(item, gone)),
            Value::Object(map) => map
                .iter()
                .any(|(key, item)| gone.ids.contains(key) || touches(item, gone)),
            _ => false,
        }
}

/// Only the objects that are one of them, and what a map holds under their id (`acts.names`). `touched`: the row
/// itself names one of them, so what was searched for may be its title.
fn part(value: &mut Value, gone: &Gone, inbox: bool, touched: bool) {
    if is(value, gone) {
        return scrub("", value);
    }
    // What the Inbox shows of several things at once is one text with their ids inside.
    if inbox
        && value["text"]
            .as_str()
            .is_some_and(|text| mentions(text, gone))
    {
        value["text"] = json!(GONE);
        if value["title"].is_string() {
            value["title"] = json!(GONE);
        }
    }
    match value {
        Value::Array(items) => items
            .iter_mut()
            .for_each(|item| part(item, gone, inbox, touched)),
        Value::Object(map) => map.iter_mut().for_each(|(key, item)| {
            // What was searched for may be the title itself.
            if gone.ids.contains(key) || touched && (key == "query" || key == "search") {
                scrub("", item)
            } else {
                part(item, gone, inbox, touched)
            }
        }),
        _ => {}
    }
}

/// A new bookmark's call names no id: it is the entry of `tiles` that the answer answers at the same place.
fn paired(columns: &mut [Value], gone: &Gone) {
    let Some((call, rest)) = columns.split_first_mut() else {
        return;
    };
    let Some(answered) = rest.iter().find_map(|column| column["tiles"].as_array()) else {
        return;
    };
    let tiles = if call["tiles"].is_array() {
        call.pointer_mut("/tiles")
    } else {
        call.pointer_mut("/arguments/tiles")
    };
    let Some(Value::Array(tiles)) = tiles else {
        return;
    };
    if tiles.len() != answered.len() {
        return;
    }
    for (tile, answer) in tiles.iter_mut().zip(answered) {
        if is(answer, gone) {
            scrub("", tile);
        }
    }
}

/// One pass over the text for what looks like an id, however many are gone.
fn mentions(text: &str, gone: &Gone) -> bool {
    // From dash to dash, not byte by byte: a receipt may hold a MiB of words.
    let found: HashSet<&str> = text
        .match_indices('-')
        .filter_map(|(at, _)| text.get(at.checked_sub(8)?..at + 28))
        .filter(|id| [13, 18, 23].iter().all(|&dash| id.as_bytes()[dash] == b'-'))
        .collect();
    found.iter().any(|id| gone.ids.contains(*id))
        || gone
            .times
            .iter()
            .any(|(series, time)| found.contains(series.as_str()) && text.contains(time.as_str()))
}

/// The JSON columns of one row of `tool` that names one of the ids: what was called first. Whether the call itself
/// is about one of them, and so must never be made.
fn empty(tool: &str, columns: &mut [Value], gone: &Gone) -> bool {
    paired(columns, gone);
    let arguments = columns
        .first()
        .map_or(&Value::Null, |call| call.get("arguments").unwrap_or(call));
    let whole = NAMES
        .iter()
        .any(|(name, key)| *name == tool && named(&arguments[*key], &gone.ids))
        || columns.iter().any(|column| about(column, gone));
    let touched = gone.found || whole || columns.iter().any(|column| touches(column, gone));
    for column in columns {
        if whole {
            scrub("", column);
        } else {
            part(column, gone, tool.starts_with("lumen_inbox_"), touched);
        }
        // A cut result is one string: the id and its words may lie anywhere in it.
        if column["truncated"] == true && touched && column["text"].is_string() {
            column["text"] = json!(GONE);
        }
    }
    whole
}

/// What was the deleter's alone.
pub async fn blank(tx: &mut RequestTransaction, ids: &[Uuid]) -> Result<(), ApiError> {
    blank_shared(tx, &Who::default(), ids).await
}

pub async fn blank_shared(
    tx: &mut RequestTransaction,
    who: &Who,
    ids: &[Uuid],
) -> Result<(), ApiError> {
    let gone = Gone {
        ids: ids.iter().map(Uuid::to_string).collect(),
        found: true,
        ..Gone::default()
    };
    run(tx, who, &gone, Find::Ids(ids.to_vec())).await
}

/// `times`: the series' id and the `occurrence_key` of each cancelled time deleted for good. The series keeps its words.
pub async fn blank_times(
    tx: &mut RequestTransaction,
    who: &Who,
    times: &[(Uuid, String)],
) -> Result<(), ApiError> {
    let series = times.iter().map(|(series, _)| *series).collect();
    let gone = Gone {
        times: times
            .iter()
            .map(|(series, time)| (series.to_string(), time.clone()))
            .collect(),
        ..Gone::default()
    };
    run(tx, who, &gone, Find::Ids(series)).await
}

/// Entries that left her password catalogue. Their ids are no UUIDs: her calls of the vault tools are read instead.
pub async fn vault(tx: &mut RequestTransaction, removed: Vec<String>) -> Result<(), ApiError> {
    if removed.is_empty() {
        return Ok(());
    }
    let gone = Gone {
        ids: removed.into_iter().collect(),
        ..Gone::default()
    };
    run(tx, &Who::default(), &gone, Find::Vault).await
}

/// Owner and members of these projects. As the server: ask before the members go.
pub async fn members(
    tx: &mut RequestTransaction,
    projects: &[Uuid],
) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT owner_id FROM project_collections WHERE id=ANY($1)
         UNION SELECT user_id FROM project_collection_members WHERE project_id=ANY($1)",
    )
    .bind(projects)
    .fetch_all(tx.connection())
    .await?)
}

enum Find {
    Ids(Vec<Uuid>),
    Vault,
}

macro_rules! receipts {
    ($filter:literal) => {
        concat!(
            "SELECT id,task_id,actor_id,name,state,decision_state,arguments,result,sources,confirmation FROM assistant_tool_calls WHERE actor_id=ANY($1) AND ",
            $filter,
            " ORDER BY id FOR UPDATE"
        )
    };
}

async fn run(
    tx: &mut RequestTransaction,
    who: &Who,
    gone: &Gone,
    find: Find,
) -> Result<(), ApiError> {
    if matches!(&find, Find::Ids(ids) if ids.is_empty()) {
        return Ok(());
    }
    let me = tx.session.id;
    let mut people = who.people.clone();
    people.push(me);
    // Rows of others where the thing was shared: only after `find` has said that it is hers to delete.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let query = match &find {
        Find::Ids(ids) => sqlx::query(receipts!(
            "lumen_named_ids(arguments,result,sources,confirmation,source_revisions) && $2"
        ))
        .bind(&people)
        .bind(ids),
        Find::Vault => sqlx::query(receipts!("name LIKE 'lumen\\_vault\\_%'")).bind(&people),
    };
    for row in query.fetch_all(tx.connection()).await? {
        let (id, task): (Uuid, Uuid) = (row.try_get("id")?, row.try_get("task_id")?);
        let tool: String = row.try_get("name")?;
        let mut columns = ["arguments", "result", "sources", "confirmation"].map(|name| {
            row.try_get::<Option<SqlJson<Value>>, _>(name)
                .ok()
                .flatten()
                .map_or(Value::Null, |value| value.0)
        });
        if !who.reaches(
            row.try_get::<Uuid, _>("actor_id")? == me,
            &tool,
            &columns[0],
        ) {
            continue;
        }
        let before = columns.clone();
        let whole = empty(&tool, &mut columns, gone);
        let pending = row
            .try_get::<Option<String>, _>("decision_state")?
            .as_deref()
            == Some("pending");
        // Emptied arguments must never run: a question about them and a call not yet done end here. A call that waits
        // for her answer is itself done (`tool_dispatch`): only its question ends.
        let started = row.try_get::<String, _>("state")? == "started";
        let stops =
            (started || pending) && (whole || columns[0] != before[0] || columns[3] != before[3]);
        if columns == before && !stops {
            continue;
        }
        // The run reads how its question ended from here: the server's own sentences stay, and a question ended by
        // this says so.
        if columns[3].is_object() {
            if stops {
                // The run is told `title: outcome`.
                columns[3]["title"] = json!("Gelöschter Eintrag");
                columns[3]["outcome"] =
                    json!({"allowed":CLOSED,"restarted":CLOSED,"declined":CLOSED,"expired":CLOSED});
            } else if before[3]["outcome"].is_object() {
                columns[3]["outcome"] = before[3]["outcome"].clone();
            }
        }
        let asked = !columns[3].is_null() || pending && stops;
        let [arguments, result, sources, confirmation] =
            columns.map(|value| (!value.is_null()).then_some(SqlJson(value)));
        // A tool's error may quote what it was told.
        sqlx::query("UPDATE assistant_tool_calls SET arguments=coalesce($2,arguments),result=$3,sources=coalesce($4,sources),confirmation=$5,
               error=CASE WHEN $8 OR error IS NOT NULL THEN $6 END,state=CASE WHEN $8 THEN 'failed' ELSE state END,
               finished=CASE WHEN $8 THEN now() ELSE finished END,
               decision_expires=CASE WHEN $7 AND decision_expires IS NOT NULL THEN least(decision_expires,clock_timestamp()) ELSE decision_expires END WHERE id=$1")
            .bind(id).bind(arguments).bind(result).bind(sources).bind(confirmation).bind(GONE).bind(stops).bind(stops && started)
            .execute(tx.connection())
            .await?;
        if asked {
            // One notice for all that a run asks: it is settled with the last open question, which the clock then
            // closes (`tool_approval::expire`) and so wakes the run.
            sqlx::query("UPDATE notifications n SET title=$2,body=CASE WHEN $3 AND o.open THEN $4 ELSE $2 END,resolved=n.resolved OR $3 AND NOT o.open,
                   attention=n.attention AND NOT ($3 AND NOT o.open),push_pending=n.push_pending AND NOT ($3 AND NOT o.open)
                 FROM (SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND decision_state='pending' AND decision_expires>clock_timestamp())
                   OR EXISTS(SELECT 1 FROM service_calls WHERE task_id=$1 AND state='pending') AS open) o
                 WHERE n.source_key='task-approval:'||$1::text AND (n.resolved OR $3)")
                .bind(task)
                .bind(GONE)
                .bind(pending && stops)
                .bind(crate::taskexec::WAITS)
                .execute(tx.connection())
                .await?;
        }
    }
    // A step names no vault entry.
    if let Find::Ids(ids) = &find {
        empty_acts(tx, who, me, &people, gone, ids).await?;
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn empty_acts(
    tx: &mut RequestTransaction,
    who: &Who,
    me: Uuid,
    people: &[Uuid],
    gone: &Gone,
    ids: &[Uuid],
) -> Result<(), ApiError> {
    let rows = sqlx::query(
        "SELECT id,user_id,step,undo,result,names FROM acts
         WHERE user_id=ANY($1) AND lumen_named_ids(step,undo,result,names,why) && $2 ORDER BY id FOR UPDATE",
    )
    .bind(people)
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    for row in rows {
        let id: Uuid = row.try_get("id")?;
        let mut columns = ["step", "undo", "result", "names"].map(|name| {
            row.try_get::<Option<SqlJson<Value>>, _>(name)
                .ok()
                .flatten()
                .map_or(Value::Null, |value| value.0)
        });
        let tool = columns[0]["tool"].as_str().unwrap_or_default().to_owned();
        if !who.reaches(
            row.try_get::<Uuid, _>("user_id")? == me,
            &tool,
            &columns[0]["arguments"],
        ) {
            continue;
        }
        let before = columns.clone();
        let whole = empty(&tool, &mut columns, gone);
        // A step about the thing by its id alone still carries its words in the title.
        let about_it = whole || columns[0] != before[0];
        if columns == before && !about_it {
            continue;
        }
        // A step that only names the thing as where something came from keeps its words and its question.
        let [step, undo, result, names] =
            columns.map(|value| (!value.is_null()).then_some(SqlJson(value)));
        // A step that still waits runs out here: her yes would make it with emptied words (`acts::tidy` closes it).
        sqlx::query("UPDATE acts SET title=CASE WHEN $7 THEN $2 ELSE title END,why=CASE WHEN $7 THEN '[]' ELSE why END,
               step=coalesce($3,step),undo=coalesce($4,undo),result=coalesce($5,result),names=$6,
               error=CASE WHEN $7 AND error<>'' THEN $2 ELSE error END,
               expires=CASE WHEN $7 AND state='proposed' THEN least(expires,clock_timestamp()) ELSE expires END WHERE id=$1")
            .bind(id).bind(GONE).bind(step).bind(undo).bind(result).bind(names).bind(about_it)
            .execute(tx.connection())
            .await?;
        if about_it {
            // A run's count of steps (`acts:`) holds no words, and `acts::tidy` closes it once none of them is open.
            sqlx::query("UPDATE notifications SET title=$2,body=$2,resolved=true,attention=false,push_pending=false WHERE source_key='act:'||$1::text")
                .bind(id)
                .bind(GONE)
                .execute(tx.connection())
                .await?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const GOES: &str = "11111111-1111-4111-8111-111111111111";
    const STAYS: &str = "22222222-2222-4222-8222-222222222222";

    fn emptied(mut columns: Vec<Value>) -> Vec<Value> {
        let ids = Ids::from([GOES.to_owned()]);
        empty(
            "lumen_notes_read",
            &mut columns,
            &Gone {
                ids,
                found: true,
                ..Gone::default()
            },
        );
        columns
    }

    #[test]
    fn what_was_searched_and_a_cut_text_stay_where_no_gone_thing_stands() {
        let living = vec![
            json!({"query":"Bank","search":"Bank"}),
            json!({"items":[{"id":STAYS,"title":"Bank"}]}),
            json!({"truncated":true,"text":"Bank"}),
        ];
        let mut columns = living.clone();
        let ids = Ids::from(["dmF1bHQtZW50cnktaWQ9PQ==".to_owned()]);
        empty(
            "lumen_vault_entries",
            &mut columns,
            &Gone {
                ids,
                ..Gone::default()
            },
        );
        assert_eq!(columns, living);
        // One time of a series: a search that only found the series keeps its words.
        let mut columns = living.clone();
        let times = vec![(STAYS.to_owned(), "2027-01-08T09:00:00Z".to_owned())];
        empty(
            "lumen_inbox_calendar_events",
            &mut columns,
            &Gone {
                times,
                ..Gone::default()
            },
        );
        assert_eq!(columns, living);
    }

    #[test]
    fn a_step_names_its_thing_and_not_where_it_came_from() {
        let step =
            json!({"tool":"lumen_inbox_change","arguments":{"message_id":GOES,"source_id":STAYS}});
        assert_eq!(things(&[step]), vec![json!(GOES)]);
    }

    #[test]
    fn a_call_about_the_thing_loses_every_word_and_keeps_ids_states_and_times() {
        // A creation: only the answer names the id.
        let made = emptied(vec![
            json!({"title":"Secret","body":"Words","collection":"Diary"}),
            json!({"id":GOES,"title":"Secret","revision":2,"created":true,"url":format!("/?document={GOES}")}),
        ]);
        assert_eq!(
            made,
            vec![
                json!({"title":GONE,"body":GONE,"collection":GONE}),
                json!({"id":GOES,"title":GONE,"revision":2,"created":true,"url":GONE}),
            ]
        );
        // An edit, a change of the calendar and a contact: named in the call, one level down too.
        for call in [
            json!({"id":GOES,"revision":1,"replace":[["Secret","Words"]],"reason":"Secret"}),
            json!({"calendar_id":STAYS,"change":{"event":{"id":GOES,"title":"Secret","attendees":["a@b.example"]},"cancel":true}}),
            json!({"contact":{"id":GOES,"name":"2027-01-01","emails":[{"value":"a@b.example","type":"work"}]}}),
        ] {
            let text = emptied(vec![call])[0].to_string();
            assert!(
                !["Secret", "Words", "example", "2027"]
                    .iter()
                    .any(|word| text.contains(word)),
                "{text}"
            );
        }
        let step = emptied(vec![
            json!({"kind":"tool","tool":"lumen_notes_propose_edit","arguments":{"id":GOES,"body":"Words"}}),
            json!({"op":"note","note":GOES,"revision":4,"before":{"title":"Secret","due":"2027-01-01T10:00:00Z"}}),
        ]);
        assert_eq!(step[0]["tool"], "lumen_notes_propose_edit");
        assert_eq!(
            step[1],
            json!({"op":"note","note":GOES,"revision":4,"before":{"title":GONE,"due":"2027-01-01T10:00:00Z"}})
        );
    }

    #[test]
    fn a_new_bookmark_is_found_by_its_place_in_the_call() {
        let saved = emptied(vec![
            json!({"tiles":[{"url":"https://secret.example","note":"Words"},{"url":"https://other.example"}]}),
            json!({"tiles":[{"id":GOES,"url":"https://secret.example/","name":"Secret"},{"id":STAYS,"name":"Other"}]}),
        ]);
        assert_eq!(
            saved[0],
            json!({"tiles":[{"url":GONE,"note":GONE},{"url":"https://other.example"}]})
        );
        assert_eq!(
            saved[1]["tiles"][0],
            json!({"id":GOES,"url":GONE,"name":GONE})
        );
        assert_eq!(saved[1]["tiles"][1]["name"], "Other");
    }

    #[test]
    fn a_phone_number_is_no_time() {
        let made = emptied(vec![
            json!({"id":GOES,"phones":["+49 170-1234567","0170-555"],
            "birthday":"Secret 1.2.","start":"2027-01-08T09:00:00+01:00","from":"09:00","due":"2027-01-08"}),
        ]);
        assert_eq!(
            made[0],
            json!({"id":GOES,"phones":[GONE,GONE],"birthday":GONE,"start":"2027-01-08T09:00:00+01:00",
                "from":"09:00","due":"2027-01-08"})
        );
    }

    #[test]
    fn one_time_of_a_series_goes_without_the_series() {
        let gone = Gone {
            times: vec![(GOES.into(), "2027-01-08".into())],
            ..Gone::default()
        };
        let run = |mut columns: Vec<Value>| {
            empty("lumen_inbox_calendar_edit", &mut columns, &gone);
            columns
        };
        // A change of that time, with what takes it back: every word.
        let changed = run(vec![
            json!({"calendar_id":STAYS,"change":{"event":{"id":GOES,"title":"Secret"},"occurrence":"2027-01-08","cancel":true}}),
            json!({"occurrence":"2027-01-08","title":"Secret"}),
        ]);
        assert!(
            !json!(changed).to_string().contains("Secret"),
            "{changed:?}"
        );
        let step = run(vec![
            json!({"op":"event","target":GOES,"occurrence":"2027-01-08","before":{"title":"Secret"}}),
        ]);
        assert_eq!(step[0]["before"]["title"], GONE);
        // The living series and its other times keep theirs, also in the same list.
        let living = vec![
            json!({"calendar_id":STAYS,"change":{"event":{"id":GOES,"title":"Series"}}}),
            json!({"calendar_id":STAYS,"change":{"event":{"id":GOES,"title":"Other"},"occurrence":"2027-01-15"}}),
            json!({"truncated":true,"text":"Series 2027-01-15","id":GOES}),
        ];
        assert_eq!(run(living.clone()), living);
        let list = run(vec![json!([
            {"id":GOES,"occurrence_key":"2027-01-08","title":"Secret"},
            {"id":GOES,"occurrence_key":"2027-01-15","title":"Other"},
        ])]);
        assert_eq!(
            (&list[0][0]["title"], &list[0][1]["title"]),
            (&json!(GONE), &json!("Other"))
        );
    }

    #[test]
    fn a_list_loses_only_the_entry_of_the_thing() {
        let found = emptied(vec![
            json!({"query":"Secret","project_id":STAYS}),
            json!([{"id":GOES,"title":"Secret","excerpt":"Words","revision":3},{"id":STAYS,"title":"Other"}]),
            json!({"names":{(GOES):"Secret",(STAYS):"Other"},"links":[{"kind":"note","resource_id":GOES,"title":"Secret"}]}),
        ]);
        assert_eq!(found[0], json!({"query":GONE,"project_id":STAYS}));
        assert_eq!(
            found[1],
            json!([{"id":GOES,"title":GONE,"excerpt":GONE,"revision":3},{"id":STAYS,"title":"Other"}])
        );
        assert_eq!(
            found[2],
            json!({"names":{(GOES):GONE,(STAYS):"Other"},"links":[{"kind":"note","resource_id":GOES,"title":GONE}]})
        );
        // A cut result hides what it names.
        let cut = emptied(vec![
            json!({"truncated":true,"size":99999,"text":"[{\"title\":\"Secret\""}),
        ]);
        assert_eq!(cut[0], json!({"truncated":true,"size":99999,"text":GONE}));
        // A thing that only stands in the project of one that goes, or came from it, keeps its words.
        let kept = json!({"id":STAYS,"project_id":GOES,"source_id":GOES,"title":"Other"});
        assert_eq!(emptied(vec![kept.clone()])[0], kept);
    }
}
