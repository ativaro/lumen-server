//! Lumen Bookmarks: a person's start page of bookmarks. The server asks a bookmark's address only while the page
//! is open or while Lumen reads the bookmarks: one `GET` without a login, for whether it answers and what the
//! page calls itself, and for a bookmark without a logo the image the service itself offers (`logos`). There is
//! no timer. For the administration every bookmark may be asked, for every other account only one at an approved
//! service target (`reach`).

use crate::held::Watched as _;
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    body::Body,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use futures_util::StreamExt;
use html5ever::{
    tendril::StrTendril,
    tokenizer::{
        BufferQueue, TagKind, Token, TokenSink, TokenSinkResult, Tokenizer, states::RawKind,
    },
};
use quick_xml::events::Event;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{cell::RefCell, cmp::Reverse, collections::HashSet, sync::Arc};
use uuid::Uuid;

/// Bookmarks one call may save.
const MOST: usize = 50;
/// How long one address may take, and how much of its page is read for the title.
const WAIT: std::time::Duration = std::time::Duration::from_secs(4);
const PAGE: usize = 64 * 1024;
/// The largest logo that is kept (the column of migration 281 holds the same), and how many of the images a
/// page names are tried before `/favicon.ico`.
const LOGO: usize = 512 * 1024;
const NAMED: usize = 3;

const ADDRESS: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Ein Lesezeichen braucht eine Adresse mit http oder https, ohne Benutzername und Kennwort.",
);
const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieses Lesezeichen gibt es nicht.");
const NO_LOGO: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieses Lesezeichen hat kein Logo.");
const NO_SYSTEM: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Dieses System gibt es in deiner Infrastruktur nicht.",
);
const SENTENCES: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "In einem Lauf, dem niemand zuschaut, schreibt Lumen auf Lesezeichen nur Sätze. Lesezeichen anlegen, ändern oder in den Papierkorb legen geht im Gespräch.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Changes {
    tiles: Vec<Change>,
}

/// Without an id a new bookmark; with one, only what is named changes.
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
    /// The id of one of the person's Infrastructure systems the bookmark stands for; empty takes it off.
    system: Option<String>,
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

/// An address a bookmark may carry.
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

/// A bookmark without a name is named after its address: the first label of the host, or the whole IP address.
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
        "title": row["title"], "checked": row["checked"], "logo": !row["icon_type"].is_null(),
        "system": row["system_id"], "trashed": !row["deleted"].is_null()})
}

/// The person's bookmarks, or the ones in the trash.
async fn rows(tx: &mut RequestTransaction, trashed: bool) -> Result<Vec<Value>, ApiError> {
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(b)-'icon' FROM bookmarks b WHERE (deleted IS NOT NULL)=$1 ORDER BY position,created,id",
    )
    .bind(trashed)
    .fetch_all(tx.connection())
    .await?;
    Ok(rows.into_iter().map(tile).collect())
}

