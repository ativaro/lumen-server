//! Separately consented contact snapshots never replace personal address-book records.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::BTreeMap, time::Duration};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Kontaktabgleich inzwischen geändert. Bitte neu laden.",
);
fn failed() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Google-Kontakte konnten nicht gelesen werden. Lesefreigabe und aktivierte People API prüfen; keine eigenen Kontakte wurden geändert.",
    )
}
fn denied() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Ungültige Zuordnung des Kontaktzugangs. Kontakte erneut verbinden.",
    )
}

async fn account(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision,'auth_provider',auth_provider,'oauth_subject',oauth_subject) FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    Ok(row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Mailkonto nicht gefunden."))?
        .0)
}
async fn source_state(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<Option<Value>, ApiError> {
    let sql = if write {
        "SELECT to_jsonb(s) FROM inbox_contact_sources s WHERE account_id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(s) FROM inbox_contact_sources s WHERE account_id=$1"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    Ok(row.map(crate::drive::public_row))
}
fn public(row: Option<&Value>) -> Value {
    json!({"connected":row.is_some(),"revision":row.map_or(json!(0),|r|r["revision"].clone()),"pending":row.is_some_and(|r|r["page_token"].as_str().is_some_and(|s|!s.is_empty())),"scanned":row.map_or(json!(0),|r|r["scanned"].clone()),"synced":row.map_or(Value::Null,|r|r["synced"].clone())})
}
pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::inbox_oauth::begin(&db, &headers, &Method::GET, &uri).await?;
    account(&mut tx, id).await?;
    let row = source_state(&mut tx, id, false).await?;
    tx.commit().await?;
    Ok(Json(public(row.as_ref())))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Revision {
    revision: i64,
}
pub(crate) async fn disconnect(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    Query(body): Query<Revision>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    if body.revision < 1 {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::DELETE).await?;
        account(&mut tx, id).await?;
        let row = source_state(&mut tx, id, true).await?.ok_or(CHANGED)?;
        if row["revision"] != body.revision {
            return Err(CHANGED);
        }
        sqlx::query("DELETE FROM inbox_provider_contacts WHERE account_id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        sqlx::query("DELETE FROM inbox_contact_sources WHERE account_id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        Ok(json!({"ok":true}))
    })
    .await
    .map(Json)
}

async fn token_with<F>(
    tx: &mut RequestTransaction,
    source: &Value,
    account: &Value,
    exchange: F,
) -> Result<String, ApiError>
where
    F: std::ops::AsyncFnOnce(&Value, &str, &str, &str, &str) -> Result<Value, ApiError>,
{
    let mut cfg = service_config::decrypt(source["config_cipher"].as_str().ok_or_else(denied)?)?;
    let (client, secret, tenant) = crate::mail_oauth::registration("google")?;
    if account["auth_provider"] != "google"
        || cfg["account_id"] != account["id"]
        || cfg["user_id"] != json!(tx.session.id)
        || cfg["purpose"] != "contacts"
        || cfg["subject"] != account["oauth_subject"]
        || cfg["client_id"] != client
    {
        return Err(denied());
    }
    if cfg["expires_at"]
        .as_f64()
        .filter(|v| v.is_finite())
        .ok_or_else(denied)?
        < jiff::Timestamp::now().as_millisecond() as f64 / 1000.0 + 90.0
    {
        let update = exchange(
            &cfg,
            &client,
            &secret,
            &tenant,
            crate::inbox_oauth::scope("google", "contacts")?,
        )
        .await?;
        cfg.as_object_mut()
            .ok_or_else(denied)?
            .extend(update.as_object().ok_or_else(denied)?.clone());
        let id =
            Uuid::parse_str(account["id"].as_str().ok_or_else(denied)?).map_err(|_| denied())?;
        sqlx::query("UPDATE inbox_contact_sources SET config_cipher=$1 WHERE account_id=$2")
            .bind(service_config::encrypt(&cfg)?)
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    cfg["access_token"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 32768 && !s.contains(['\r', '\n', '\0']))
        .map(str::to_owned)
        .ok_or_else(denied)
}

struct Client {
    url: reqwest::Url,
    http: reqwest::Client,
}
impl Client {
    async fn new() -> Result<Self, ApiError> {
        let (url, addresses) = service_config::target(
            "https://people.googleapis.com/v1/people/me/connections",
            "https://people.googleapis.com",
            false,
        )
        .await?;
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(20))
            .resolve_to_addrs(url.host_str().ok_or_else(failed)?, &addresses)
            .build()
            .map_err(|_| failed())?;
        Ok(Self { url, http })
    }
    async fn page(
        &self,
        token: &str,
        cursor: Option<&str>,
    ) -> Result<(Vec<Value>, Option<String>), ApiError> {
        let mut url = self.url.clone();
        url.query_pairs_mut()
            .append_pair(
                "personFields",
                "names,emailAddresses,phoneNumbers,organizations",
            )
            .append_pair("pageSize", "100");
        if let Some(cursor) = cursor {
            url.query_pairs_mut().append_pair("pageToken", cursor);
        }
        let response = self
            .http
            .get(url)
            .bearer_auth(token)
            .send()
            .await
            .map_err(|_| failed())?;
        if response.status() != reqwest::StatusCode::OK {
            return Err(failed());
        }
        let mut bytes = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| failed())?;
            if bytes.len() + chunk.len() > 2 * 1024 * 1024 {
                return Err(failed());
            }
            bytes.extend_from_slice(&chunk);
        }
        let mut value = crate::mcp_frames::json(&bytes).map_err(|_| failed())?;
        if !value.is_object() {
            return Err(failed());
        }
        let rows = value
            .as_object_mut()
            .ok_or_else(failed)?
            .remove("connections")
            .unwrap_or_else(|| json!([]));
        let rows = rows
            .as_array()
            .filter(|r| r.len() <= 100)
            .ok_or_else(failed)?
            .clone();
        let next = value
            .get("nextPageToken")
            .filter(|v| !v.is_null())
            .map(|v| {
                v.as_str()
                    .filter(|s| !s.is_empty() && s.chars().count() <= 4000 && Some(*s) != cursor)
                    .map(str::to_owned)
                    .ok_or_else(failed)
            })
            .transpose()?;
        Ok((rows, next))
    }
}
fn people(id: Uuid, values: &[Value]) -> BTreeMap<Uuid, Value> {
    fn first(person: &Value, key: &str, field: &str) -> String {
        person[key]
            .as_array()
            .and_then(|a| a.first())
            .and_then(|v| v[field].as_str())
            .filter(|s| !s.chars().any(|c| c < ' ' && !c.is_whitespace()))
            .map(|s| s.split_whitespace().collect::<Vec<_>>().join(" "))
            .unwrap_or_default()
    }
    let mut result = BTreeMap::new();
    for person in values {
        let Some(resource) = person["resourceName"].as_str() else {
            continue;
        };
        let Some(_) = resource.strip_prefix("people/").filter(|s| {
            !s.is_empty()
                && s.len() <= 480
                && s.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
        }) else {
            continue;
        };
        let Some(emails) = person["emailAddresses"].as_array() else {
            continue;
        };
        for entry in emails.iter().take(10) {
            let Some(email) = entry["value"]
                .as_str()
                .filter(|s| crate::inbox_identity::address(s).is_ok())
            else {
                continue;
            };
            let identity = Uuid::new_v5(
                &id,
                format!("{resource}:{}", email.to_ascii_lowercase()).as_bytes(),
            );
            let name = first(person, "names", "displayName");
            result.insert(identity,json!({"name":if name.is_empty(){email.chars().take(200).collect::<String>()}else{name.chars().take(200).collect::<String>()},"email":email,"organization":first(person,"organizations","name").chars().take(300).collect::<String>(),"phone":first(person,"phoneNumbers","value").chars().take(100).collect::<String>(),"note":"","favorite":false}));
        }
    }
    result
}

