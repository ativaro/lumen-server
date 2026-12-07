//! Lumen Bookmarks: a person's start page of tiles. The server asks a tile's address only while the page
//! is open or while Lumen reads the tiles: one `GET` without a login, for whether it answers and what the
//! page calls itself. There is no timer. For the administration every tile may be asked, for every other
//! account only one at an approved service target (`reach`).

use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashSet;
use uuid::Uuid;

/// Tiles one call may save.
const MOST: usize = 50;
/// How long one address may take, and how much of its page is read for the title.
const WAIT: std::time::Duration = std::time::Duration::from_secs(4);
const PAGE: usize = 64 * 1024;

const ADDRESS: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Eine Kachel braucht eine Adresse mit http oder https, ohne Benutzername und Kennwort.",
);
const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Diese Kachel gibt es nicht.");
const SENTENCES: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "In einem Lauf, dem niemand zuschaut, schreibt Lumen auf Kacheln nur Sätze. Kacheln anlegen, ändern oder in den Papierkorb legen geht im Gespräch.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Changes {
    tiles: Vec<Change>,
}

/// Without an id a new tile; with one, only what is named changes.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    id: Option<Uuid>,
    url: Option<String>,
    name: Option<String>,
    group: Option<String>,
    note: Option<String>,
    position: Option<i32>,
    trashed: Option<bool>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    #[serde(default)]
    trashed: bool,
}

fn changes(value: Value) -> Result<Vec<Change>, ApiError> {
    let tiles = serde_json::from_value::<Changes>(value)
        .map_err(|_| invalid())?
        .tiles;
    if tiles.is_empty() || tiles.len() > MOST {
        return Err(invalid());
    }
    Ok(tiles)
}

/// An address a tile may carry.
fn address(value: &str) -> Result<reqwest::Url, ApiError> {
    let url = reqwest::Url::parse(value.trim()).map_err(|_| ADDRESS)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.as_str().len() > 2000
    {
        return Err(ADDRESS);
    }
    Ok(url)
}

/// One line of plain text of at most `most` characters.
fn line(value: &str, most: usize) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let text = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() > most {
        return Err(invalid());
    }
    Ok(text)
}

/// A tile without a name is named after its address: the first label of the host, or the whole IP address.
fn named(url: &reqwest::Url) -> String {
    let host = url.host_str().unwrap_or_default();
    if host.starts_with('[') || host.parse::<std::net::Ipv4Addr>().is_ok() {
        return host.to_owned();
    }
    let host = host.strip_prefix("www.").unwrap_or(host);
    let mut label = host.split('.').next().unwrap_or(host).chars();
    label.next().map_or_else(String::new, |first| {
        first.to_uppercase().chain(label).take(80).collect()
    })
}

fn tile(SqlJson(row): SqlJson<Value>) -> Value {
    json!({"id": row["id"], "url": row["url"], "name": row["name"], "group": row["group_name"],
        "position": row["position"], "note": row["note"], "noted": row["noted"], "state": row["state"],
        "title": row["title"], "checked": row["checked"], "trashed": !row["deleted"].is_null()})
}

/// The person's tiles, or the ones in the trash.
async fn rows(tx: &mut RequestTransaction, trashed: bool) -> Result<Vec<Value>, ApiError> {
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(b) FROM bookmarks b WHERE (deleted IS NOT NULL)=$1 ORDER BY position,created,id",
    )
    .bind(trashed)
    .fetch_all(tx.connection())
    .await?;
    Ok(rows.into_iter().map(tile).collect())
}