/// Saves what each change names, in the caller's transaction: all of the call or none of it.
async fn apply(
    tx: &mut RequestTransaction,
    changes: Vec<Change>,
    personal: bool,
) -> Result<Vec<Value>, ApiError> {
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
        if let Some(system) = change.system.as_deref().filter(|id| !id.is_empty()) {
            let own: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid())",
            )
            .bind(Uuid::parse_str(system).map_err(|_| NO_SYSTEM)?)
            .fetch_one(tx.connection())
            .await?;
            if !own {
                return Err(NO_SYSTEM);
            }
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
        // A new address is unchecked again and has no logo yet; a sentence carries the time it was written.
        let row = sqlx::query_scalar::<_, SqlJson<Value>>(
            "UPDATE bookmarks SET personal_address=CASE WHEN $2::text IS NULL THEN personal_address WHEN $2=url THEN personal_address OR $9 ELSE $9 END,url=coalesce($2,url),name=coalesce($3,name),group_name=coalesce($4,group_name),position=coalesce($5,position),note=coalesce($6,note),noted=CASE WHEN $6::text IS NULL THEN noted WHEN $6<>'' THEN clock_timestamp() END,state=CASE WHEN $2<>url THEN 'unchecked' ELSE state END,title=CASE WHEN $2<>url THEN '' ELSE title END,checked=CASE WHEN $2<>url THEN NULL ELSE checked END,icon=CASE WHEN $2<>url THEN NULL ELSE icon END,icon_type=CASE WHEN $2<>url THEN NULL ELSE icon_type END,deleted=CASE WHEN $7::boolean IS NULL THEN deleted WHEN $7 THEN coalesce(deleted,clock_timestamp()) END,system_id=CASE WHEN $8::text IS NULL THEN system_id ELSE nullif($8,'')::uuid END WHERE id=$1 RETURNING to_jsonb(bookmarks)-'icon'",
        )
        .bind(id)
        .bind(url.as_ref().map(reqwest::Url::as_str))
        .bind(name)
        .bind(group)
        .bind(change.position)
        .bind(note)
        .bind(change.trashed)
        .bind(change.system)
        .bind(personal)
        .fetch_one(tx.connection())
        .await?;
        tiles.push(tile(row));
    }
    Ok(tiles)
}

/// The origins the server may ask for this account; `None` is any, and only the administration has that:
/// what its person puts on a bookmark may be checked. Every other account keeps the rule of its services, the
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

/// What `reach` answers, and whether an address is one of it.
type Reach = Option<HashSet<String>>;
fn within(reach: &Reach, url: &reqwest::Url) -> bool {
    reach
        .as_ref()
        .is_none_or(|approved| approved.contains(&url.origin().ascii_serialization()))
}

