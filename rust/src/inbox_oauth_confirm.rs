//! Explicit account confirmation is the only step that installs provider credentials.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    inbox_oauth,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Konto geändert oder anderes Anbieterkonto gewählt. Bitte neu beginnen.",
    )
}
async fn lock(tx: &mut RequestTransaction, key: String) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}
async fn account(tx: &mut RequestTransaction, id: Uuid, calendar: bool) -> Result<Value, ApiError> {
    let sql = if calendar {
        "SELECT to_jsonb(a) FROM calendar_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE"
    } else {
        "SELECT to_jsonb(a) FROM mail_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE"
    };
    let row: SqlJson<Value> = sqlx::query_scalar(sql)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Konto nicht gefunden."))?;
    Ok(row.0)
}
async fn destination(
    tx: &mut RequestTransaction,
    provider: &str,
    subject: &str,
    protocol: &str,
) -> Result<Uuid, ApiError> {
    let (host, port, tls) = match (provider, protocol) {
        ("google", "imap") => ("imap.gmail.com", 993, "ssl"),
        ("google", "smtp") => ("smtp.gmail.com", 465, "ssl"),
        ("microsoft", "imap") => ("outlook.office365.com", 993, "ssl"),
        ("microsoft", "smtp") if subject.starts_with("9188040d-6c67-4c5b-b112-36a304b66dad:") => {
            ("smtp-mail.outlook.com", 587, "starttls")
        }
        ("microsoft", "smtp") => ("smtp.office365.com", 587, "starttls"),
        _ => return Err(invalid()),
    };
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query("INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES($1,$2,$3,$4,$5) ON CONFLICT(host,port,protocol,tls) DO NOTHING")
        .bind(Uuid::new_v4()).bind(host).bind(port).bind(protocol).bind(tls).execute(tx.connection()).await?;
    let id:Option<Uuid>=sqlx::query_scalar("SELECT id FROM mail_targets WHERE host=$1 AND port=$2 AND protocol=$3 AND tls=$4 AND NOT revoked FOR SHARE")
        .bind(host).bind(port).bind(protocol).bind(tls).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    id.ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Der Anbieter-Server wurde von der Administration gesperrt.",
    ))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Confirm {
    title: String,
    store_credentials: bool,
}

