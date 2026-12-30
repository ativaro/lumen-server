//! Private calendar bindings share the same encrypted identity and provider reader.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_shared,
};
use crate::{account_sign_in, mail_oauth::Store};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) async fn owned(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('data_owner',lumen_data_key(a.data_owner)) FROM calendar_accounts a WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    Ok(row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Kalenderkonto nicht gefunden.",
        ))?
        .0)
}
pub(crate) fn credentials(row: &Value) -> Result<Value, ApiError> {
    let cfg = bound_credentials(row)?;
    if cfg.get("bridge").is_some() {
        crate::inbox_bridge::validate_calendar(&cfg)?;
    }
    Ok(cfg)
}
fn bound_credentials(row: &Value) -> Result<Value, ApiError> {
    let cfg = crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?;
    if [
        "id",
        "user_id",
        "data_owner",
        "target_id",
        "path",
        "service_id",
    ]
    .iter()
    .any(|k| cfg[*k] != row[*k])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Zuordnung dieses Kalenderkontos ist ungültig.",
        ));
    }
    if let Some(provider) = row["provider"].as_str().filter(|s| !s.is_empty())
        && (!matches!(provider, "google" | "microsoft")
            || cfg["provider"] != provider
            || cfg["subject"] != row["oauth_subject"])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kalender-Anbieteridentität stimmt nicht überein.",
        ));
    }
    Ok(cfg)
}
pub(crate) async fn target(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(t) FROM mail_targets t WHERE id=$1 AND protocol='caldav' AND NOT revoked FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(row
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Kalenderziel ist nicht freigegeben.",
        ))?
        .0)
}
pub(crate) fn public(row: Value) -> Value {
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
        "sign_in_ended",
        "service_id",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    // Only an ended sign-in carries its mark, only an account over a connection names it.
    .filter(|(key, value)| key.as_str() != "sign_in_ended" || *value == true)
    .filter(|(key, value)| key.as_str() != "service_id" || !value.is_null())
    .collect()
}
async fn edit_lock(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar-account-edit:{id}"))
        .execute(tx.connection())
        .await?;
    owned(tx, id).await
}
fn login(title: &str, username: &str, password: Option<&str>) -> Result<(), ApiError> {
    if title.is_empty()
        || title.chars().count() > 100
        || title.contains('\0')
        || username.is_empty()
        || username.chars().count() > 300
        || username.contains([':', '\r', '\n', '\0'])
        || password.is_some_and(|s| {
            s.is_empty() || s.chars().count() > 4000 || s.contains(['\r', '\n', '\0'])
        })
    {
        return Err(invalid());
    }
    Ok(())
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Create {
    id: Uuid,
    title: String,
    target_id: Uuid,
    path: String,
    username: String,
    password: String,
    store_credentials: bool,
}
pub async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Create>,
) -> Result<Json<Value>, ApiError> {
    login(&body.title, &body.username, Some(&body.password))?;
    if !body.store_credentials || body.path.chars().count() > 2000 {
        return Err(invalid());
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let id = body.id;
    let (result, created) = insert(&mut tx, body, None).await?;
    if created {
        crate::account_read::start(&db, tx, &[(Store::Calendar, id)]).await?;
    } else {
        tx.commit().await?;
    }
    Ok(Json(result))
}
pub(crate) async fn connect_pair(
    tx: &mut RequestTransaction,
    id: Uuid,
    target_id: Uuid,
    address: &str,
    password: &str,
    (profile, path): (Uuid, &str),
    existing: bool,
) -> Result<(), ApiError> {
    if !existing {
        insert(
            tx,
            Create {
                id,
                title: "Proton Calendar".into(),
                target_id,
                path: path.into(),
                username: address.into(),
                password: password.into(),
                store_credentials: true,
            },
            Some(profile),
        )
        .await?;
        return Ok(());
    }
    let row = edit_lock(tx, id).await?;
    let mut cfg = credentials(&row)?;
    if cfg["bridge"] != profile.to_string()
        || cfg["path"] != path
        || cfg["username"] != address
        || cfg["target_id"] != target_id.to_string()
    {
        return Err(crate::inbox_bridge::MANAGED);
    }
    if cfg["password"] != password {
        cfg["password"] = json!(password);
        let changed: SqlJson<Value> = sqlx::query_scalar("UPDATE calendar_accounts SET config_cipher=$2,revision=revision+1,checked_at=now(),connection_error='' WHERE id=$1 RETURNING to_jsonb(calendar_accounts)")
           .bind(id).bind(crate::service_config::encrypt(&cfg)?).fetch_one(tx.connection()).await?;
        account_sign_in::keep_approved(tx, Store::Calendar, &changed.0).await?;
    }
    Ok(())
}
async fn insert(
    tx: &mut RequestTransaction,
    body: Create,
    bridge: Option<Uuid>,
) -> Result<(Value, bool), ApiError> {
    let destination = target(tx, body.target_id).await?;
    if bridge.is_none() {
        crate::inbox_bridge::pool::manual(&destination)?;
    }
    let path = crate::calendar_dav::resource_path(&destination, &body.path)
        .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültiger Kalenderpfad."))?;
    let owner = crate::file_upload::Owner(tx.session.id, None);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let mut cfg = json!({"id":body.id,"title":body.title,"target_id":body.target_id,"path":path,"username":body.username,"password":body.password,"user_id":tx.session.id,"data_owner":owner.key()});
    if let Some(id) = bridge {
        cfg["bridge"] = json!(id);
    }
    let old: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('data_owner',lumen_data_key(a.data_owner)) FROM calendar_accounts a WHERE id=$1")
        .bind(body.id).fetch_optional(tx.connection()).await?;
    let conflict = ApiError(
        StatusCode::CONFLICT,
        "Diese Konto-ID wurde bereits anders verwendet.",
    );
    if let Some(old) = old {
        if old.0["revoked"] == true || credentials(&old.0)? != cfg {
            return Err(conflict);
        }
        return Ok((public(old.0), false));
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM calendar_accounts WHERE user_id=lumen_uid() AND NOT revoked",
    )
    .fetch_one(tx.connection())
    .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Kalenderkonten.",
        ));
    }
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5,$6) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_accounts)")
        .bind(body.id).bind(owner.sql()).bind(body.title).bind(body.target_id).bind(path).bind(crate::service_config::encrypt(&cfg)?).fetch_optional(tx.connection()).await?.ok_or(conflict)?;
    Ok((public(row.0), true))
}
pub async fn list(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::GET).await?;
    let mut rows = list_in(&mut tx).await?;
    crate::account_read::attach(&mut tx, Store::Calendar, &mut rows).await?;
    tx.commit().await?;
    Ok(Json(json!(rows)))
}
pub(crate) async fn list_in(
    tx: &mut crate::access::RequestTransaction,
) -> Result<Vec<Value>, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('sign_in_ended',lumen_sign_in_ended(a.id,'calendar') OR a.provider IS NOT DISTINCT FROM 'google' AND a.service_id IS NULL) FROM calendar_accounts a WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|r| public(r.0)).collect())
}
pub async fn settings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::GET).await?;
    let row = owned(&mut tx, id).await?;
    let cfg = if row["provider"].as_str().is_none_or(|v| v.is_empty()) {
        Some(credentials(&row)?)
    } else {
        None
    };
    let mut value = public(row);
    if let Some(cfg) = cfg {
        value["username"] = cfg["username"].clone();
    }
    tx.commit().await?;
    Ok(Json(value))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Edit {
    revision: i32,
    title: String,
    target_id: Uuid,
    path: String,
    username: String,
    password: Option<String>,
}
pub async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Edit>,
) -> Result<Json<Value>, ApiError> {
    login(&body.title, &body.username, body.password.as_deref())?;
    if body.revision < 1 || body.title.trim().is_empty() || body.path.chars().count() > 2000 {
        return Err(invalid());
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::PATCH).await?;
    let destination = target(&mut tx, body.target_id).await?;
    crate::inbox_bridge::pool::manual(&destination)?;
    let path =
        crate::calendar_dav::resource_path(&destination, &body.path).map_err(|_| invalid())?;
    let row = edit_lock(&mut tx, id).await?;
    if row["provider"].as_str().is_some_and(|s| !s.is_empty()) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalender-Anbieterzugänge über Anmeldung erneuern.",
        ));
    }
    if row["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto inzwischen geändert. Bitte neu laden.",
        ));
    }
    let mut cfg = credentials(&row)?;
    if cfg.get("bridge").is_some() {
        return Err(crate::inbox_bridge::MANAGED);
    }
    let changed = row["target_id"] != body.target_id.to_string()
        || row["path"] != path
        || cfg["username"] != body.username;
    if changed && body.password.is_none() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Für einen anderen Kalenderzugang das Passwort erneut eingeben.",
        ));
    }
    cfg["title"] = json!(body.title.trim());
    cfg["target_id"] = json!(body.target_id);
    cfg["path"] = json!(path);
    cfg["username"] = json!(body.username);
    // A new password is a new sign-in.
    let signed_in_anew = body.password.is_some();
    if let Some(password) = body.password {
        cfg["password"] = json!(password);
    }
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE calendar_accounts SET title=$2,target_id=$3,path=$4,config_cipher=$5,revision=revision+1,checked_at=NULL,connection_error='' WHERE id=$1 RETURNING to_jsonb(calendar_accounts)")
        .bind(id).bind(body.title.trim()).bind(body.target_id).bind(path).bind(crate::service_config::encrypt(&cfg)?).fetch_one(tx.connection()).await?;
    if changed {
        sqlx::query("UPDATE calendar_proposals SET state='declined',detail='Kalenderzugang geändert. Diesen Termin erneut vorbereiten und prüfen.' WHERE account_id=$1 AND state='pending'").bind(id).execute(tx.connection()).await?;
    }
    if signed_in_anew {
        if !changed {
            account_sign_in::keep_approved(&mut tx, Store::Calendar, &row.0).await?;
        }
        account_sign_in::clear(&mut tx, Store::Calendar, id).await?;
    }
    if signed_in_anew {
        crate::account_read::start(&db, tx, &[(Store::Calendar, id)]).await?;
    } else {
        tx.commit().await?;
    }
    Ok(Json(public(row.0)))
}
pub async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::DELETE).await?;
    revoke_in(&mut tx, id, false).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn revoke_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    paired: bool,
) -> Result<(), ApiError> {
    let row = edit_lock(tx, id).await?;
    let managed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked AND preferences ? 'bridge')").bind(id).fetch_one(tx.connection()).await?;
    if managed != paired || (paired && bound_credentials(&row)?.get("bridge").is_none()) {
        return Err(crate::inbox_bridge::MANAGED);
    }
    account_sign_in::clear(tx, Store::Calendar, id).await?;
    sqlx::query("UPDATE calendar_accounts SET revoked=true,config_cipher='' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    sqlx::query("DELETE FROM calendar_oauth_tokens WHERE account_id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE calendar_external_collections SET active=false WHERE account_id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    sqlx::query(
        "UPDATE calendar_proposals SET state='declined' WHERE account_id=$1 AND state='pending'",
    )
    .bind(id)
    .execute(tx.connection())
    .await?;
    Ok(())
}

