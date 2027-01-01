//! Private address suggestions use her address book, a paired one's snapshot, her mail and, from three characters,
//! the MCP connection she chose for contacts (`service_client`). That one is asked live and nothing of it is kept.
use crate::{
    access::{Database, RequestTransaction},
    account_sign_in,
    api::{ApiError, invalid},
    mail_oauth::Store,
    service_client,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use caseless::Caseless;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    cmp::Reverse,
    collections::{HashMap, HashSet},
};
use uuid::Uuid;

fn folded(text: &str) -> String {
    text.chars().default_case_fold().collect()
}
fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}
fn name(raw: &str) -> String {
    raw.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(200)
        .collect()
}
pub(crate) fn addresses(raw: &str) -> Vec<(String, String)> {
    let raw = format!("To: {}\r\n\r\n", raw.replace(['\r', '\n'], " "));
    let Some(parsed) = mail_parser::MessageParser::new().parse(raw.as_bytes()) else {
        return vec![];
    };
    parsed
        .to()
        .map(|list| {
            list.mailboxes()
                .filter_map(|address| {
                    let email = address.address()?;
                    crate::inbox_identity::address(email).ok()?;
                    Some((name(address.name().unwrap_or_default()), email.to_owned()))
                })
                .collect()
        })
        .unwrap_or_default()
}
#[derive(Default, Deserialize)]
pub struct Search {
    #[serde(default)]
    query: String,
}
fn needle(input: Search) -> Result<(String, String), ApiError> {
    if input.query.chars().count() > 200 {
        return Err(invalid());
    }
    let needle = folded(input.query.trim());
    let pattern = format!(
        "%{}%",
        needle
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    Ok((needle, pattern))
}
/// The tool a connection must offer to suggest addresses.
const TOOL: &str = "search_contacts";
/// Google does not document a daily amount for contacts, so it is asked sparingly: from this length only.
const FROM: usize = 3;
pub(crate) const SIGN_IN: ApiError = ApiError(
    StatusCode::FAILED_DEPENDENCY,
    "Deine Google-Kontakte brauchen eine neue Anmeldung",
);

/// An error of the connection as this request's: the app reads 401, 403, 404 and 409 as something about itself.
pub(crate) fn trouble(error: ApiError) -> ApiError {
    match error.0 {
        StatusCode::NOT_FOUND | StatusCode::CONFLICT => {
            ApiError(StatusCode::FAILED_DEPENDENCY, error.1)
        }
        StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => {
            ApiError(StatusCode::BAD_GATEWAY, error.1)
        }
        _ => error,
    }
}

/// Before a connection is saved as the one for contacts: it has to offer the search.
pub(crate) async fn searches(db: &Database, user: Uuid, service: Uuid) -> Result<(), ApiError> {
    let mut connection = service_client::connect(db, user, service)
        .await
        .map_err(trouble)?;
    if connection
        .tools()
        .await
        .map_err(trouble)?
        .iter()
        .any(|tool| tool["name"] == TOOL)
    {
        return Ok(());
    }
    Err(ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Dieser Verbindung fehlt das Werkzeug zum Suchen von Kontakten (search_contacts).",
    ))
}

/// The connection chosen for contacts, as far as it is read before asking it.
pub(crate) struct Chosen {
    service: Uuid,
    cipher: String,
    ended: bool,
    read_check: Value,
    own: HashSet<String>,
}

/// What a search of `query` goes out to: nothing for a short text or where no connection is chosen.
pub(crate) async fn chosen(
    tx: &mut RequestTransaction,
    query: &str,
) -> Result<Option<Chosen>, ApiError> {
    if query.trim().chars().count() < FROM {
        return Ok(None);
    }
    selected(tx).await
}

async fn selected(tx: &mut RequestTransaction) -> Result<Option<Chosen>, ApiError> {
    let row: Option<(Uuid, String, bool, Value)> = sqlx::query_as("SELECT s.id,s.config_cipher,lumen_sign_in_ended(s.id,'contacts'),coalesce(p.read_check,'null'::jsonb) FROM inbox_preferences p JOIN service_access s ON s.id=p.contact_service_id WHERE p.owner_id=lumen_uid() AND s.user_id=lumen_uid() AND NOT s.revoked")
        .fetch_optional(tx.connection())
        .await?;
    let Some((service, cipher, ended, read_check)) = row else {
        return Ok(None);
    };
    let own = own_addresses(tx).await?;
    Ok(Some(Chosen {
        service,
        cipher,
        ended,
        read_check,
        own,
    }))
}