/// A logo: the image type read from its bytes, and the bytes.
type Logo = (&'static str, Vec<u8>);

/// The images a page names as its icon, each with its rank, and what its relative addresses count from.
#[derive(Default)]
struct Icons {
    base: Option<String>,
    named: Vec<(u32, String)>,
}
struct Sink(RefCell<Icons>);
impl TokenSink for Sink {
    type Handle = ();
    fn process_token(&self, token: Token, _: u64) -> TokenSinkResult<()> {
        let Token::TagToken(tag) = token else {
            return TokenSinkResult::Continue;
        };
        if tag.kind != TagKind::StartTag {
            return TokenSinkResult::Continue;
        }
        let attribute = |wanted: &str| {
            tag.attrs
                .iter()
                .find(|attribute| &*attribute.name.local == wanted)
                .map(|attribute| attribute.value.trim())
        };
        let mut icons = self.0.borrow_mut();
        match &*tag.name {
            "base" if icons.base.is_none() => icons.base = attribute("href").map(str::to_owned),
            "link" => {
                let rel = attribute("rel").unwrap_or_default().to_ascii_lowercase();
                let touch = rel
                    .split_ascii_whitespace()
                    .any(|rel| rel.starts_with("apple-touch-icon"));
                if (touch || rel.split_ascii_whitespace().any(|rel| rel == "icon"))
                    && let Some(href) = attribute("href").filter(|href| !href.is_empty())
                {
                    let path = href.split(['?', '#']).next().unwrap_or_default();
                    let vector = path.to_ascii_lowercase().ends_with(".svg")
                        || attribute("type")
                            .is_some_and(|kind| kind.eq_ignore_ascii_case("image/svg+xml"));
                    // The widest of `sizes`; without one an Apple touch icon has 180 pixels.
                    let size = attribute("sizes")
                        .unwrap_or_default()
                        .split_ascii_whitespace()
                        .filter_map(|size| size.split(['x', 'X']).next()?.parse::<u32>().ok())
                        .max()
                        .unwrap_or(if touch { 180 } else { 1 });
                    let rank = if vector {
                        u32::MAX
                    } else {
                        size.min(u32::MAX - 1)
                    };
                    icons.named.push((rank, href.to_owned()));
                }
            }
            "script" if !tag.self_closing => {
                return TokenSinkResult::RawData(RawKind::ScriptData);
            }
            "style" if !tag.self_closing => return TokenSinkResult::RawData(RawKind::Rawtext),
            "title" | "textarea" if !tag.self_closing => {
                return TokenSinkResult::RawData(RawKind::Rcdata);
            }
            _ => {}
        }
        TokenSinkResult::Continue
    }
}

/// Where the logo of the page at `at` may be, best first: a vector image, then the largest the page names,
/// and `/favicon.ico` last. Only the same host, never with a login, and only what the account may be asked.
fn logos(page: &[u8], at: &reqwest::Url, reach: &Reach) -> Vec<reqwest::Url> {
    let input = BufferQueue::default();
    input.push_back(StrTendril::from_slice(&String::from_utf8_lossy(page)));
    let tokenizer = Tokenizer::new(Sink(RefCell::new(Icons::default())), Default::default());
    let _ = tokenizer.feed(&input);
    tokenizer.end();
    let mut icons = tokenizer.sink.0.into_inner();
    icons.named.sort_by_key(|(rank, _)| Reverse(*rank));
    let base = icons.base.and_then(|base| at.join(&base).ok());
    let base = base.as_ref().unwrap_or(at);
    let allowed = |url: &reqwest::Url| {
        matches!(url.scheme(), "http" | "https")
            && url.origin() == at.origin()
            && url.username().is_empty()
            && url.password().is_none()
            && within(reach, url)
    };
    let mut found = Vec::new();
    for url in icons
        .named
        .iter()
        .filter_map(|(_, href)| base.join(href).ok())
    {
        if found.len() < NAMED && allowed(&url) && !found.contains(&url) {
            found.push(url);
        }
    }
    if let Ok(url) = at.join("/favicon.ico")
        && allowed(&url)
        && !found.contains(&url)
    {
        found.push(url);
    }
    found
}

/// Whether the first element of this document is `<svg>`.
fn vector(bytes: &[u8]) -> bool {
    let Ok(text) = std::str::from_utf8(bytes) else {
        return false;
    };
    let mut reader = quick_xml::Reader::from_str(text.trim_start_matches('\u{feff}'));
    loop {
        match reader.read_event() {
            Ok(Event::Start(tag) | Event::Empty(tag)) => {
                return tag.local_name().as_ref() == b"svg";
            }
            Ok(Event::Decl(_) | Event::Comment(_) | Event::PI(_) | Event::DocType(_)) => {}
            Ok(Event::Text(text)) if text.iter().all(u8::is_ascii_whitespace) => {}
            _ => return false,
        }
    }
}

/// The image type of an answer that calls itself an image, read from its bytes: a raster image is served
/// as what it is, whatever raster type it was called; a vector image must be called one.
fn image_type(claimed: &str, bytes: &[u8]) -> Option<&'static str> {
    if claimed == "image/svg+xml" {
        return vector(bytes).then_some("image/svg+xml");
    }
    if !claimed.starts_with("image/") {
        return None;
    }
    match bytes {
        [0x89, b'P', b'N', b'G', b'\r', b'\n', 0x1a, b'\n', ..] => Some("image/png"),
        [0xff, 0xd8, 0xff, ..] => Some("image/jpeg"),
        [b'G', b'I', b'F', b'8', b'7' | b'9', b'a', ..] => Some("image/gif"),
        [
            b'R',
            b'I',
            b'F',
            b'F',
            _,
            _,
            _,
            _,
            b'W',
            b'E',
            b'B',
            b'P',
            ..,
        ] => Some("image/webp"),
        [0, 0, 1, 0, low, high, ..] if (*low, *high) != (0, 0) => Some("image/x-icon"),
        _ => None,
    }
}

