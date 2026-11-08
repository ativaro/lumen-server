//! Private calendar bindings share the same encrypted identity and provider reader.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_shared,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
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
    let cfg = crate::service_config::decrypt(row["config_cipher"].as_str().ok_or_else(invalid)?)?;
    if ["id", "user_id", "data_owner", "target_id", "path"]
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
fn public(row: Value) -> Value {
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
pub(crate) struct Create {
    id: Uuid,
    title: String,
    target_id: Uuid,
    path: String,
    username: String,
    password: String,
    store_credentials: bool,
}
pub(crate) async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Create>,
) -> Result<Json<Value>, ApiError> {
    login(&body.title, &body.username, Some(&body.password))?;
    if !body.store_credentials || body.path.chars().count() > 2000 {
        return Err(invalid());
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST, &uri).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let destination = target(&mut tx, body.target_id).await?;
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
    let cfg = json!({"id":body.id,"title":body.title,"target_id":body.target_id,"path":path,"username":body.username,"password":body.password,"user_id":tx.session.id,"data_owner":owner.key()});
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
        tx.commit().await?;
        return Ok(Json(public(old.0)));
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
    tx.commit().await?;
    Ok(Json(public(row.0)))
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::GET, &uri).await?;
    let rows = list_in(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(json!(rows)))
}
pub(crate) async fn list_in(
    tx: &mut crate::access::RequestTransaction,
) -> Result<Vec<Value>, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a) FROM calendar_accounts a WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|r| public(r.0)).collect())
}
pub(crate) async fn settings(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::GET, &uri).await?;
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
pub(crate) struct Edit {
    revision: i32,
    title: String,
    target_id: Uuid,
    path: String,
    username: String,
    password: Option<String>,
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Edit>,
) -> Result<Json<Value>, ApiError> {
    login(&body.title, &body.username, body.password.as_deref())?;
    if body.revision < 1 || body.title.trim().is_empty() || body.path.chars().count() > 2000 {
        return Err(invalid());
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::PATCH, &uri).await?;
    let destination = target(&mut tx, body.target_id).await?;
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
    if let Some(password) = body.password {
        cfg["password"] = json!(password);
    }
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE calendar_accounts SET title=$2,target_id=$3,path=$4,config_cipher=$5,revision=revision+1,checked_at=NULL,connection_error='' WHERE id=$1 RETURNING to_jsonb(calendar_accounts)")
        .bind(id).bind(body.title.trim()).bind(body.target_id).bind(path).bind(crate::service_config::encrypt(&cfg)?).fetch_one(tx.connection()).await?;
    if changed {
        sqlx::query("UPDATE calendar_proposals SET state='declined',detail='Kalenderzugang geändert. Diesen Termin erneut vorbereiten und prüfen.' WHERE account_id=$1 AND state='pending'").bind(id).execute(tx.connection()).await?;
    }
    tx.commit().await?;
    Ok(Json(public(row.0)))
}
pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = calendar_shared::begin(&db, &headers, &Method::DELETE, &uri).await?;
    edit_lock(&mut tx, id).await?;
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
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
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
pub(crate) async fn check(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    calendar_shared::begin(&db, &headers, &Method::POST, &uri)
        .await?
        .commit()
        .await?;
    let (before, result) =
        discover(&db, crate::mail_folders::Principal::Inbox(&headers), id).await?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST, &uri).await?;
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
pub(crate) async fn sync(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    calendar_shared::begin(&db, &headers, &Method::POST, &uri)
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
