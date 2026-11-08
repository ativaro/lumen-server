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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NewAccount {
    id: Uuid,
    title: String,
    address: String,
    username: String,
    password: String,
    imap_target: Uuid,
    smtp_target: Uuid,
    store_credentials: bool,
    #[serde(default)]
    preferences: Preferences,
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 100000, Some(Scope::Area("inbox")), "inbox").await?;
    let body: NewAccount = serde_json::from_value(value).map_err(|_| invalid())?;
    if !body.store_credentials
        || body.title.is_empty()
        || body.title.chars().count() > 100
        || body.title.contains('\0')
    {
        return Err(invalid());
    }
    crate::inbox_identity::address(&body.address)?;
    login(&body.username, 300)?;
    login(&body.password, 4000)?;
    let preferences = body.preferences.value()?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;let mut tx=begin(&db,&headers,&Method::POST,&uri).await?;
        let actor=tx.session.id;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail:{actor}")).execute(tx.connection()).await?;
        sqlx::query("SELECT lumen_lock_data_owner(ROW(lumen_uid(),NULL)::lumen_data_owner,true)").execute(tx.connection()).await?;
        target(&mut tx,body.imap_target,"imap").await?;target(&mut tx,body.smtp_target,"smtp").await?;
        let config=json!({"id":body.id,"title":body.title,"address":body.address,"username":body.username,"password":body.password,"imap_target":body.imap_target,"smtp_target":body.smtp_target,"user_id":actor,"data_owner":actor});
        let existing:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(a) FROM mail_accounts a WHERE id=$1 FOR UPDATE").bind(body.id).fetch_optional(tx.connection()).await?;
        if let Some(old)=existing {
            if old.0["revoked"]==true || old.0["preferences"]!=preferences || crate::service_config::decrypt(old.0["config_cipher"].as_str().ok_or_else(invalid)?)?!=config {return Err(ApiError(StatusCode::CONFLICT,"Diese Konto-ID wurde bereits anders verwendet."));}
            let result=public(old.0);tx.commit().await?;return Ok(Json(result));
        }
        let count:i64=sqlx::query_scalar("SELECT count(*) FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked").fetch_one(tx.connection()).await?;
        if count>=10 {return Err(ApiError(StatusCode::CONFLICT,"Maximal zehn Mailkonten."));}
        let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,preferences) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,$3,$4,$5,$6,$7) RETURNING to_jsonb(mail_accounts)")
            .bind(body.id).bind(&body.title).bind(&body.address).bind(crate::service_config::encrypt(&config)?).bind(body.imap_target).bind(body.smtp_target).bind(SqlJson(preferences)).fetch_one(tx.connection()).await?;
        tx.commit().await?;Ok(Json(public(row.0)))
    }).await
}
pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(async move {
        let mut tx=begin(&db,&headers,&Method::DELETE,&uri).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail-account-edit:{id}")).execute(tx.connection()).await?;
        let present:Option<Uuid>=sqlx::query_scalar("SELECT id FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE").bind(id).fetch_optional(tx.connection()).await?;
        if present.is_none(){return Err(ApiError(StatusCode::NOT_FOUND,"Mailkonto nicht gefunden."));}
        sqlx::query("UPDATE mail_accounts SET revoked=true,config_cipher='' WHERE id=$1").bind(id).execute(tx.connection()).await?;
        sqlx::query("DELETE FROM inbox_oauth_tokens WHERE account_id=$1").bind(id).execute(tx.connection()).await?;
        sqlx::query("UPDATE mail_drafts SET state='declined',approved_revision=NULL,scheduled_at=NULL,revision=revision+1,detail='Mailkonto entfernt. Diese Nachricht wird nicht versendet.' WHERE account_id=$1 AND state IN ('pending','queued','scheduled')").bind(id).execute(tx.connection()).await?;
        tx.commit().await?;Ok(Json(json!({"ok":true})))
    }).await
}
pub(crate) async fn targets(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM mail_targets t WHERE NOT revoked ORDER BY protocol,host,port",
    )
    .fetch_all(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(crate::drive::public_row)
            .collect::<Vec<_>>()
    )))
}