async fn discover(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    id: Uuid,
) -> Result<(Value, Result<Value, ApiError>), ApiError> {
    let mut tx = principal.begin(db).await?;
    let row = owned(&mut tx, id).await?;
    tx.commit().await?;
    Ok((
        row,
        crate::calendar_remote::read(db, principal, id, None).await,
    ))
}
pub async fn check(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    calendar_shared::begin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    let (before, result) =
        discover(&db, crate::mail_folders::Principal::Inbox(&headers), id).await?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    let row = edit_lock(&mut tx, id).await?;
    if row["revision"] != before["revision"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto geändert. Abgleich erneut starten.",
        ));
    }
    let ok = result.is_ok();
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE calendar_accounts SET checked_at=now(),connection_error=$2 WHERE id=$1 RETURNING to_jsonb(calendar_accounts)")
        .bind(id).bind(if ok {""} else {"Kalenderzugang prüfen."}).fetch_one(tx.connection()).await?;
    let mut value = public(row.0);
    value["connected"] = json!(ok);
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn sync(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    calendar_shared::begin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    sync_in(&db, crate::mail_folders::Principal::Inbox(&headers), id)
        .await
        .map(Json)
}
pub(crate) async fn sync_in(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    id: Uuid,
) -> Result<Value, ApiError> {
    let (before, result) = discover(db, principal, id).await?;
    let entries = result?;
    let entries = entries.as_array().ok_or_else(invalid)?;
    let mut tx = principal.begin(db).await?;
    let row = edit_lock(&mut tx, id).await?;
    if row["revision"] != before["revision"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Kalenderkonto geändert. Abgleich erneut starten.",
        ));
    }
    sqlx::query("UPDATE calendar_external_collections SET active=false WHERE account_id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    for entry in entries {
        let path = entry["path"]
            .as_str()
            .filter(|v| !v.is_empty() && v.chars().count() <= 2000)
            .ok_or(ApiError(
                StatusCode::BAD_GATEWAY,
                "Ungültige Kalenderkennung beim Anbieter.",
            ))?;
        let title = entry["name"]
            .as_str()
            .unwrap_or("Kalender")
            .chars()
            .take(200)
            .collect::<String>();
        sqlx::query("INSERT INTO calendar_external_collections(id,account_id,user_id,path,title,writable,account_revision,rights_known) VALUES($1,$2,lumen_uid(),$3,$4,$5,$6,$7) ON CONFLICT(account_id,path) DO UPDATE SET title=excluded.title,writable=excluded.writable,rights_known=excluded.rights_known,active=true,account_revision=excluded.account_revision,updated=now()")
            .bind(Uuid::new_v5(&id,path.as_bytes())).bind(id).bind(path).bind(title).bind(entry["writable"]!=false).bind(row["revision"].as_i64().and_then(|n|i32::try_from(n).ok()).ok_or_else(invalid)?).bind(entry["writable"].is_boolean()).execute(tx.connection()).await?;
    }
    sqlx::query("UPDATE calendar_accounts SET checked_at=now(),connection_error='' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(json!({"calendars":entries.len(),"complete":true}))
}
