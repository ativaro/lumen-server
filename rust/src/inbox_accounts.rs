//! Account metadata and edits preserve the existing encrypted credential binding.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use crate::{account_sign_in, mail_oauth::Store};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub fn public(row: Value) -> Value {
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
        "service_id",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect()
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("inbox")).await?)
}

pub async fn settings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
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
pub(crate) async fn target(
    tx: &mut RequestTransaction,
    id: Uuid,
    protocol: &str,
) -> Result<Value, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let allowed: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM mail_targets t WHERE id=$1 AND protocol=$2 AND NOT revoked FOR SHARE",
    )
    .bind(id)
    .bind(protocol)
    .fetch_optional(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let Some(allowed) = allowed else {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Mailziel ist nicht freigegeben.",
        ));
    };
    Ok(allowed.0)
}
pub async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 100000, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Edit = serde_json::from_value(value).map_err(|_| invalid())?;
    let title = body
        .title
        .trim_matches(lumen_memory::unicode::whitespace)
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
        let mut tx = begin(&db, &headers, &Method::PATCH).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail-account-edit:{id}")).execute(tx.connection()).await?;
        let (row, mut cfg) = crate::mail_folders::account(&mut tx, id, true).await?;
        let mut preferences=preferences;
        if crate::inbox_bridge::is_managed(&row){
            if body.password.is_some() || body.username.is_some() || body.imap_target.is_some() || body.smtp_target.is_some(){return Err(crate::inbox_bridge::MANAGED)}
            preferences["bridge"]=row["preferences"]["bridge"].clone();
        }
        if row["revision"].as_i64() != Some(body.revision) { return Err(ApiError(StatusCode::CONFLICT, "Konto inzwischen geändert. Bitte neu laden.")); }
        // A mailbox a connection carries has no sign-in of its own and keeps Gmail's folders: name and signature are hers.
        if crate::mail_google::connection(&row).is_some() {
            if body.password.is_some() || body.username.is_some() || body.imap_target.is_some() || body.smtp_target.is_some() {
                return Err(invalid());
            }
            cfg["title"] = json!(title);
            let changed: SqlJson<Value> = sqlx::query_scalar("UPDATE mail_accounts SET title=$2,config_cipher=$3,preferences=jsonb_set(preferences,'{signature}',$4),revision=revision+1 WHERE id=$1 RETURNING to_jsonb(mail_accounts)")
                .bind(id).bind(title).bind(crate::service_config::encrypt(&cfg)?).bind(SqlJson(&preferences["signature"])).fetch_one(tx.connection()).await?;
            tx.commit().await?;
            return Ok(Json(public(changed.0)));
        }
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
        let same_login = imap == old_imap && smtp == old_smtp && cfg["username"] == username;
        let incoming = target(&mut tx,imap,"imap").await?;
        let outgoing = target(&mut tx,smtp,"smtp").await?;
        if !crate::inbox_bridge::is_managed(&row) {
            crate::inbox_bridge::pool::manual(&incoming)?;
            crate::inbox_bridge::pool::manual(&outgoing)?;
        }
        cfg["title"] = json!(title);
        cfg["username"] = json!(username);
        cfg["password"] = json!(password);
        cfg["imap_target"] = json!(imap);
        cfg["smtp_target"] = json!(smtp);
        let encrypted = crate::service_config::encrypt(&cfg)?;
        let changed: SqlJson<Value> = sqlx::query_scalar("UPDATE mail_accounts SET title=$2,preferences=$3,config_cipher=$4,imap_target=$5,smtp_target=$6,revision=revision+1,checked_at=CASE WHEN $7 THEN NULL ELSE checked_at END,connection_error=connection_error AND NOT $7 WHERE id=$1 RETURNING to_jsonb(mail_accounts)")
            .bind(id).bind(title).bind(SqlJson(preferences)).bind(encrypted).bind(imap).bind(smtp).bind(!same_login || body.password.is_some()).fetch_one(tx.connection()).await?;
        // A new password is a new sign-in.
        if body.password.is_some() {
            if same_login {
                account_sign_in::keep_approved(&mut tx, Store::Mail, &changed.0).await?;
            }
            account_sign_in::clear(&mut tx, Store::Mail, id).await?;
        }
        let result = public(changed.0);
        if body.password.is_some(){crate::account_read::start(&db,tx,&[(Store::Mail,id)]).await?;}else{tx.commit().await?;}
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
pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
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
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::POST).await?;
        let id = body.id;
        let (result, created) = insert(&mut tx, body, preferences).await?;
        if created {
            crate::account_read::start(&db, tx, &[(Store::Mail, id)]).await?;
        } else {
            tx.commit().await?;
        }
        Ok(Json(result))
    })
    .await
}

