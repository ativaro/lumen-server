//! One search for all apps (`GET /api/search`): Chat, Notes, Gedächtnis, Drive, Mail, Kalender, Projekte and Aufgaben,
//! the newest first. A plain read with the person's rights: row security decides for notes, memories and files;
//! chat messages, voice messages by their words, are found by `lumen_chat_find` (294, 461) and what was said in
//! meetings by `lumen_meeting_find` (460), which ask for membership themselves, and are then read under row security
//! like everywhere. New groups share `project_sources::matching` with the agent search.
//! This HTTP route accepts browser sessions only; it never contacts a mail or calendar provider.

use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    chat, chat_links,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeSet, HashMap};
use uuid::Uuid;

/// The groups of an answer, in the order the page shows them.
const APPS: [&str; 8] = [
    "chat", "note", "memory", "file", "mail", "event", "project", "task",
];
/// Hits of one group when several apps are asked, and of the one app asked alone.
const FIRST: usize = 5;
const PAGE: usize = 20;
/// Characters of text around the first word of a hit.
pub(crate) const AROUND: &str = "CASE WHEN strpos(lower({text}),lower($1))>61 THEN '…' ELSE '' END||substring({text} FROM greatest(1,strpos(lower({text}),lower($1))-60) FOR 200)";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Asked {
    #[serde(default)]
    q: String,
    /// One or several of `APPS`, separated by commas.
    app: Option<String>,
    /// Who wrote it. Like `attachment` and `chat` a question only a chat can answer.
    person: Option<Uuid>,
    /// Points in time (RFC 3339): from `from` on, before `to`.
    from: Option<String>,
    to: Option<String>,
    #[serde(default)]
    attachment: bool,
    chat: Option<Uuid>,
    /// `next` of a group answered before; only with that one app.
    before: Option<i64>,
}

/// The words as LIKE patterns: each must be there, and `%`, `_` and `\` mean themselves.
pub(crate) fn patterns(query: &str) -> Vec<String> {
    query
        .split_whitespace()
        .map(|word| {
            let plain = word
                .replace('\\', "\\\\")
                .replace('%', "\\%")
                .replace('_', "\\_");
            format!("%{plain}%")
        })
        .collect()
}

pub(crate) async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    // The session is judged before the question: a paired device learns nothing about it.
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    // A phone or a chat window with the right "chat" searches chats, and nothing else.
    let device = matches!(
        tx.session.device,
        Device::Mobile(_) | Device::Desktop { .. }
    ) && tx.session.capabilities.iter().any(|v| v == "chat");
    if !device {
        crate::code_content_preferences::browser(&tx)?;
    }
    let Query(mut asked) = Query::<Asked>::try_from_uri(&uri).map_err(|_| invalid())?;
    asked.q = asked.q.trim().to_owned();
    for at in [&mut asked.from, &mut asked.to].into_iter().flatten() {
        *at = at
            .parse::<jiff::Timestamp>()
            .map_err(|_| invalid())?
            .to_string();
    }
    let only_chats = asked.person.is_some() || asked.attachment || asked.chat.is_some();
    let named: Vec<&str> = match &asked.app {
        Some(list) => list.split(',').collect(),
        None => APPS.to_vec(),
    };
    let filtered = only_chats || asked.app.is_some() || asked.from.is_some() || asked.to.is_some();
    let length = asked.q.chars().count();
    if named.iter().any(|app| !APPS.contains(app))
        || length > 200
        // One letter or digit finds too much to mean anything; a sign like „?“ is looked for.
        || length == 1 && asked.q.chars().all(|c| c.is_alphanumeric() || c.is_whitespace())
        || (length == 0 && !filtered)
    {
        return Err(invalid());
    }
    let apps: Vec<&str> = APPS
        .into_iter()
        .filter(|app| named.contains(app) && (!(only_chats || device) || *app == "chat"))
        .collect();
    if asked.before.is_some_and(|at| at < 0 || apps.len() != 1) {
        return Err(invalid());
    }
    let size = if apps.len() == 1 { PAGE } else { FIRST };
    let mut groups = Vec::new();
    let mut people = Vec::new();
    for app in apps {
        // One more than shown says whether there is more.
        let (mut hits, next) = match app {
            "chat" => {
                let mut hits = messages(&mut tx, &asked, size + 1).await?;
                let next = cut(&mut hits, size).then(|| hits[size - 1]["seq"].clone());
                (hits, next)
            }
            "file" => {
                let offset = asked.before.unwrap_or(0);
                let mut hits = files(&mut tx, &asked, offset, size + 1).await?;
                let next = cut(&mut hits, size).then(|| json!(offset + size as i64));
                (hits, next)
            }
            "mail" | "event" | "project" | "task" => {
                let offset = asked.before.unwrap_or(0);
                let kinds: &[&str] = if app == "task" {
                    &["project_task", "inbox_task", "task"]
                } else {
                    &[app]
                };
                let mut hits = crate::project_sources::matching(
                    &mut tx,
                    kinds,
                    crate::project_sources::MatchPage {
                        query: &asked.q,
                        offset,
                        most: (size + 1) as i64,
                        category: "all",
                        text: crate::project_sources::MatchText::Words,
                        from: asked.from.as_deref(),
                        to: asked.to.as_deref(),
                        task_origin: Some(db.origin()),
                    },
                )
                .await?;
                let next = cut(&mut hits, size).then(|| json!(offset + size as i64));
                (hits, next)
            }
            kind => {
                let offset = asked.before.unwrap_or(0);
                let mut hits = documents(&mut tx, &asked, kind, offset, size + 1).await?;
                let next = cut(&mut hits, size).then(|| json!(offset + size as i64));
                (hits, next)
            }
        };
        if app == "chat" {
            // A message that is only references is named by the first one, as the reader may see it.
            let bare = |hit: &Value| {
                (hit["links"].as_i64() > Some(0) && hit["text"] == "" && hit["file"].is_null())
                    .then(|| hit["id"].as_str()?.parse::<Uuid>().ok())
                    .flatten()
            };
            let ids: Vec<Uuid> = hits.iter().filter_map(bare).collect();
            let mut firsts = chat_links::firsts(&mut tx, &ids).await?;
            for hit in &mut hits {
                if let Some(link) = bare(hit).and_then(|id| firsts.remove(&id)) {
                    hit["link"] = link;
                }
                people.extend([hit["sender"].clone(), hit["peer"].clone()]);
            }
        }
        groups.push(json!({"app": app, "hits": hits, "next": next}));
    }
    let known = chat::names(&mut tx).await?;
    tx.commit().await?;
    let names = chat::only(people.iter(), &known);
    Ok(Json(json!({"groups": groups, "names": names})))
}