/// The first of these addresses that answers with an image of at most `LOGO` bytes.
async fn logo(client: &reqwest::Client, addresses: Vec<reqwest::Url>) -> Option<Logo> {
    'next: for url in addresses {
        let Ok(mut reply) = client.get(url).watched().send().await else {
            continue;
        };
        if reply.status() != StatusCode::OK {
            continue;
        }
        let claimed = reply
            .headers()
            .get("content-type")
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.split(';').next())
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase();
        let mut bytes = Vec::new();
        loop {
            match reply.chunk().await {
                Ok(Some(chunk)) if bytes.len() + chunk.len() <= LOGO => {
                    bytes.extend_from_slice(&chunk)
                }
                Ok(None) => break,
                _ => continue 'next,
            }
        }
        if let Some(kind) = image_type(&claimed, &bytes) {
            return Some((kind, bytes));
        }
    }
    None
}

/// A name on the public web cannot authorize its own resolution to a LAN address.
/// Use a literal the person entered, or the exact origin of their linked service.
fn lan(ip: std::net::IpAddr) -> bool {
    match ip {
        std::net::IpAddr::V4(ip) => ip.is_private(),
        std::net::IpAddr::V6(ip) => ip.is_unique_local(),
    }
}

fn on_link(ip: std::net::IpAddr, interfaces: &[if_addrs::Interface]) -> bool {
    interfaces
        .iter()
        .any(|interface| match (ip, &interface.addr) {
            (std::net::IpAddr::V4(ip), if_addrs::IfAddr::V4(net)) => {
                ip & net.netmask == net.ip & net.netmask
            }
            (std::net::IpAddr::V6(ip), if_addrs::IfAddr::V6(net)) => {
                ip & net.netmask == net.ip & net.netmask
            }
            _ => false,
        })
}

async fn probe(
    tile: &Value,
    wanted: Option<&Reach>,
    interfaces: &[if_addrs::Interface],
) -> (&'static str, String, Option<Logo>) {
    let unasked = ("unchecked", String::new(), None);
    let silent = ("silent", String::new(), None);
    let Ok(url) = address(tile["url"].as_str().unwrap_or_default()) else {
        return unasked;
    };
    let (Some(host), Some(port)) = (url.host_str(), url.port_or_known_default()) else {
        return unasked;
    };
    let bare = host.trim_matches(['[', ']']);
    let Ok(addresses) = crate::service_config::addresses(bare, port).await else {
        return unasked;
    };
    let origin = url.origin();
    let linked = tile["service_origin"].as_str() == Some(&origin.ascii_serialization());
    let local = addresses.iter().all(|addr| {
        lan(addr.ip()) || crate::inbox_images::public(addr.ip()) && on_link(addr.ip(), interfaces)
    });
    let literal = bare.parse::<std::net::IpAddr>().ok();
    if !addresses
        .iter()
        .all(|addr| crate::inbox_images::public(addr.ip()) && !on_link(addr.ip(), interfaces))
        && !(local
            && (linked
                || tile["personal_address"] == true
                    && addresses.iter().all(|addr| Some(addr.ip()) == literal)))
    {
        return unasked;
    }
    let _ = rustls::crypto::ring::default_provider().install_default();
    let mut client = reqwest::Client::builder()
        .no_proxy()
        .retry(reqwest::retry::never())
        .resolve_to_addrs(bare, &addresses)
        .redirect(reqwest::redirect::Policy::custom(move |attempt| {
            if attempt.url().origin() == origin
                && attempt.url().username().is_empty()
                && attempt.url().password().is_none()
                && attempt.previous().len() <= 3
            {
                attempt.follow()
            } else {
                attempt.stop()
            }
        }))
        .timeout(WAIT);
    if local
        && linked
        && let Some(pin) = tile["pin"].as_str()
    {
        let Some(tls) = crate::tls_pin::pinned(pin) else {
            return unasked;
        };
        client = client.tls_backend_preconfigured(tls);
    }
    let Ok(client) = client.build() else {
        return unasked;
    };
    let Ok(mut reply) = client.get(url).watched().send().await else {
        return silent;
    };
    if matches!(reply.status().as_u16(), 502..=504) {
        return silent;
    }
    let at = reply.url().clone();
    let mut page = Vec::new();
    while page.len() < PAGE
        && let Ok(Some(chunk)) = reply.chunk().await
    {
        page.extend_from_slice(&chunk[..chunk.len().min(PAGE - page.len())]);
    }
    let title = crate::infrastructure_probe::title(&page);
    let found = match wanted {
        Some(reach) => tokio::time::timeout(WAIT, logo(&client, logos(&page, &at, reach)))
            .await
            .ok()
            .flatten(),
        None => None,
    };
    ("answers", title.unwrap_or_default(), found)
}