pub(crate) async fn confirm(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16384, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Confirm = serde_json::from_value(value).map_err(|_| invalid())?;
    let title = body
        .title
        .trim_matches(crate::note_unicode::whitespace)
        .to_owned();
    if !body.store_credentials
        || title.is_empty()
        || body.title.chars().count() > 100
        || title.contains('\0')
    {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=inbox_oauth::begin(&db,&headers,&Method::POST,&uri).await?;
        let actor=tx.session.id;
        lock(&mut tx,format!("mail:{actor}")).await?;
        let flow=inbox_oauth::own(&mut tx,id).await?;
        let cfg=if flow["config_cipher"].as_str().is_some_and(|v|!v.is_empty()) {crate::service_config::decrypt(flow["config_cipher"].as_str().ok_or_else(invalid)?)?} else {Value::Null};
        if cfg["purpose"]=="calendar" {
            let result=calendar(&mut tx,id,&flow,cfg,&title).await?;
            tx.commit().await?;return Ok(Json(result));
        }
        if flow["state"]=="complete" {
            let account_id=flow["account_id"].as_str().and_then(|v|v.parse().ok()).ok_or_else(invalid)?;
            let result=crate::inbox_accounts::public(account(&mut tx,account_id,false).await?);
            tx.commit().await?;return Ok(Json(result));
        }
        if flow["state"]!="ready" {return Err(ApiError(StatusCode::CONFLICT,"Anmeldung zuerst abschließen."));}
        let provider=flow["provider"].as_str().ok_or_else(invalid)?;
        if cfg["client_id"]!=crate::mail_oauth::registration(provider)?.0 {return Err(conflict());}
        let old_id=flow["account_id"].as_str().map(|s|s.parse::<Uuid>().map_err(|_|invalid())).transpose()?;
        let account_id=old_id.unwrap_or_else(Uuid::new_v4);
        lock(&mut tx,format!("mail-account-edit:{account_id}")).await?;
        let old=if old_id.is_some() {Some(account(&mut tx,account_id,false).await?)} else {None};
        if let Some(old)=&old && (old["revision"]!=flow["account_revision"] || old["oauth_subject"]!=cfg["subject"] || old["address"].as_str().map(str::to_ascii_lowercase)!=cfg["address"].as_str().map(str::to_owned)) {return Err(conflict());}
        if cfg["purpose"]=="contacts" {
            let old=old.ok_or_else(conflict)?;
            if old["auth_provider"]!="google" {return Err(conflict());}
            let mut bound=cfg;bound["account_id"]=json!(account_id);bound["user_id"]=json!(actor);
            sqlx::query("INSERT INTO inbox_contact_sources(account_id,user_id,config_cipher) VALUES($1,lumen_uid(),$2) ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher,revision=inbox_contact_sources.revision+1,scan_id=NULL,page_token=NULL,pages=0,scanned=0")
                .bind(account_id).bind(crate::service_config::encrypt(&bound)?).execute(tx.connection()).await?;
            sqlx::query("DELETE FROM inbox_provider_contacts WHERE account_id=$1 AND scan_id IS DISTINCT FROM (SELECT complete_id FROM inbox_contact_sources WHERE account_id=$1)").bind(account_id).execute(tx.connection()).await?;
            sqlx::query("UPDATE inbox_oauth_flows SET state='complete',config_cipher='' WHERE id=$1").bind(id).execute(tx.connection()).await?;
            tx.commit().await?;return Ok(Json(crate::inbox_accounts::public(old)));
        }
        let duplicate:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM mail_accounts WHERE user_id=lumen_uid() AND auth_provider=$1 AND oauth_subject=$2 AND NOT revoked AND id<>$3)")
            .bind(provider).bind(cfg["subject"].as_str().ok_or_else(invalid)?).bind(account_id).fetch_one(tx.connection()).await?;
        if duplicate {return Err(ApiError(StatusCode::CONFLICT,"Dieses Anbieterkonto ist schon verbunden. In der Kontenübersicht Wiederverbinden wählen."));}
        if old.is_none() {
            let count:i64=sqlx::query_scalar("SELECT count(*) FROM mail_accounts WHERE NOT revoked").fetch_one(tx.connection()).await?;
            if count>=10 {return Err(ApiError(StatusCode::CONFLICT,"Maximal zehn Mailkonten."));}
        }
        let subject=cfg["subject"].as_str().ok_or_else(invalid)?;
        let imap=destination(&mut tx,provider,subject,"imap").await?;
        let smtp=destination(&mut tx,provider,subject,"smtp").await?;
        let bound=json!({"id":account_id,"user_id":actor,"data_owner":actor,"address":cfg["address"],"imap_target":imap,"smtp_target":smtp,"username":cfg["address"],"password":"","auth_provider":provider});
        let cipher=crate::service_config::encrypt(&bound)?;
        let row:SqlJson<Value>=if old.is_some() {
            let result=sqlx::query_scalar("UPDATE mail_accounts SET config_cipher=$2,revision=revision+1,checked_at=NULL,connection_error=false WHERE id=$1 RETURNING to_jsonb(mail_accounts)").bind(account_id).bind(cipher).fetch_one(tx.connection()).await?;
            sqlx::query("UPDATE mail_drafts SET state='pending',approved_revision=NULL,scheduled_at=NULL,revision=revision+1,detail='Anbieterzugang erneuert. Nachricht erneut prüfen.' WHERE account_id=$1 AND state IN ('queued','scheduled')").bind(account_id).execute(tx.connection()).await?;
            result
        } else {
            sqlx::query_scalar("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,auth_provider,oauth_subject) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,$3,$4,$5,$6,$7,$8) RETURNING to_jsonb(mail_accounts)")
                .bind(account_id).bind(title).bind(cfg["address"].as_str().ok_or_else(invalid)?).bind(cipher).bind(imap).bind(smtp).bind(provider).bind(subject).fetch_one(tx.connection()).await?
        };
        let mut token_cfg=cfg.clone();token_cfg["account_id"]=json!(account_id);token_cfg["user_id"]=json!(actor);token_cfg["provider"]=json!(provider);
        sqlx::query("INSERT INTO inbox_oauth_tokens(account_id,user_id,config_cipher) VALUES($1,lumen_uid(),$2) ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher").bind(account_id).bind(crate::service_config::encrypt(&token_cfg)?).execute(tx.connection()).await?;
        sqlx::query("UPDATE inbox_oauth_flows SET state='complete',config_cipher='',account_id=$2 WHERE id=$1").bind(id).bind(account_id).execute(tx.connection()).await?;
        tx.commit().await?;Ok(Json(crate::inbox_accounts::public(row.0)))
    }).await
}

