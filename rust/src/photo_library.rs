//! Library settings stay in the caller's existing Photos and project scope.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    file_read,
    photo_catalog::FORMATS,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::collections::HashMap;
use uuid::Uuid;

/// A library as she is shown it, read or just saved.
macro_rules! shown {
    () => {
        "to_jsonb(l) || jsonb_build_object('can_manage',lumen_data_role(data_owner)='manager','available',lumen_photo_contains(data_owner,folder_id),'can_write',lumen_drive_folder_write(data_owner,folder_id),'folder_name',(SELECT name FROM file_folders WHERE id=l.folder_id),'personal',data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner)"
    };
}

pub(crate) async fn settings(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let identity = params
        .get("library_id")
        .map(|s| Uuid::parse_str(s))
        .transpose()
        .map_err(|_| invalid())?;
    let rows=sqlx::query(concat!("SELECT ", shown!(), " AS body, data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner AS personal FROM photo_libraries l WHERE ($1::uuid IS NULL OR id=$1) ORDER BY id"))
        .bind(identity).fetch_all(tx.connection()).await?;
    if identity.is_some() {
        let row = rows.into_iter().next().ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Fotobibliothek nicht gefunden.",
        ))?;
        return Ok(Json(file_read::public(
            row.try_get::<SqlJson<Value>, _>("body")?.0,
        )));
    }
    let has_personal = rows
        .iter()
        .map(|r| r.try_get::<bool, _>("personal"))
        .collect::<Result<Vec<_>, _>>()?
        .into_iter()
        .any(|v| v);
    let can_create = sqlx::query_scalar::<_, bool>(
        "SELECT coalesce(lumen_data_role(ROW(lumen_uid(),NULL)::lumen_data_owner)='manager',false)",
    )
    .fetch_one(tx.connection())
    .await?
        && !has_personal;
    let values = rows
        .into_iter()
        .map(|r| {
            r.try_get::<SqlJson<Value>, _>("body")
                .map(|v| file_read::public(v.0))
        })
        .collect::<Result<Vec<_>, _>>()?;
    let shared:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT DISTINCT jsonb_build_object('id',root_id,'name',name,'shared_by',shared_by,'visible',visible) FROM lumen_photo_shares() ORDER BY 1")
        .fetch_all(tx.connection()).await?;
    Ok(Json(
        json!({"shared":shared,"enabled":values.iter().any(|v|v["enabled"]==true),
        "available":values.iter().any(|v|v["enabled"]==true && v["available"]==true),
        "folder_id":null,"revision":0,"can_create":can_create,
        "unavailable_count":values.iter().filter(|v|v["enabled"]==true && v["available"]==false).count(),
        "libraries":values,"supported_mimes":crate::photo_catalog::mimes()}),
    ))
}