async fn sync_with(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
    revision: i64,
    client: Option<&Client>,
) -> Result<Value, ApiError> {
    let mut tx = crate::inbox_preferences::begin(db, headers, &Method::POST).await?;
    let actor = tx.session.id;
    let original = account(&mut tx, id).await?;
    let mut source = source_state(&mut tx, id, true).await?.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Google-Kontakte zuerst ausdrücklich verbinden.",
    ))?;
    if source["revision"] != revision {
        return Err(CHANGED);
    }
    let token = token_with(
        &mut tx,
        &source,
        &original,
        async |cfg, client, secret, tenant, scope| {
            crate::mail_oauth::refresh_for("google", cfg, client, secret, tenant, scope).await
        },
    )
    .await?;
    source["config_cipher"] = json!(
        sqlx::query_scalar::<_, String>(
            "SELECT config_cipher FROM inbox_contact_sources WHERE account_id=$1"
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?
    );
    tx.commit().await?;
    let _guard = db
        .source_read_guard("contacts", actor)
        .await?
        .ok_or(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Ein Kontaktabgleich läuft bereits.",
        ))?;
    let mut check = crate::inbox_preferences::begin(db, headers, &Method::POST).await?;
    let current = account(&mut check, id).await?;
    let still = source_state(&mut check, id, false).await?.ok_or(CHANGED)?;
    if current["revision"] != original["revision"]
        || still["revision"] != source["revision"]
        || still["config_cipher"] != source["config_cipher"]
    {
        return Err(CHANGED);
    }
    check.commit().await?;
    let owned;
    let client = if let Some(client) = client {
        client
    } else {
        owned = Client::new().await?;
        &owned
    };
    let cursor = source["page_token"].as_str().filter(|s| !s.is_empty());
    let (values, next) = client.page(&token, cursor).await?;
    let snapshot = if cursor.is_some() {
        Uuid::parse_str(source["scan_id"].as_str().ok_or_else(failed)?).map_err(|_| failed())?
    } else {
        Uuid::new_v4()
    };
    let pages = if cursor.is_some() {
        source["pages"].as_i64().ok_or_else(failed)? + 1
    } else {
        1
    };
    let scanned = if cursor.is_some() {
        source["scanned"].as_i64().ok_or_else(failed)?
    } else {
        0
    } + values.len() as i64;
    // shortcut: existing snapshot limit is 10,000 people; extend only for a paged-directory use case.
    if next.is_some() && (pages >= 100 || scanned >= 10000) {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Kontaktabgleich auf 10000 Kontakte begrenzt; bisheriger vollständiger Stand bleibt erhalten.",
        ));
    }
    let entries = people(id, &values);
    let mut tx = crate::inbox_preferences::begin(db, headers, &Method::POST).await?;
    let current = account(&mut tx, id).await?;
    let row = source_state(&mut tx, id, true).await?.ok_or(CHANGED)?;
    if current["revision"] != original["revision"]
        || row["revision"] != source["revision"]
        || row["config_cipher"] != source["config_cipher"]
    {
        return Err(CHANGED);
    }
    let (ids, payloads): (Vec<_>, Vec<_>) = entries
        .into_iter()
        .map(|(id, value)| (id, SqlJson(value)))
        .unzip();
    sqlx::query("INSERT INTO inbox_provider_contacts(id,account_id,user_id,scan_id,payload) SELECT entry_id,$3,lumen_uid(),$4,payload FROM unnest($1::uuid[],$2::jsonb[]) AS e(entry_id,payload) ON CONFLICT(id,scan_id) DO UPDATE SET payload=excluded.payload")
        .bind(ids).bind(payloads).bind(id).bind(snapshot).execute(tx.connection()).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_contact_sources SET scan_id=$2,page_token=$3,pages=$4,scanned=$5,complete_id=CASE WHEN $3::text IS NOT NULL THEN complete_id ELSE $2 END,synced=CASE WHEN $3::text IS NOT NULL THEN synced ELSE now() END,revision=revision+1 WHERE account_id=$1 RETURNING to_jsonb(inbox_contact_sources)")
        .bind(id).bind(snapshot).bind(&next).bind(i32::try_from(pages).map_err(|_|failed())?).bind(i32::try_from(scanned).map_err(|_|failed())?).fetch_one(tx.connection()).await?;
    if next.is_none() {
        sqlx::query("DELETE FROM inbox_provider_contacts WHERE account_id=$1 AND scan_id<>$2")
            .bind(id)
            .bind(snapshot)
            .execute(tx.connection())
            .await?;
    }
    let value = public(Some(&crate::drive::public_row(row)));
    tx.commit().await?;
    Ok(value)
}

#[cfg(test)]
mod tests;
pub(crate) async fn sync(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Revision = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let _io = tokio::time::timeout(
            Duration::from_secs(5),
            crate::mail_folders::PROVIDER_IO.acquire(),
        )
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Kontaktabgleich gerade ausgelastet.",
            )
        })?
        .map_err(|_| failed())?;
        tokio::time::timeout(
            Duration::from_secs(40),
            sync_with(&db, &headers, id, body.revision, None),
        )
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Kontaktanbieter antwortet nicht rechtzeitig.",
            )
        })?
    })
    .await
    .map(Json)
}