/// Whether there is more than one page, and then only that page stays.
fn cut(hits: &mut Vec<Value>, size: usize) -> bool {
    let more = hits.len() > size;
    hits.truncate(size);
    more
}

/// Of the chat `c` of a hit: how the page calls it.
const CHAT_OF: &str = "'group',c.kind='group','name',c.name,'icon',c.icon,'peer',(SELECT o.user_id FROM chat_members o WHERE o.chat_id=c.id AND c.kind='direct' AND o.user_id<>lumen_uid())";

async fn messages(
    tx: &mut RequestTransaction,
    asked: &Asked,
    most: usize,
) -> Result<Vec<Value>, ApiError> {
    // The functions compare in the collation of the patterns they are given: pg_c_utf8 puts the same letters into
    // small ones about twice as fast as the database's own.
    let found: Vec<i64> = sqlx::query_scalar(
        "SELECT lumen_chat_find($1::text[] COLLATE \"pg_c_utf8\",$2,$3::timestamptz,$4::timestamptz,$5,$6,$7,$8)",
    )
    .bind(patterns(&asked.q))
    .bind(asked.person)
    .bind(&asked.from)
    .bind(&asked.to)
    .bind(asked.attachment)
    .bind(asked.chat)
    .bind(asked.before)
    .bind(most as i32)
    .fetch_all(tx.connection())
    .await?;
    // What was said in meetings stands among the messages, in one order of numbers. Only words find a line, and a line
    // carries no file.
    let spoken: Vec<i64> = if asked.q.is_empty() || asked.attachment {
        Vec::new()
    } else {
        sqlx::query_scalar(
            "SELECT lumen_meeting_find($1::text[] COLLATE \"pg_c_utf8\",$2,$3::timestamptz,$4::timestamptz,$5,$6,$7)",
        )
        .bind(patterns(&asked.q))
        .bind(asked.person)
        .bind(&asked.from)
        .bind(&asked.to)
        .bind(asked.chat)
        .bind(asked.before)
        .bind(most as i32)
        .fetch_all(tx.connection())
        .await?
    };
    let mut both: BTreeSet<i64> = found.into_iter().chain(spoken.iter().copied()).collect();
    // What stands in the files and things these messages let the person read is found too, with the passage.
    let mut inside: HashMap<i64, Value> = HashMap::new();
    if !asked.q.is_empty() {
        let look = chat_links::Inside {
            words: &asked.q,
            chat: asked.chat,
            person: asked.person,
            from: asked.from.as_deref(),
            to: asked.to.as_deref(),
            // Nothing older than a full page can still be on it.
            after: both.iter().rev().nth(most - 1).map_or(0, |seq| seq - 1),
            only: None,
            along: None,
            below: asked.before,
            lumen: None,
        };
        for hit in chat_links::found(tx, &look, most).await? {
            inside.insert(hit.seq, hit.found);
            both.insert(hit.seq);
        }
    }
    let found: Vec<i64> = both.into_iter().rev().take(most).collect();
    // Read under row security: whatever the search found, only what the person may read comes out.
    let query = format!(
        "SELECT jsonb_build_object('id',m.id,'chat',m.chat_id,'seq',m.seq,'sender',m.sender_id,'lumen',m.lumen,'text',{},'file',m.file-'id'-'opened','voice',m.voice,'links',m.links,'created',m.created,{}) FROM chat_messages m JOIN chats c ON c.id=m.chat_id WHERE m.seq=ANY($2) ORDER BY m.seq DESC",
        AROUND.replace("{text}", "lumen_chat_words(m)"),
        CHAT_OF
    );
    let first = asked.q.split_whitespace().next().unwrap_or("");
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(query))
        .bind(first)
        .bind(&found)
        .fetch_all(tx.connection())
        .await?;
    // A hit of what was said: who, in which meeting and the line; its number opens the transcript there.
    if found.iter().any(|seq| spoken.contains(seq)) {
        let query = format!(
            "SELECT jsonb_build_object('id',m.seq::text,'chat',m.chat_id,'seq',m.seq,'sender',m.user_id,'text',{},'created',m.said,'said',jsonb_build_object('from',m.speaker,'meeting',g.title),{}) FROM meeting_lines m JOIN chat_meetings g ON g.id=m.meeting_id JOIN chats c ON c.id=m.chat_id WHERE m.seq=ANY($2)",
            AROUND.replace("{text}", "m.words"),
            CHAT_OF
        );
        rows.extend(
            sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(query))
                .bind(first)
                .bind(&found)
                .fetch_all(tx.connection())
                .await?,
        );
        rows.sort_by_key(|row| std::cmp::Reverse(row.0["seq"].as_i64()));
    }
    Ok(rows
        .into_iter()
        .map(|SqlJson(mut row)| {
            if let Some(thing) = row["seq"].as_i64().and_then(|seq| inside.remove(&seq)) {
                row["found"] = thing;
            }
            row
        })
        .collect())
}