pub(crate) async fn formats(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    // A fixed list of what Photos takes: her phone reads it too, to offer the same files.
    let _tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;

    Ok(Json(
        json!({"accept":FORMATS.iter().map(|v|v.0).collect::<Vec<_>>().join(","),
        "formats":FORMATS.iter().map(|(extension,mime)|json!({"extension":extension,"mime":mime,"kind":if mime.starts_with("video/"){"video"}else{"image"}})).collect::<Vec<_>>()}),
    ))
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: axum::extract::Request,
) -> Result<Json<Value>, ApiError> {
    use crate::{
        drive_edit,
        file_upload::{self, Owner},
    };
    let headers = request.headers().clone();
    let access = db
        .begin(&headers, &Method::PUT, Scope::Area("photos"))
        .await?;
    if access.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if body.as_object().is_none_or(|o| {
        o.keys().any(|k| {
            !matches!(
                k.as_str(),
                "library_id" | "enabled" | "auto_analysis" | "folder_id" | "revision"
            )
        })
    }) {
        return Err(invalid());
    }
    let id = drive_edit::id(&body, "library_id")?;
    let mut folder = drive_edit::id(&body, "folder_id")?;
    let enabled = drive_edit::boolean(&body, "enabled", Some(false))?;
    let auto = if body.get("auto_analysis").is_none_or(Value::is_null) {
        None
    } else {
        Some(drive_edit::boolean(&body, "auto_analysis", None)?)
    };
    let revision = match body.get("revision") {
        None => 0,
        Some(v) => v
            .as_i64()
            .or_else(|| v.as_str().and_then(|s| s.parse().ok()))
            .filter(|v| *v >= 0)
            .ok_or_else(invalid)?,
    };
    if enabled && folder.is_none() {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let owner = if let Some(id) = id {
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM photo_libraries WHERE id=$1")
            .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Fotobibliothek nicht gefunden."))?;
        Owner::row(&row)?
    } else {
        file_upload::destination(&mut tx, &mut folder, None).await?
    };
    file_upload::lock_project_owner(&mut tx, &owner).await?;
    let manager: bool = sqlx::query_scalar(
        "SELECT coalesce(lumen_data_role($1::text::lumen_data_owner)='manager',false)",
    )
    .bind(owner.sql())
    .fetch_one(tx.connection())
    .await?;
    if !manager {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Du darfst diese Fotobibliothek nicht verwalten.",
        ));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    let current = sqlx::query(
        "SELECT id,revision FROM photo_libraries WHERE data_owner=$1::text::lumen_data_owner",
    )
    .bind(owner.sql())
    .fetch_optional(tx.connection())
    .await?;
    if let Some(row) = &current
        && Some(row.try_get::<Uuid, _>("id")?) != id
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Für diesen Zielordner besteht bereits eine Bibliothek. Bitte diese Bibliothek bearbeiten.",
        ));
    }
    let expected = if let Some(row) = current {
        i64::from(row.try_get::<i32, _>("revision")?)
    } else {
        0
    };
    if revision != expected {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Photos-Einstellungen wurden inzwischen geändert. Bitte neu laden.",
        ));
    }
    if let Some(folder) = folder {
        let present:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM file_folders WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND NOT trashed)").bind(folder).bind(owner.sql()).fetch_one(tx.connection()).await?;
        if !present {
            return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
        }
        let allowed: bool =
            sqlx::query_scalar("SELECT lumen_drive_folder_write($1::text::lumen_data_owner,$2)")
                .bind(owner.sql())
                .bind(folder)
                .fetch_one(tx.connection())
                .await?;
        if !allowed {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
            ));
        }
    }
    let saved:Uuid=sqlx::query_scalar("INSERT INTO photo_libraries(data_owner,enabled,folder_id,auto_analysis) VALUES($1::text::lumen_data_owner,$2,$3,coalesce($4,true)) ON CONFLICT(data_owner) DO UPDATE SET enabled=excluded.enabled,folder_id=excluded.folder_id,auto_analysis=coalesce($4,photo_libraries.auto_analysis),revision=photo_libraries.revision+1 RETURNING id")
        .bind(owner.sql()).bind(enabled).bind(folder).bind(auto).fetch_one(tx.connection()).await?;
    let result: SqlJson<Value> = sqlx::query_scalar(concat!(
        "SELECT ",
        shown!(),
        " FROM photo_libraries l WHERE id=$1"
    ))
    .bind(saved)
    .fetch_one(tx.connection())
    .await?;
    drive_edit::event(&mut tx, &owner, "photos.settings", json!({})).await?;
    tx.commit().await?;
    Ok(Json(file_read::public(result.0)))
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Visibility {
    visible: bool,
    /// Hidden from one of its pictures: every grant that shows that picture closes with this one.
    photo: Option<Uuid>,
}

pub(crate) async fn shared(
    State(db): State<Database>,
    headers: HeaderMap,
    axum::extract::Path(folder): axum::extract::Path<Uuid>,
    Json(body): Json<Visibility>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    if !sqlx::query_scalar::<_, bool>(
        "SELECT EXISTS(SELECT FROM lumen_photo_shares() WHERE root_id=$1)",
    )
    .bind(folder)
    .fetch_one(tx.connection())
    .await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
    }
    let update = if body.visible {
        sqlx::query("DELETE FROM photo_hidden_folders WHERE user_id=lumen_uid() AND folder_id=$1")
            .bind(folder)
    } else {
        sqlx::query("INSERT INTO photo_hidden_folders SELECT DISTINCT lumen_uid(),root_id FROM lumen_photo_shares() WHERE root_id=$1 OR folder_id=(SELECT folder_id FROM files WHERE id=$2) ON CONFLICT DO NOTHING")
            .bind(folder)
            .bind(body.photo)
    };
    if update.execute(tx.connection()).await?.rows_affected() > 0 {
        let owner = crate::file_upload::Owner(tx.session.id, None);
        crate::drive_edit::event(&mut tx, &owner, "photos.settings", json!({})).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({})))
}