async fn calendar(
    tx: &mut RequestTransaction,
    flow_id: Uuid,
    flow: &Value,
    cfg: Value,
    title: &str,
) -> Result<Value, ApiError> {
    let old_id = cfg["calendar_id"]
        .as_str()
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let id = old_id.unwrap_or_else(Uuid::new_v4);
    if flow["state"] == "complete" {
        return Ok(calendar_public(account(tx, id, true).await?));
    }
    if flow["state"] != "ready" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Anmeldung zuerst abschließen.",
        ));
    }
    let provider = flow["provider"].as_str().ok_or_else(invalid)?;
    if cfg["client_id"] != crate::mail_oauth::registration(provider)?.0 {
        return Err(conflict());
    }
    let actor = tx.session.id;
    lock(tx, format!("calendar:{actor}")).await?;
    lock(tx, format!("calendar-account-edit:{id}")).await?;
    let old = if old_id.is_some() {
        Some(account(tx, id, true).await?)
    } else {
        None
    };
    if let Some(old) = &old
        && (old["revision"] != cfg["calendar_revision"]
            || old["provider"] != provider
            || old["oauth_subject"] != cfg["subject"]
            || old["address"].as_str().map(str::to_ascii_lowercase)
                != cfg["address"].as_str().map(str::to_ascii_lowercase))
    {
        return Err(conflict());
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM calendar_accounts WHERE NOT revoked")
        .fetch_one(tx.connection())
        .await?;
    if old.is_none() && count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Kalenderkonten.",
        ));
    }
    let duplicate:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM calendar_accounts WHERE provider=$1 AND oauth_subject=$2 AND NOT revoked AND id<>$3)").bind(provider).bind(cfg["subject"].as_str().ok_or_else(invalid)?).bind(id).fetch_one(tx.connection()).await?;
    if duplicate {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses Kalenderkonto ist bereits verbunden. Dort Wiederverbinden wählen.",
        ));
    }
    let config = json!({"id":id,"user_id":actor,"data_owner":actor,"target_id":null,"path":"","provider":provider,"subject":cfg["subject"]});
    let cipher = crate::service_config::encrypt(&config)?;
    let row: SqlJson<Value> = if old.is_some() {
        let row=sqlx::query_scalar("UPDATE calendar_accounts SET title=$2,config_cipher=$3,revision=revision+1,checked_at=NULL,connection_error='' WHERE id=$1 RETURNING to_jsonb(calendar_accounts)").bind(id).bind(title).bind(cipher).fetch_one(tx.connection()).await?;
        sqlx::query("UPDATE calendar_proposals SET state='declined',detail='Kalenderzugang erneuert. Termin erneut prüfen.' WHERE account_id=$1 AND state='pending'").bind(id).execute(tx.connection()).await?;
        row
    } else {
        sqlx::query_scalar("INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher,provider,oauth_subject,address) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,NULL,'',$3,$4,$5,$6) RETURNING to_jsonb(calendar_accounts)")
            .bind(id).bind(title).bind(cipher).bind(provider).bind(cfg["subject"].as_str().ok_or_else(invalid)?).bind(cfg["address"].as_str().ok_or_else(invalid)?).fetch_one(tx.connection()).await?
    };
    let mut tokens = cfg.clone();
    tokens["id"] = json!(id);
    tokens["user_id"] = json!(actor);
    tokens["provider"] = json!(provider);
    tokens["revision"] = row.0["revision"].clone();
    sqlx::query("INSERT INTO calendar_oauth_tokens(account_id,user_id,config_cipher) VALUES($1,lumen_uid(),$2) ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher").bind(id).bind(crate::service_config::encrypt(&tokens)?).execute(tx.connection()).await?;
    sqlx::query("UPDATE inbox_oauth_flows SET state='complete',config_cipher=$2 WHERE id=$1")
        .bind(flow_id)
        .bind(crate::service_config::encrypt(
            &json!({"purpose":"calendar","calendar_id":id}),
        )?)
        .execute(tx.connection())
        .await?;
    Ok(calendar_public(row.0))
}
fn calendar_public(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    [
        "id",
        "title",
        "target_id",
        "path",
        "revision",
        "checked_at",
        "connection_error",
        "provider",
        "address",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect()
}
