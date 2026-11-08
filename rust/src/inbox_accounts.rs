//! Account metadata and edits preserve the existing encrypted credential binding.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) fn public(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    [
        "id",
        "title",
        "address",
        "imap_target",
        "smtp_target",
        "preferences",
        "revision",
        "checked_at",
        "connection_error",
        "auth_provider",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect()
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    crate::api::reject_retired_scope(uri)?;
    Ok(db.begin(headers, method, Scope::Area("inbox")).await?)
}

pub(crate) async fn settings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let (row, cfg) = crate::mail_folders::account(&mut tx, id, false).await?;
    let mut result = public(row);
    result["username"] = cfg["username"].clone();
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
struct Preferences {
    sender_name: String,
    signature: String,
    archive_folder: Option<String>,
    trash_folder: Option<String>,
    sent_folder: Option<String>,
    drafts_folder: Option<String>,
    spam_folder: Option<String>,
}
impl Preferences {
    fn value(&self) -> Result<Value, ApiError> {
        if self.sender_name.chars().count() > 200
            || self.sender_name.contains(['\r', '\n', '\0'])
            || self.signature.chars().count() > 10000
            || self.signature.contains('\0')
        {
            return Err(invalid());
        }
        for value in [
            &self.archive_folder,
            &self.trash_folder,
            &self.sent_folder,
            &self.drafts_folder,
            &self.spam_folder,
        ]
        .into_iter()
        .flatten()
        {
            crate::mail_transport::mailbox_name(value).map_err(|_| invalid())?;
        }
        Ok(
            json!({"sender_name":self.sender_name,"signature":self.signature,"archive_folder":self.archive_folder,"trash_folder":self.trash_folder,"sent_folder":self.sent_folder,"drafts_folder":self.drafts_folder,"spam_folder":self.spam_folder}),
        )
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    revision: i64,
    title: String,
    #[serde(default)]
    preferences: Preferences,
    username: Option<String>,
    password: Option<String>,
    imap_target: Option<Uuid>,
    smtp_target: Option<Uuid>,
}
fn login(value: &str, max: usize) -> Result<(), ApiError> {
    if value.is_empty() || value.chars().count() > max || value.contains(['\r', '\n', '\0']) {
        return Err(invalid());
    }
    Ok(())
}
async fn target(tx: &mut RequestTransaction, id: Uuid, protocol: &str) -> Result<(), ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let allowed: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM mail_targets WHERE id=$1 AND protocol=$2 AND NOT revoked)",
    )
    .bind(id)
    .bind(protocol)
    .fetch_one(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Mailziel ist nicht freigegeben.",
        ));
    }
    Ok(())
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 100000, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Edit = serde_json::from_value(value).map_err(|_| invalid())?;
    let title = body
        .title
        .trim_matches(crate::note_unicode::whitespace)
        .to_owned();
    if body.revision < 1
        || body.title.chars().count() > 100
        || title.is_empty()
        || title.contains('\0')
    {
        return Err(invalid());
    }
    if let Some(value) = &body.username {
        login(value, 300)?;
    }
    if let Some(value) = &body.password {
        login(value, 4000)?;
    }
    let preferences = body.preferences.value()?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::PATCH, &uri).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail-account-edit:{id}")).execute(tx.connection()).await?;
        let (row, mut cfg) = crate::mail_folders::account(&mut tx, id, true).await?;
        if row["revision"].as_i64() != Some(body.revision) { return Err(ApiError(StatusCode::CONFLICT, "Konto inzwischen geändert. Bitte neu laden.")); }
        if row["auth_provider"].as_str().is_some_and(|s| !s.is_empty()) && (body.username.is_some() || body.password.is_some() || body.imap_target.is_some() || body.smtp_target.is_some()) {
            return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, "Anbieterzugang über Wiederverbinden erneuern. Mailserver und Benutzer bleiben beim Anbieter."));
        }
        let old_imap = row["imap_target"].as_str().and_then(|v| v.parse::<Uuid>().ok()).ok_or_else(invalid)?;
        let old_smtp = row["smtp_target"].as_str().and_then(|v| v.parse::<Uuid>().ok()).ok_or_else(invalid)?;
        let imap = body.imap_target.unwrap_or(old_imap);
        let smtp = body.smtp_target.unwrap_or(old_smtp);
        let username = body.username.as_deref().unwrap_or(cfg["username"].as_str().ok_or_else(invalid)?).to_owned();
        if (imap != old_imap || smtp != old_smtp || cfg["username"] != username) && body.password.is_none() { return Err(invalid()); }
        let password = body.password.as_deref().unwrap_or(cfg["password"].as_str().ok_or_else(invalid)?).to_owned();
        target(&mut tx, imap, "imap").await?;
        target(&mut tx, smtp, "smtp").await?;
        cfg["title"] = json!(title);
        cfg["username"] = json!(username);
        cfg["password"] = json!(password);
        cfg["imap_target"] = json!(imap);
        cfg["smtp_target"] = json!(smtp);
        let encrypted = crate::service_config::encrypt(&cfg)?;
        let changed: SqlJson<Value> = sqlx::query_scalar("UPDATE mail_accounts SET title=$2,preferences=$3,config_cipher=$4,imap_target=$5,smtp_target=$6,revision=revision+1,checked_at=NULL,connection_error=false WHERE id=$1 RETURNING to_jsonb(mail_accounts)")
            .bind(id).bind(title).bind(SqlJson(preferences)).bind(encrypted).bind(imap).bind(smtp).fetch_one(tx.connection()).await?;
        let result = public(changed.0);
        tx.commit().await?;
        Ok(Json(result))
    }).await
}