async fn connection_state(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<(Value, Value, Vec<Value>), ApiError> {
    let (row, cfg) = crate::mail_folders::account(tx, id, write).await?;
    let ids = [
        row["imap_target"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?,
        row["smtp_target"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?,
    ];
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let targets: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM mail_targets t WHERE id=ANY($1) ORDER BY protocol FOR SHARE",
    )
    .bind(ids.as_slice())
    .fetch_all(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if targets.len() != 2 {
        return Err(invalid());
    }
    Ok((row, cfg, targets.into_iter().map(|v| v.0).collect()))
}
async fn probe(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    id: Uuid,
    row: &Value,
    cfg: &Value,
    target: &Value,
) -> bool {
    let result = async {
        if target["revoked"] == true {
            return Err(invalid());
        }
        let protocol = target["protocol"].as_str().ok_or_else(invalid)?;
        let provider = cfg["auth_provider"].as_str().unwrap_or("");
        let password = if provider.is_empty() {
            cfg["password"].as_str().ok_or_else(invalid)?.to_owned()
        } else {
            let mut tx = begin(db, headers, &Method::POST, uri).await?;
            let (current, _, targets) = connection_state(&mut tx, id, false).await?;
            if current["config_cipher"] != row["config_cipher"] || !targets.contains(target) {
                return Err(invalid());
            }
            let token = crate::mail_oauth::access_token(&mut tx, id, provider, target).await?;
            tx.commit().await?;
            token
        };
        let username = cfg["username"].as_str().ok_or_else(invalid)?;
        match protocol {
            "imap" => {
                crate::mail_transport::folders(target, username, &password, !provider.is_empty())
                    .await
                    .map(|_| ())
            }
            "smtp" => {
                crate::mail_smtp::verify(target, username, &password, !provider.is_empty()).await
            }
            _ => Err(invalid()),
        }
    }
    .await;
    result.is_ok()
}
pub(crate) async fn check(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    static CHECKS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let slot = CHECKS.try_acquire().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Verbindungsprüfung läuft bereits. Bitte erneut versuchen.",
        )
    })?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let (row, cfg, targets) = connection_state(&mut tx, id, false).await?;
    tx.commit().await?;
    let imap = targets
        .iter()
        .find(|v| v["protocol"] == "imap")
        .ok_or_else(invalid)?;
    let smtp = targets
        .iter()
        .find(|v| v["protocol"] == "smtp")
        .ok_or_else(invalid)?;
    let network = async {
        tokio::join!(
            probe(&db, &headers, &uri, id, &row, &cfg, imap),
            probe(&db, &headers, &uri, id, &row, &cfg, smtp)
        )
    };
    tokio::pin!(network);
    let (imap, smtp) = loop {
        tokio::select! {
            result=&mut network=>break result,
            _=tokio::time::sleep(std::time::Duration::from_millis(200))=>{
                let mut tx=begin(&db,&headers,&Method::POST,&uri).await?;
                let (current,_,current_targets)=connection_state(&mut tx,id,false).await?;
                if current["config_cipher"]!=row["config_cipher"] || current["revision"]!=row["revision"] || current_targets!=targets {return Err(ApiError(StatusCode::CONFLICT,"Konto inzwischen geändert. Bitte erneut prüfen."));}
                tx.commit().await?;
            }
        }
    };
    let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
    let (current, _, current_targets) = connection_state(&mut tx, id, true).await?;
    if current["config_cipher"] != row["config_cipher"]
        || current["revision"] != row["revision"]
        || current_targets != targets
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Konto inzwischen geändert. Bitte erneut prüfen.",
        ));
    }
    sqlx::query("UPDATE mail_accounts SET checked_at=now(),connection_error=$2 WHERE id=$1")
        .bind(id)
        .bind(!(imap && smtp))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    drop(slot);
    Ok(Json(json!({"imap":imap,"smtp":smtp})))
}