type Answer = (Value, &'static str, String, Option<Logo>);

/// Server-only inputs for a probe. The fingerprint belongs to the owner's active service.
async fn targets(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT jsonb_build_object('id',b.id,'url',b.url,'logo',b.icon_type IS NOT NULL,'personal_address',b.personal_address,'service_origin',a.origin,'system',b.system_id,'pin',s.pin) FROM bookmarks b LEFT JOIN infrastructure_systems s ON s.id=b.system_id AND s.user_id=b.user_id AND NOT s.locked LEFT JOIN service_access a ON a.id=s.service_id AND a.user_id=b.user_id AND NOT a.revoked WHERE b.deleted IS NULL",
    ).fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|r| r.0).collect())
}

/// What each bookmark's address says now, asked side by side; one outside `reach` is not asked.
// 64 at a time and no memory of fresh answers or of a service without a logo, which is asked for
// it again each time; with some hundred silent addresses Lumen's read runs into the 20 seconds of a tool
// call. Then keep answers for a minute.
async fn ask(tiles: Vec<Value>, reach: Reach) -> Vec<Answer> {
    let reach = Arc::new(reach);
    let interfaces = if_addrs::get_if_addrs().ok();
    let tiles: Vec<(Value, bool)> = tiles
        .into_iter()
        .map(|tile| {
            let asked = reach.is_none()
                || reqwest::Url::parse(tile["url"].as_str().unwrap_or_default())
                    .is_ok_and(|url| within(&reach, &url));
            (tile, asked)
        })
        .collect();
    futures_util::stream::iter(tiles)
        .map(|(tile, asked)| {
            let reach = reach.clone();
            let interfaces = interfaces.as_deref();
            async move {
                let (state, title, logo) = if let Some(interfaces) = interfaces.filter(|_| asked) {
                    let wanted = (tile["logo"] != true).then_some(&*reach);
                    probe(&tile, wanted, interfaces).await
                } else {
                    ("unchecked", String::new(), None)
                };
                (tile, state, title, logo)
            }
        })
        .buffer_unordered(64)
        .collect()
        .await
}