/// The first page of the same address search, without a filter or a local copy.
pub(crate) async fn page(db: &Database, user: Uuid, id: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let chosen = selected(&mut tx)
        .await?
        .filter(|v| v.service == id)
        .ok_or(SIGN_IN)?;
    tx.commit().await?;
    match ask(db, user, chosen, "").await? {
        Connected::Found(_) => Ok(()),
        Connected::SignIn(_) => Err(SIGN_IN),
    }
}

pub(crate) enum Connected {
    /// Who the connection knows, as name and address.
    Found(Vec<(String, String)>),
    /// She has to sign this connection in anew; told once, and not asked again until she does.
    SignIn(Uuid),
}

/// Asks the chosen connection. No transaction is open meanwhile.
pub(crate) async fn ask(
    db: &Database,
    user: Uuid,
    chosen: Chosen,
    query: &str,
) -> Result<Connected, ApiError> {
    let service = chosen.service;
    let result = search(db, user, &chosen, query).await;
    match &result {
        Err(error) => {
            crate::account_read::failed(
                db,
                user,
                Store::Contacts,
                service,
                &chosen.read_check,
                error,
            )
            .await
        }
        Ok(Connected::SignIn(_)) => {
            crate::account_read::failed(
                db,
                user,
                Store::Contacts,
                service,
                &chosen.read_check,
                &SIGN_IN,
            )
            .await
        }
        Ok(Connected::Found(_)) if chosen.read_check["state"] != "ok" => {
            let mut tx = db.mcp_actor(user).await?;
            crate::account_read::recovered(
                &mut tx,
                Store::Contacts,
                service,
                &chosen.read_check,
                Some(json!({"state":"ok"})),
            )
            .await?;
            tx.commit().await?;
        }
        _ => {}
    }
    result
}

async fn search(
    db: &Database,
    user: Uuid,
    chosen: &Chosen,
    query: &str,
) -> Result<Connected, ApiError> {
    if chosen.ended {
        return Ok(Connected::SignIn(chosen.service));
    }
    let answer = async {
        let mut connection = service_client::reader(db, user, chosen.service).await?;
        let answer = connection
            .ask(TOOL, json!({"query":query.trim(),"maxResults":10}))
            .await?;
        // A service without a structured answer says the same as JSON text.
        let text = answer.text();
        answer
            .data
            .or_else(|| serde_json::from_str(&text).ok())
            .filter(Value::is_object)
            .ok_or(ApiError(
                StatusCode::BAD_GATEWAY,
                "Google hat eine Antwort geliefert, die Lumen nicht versteht.",
            ))
    }
    .await;
    let data = match answer {
        Ok(data) => data,
        Err(error) if crate::mcp_oauth_tokens::refused(&error) => {
            account_sign_in::ended(db, user, Store::Contacts, chosen.service, &chosen.cipher).await;
            return Ok(Connected::SignIn(chosen.service));
        }
        Err(error) => return Err(trouble(error)),
    };
    let mut seen = HashSet::new();
    Ok(Connected::Found(
        data["results"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|row| {
                let email = text(row, "email").trim();
                crate::inbox_identity::address(email).ok()?;
                let key = folded(email);
                (!chosen.own.contains(&key) && seen.insert(key))
                    .then(|| (name(text(row, "name")), email.to_owned()))
            })
            .collect(),
    ))
}

pub async fn own_addresses(tx: &mut RequestTransaction) -> Result<HashSet<String>, ApiError> {
    Ok(
        sqlx::query_scalar::<_, String>("SELECT address FROM mail_accounts WHERE NOT revoked")
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .map(|v| folded(&v))
            .collect(),
    )
}

/// What the connection adds to the suggestions of `/inbox/recipients`: the app shows those at once and this behind.
pub async fn connected(
    State(db): State<Database>,
    Query(input): Query<Search>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    needle(Search {
        query: input.query.clone(),
    })?;
    // A sign-in renewed for this search is stored even where the page stops waiting.
    crate::telemetry::owned_request(async move {
        let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET).await?;
        let user = tx.session.id;
        let chosen = chosen(&mut tx, &input.query).await?;
        tx.commit().await?;
        let Some(chosen) = chosen else {
            return Ok(json!({"items":[]}));
        };
        Ok(match ask(&db, user, chosen, &input.query).await? {
            Connected::SignIn(service) => json!({"items":[],"sign_in":service}),
            Connected::Found(found) => json!({"items":found
                .into_iter()
                .map(|(name, email)| json!({"name":name,"email":email,"source":"google"}))
                .collect::<Vec<_>>()}),
        })
    })
    .await
    .map(Json)
}

