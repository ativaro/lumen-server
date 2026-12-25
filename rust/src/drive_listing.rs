use std::collections::{HashMap, HashSet};

use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

use crate::{
    access::{Database, Device, RequestTransaction, Scope, Session},
    api::{ApiError, invalid},
    drive::public_row,
};

fn hide_photos(session: &Session) -> bool {
    session.device.phone_like() && !session.capabilities.iter().any(|c| c == "photos")
}

pub(crate) fn boolean(value: Option<&String>) -> Result<bool, ApiError> {
    match value.map(|v| v.to_ascii_lowercase()).as_deref() {
        None | Some("0" | "false" | "f" | "off" | "no" | "n") => Ok(false),
        Some("1" | "true" | "t" | "on" | "yes" | "y") => Ok(true),
        _ => Err(invalid()),
    }
}

async fn folder_reader(
    database: &Database,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = database
        .begin(headers, &Method::GET, Scope::Profile)
        .await?;
    match &tx.session.device {
        Device::Desktop { app, .. } if app == "photos" => {
            if tx
                .project_resource_grants()
                .await?
                .is_none_or(|caps| !caps.iter().any(|c| c == "drive"))
            {
                return Err(crate::access::Error::Scope.into());
            }
        }
        Device::Browser => (),
        Device::Mobile(_) if tx.session.capabilities.iter().any(|c| c == "drive") => (),
        _ => return Err(crate::access::Error::Scope.into()),
    }
    Ok(tx)
}

pub(crate) async fn folders(
    State(database): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = folder_reader(&database, &headers).await?;
    let result = folder_rows(&mut request, None).await?;
    request.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn folder_rows(
    request: &mut RequestTransaction,
    owners: Option<Vec<String>>,
) -> Result<Value, ApiError> {
    let hidden = hide_photos(&request.session);
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(r#"SELECT (to_jsonb(d)-'data_owner'-'owner_user_id'-'owner_project_id') || jsonb_build_object(
        'can_write',coalesce(lumen_data_role(d.data_owner) IN ('manager','editor'),false) OR d.id IN(SELECT id FROM lumen_drive_shared_folders(true)),
        'count',(SELECT count(*) FROM files f WHERE f.folder_id=d.id AND f.purpose='user' AND f.current AND NOT f.trashed))
        FROM file_folders d WHERE NOT trashed AND (NOT $1 OR (d.id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
        AND ($2::text[] IS NULL OR d.data_owner=ANY(ARRAY(SELECT unnest($2::text[])::lumen_data_owner))) ORDER BY name,id"#)
        .bind(hidden).bind(owners).fetch_all(request.connection()).await?;
    Ok(json!(rows.into_iter().map(public_row).collect::<Vec<_>>()))
}

pub(crate) async fn files(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = database
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let folder = params
        .get("folder")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let name = params.get("name");
    if name.is_some_and(|v| v.chars().count() > 200) {
        return Err(invalid());
    }
    let destination = boolean(params.get("destination"))?;
    let trash = boolean(params.get("trash"))?;
    let hidden = hide_photos(&request.session);
    let mut owner = None;
    let mut project = None;
    if destination {
        owner = Some(request.session.id);
        if let Some(folder) = folder {
            let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,lumen_photo_contains(data_owner,id) AS photo FROM file_folders WHERE id=$1 AND NOT trashed")
                .bind(folder).fetch_optional(request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Zielordner nicht gefunden."))?;
            if hidden && row.try_get::<bool, _>("photo")? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Die Gerätefreigabe wurde entzogen.",
                ));
            }
            owner = Some(row.try_get::<Uuid, _>("owner")?);
            project = row.try_get::<Option<Uuid>, _>("project")?;
        }
        let allowed: bool =
            sqlx::query_scalar("SELECT lumen_drive_folder_write(ROW($1,$2)::lumen_data_owner,$3)")
                .bind(owner)
                .bind(project)
                .bind(folder)
                .fetch_one(request.connection())
                .await?;
        if !allowed {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
            ));
        }
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(r#"SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id') || jsonb_build_object(
        'can_write',coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true)),
        'favorite',EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()))
        FROM files f WHERE ($1::uuid IS NULL OR data_owner=ROW($1,$2)::lumen_data_owner) AND purpose='user' AND current AND trashed=$3
        AND ($4::text IS NULL OR name=$4) AND ($5::uuid IS NULL OR folder_id=$5)
        AND (NOT $6 OR folder_id IS NOT DISTINCT FROM $5::uuid)
        AND (NOT $7 OR (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE) ORDER BY updated DESC LIMIT 1000"#)
        .bind(owner).bind(project).bind(trash).bind(name).bind(folder).bind(destination).bind(hidden).fetch_all(request.connection()).await?;
    request.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(public_row).collect::<Vec<_>>()
    )))
}