/// Keeps the answers of the addresses that did not change meanwhile.
async fn record(tx: &mut RequestTransaction, answers: Vec<Answer>) -> Result<(), ApiError> {
    for (tile, state, title, logo) in answers {
        let (kind, bytes) = logo.unzip();
        sqlx::query(
            "UPDATE bookmarks SET state=$3,title=$4,checked=CASE WHEN $3<>'unchecked' THEN clock_timestamp() END,icon=coalesce($5,icon),icon_type=coalesce($6,icon_type) WHERE id=$1::uuid AND url=$2 AND deleted IS NULL AND personal_address=$7 AND system_id IS NOT DISTINCT FROM $8::text::uuid",
        )
        .bind(tile["id"].as_str())
        .bind(tile["url"].as_str())
        .bind(state)
        .bind(title)
        .bind(bytes)
        .bind(kind)
        .bind(tile["personal_address"] == true)
        .bind(tile["system"].as_str())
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
    let personal = matches!(
        tx.session.device,
        crate::access::Device::Browser | crate::access::Device::Mobile(_)
    );
    let tiles = apply(&mut tx, changes, personal).await?;
    tx.commit().await?;
    Ok(Json(json!({"tiles": tiles})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Purged {
    id: Option<Uuid>,
}

/// Deletes for good what is in the trash: the one bookmark named, else all of it. This is the person's own act on
/// the page; Lumen's tool only moves bookmarks into the trash and back.
pub(crate) async fn purge(
    State(db): State<Database>,
    Query(wanted): Query<Purged>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("tasks"))
        .await?;
    let removed = sqlx::query(
        "DELETE FROM bookmarks WHERE deleted IS NOT NULL AND ($1::uuid IS NULL OR id=$1)",
    )
    .bind(wanted.id)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if removed == 0 && wanted.id.is_some() {
        return Err(GONE);
    }
    tx.commit().await?;
    Ok(Json(json!({"removed": removed})))
}

/// A bookmark's logo for its person, as an image only: opened by itself it runs nothing and loads nothing.
pub(crate) async fn logo_image(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    let (kind, bytes): (String, Vec<u8>) =
        sqlx::query_as("SELECT icon_type,icon FROM bookmarks WHERE id=$1 AND icon IS NOT NULL")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NO_LOGO)?;
    tx.commit().await?;
    Response::builder()
        .header("content-type", kind)
        .header("content-security-policy", "default-src 'none'; sandbox")
        .header("x-content-type-options", "nosniff")
        .body(Body::from(bytes))
        .map_err(|_| NO_LOGO)
}

/// The open page asks: every bookmark outside the trash, with no transaction held while the addresses answer.
pub(crate) async fn check(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let begin = || db.begin(&headers, &Method::POST, Scope::Area("tasks"));
    let mut tx = begin().await?;
    let tiles = targets(&mut tx).await?;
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
                    system: None,
                }
            )
        });
        if !call.watched() && !sentences {
            return Err(SENTENCES);
        }
        let mut tiles = apply(&mut call.request, changes, false).await?;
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
    if !trashed {
        let tiles = targets(&mut call.request).await?;
        // The addresses answer while no lock is held on the task.
        let reach = reach(&mut call.request).await?;
        let asked = async { Ok(ask(tiles, reach).await) };
        let (again, answers) = crate::tool::unlocked(database, call, proof, asked).await?;
        call = again;
        record(&mut call.request, answers).await?;
    }
    let tiles = rows(&mut call.request, trashed).await?;
    call.finish().await?;
    Ok(json!({"tiles": tiles}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_globally_numbered_lan_is_still_local() {
        let interfaces = [if_addrs::Interface {
            name: "test".into(),
            index: None,
            addr: if_addrs::IfAddr::V6(if_addrs::Ifv6Addr {
                ip: "2606:4700::1".parse().unwrap(),
                netmask: "ffff:ffff:ffff:ffff::".parse().unwrap(),
                prefixlen: 64,
                broadcast: None,
            }),
            oper_status: if_addrs::IfOperStatus::Up,
            is_p2p: false,
            #[cfg(windows)]
            adapter_name: String::new(),
        }];
        assert!(on_link("2606:4700::2".parse().unwrap(), &interfaces));
        assert!(!on_link("2606:4700:1::2".parse().unwrap(), &interfaces));
    }

    fn found(page: &str, at: &str, reach: &Reach) -> Vec<String> {
        let at = reqwest::Url::parse(at).unwrap();
        logos(page.as_bytes(), &at, reach)
            .into_iter()
            .map(String::from)
            .collect()
    }

    #[test]
    fn the_vector_image_then_the_largest_of_the_same_host_then_the_favicon() {
        let page = r#"<head><script>"<link rel=icon href=/in-script.png>"</script>
            <link rel="icon" sizes="16x16 32x32" href="small.png">
            <LINK REL="apple-touch-icon-precomposed" HREF="/touch.png">
            <link rel="mask-icon" href="/mask.svg"><link rel="stylesheet" href="/icon.svg">
            <link rel="icon" href="https://cdn.example/logo.svg">
            <link rel="icon" href="//cdn.example/other.svg">
            <link rel="icon" href="http://user:secret@nas.test/login.svg">
            <link rel="icon" href="data:image/svg+xml,<svg/>">
            <link rel="icon" type="image/svg+xml" href="/vector?v=1">
            <link rel="shortcut icon" sizes="any" href="/last.ico">"#;
        assert_eq!(
            found(page, "https://nas.test/app/start", &None),
            [
                "https://nas.test/vector?v=1",
                "https://nas.test/touch.png",
                "https://nas.test/app/small.png",
                "https://nas.test/favicon.ico",
            ]
        );
        // A base may move relative addresses, never to another host.
        let based = |base| format!(r#"<base href="{base}"><link rel=icon href=a.png>"#);
        assert_eq!(
            found(&based("/sub/"), "http://nas.test:8080/", &None),
            [
                "http://nas.test:8080/sub/a.png",
                "http://nas.test:8080/favicon.ico"
            ]
        );
        assert_eq!(
            found(&based("https://cdn.example/"), "http://nas.test/", &None),
            ["http://nas.test/favicon.ico"]
        );
        let page = r#"<link rel=icon href="http://nas.test/down.png"><link rel=icon href="https://nas.test:8443/other.png">"#;
        assert_eq!(
            found(page, "https://nas.test/", &None),
            ["https://nas.test/favicon.ico"]
        );
        // An account with approved targets only is asked there only, also on the same host.
        let reach = Some(HashSet::from(["https://nas.test".to_owned()]));
        let page = r#"<link rel=icon href="http://nas.test/plain.png"><link rel=icon href="https://nas.test:8443/other.png">"#;
        assert_eq!(
            found(page, "https://nas.test/", &reach),
            ["https://nas.test/favicon.ico"]
        );
    }

    #[test]
    fn only_an_answer_that_calls_itself_an_image_and_is_one() {
        let png = b"\x89PNG\r\n\x1a\nrest";
        assert_eq!(image_type("image/png", png), Some("image/png"));
        assert_eq!(image_type("image/x-icon", png), Some("image/png"));
        assert_eq!(
            image_type("image/vnd.microsoft.icon", &[0, 0, 1, 0, 1, 0]),
            Some("image/x-icon")
        );
        assert_eq!(
            image_type("image/jpeg", &[0xff, 0xd8, 0xff, 0]),
            Some("image/jpeg")
        );
        assert_eq!(image_type("image/gif", b"GIF89a.."), Some("image/gif"));
        assert_eq!(
            image_type("image/webp", b"RIFF\0\0\0\0WEBPVP8 "),
            Some("image/webp")
        );
        let svg = "\u{feff}<?xml version=\"1.0\"?>\n<!-- a -->\n<!DOCTYPE svg>\n<svg xmlns=\"http://www.w3.org/2000/svg\"/>";
        assert_eq!(
            image_type("image/svg+xml", svg.as_bytes()),
            Some("image/svg+xml")
        );
        for (claimed, bytes) in [
            ("text/html", &png[..]),
            ("application/octet-stream", &png[..]),
            ("", &png[..]),
            ("image/png", b"<!doctype html><html></html>"),
            ("image/png", svg.as_bytes()),
            ("image/svg+xml", png),
            ("image/svg+xml", b"<!doctype html><html><svg/></html>"),
            ("image/svg+xml", b"text <svg/>"),
            ("image/x-icon", &[0, 0, 1, 0, 0, 0]),
            ("image/png", b""),
        ] {
            assert_eq!(image_type(claimed, bytes), None, "{claimed} {bytes:?}");
        }
    }
}