/// She signed a connection in anew: what was noted about its ended sign-in goes.
pub(crate) async fn signed_in(db: &Database, user: Uuid, service: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    account_sign_in::clear(&mut tx, Store::Contacts, service).await?;
    if crate::inbox_preferences::contact_service(&mut tx).await? == Some(service) {
        crate::account_read::start(db, tx, &[(Store::Contacts, service)]).await
    } else {
        Ok(tx.commit().await?)
    }
}

struct Candidate {
    /// Of a contact of hers: what is kept of this answer loses the words with it (`purge/receipts.rs`).
    contact: Value,
    name: String,
    email: String,
    source: &'static str,
    favorite: bool,
}

pub async fn suggest(
    State(db): State<Database>,
    Query(input): Query<Search>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET).await?;
    let value = suggest_in(&mut tx, input.query, Vec::new()).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn suggest_in(
    tx: &mut RequestTransaction,
    query: String,
    connected: Vec<(String, String)>,
) -> Result<Value, ApiError> {
    let (needle, pattern) = needle(Search { query })?;
    let mut contacts:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT payload||jsonb_build_object('id',id) FROM inbox_contacts WHERE NOT coalesce((payload->>'trashed')::boolean,false) AND concat_ws(' ',payload->>'name',payload->>'email') ILIKE $1 ORDER BY (payload->>'favorite')::boolean DESC,updated DESC,id LIMIT 30").bind(&pattern).fetch_all(tx.connection()).await?;
    contacts.extend(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT c.payload FROM inbox_provider_contacts c JOIN inbox_contact_sources s ON s.account_id=c.account_id AND s.complete_id=c.scan_id JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked AND a.preferences ? 'bridge' WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email') ILIKE $1 ORDER BY c.payload->>'name',c.id LIMIT 30").bind(&pattern).fetch_all(tx.connection()).await?);
    let own = own_addresses(tx).await?;
    let recent:Vec<String>=sqlx::query_scalar("SELECT concat_ws(', ',m.metadata->>'sender',m.metadata->>'to',m.metadata->>'cc') FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE concat_ws(' ',m.metadata->>'sender',m.metadata->>'to',m.metadata->>'cc') ILIKE $1 ORDER BY m.updated DESC,m.id LIMIT 200").bind(&pattern).fetch_all(tx.connection()).await?;
    let sent:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('recipients',d.recipients,'cc',d.details->'cc','bcc',d.details->'bcc') FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id AND NOT a.revoked WHERE d.state='accepted' ORDER BY d.created DESC,d.id LIMIT 100").fetch_all(tx.connection()).await?;
    let prefs: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT payload FROM inbox_preferences")
        .fetch_optional(tx.connection())
        .await?;
    let mut usage: HashMap<String, usize> = HashMap::new();
    let mut recent_rank: HashMap<String, i64> = HashMap::new();
    let mut known = vec![];
    let mut remember = |raw: &str, index: usize| {
        for (name, email) in addresses(raw) {
            let key = folded(&email);
            *usage.entry(key.clone()).or_default() += 1;
            recent_rank.entry(key).or_insert(index as i64);
            known.push(Candidate {
                contact: Value::Null,
                name,
                email,
                source: "mail",
                favorite: false,
            });
        }
    };
    for (index, row) in sent.iter().enumerate() {
        let raw = ["recipients", "cc", "bcc"]
            .iter()
            .flat_map(|key| row.0[*key].as_array().into_iter().flatten())
            .filter_map(Value::as_str)
            .collect::<Vec<_>>()
            .join(", ");
        remember(&raw, index);
    }
    for (index, raw) in recent.iter().enumerate() {
        remember(raw, 100 + index);
    }
    let mut found = vec![];
    let mut seen = HashSet::new();
    for item in contacts
        .iter()
        .map(|row| Candidate {
            contact: row.0["id"].clone(),
            name: name(text(&row.0, "name")),
            email: text(&row.0, "email").to_owned(),
            source: "contact",
            favorite: row.0["favorite"] == true,
        })
        .chain(connected.into_iter().map(|(name, email)| Candidate {
            contact: Value::Null,
            name,
            email,
            source: "google",
            favorite: false,
        }))
        .chain(known)
    {
        let key = folded(&item.email);
        if crate::inbox_identity::address(&item.email).is_ok()
            && !own.contains(&key)
            // The connection has already matched, also by what is not in name and address.
            && (item.source == "google"
                || folded(&format!("{} {}", item.name, item.email)).contains(&needle))
            && seen.insert(key)
        {
            found.push(item);
        }
    }
    found.sort_by_cached_key(|item| {
        let email = folded(&item.email);
        let name = folded(&item.name);
        (
            !item.favorite,
            !email.starts_with(&needle),
            !name.starts_with(&needle),
            Reverse(*usage.get(&email).unwrap_or(&0)),
            *recent_rank.get(&email).unwrap_or(&-1),
            name,
        )
    });
    let mut groups: Vec<Value> = prefs
        .as_ref()
        .and_then(|p| p.0["recipient_groups"].as_array())
        .into_iter()
        .flatten()
        .filter(|g| folded(text(g, "name")).contains(&needle))
        .map(|g| json!({"name":g["name"],"email":"","emails":g["emails"],"source":"group"}))
        .collect();
    groups.sort_by_cached_key(|g| {
        let name = folded(text(g, "name"));
        (!name.starts_with(&needle), name)
    });
    groups.extend(found.into_iter().map(|item| {
        let mut row = json!({"name":item.name,"email":item.email,"source":item.source});
        if item.contact.is_string() {
            row["contact_id"] = item.contact;
        }
        row
    }));
    groups.truncate(10);
    Ok(json!(groups))
}

pub async fn discovered(
    State(db): State<Database>,
    Query(input): Query<Search>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (needle, pattern) = needle(input)?;
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET).await?;
    let mut own: HashSet<String> =
        sqlx::query_scalar::<_, String>("SELECT address FROM mail_accounts WHERE NOT revoked")
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .map(|v| folded(&v))
            .collect();
    own.extend(
        sqlx::query_scalar::<_, String>("SELECT payload->>'email' FROM inbox_contacts")
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .map(|v| folded(&v)),
    );
    let cached:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'payload',c.payload,'source',a.preferences->'bridge'->>'provider','title',a.title) FROM inbox_provider_contacts c JOIN inbox_contact_sources s ON s.account_id=c.account_id AND s.complete_id=c.scan_id JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked AND a.preferences ? 'bridge' WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email',c.payload->>'organization') ILIKE $1 ORDER BY c.payload->>'name',c.id LIMIT 201").bind(&pattern).fetch_all(tx.connection()).await?;
    let recent:Vec<(Uuid,Option<String>)>=sqlx::query_as("SELECT m.id,m.metadata->>'sender' FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.metadata->>'sender' ILIKE $1 ORDER BY m.updated DESC,m.id LIMIT 600").bind(&pattern).fetch_all(tx.connection()).await?;
    let mut found = vec![];
    let mut indices: HashMap<String, usize> = HashMap::new();
    for row in &cached {
        let email = text(&row.0["payload"], "email");
        let key = folded(email);
        if !own.contains(&key) {
            let mut value = row.0["payload"].as_object().cloned().ok_or_else(invalid)?;
            value.insert("id".into(), row.0["id"].clone());
            value.insert("source".into(), row.0["source"].clone());
            value.insert("source_title".into(), row.0["title"].clone());
            let value = Value::Object(value);
            if let Some(index) = indices.get(&key) {
                found[*index] = value;
            } else {
                indices.insert(key, found.len());
                found.push(value);
            }
        }
    }
    for (reference, sender) in &recent {
        for (name, email) in addresses(sender.as_deref().unwrap_or_default()) {
            let key = folded(&email);
            if own.contains(&key)
                || indices.contains_key(&key)
                || !folded(&format!("{name} {email}")).contains(&needle)
            {
                continue;
            }
            let id = Uuid::new_v5(&tx.session.id, format!("correspondent:{key}").as_bytes());
            indices.insert(key, found.len());
            found.push(json!({"id":id,"name":if name.is_empty(){email.clone()}else{name},"email":email,"source":"mail","reference_id":reference}));
        }
    }
    let limited = cached.len() > 200 || recent.len() == 600 || found.len() > 200;
    found.truncate(200);
    tx.commit().await?;
    Ok(Json(json!({"items":found,"limited":limited})))
}