/// Saves what each change names, in the caller's transaction: all of the call or none of it.
async fn apply(tx: &mut RequestTransaction, changes: Vec<Change>) -> Result<Vec<Value>, ApiError> {
    let mut tiles = Vec::with_capacity(changes.len());
    for change in changes {
        let url = change.url.as_deref().map(address).transpose()?;
        let text =
            |value: &Option<String>, most| value.as_deref().map(|v| line(v, most)).transpose();
        let (mut name, group, note) = (
            text(&change.name, 80)?,
            text(&change.group, 40)?,
            text(&change.note, 300)?,
        );
        if change.position.is_some_and(|p| !(0..=100_000).contains(&p)) {
            return Err(invalid());
        }
        let id = if let Some(id) = change.id {
            let old: String =
                sqlx::query_scalar("SELECT url FROM bookmarks WHERE id=$1 FOR UPDATE")
                    .bind(id)
                    .fetch_optional(tx.connection())
                    .await?
                    .ok_or(GONE)?;
            if name.as_deref() == Some("") {
                name = Some(named(&url.clone().map_or_else(|| address(&old), Ok)?));
            }
            id
        } else {
            let url = url.as_ref().ok_or(ADDRESS)?;
            if name.as_deref().is_none_or(str::is_empty) {
                name = Some(named(url));
            }
            sqlx::query_scalar(
                "INSERT INTO bookmarks(user_id,url,name) VALUES(lumen_uid(),$1,$2) RETURNING id",
            )
            .bind(url.as_str())
            .bind(name.as_deref())
            .fetch_one(tx.connection())
            .await?
        };
        // A new address is unchecked again; a sentence carries the time it was written.
        let row = sqlx::query_scalar::<_, SqlJson<Value>>(
            "UPDATE bookmarks SET url=coalesce($2,url),name=coalesce($3,name),group_name=coalesce($4,group_name),position=coalesce($5,position),note=coalesce($6,note),noted=CASE WHEN $6::text IS NULL THEN noted WHEN $6<>'' THEN clock_timestamp() END,state=CASE WHEN $2<>url THEN 'unchecked' ELSE state END,title=CASE WHEN $2<>url THEN '' ELSE title END,checked=CASE WHEN $2<>url THEN NULL ELSE checked END,deleted=CASE WHEN $7::boolean IS NULL THEN deleted WHEN $7 THEN coalesce(deleted,clock_timestamp()) END WHERE id=$1 RETURNING to_jsonb(bookmarks)",
        )
        .bind(id)
        .bind(url.as_ref().map(reqwest::Url::as_str))
        .bind(name)
        .bind(group)
        .bind(change.position)
        .bind(note)
        .bind(change.trashed)
        .fetch_one(tx.connection())
        .await?;
        tiles.push(tile(row));
    }
    Ok(tiles)
}

/// The origins the server may ask for this account; `None` is any, and only the administration has that:
/// what its person puts on a tile may be checked. Every other account keeps the rule of its services, the
/// approved targets with the ones the host manages.
async fn reach(tx: &mut RequestTransaction) -> Result<Option<HashSet<String>>, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let admin: bool = sqlx::query_scalar("SELECT admin FROM users WHERE id=lumen_uid()")
        .fetch_one(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if admin {
        return Ok(None);
    }
    crate::service_config::allowed(tx).await.map(Some)
}

/// One `GET` without a login. `unchecked` where the server does not ask: itself, a link-local address or a
/// name it cannot resolve. No answer or a gateway error is `silent`; any other answer is one. A redirect is
/// followed only on the same host. The certificate is not verified: only the title is taken from the answer,
/// and services at home often sign their own.
async fn probe(address: &str) -> (&'static str, String) {
    let unasked = ("unchecked", String::new());
    let silent = ("silent", String::new());
    let Ok(url) = reqwest::Url::parse(address) else {
        return unasked;
    };
    let (Some(host), Some(port)) = (url.host_str(), url.port_or_known_default()) else {
        return unasked;
    };
    let bare = host.trim_start_matches('[').trim_end_matches(']');
    let Ok(addresses) = crate::service_config::addresses(bare, port).await else {
        return unasked;
    };
    let _ = rustls::crypto::ring::default_provider().install_default();
    let same = host.to_owned();
    let Ok(client) = reqwest::Client::builder()
        .no_proxy()
        .retry(reqwest::retry::never())
        .tls_danger_accept_invalid_certs(true)
        .resolve_to_addrs(bare, &addresses)
        .redirect(reqwest::redirect::Policy::custom(move |attempt| {
            if attempt.url().host_str() == Some(same.as_str()) && attempt.previous().len() <= 3 {
                attempt.follow()
            } else {
                attempt.stop()
            }
        }))
        .timeout(WAIT)
        .build()
    else {
        return unasked;
    };
    let Ok(mut reply) = client.get(url).send().await else {
        return silent;
    };
    if matches!(reply.status().as_u16(), 502..=504) {
        return silent;
    }
    let mut page = Vec::new();
    while page.len() < PAGE
        && let Ok(Some(chunk)) = reply.chunk().await
    {
        page.extend_from_slice(&chunk[..chunk.len().min(PAGE - page.len())]);
    }
    let title = crate::infrastructure_probe::title(&page);
    ("answers", title.unwrap_or_default())
}