pub(crate) async fn destinations(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = folder_reader(&database, &headers).await?;
    let Query(pairs) = Query::<Vec<(String, String)>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let files: Vec<Uuid> = pairs
        .iter()
        .filter(|(k, _)| k == "file")
        .map(|(_, v)| Uuid::parse_str(v).map_err(|_| invalid()))
        .collect::<Result<_, _>>()?;
    if files.len() > 1000 {
        return Err(invalid());
    }
    let params: HashMap<String, String> = pairs.into_iter().collect();
    let folder = params
        .get("folder")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let library = params
        .get("library")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let personal = boolean(params.get("personal"))?;
    let hidden = hide_photos(&request.session);
    let mut scopes = HashSet::<(Uuid, Option<Uuid>)>::new();
    if let Some(library) = library {
        if hidden {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Photos ist für dieses Gerät nicht freigegeben.",
            ));
        }
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM photo_libraries WHERE id=$1")
            .bind(library).fetch_optional(request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Fotobibliothek nicht gefunden."))?;
        scopes.insert((row.try_get("owner")?, row.try_get("project")?));
    }
    let unique: Vec<Uuid> = files
        .into_iter()
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    if !unique.is_empty() {
        // Check all source IDs together; no per-file query for a large selection.
        let rows=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM files WHERE id=ANY($1) AND purpose='user' AND current AND (NOT $2 OR NOT lumen_photo_contains(data_owner,folder_id))")
            .bind(&unique).bind(hidden).fetch_all(request.connection()).await?;
        if rows.len() != unique.len() {
            return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht verfügbar."));
        }
        for row in rows {
            scopes.insert((row.try_get("owner")?, row.try_get("project")?));
        }
    }
    if let Some(folder) = folder {
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM file_folders WHERE id=$1 AND NOT trashed AND (NOT $2 OR NOT lumen_photo_contains(data_owner,id))")
            .bind(folder).bind(hidden).fetch_optional(request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Ordner nicht verfügbar."))?;
        scopes.insert((row.try_get("owner")?, row.try_get("project")?));
    }
    if scopes.len() > 1 {
        request.commit().await?;
        return Ok(Json(json!([])));
    }
    let scope = if personal {
        Some((request.session.id, None))
    } else {
        scopes.into_iter().next()
    };
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(r#"SELECT (to_jsonb(d)-'data_owner'-'owner_user_id'-'owner_project_id') || jsonb_build_object('can_write',true)
        FROM file_folders d WHERE NOT trashed AND lumen_drive_folder_write(data_owner,id)
        AND ($1::uuid IS NULL OR data_owner=ROW($1,$2)::lumen_data_owner)
        AND (NOT $3 OR (id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE) ORDER BY name,id"#)
        .bind(scope.map(|s|s.0)).bind(scope.and_then(|s|s.1)).bind(hidden).fetch_all(request.connection()).await?;
    request.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(public_row).collect::<Vec<_>>()
    )))
}

pub(crate) async fn storage(
    State(database): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = database
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let result = usage(&mut request).await?;
    request.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn usage(request: &mut RequestTransaction) -> Result<Value, ApiError> {
    let SqlJson(mut result): SqlJson<Value> = sqlx::query_scalar(
        r#"SELECT jsonb_build_object(
        'used',coalesce(sum(size),0),'files',coalesce(sum(size) FILTER(WHERE purpose='user'),0),
        'application',coalesce(sum(size) FILTER(WHERE purpose!='user'),0),
        'knowledge',(SELECT coalesce(sum(octet_length(body)),0) FROM documents WHERE NOT deleted),
        'cache',NULL,'limit',0) FROM files"#,
    )
    .fetch_one(request.connection())
    .await?;
    let (bytes, complete) = request.backup_usage().await?;
    result["backups"] = json!(bytes);
    result["backups_complete"] = json!(complete);
    Ok(result)
}