async fn insert(
    tx: &mut RequestTransaction,
    body: NewAccount,
    preferences: Value,
) -> Result<(Value, bool), ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail:{actor}"))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner(ROW(lumen_uid(),NULL)::lumen_data_owner,true)")
        .execute(tx.connection())
        .await?;
    let incoming = target(tx, body.imap_target, "imap").await?;
    let outgoing = target(tx, body.smtp_target, "smtp").await?;
    if !preferences["bridge"].is_object() {
        crate::inbox_bridge::pool::manual(&incoming)?;
        crate::inbox_bridge::pool::manual(&outgoing)?;
    }
    let mut config = json!({"id":body.id,"title":body.title,"address":body.address,"username":body.username,"password":body.password,"imap_target":body.imap_target,"smtp_target":body.smtp_target,"user_id":actor,"data_owner":actor});
    if let Some(bridge) = preferences.get("bridge") {
        config["bridge"] = bridge.clone();
        let duplicate:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM mail_accounts WHERE user_id=lumen_uid() AND id<>$1 AND NOT revoked AND lower(address)=lower($2))").bind(body.id).bind(&body.address).fetch_one(tx.connection()).await?;
        if duplicate {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Konto ist bereits verbunden. Bitte unter Konten verwalten.",
            ));
        }
    }
    let existing: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(a) FROM mail_accounts a WHERE id=$1 FOR UPDATE")
            .bind(body.id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(old) = existing {
        if old.0["revoked"] == true
            || old.0["preferences"] != preferences
            || crate::service_config::decrypt(old.0["config_cipher"].as_str().ok_or_else(invalid)?)?
                != config
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Konto-ID wurde bereits anders verwendet.",
            ));
        }
        return Ok((public(old.0), false));
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked",
    )
    .fetch_one(tx.connection())
    .await?;
    if count >= 10 {
        return Err(ApiError(StatusCode::CONFLICT, "Maximal zehn Mailkonten."));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,preferences) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,$3,$4,$5,$6,$7) RETURNING to_jsonb(mail_accounts)")
            .bind(body.id).bind(&body.title).bind(&body.address).bind(crate::service_config::encrypt(&config)?).bind(body.imap_target).bind(body.smtp_target).bind(SqlJson(preferences)).fetch_one(tx.connection()).await?;
    Ok((public(row.0), true))
}

