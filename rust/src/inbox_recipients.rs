//! Private address suggestions use completed contact snapshots and current mail accounts.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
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
fn addresses(raw: &str) -> Vec<(String, String)> {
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
pub(crate) struct Search {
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
struct Candidate {
    name: String,
    email: String,
    source: &'static str,
    favorite: bool,
}

pub(crate) async fn suggest(
    State(db): State<Database>,
    Query(input): Query<Search>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET).await?;
    let value = suggest_in(&mut tx, input.query).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn suggest_in(
    tx: &mut crate::access::RequestTransaction,
    query: String,
) -> Result<Value, ApiError> {
    let (needle, pattern) = needle(Search { query })?;
    let mut contacts:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT payload FROM inbox_contacts WHERE NOT coalesce((payload->>'trashed')::boolean,false) AND concat_ws(' ',payload->>'name',payload->>'email') ILIKE $1 ORDER BY (payload->>'favorite')::boolean DESC,updated DESC,id LIMIT 30").bind(&pattern).fetch_all(tx.connection()).await?;
    contacts.extend(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT c.payload FROM inbox_provider_contacts c JOIN inbox_contact_sources s ON s.account_id=c.account_id AND s.complete_id=c.scan_id JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email') ILIKE $1 ORDER BY c.payload->>'name',c.id LIMIT 30").bind(&pattern).fetch_all(tx.connection()).await?);
    let own: HashSet<String> =
        sqlx::query_scalar::<_, String>("SELECT address FROM mail_accounts WHERE NOT revoked")
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .map(|v| folded(&v))
            .collect();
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
            name: name(text(&row.0, "name")),
            email: text(&row.0, "email").to_owned(),
            source: "contact",
            favorite: row.0["favorite"] == true,
        })
        .chain(known)
    {
        let key = folded(&item.email);
        if crate::inbox_identity::address(&item.email).is_ok()
            && !own.contains(&key)
            && folded(&format!("{} {}", item.name, item.email)).contains(&needle)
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
    groups.extend(
        found
            .into_iter()
            .map(|item| json!({"name":item.name,"email":item.email,"source":item.source})),
    );
    groups.truncate(10);
    Ok(json!(groups))
}

pub(crate) async fn discovered(
    State(db): State<Database>,
    Query(input): Query<Search>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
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
    let cached:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'payload',c.payload,'title',a.title) FROM inbox_provider_contacts c JOIN inbox_contact_sources s ON s.account_id=c.account_id AND s.complete_id=c.scan_id JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email',c.payload->>'organization') ILIKE $1 ORDER BY c.payload->>'name',c.id LIMIT 201").bind(&pattern).fetch_all(tx.connection()).await?;
    let recent:Vec<(Uuid,Option<String>)>=sqlx::query_as("SELECT m.id,m.metadata->>'sender' FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.metadata->>'sender' ILIKE $1 ORDER BY m.updated DESC,m.id LIMIT 600").bind(&pattern).fetch_all(tx.connection()).await?;
    let mut found = vec![];
    let mut indices: HashMap<String, usize> = HashMap::new();
    for row in &cached {
        let email = text(&row.0["payload"], "email");
        let key = folded(email);
        if !own.contains(&key) {
            let mut value = row.0["payload"].as_object().cloned().ok_or_else(invalid)?;
            value.insert("id".into(), row.0["id"].clone());
            value.insert("source".into(), json!("google"));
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