type Answer = (Value, &'static str, String);

/// What each tile's address says now, asked side by side; one outside `reach` is not asked.
// 64 at a time and no memory of fresh answers; with some hundred silent addresses Lumen's read
// runs into the 20 seconds of a tool call. Then keep answers for a minute.
async fn ask(tiles: Vec<Value>, reach: Option<HashSet<String>>) -> Vec<Answer> {
    let tiles: Vec<(Value, bool)> = tiles
        .into_iter()
        .map(|tile| {
            let within = reach.as_ref().is_none_or(|approved| {
                reqwest::Url::parse(tile["url"].as_str().unwrap_or_default())
                    .is_ok_and(|url| approved.contains(&url.origin().ascii_serialization()))
            });
            (tile, within)
        })
        .collect();
    futures_util::stream::iter(tiles)
        .map(|(tile, within)| async move {
            let (state, title) = if within {
                probe(tile["url"].as_str().unwrap_or_default()).await
            } else {
                ("unchecked", String::new())
            };
            (tile, state, title)
        })
        .buffer_unordered(64)
        .collect()
        .await
}

/// Keeps the answers of the addresses that did not change meanwhile.
async fn record(tx: &mut RequestTransaction, answers: Vec<Answer>) -> Result<(), ApiError> {
    for (tile, state, title) in answers {
        sqlx::query(
            "UPDATE bookmarks SET state=$3,title=$4,checked=CASE WHEN $3<>'unchecked' THEN clock_timestamp() END WHERE id=$1::uuid AND url=$2",
        )
        .bind(tile["id"].as_str())
        .bind(tile["url"].as_str())
        .bind(state)
        .bind(title)
        .execute(tx.connection())
        .await?;
    }
    Ok(())
}

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    let tiles = rows(&mut tx, false).await?;
    let trash = rows(&mut tx, true).await?;
    tx.commit().await?;
    Ok(Json(json!({"tiles": tiles, "trash": trash})))
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let scope = Scope::Area("tasks");
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 256 * 1024, Some(scope), "tasks").await?;
    let changes = changes(value)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    let tiles = apply(&mut tx, changes).await?;
    tx.commit().await?;
    Ok(Json(json!({"tiles": tiles})))
}

/// The open page asks: every tile outside the trash, with no transaction held while the addresses answer.
pub(crate) async fn check(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let begin = || db.begin(&headers, &Method::POST, Scope::Area("tasks"));
    let mut tx = begin().await?;
    let tiles = rows(&mut tx, false).await?;
    let reach = reach(&mut tx).await?;
    tx.commit().await?;
    let answers = ask(tiles, reach).await;
    let mut tx = begin().await?;
    record(&mut tx, answers).await?;
    let tiles = rows(&mut tx, false).await?;
    tx.commit().await?;
    Ok(Json(json!({"tiles": tiles})))
}

/// `lumen_bookmarks_read` and `lumen_bookmarks_save`, in every run by the person's rights.
pub(crate) async fn tool(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(database).await?;
    if call.name == "lumen_bookmarks_save" {
        let changes = changes(call.arguments.clone())?;
        // A run nobody watches records what it saw and changes nothing else.
        let sentences = changes.iter().all(|change| {
            matches!(
                change,
                Change {
                    id: Some(_),
                    note: Some(_),
                    url: None,
                    name: None,
                    group: None,
                    position: None,
                    trashed: None,
                }
            )
        });
        if !call.watched() && !sentences {
            return Err(SENTENCES);
        }
        let mut tiles = apply(&mut call.request, changes).await?;
        call.finish().await?;
        // This answer carries no web text: what a page calls itself comes only from a read.
        for tile in &mut tiles {
            if let Some(tile) = tile.as_object_mut() {
                tile.remove("title");
            }
        }
        return Ok(json!({"tiles": tiles}));
    }
    let Reading { trashed } =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let mut tiles = rows(&mut call.request, trashed).await?;
    if !trashed {
        // The addresses answer while no lock is held on the task.
        let reach = reach(&mut call.request).await?;
        let asked = async { Ok(ask(tiles, reach).await) };
        let (again, answers) = crate::tool::unlocked(database, call, proof, asked).await?;
        call = again;
        record(&mut call.request, answers).await?;
        tiles = rows(&mut call.request, false).await?;
    }
    call.finish().await?;
    Ok(json!({"tiles": tiles}))
}