/// Notes or memories: every word stands in the title or the text.
async fn documents(
    tx: &mut RequestTransaction,
    asked: &Asked,
    kind: &str,
    offset: i64,
    most: usize,
) -> Result<Vec<Value>, ApiError> {
    let query = format!(
        "SELECT jsonb_build_object('id',id,'title',title,'text',{},'updated',updated) FROM documents WHERE NOT deleted AND kind=$2 AND concat_ws(E'\\n',title,body) ILIKE ALL($3) AND ($4::timestamptz IS NULL OR updated>=$4::timestamptz) AND ($5::timestamptz IS NULL OR updated<$5::timestamptz) ORDER BY updated DESC,id LIMIT $6 OFFSET $7",
        AROUND.replace("{text}", "body")
    );
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(query))
        .bind(asked.q.split_whitespace().next().unwrap_or(""))
        .bind(kind)
        .bind(patterns(&asked.q))
        .bind(&asked.from)
        .bind(&asked.to)
        .bind(most as i64)
        .bind(offset)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// Files as Drive itself finds them (name, or the words inside), each with the passage or else its folder.
async fn files(
    tx: &mut RequestTransaction,
    asked: &Asked,
    offset: i64,
    most: usize,
) -> Result<Vec<Value>, ApiError> {
    let offset = i32::try_from(offset).map_err(|_| invalid())?;
    let page = crate::drive::Page {
        offset,
        most: most as i64,
        from: asked.from.clone(),
        to: asked.to.clone(),
        only: Default::default(),
    };
    let found = crate::drive::search_files(tx, &asked.q, page, None, None).await?;
    let found = found.as_array().cloned().unwrap_or_default();
    let folders: Vec<Uuid> = found
        .iter()
        .filter_map(|file| file["folder_id"].as_str()?.parse().ok())
        .collect();
    let folders: Vec<(Uuid, String)> =
        sqlx::query_as("SELECT id,name FROM file_folders WHERE id=ANY($1)")
            .bind(folders)
            .fetch_all(tx.connection())
            .await?;
    Ok(found
        .into_iter()
        .map(|file| {
            let folder = folders
                .iter()
                .find(|(id, _)| file["folder_id"] == id.to_string())
                .map(|(_, name)| name.as_str());
            let text = file["matches"][0]["snippet"].as_str().or(folder);
            json!({"id": file["id"], "title": file["name"], "text": text.unwrap_or(""), "updated": file["updated"]})
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_word_is_looked_for_and_signs_mean_themselves() {
        assert_eq!(patterns(" 5% a_b\\ "), ["%5\\%%", "%a\\_b\\\\%"]);
        assert!(patterns("  ").is_empty());
        let mut hits = vec![json!(1), json!(2), json!(3)];
        assert!(cut(&mut hits, 2) && hits.len() == 2 && !cut(&mut hits, 2));
    }
}