pub(crate) async fn connect_pair(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    address: &str,
    targets: (Uuid, Uuid),
    password: &str,
    bridge: Value,
) -> Result<Value, ApiError> {
    if revision == 0 {
        let mut preferences = Preferences::default().value()?;
        preferences["bridge"] = bridge;
        return insert(
            tx,
            NewAccount {
                id,
                title: "Proton Mail".into(),
                address: address.into(),
                username: address.into(),
                password: password.into(),
                imap_target: targets.0,
                smtp_target: targets.1,
                store_credentials: true,
                preferences: Preferences::default(),
            },
            preferences,
        )
        .await
        .map(|(row, _)| row);
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail-account-edit:{id}"))
        .execute(tx.connection())
        .await?;
    let (row, mut cfg) = crate::mail_folders::account(tx, id, true).await?;
    if row["revision"] != revision
        || row["preferences"]["bridge"]["profile"] != bridge["profile"]
        || row["address"] != address
        || row["imap_target"] != targets.0.to_string()
        || row["smtp_target"] != targets.1.to_string()
    {
        return Err(crate::inbox_bridge::MANAGED);
    }
    cfg["password"] = json!(password);
    cfg["bridge"] = bridge.clone();
    let mut preferences = row["preferences"].clone();
    preferences["bridge"] = bridge;
    let result:SqlJson<Value>=sqlx::query_scalar("UPDATE mail_accounts SET preferences=$2,config_cipher=$3,revision=revision+1,checked_at=now(),connection_error=false WHERE id=$1 RETURNING to_jsonb(mail_accounts)")
        .bind(id).bind(SqlJson(preferences)).bind(crate::service_config::encrypt(&cfg)?).fetch_one(tx.connection()).await?;
    account_sign_in::keep_approved(tx, Store::Mail, &result.0).await?;
    Ok(public(result.0))
}
pub async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(async move {
        let mut tx=begin(&db,&headers,&Method::DELETE).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("mail-account-edit:{id}")).execute(tx.connection()).await?;
        let present:Option<Uuid>=sqlx::query_scalar("SELECT id FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE").bind(id).fetch_optional(tx.connection()).await?;
        if present.is_none(){return Err(ApiError(StatusCode::NOT_FOUND,"Mailkonto nicht gefunden."));}
        account_sign_in::clear(&mut tx,Store::Mail,id).await?;
        let managed:bool=sqlx::query_scalar("SELECT preferences ? 'bridge' FROM mail_accounts WHERE id=$1").bind(id).fetch_one(tx.connection()).await?;
        if managed{
            crate::task_approvals::needs_key(&mut tx).await?;
            crate::calendar_accounts::revoke_in(&mut tx,id,true).await?;
            sqlx::query("DELETE FROM inbox_provider_contacts WHERE account_id=$1").bind(id).execute(tx.connection()).await?;
            sqlx::query("DELETE FROM inbox_contact_sources WHERE account_id=$1").bind(id).execute(tx.connection()).await?;
        }
        sqlx::query("UPDATE mail_accounts SET revoked=true,config_cipher='' WHERE id=$1").bind(id).execute(tx.connection()).await?;
        // A deletion for good whose answer was lost: no listing will say any more, so what she chose to delete goes.
        sqlx::query("UPDATE mail_purge_due SET gone=true WHERE account_id=$1").bind(id).execute(tx.connection()).await?;
        sqlx::query("DELETE FROM inbox_oauth_tokens WHERE account_id=$1").bind(id).execute(tx.connection()).await?;
        sqlx::query("UPDATE mail_drafts SET state='declined',approved_revision=NULL,scheduled_at=NULL,revision=revision+1,detail='Mailkonto entfernt. Diese Nachricht wird nicht versendet.' WHERE account_id=$1 AND state IN ('pending','queued','scheduled')").bind(id).execute(tx.connection()).await?;
        tx.commit().await?;Ok(Json(json!({"ok":true})))
    }).await
}
pub async fn targets(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM mail_targets t WHERE NOT revoked ORDER BY protocol,host,port",
    )
    .fetch_all(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .filter(|v| crate::inbox_bridge::pool::manual(&v.0).is_ok())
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
    if crate::account_sign_in::moved(&row) {
        return Err(crate::account_sign_in::MOVED);
    }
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
            let person = crate::mail_folders::Principal::Inbox(headers);
            crate::mail_oauth::renew(db, person, crate::mail_oauth::Store::Mail, id).await?;
            let mut tx = begin(db, headers, &Method::POST).await?;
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
pub async fn check(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    static CHECKS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let slot = CHECKS.try_acquire().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Eine Verbindungsprüfung läuft bereits. Bitte erneut versuchen.",
        )
    })?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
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
            probe(&db, &headers, id, &row, &cfg, imap),
            probe(&db, &headers, id, &row, &cfg, smtp)
        )
    };
    tokio::pin!(network);
    let (imap, smtp) = loop {
        tokio::select! {
            result=&mut network=>break result,
            _=tokio::time::sleep(std::time::Duration::from_millis(200))=>{
                let mut tx=begin(&db,&headers,&Method::POST).await?;
                let (current,_,current_targets)=connection_state(&mut tx,id,false).await?;
                if current["config_cipher"]!=row["config_cipher"] || current["revision"]!=row["revision"] || current_targets!=targets {return Err(ApiError(StatusCode::CONFLICT,"Konto inzwischen geändert. Bitte erneut prüfen."));}
                tx.commit().await?;
            }
        }
    };
    let mut tx = begin(&db, &headers, &Method::POST).await?;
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
    // The mail server took the password again: it was busy, or she changed it back at the provider.
    if imap {
        account_sign_in::clear(&mut tx, Store::Mail, id).await?;
    }
    tx.commit().await?;
    drop(slot);
    Ok(Json(json!({"imap":imap,"smtp":smtp})))
}
