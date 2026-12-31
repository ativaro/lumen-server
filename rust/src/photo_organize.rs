//! A revision-bound selection commits as one change, including its folder checks and events.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    drive_edit,
    file_upload::Owner,
    photo_albums,
    photo_catalog::mimes,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::Row;
use std::collections::HashMap;
use uuid::Uuid;
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ein ausgewähltes Foto wurde geändert oder entfernt. Bitte neu laden.",
);
fn conflict(e: sqlx::Error) -> ApiError {
    if e.as_database_error().and_then(|d| d.code()).as_deref() == Some("23505") {
        ApiError(
            StatusCode::CONFLICT,
            "Im Zielordner existiert bereits eine Datei mit diesem Namen. Keine Auswahl wurde geändert.",
        )
    } else {
        e.into()
    }
}
pub(crate) async fn organize(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let access = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if access.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 16384),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if body.as_object().is_none_or(|o| {
        o.keys()
            .any(|k| !matches!(k.as_str(), "files" | "action" | "album_id"))
    }) {
        return Err(invalid());
    }
    let selected = body["files"]
        .as_array()
        .filter(|a| !a.is_empty() && a.len() <= 100)
        .ok_or_else(invalid)?;
    let action = body["action"]
        .as_str()
        .filter(|s| matches!(*s, "trash" | "restore" | "album-add" | "album-remove"))
        .ok_or_else(invalid)?;
    let album = drive_edit::id(&body, "album_id")?;
    let mut chosen = HashMap::new();
    for file in selected {
        let id = drive_edit::id(file, "id")?.ok_or_else(invalid)?;
        let rev = drive_edit::revision(file)?;
        if chosen.insert(id, rev).is_some() {
            return Err(invalid());
        }
    }
    if action.starts_with("album-") != album.is_some() {
        return Err(invalid());
    }
    let ids = chosen.keys().copied().collect::<Vec<_>>();
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let scopes=sqlx::query("SELECT DISTINCT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM files WHERE id=ANY($1) ORDER BY owner,project").bind(&ids).fetch_all(tx.connection()).await?;
    for row in scopes {
        let owner = Owner::row(&row)?;
        if action == "trash" && owner.1.is_none() && owner.0 != tx.session.id {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(owner.key())
                .execute(tx.connection())
                .await?;
            let allowed:bool=sqlx::query_scalar("SELECT coalesce(bool_and(lumen_drive_file_write(data_owner,family)),false) FROM lumen_visible_photos WHERE id=ANY($1) AND owner_user_id=$2 AND owner_project_id IS NULL")
                .bind(&ids).bind(owner.0).fetch_one(tx.connection()).await?;
            if !allowed {
                return Err(Error::Scope.into());
            }
            continue;
        }
        let allowed:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IS NOT NULL AND (NOT $2 OR lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor')),false)")
            .bind(owner.sql()).bind(album.is_none()).fetch_one(tx.connection()).await?;
        if !allowed {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(tx.connection())
            .await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,$2)")
            .bind(owner.sql())
            .bind(album.is_none())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                if e.as_database_error().and_then(|d| d.code()).as_deref() == Some("42501") {
                    ApiError(
                        StatusCode::FORBIDDEN,
                        "Dieser Bereich ist nicht freigegeben.",
                    )
                } else {
                    e.into()
                }
            })?;
    }
    if let Some(id) = album {
        photo_albums::locked_revision(&mut tx, id).await?;
    }
    let sql = format!(
        "SELECT f.id,(f.data_owner).user_id AS owner,(f.data_owner).project_id AS project,f.family,f.revision,f.trashed,f.folder_id FROM files f WHERE f.id=ANY($1) AND f.mime=ANY($2) AND EXISTS(SELECT FROM lumen_visible_photos v WHERE v.id=f.id) ORDER BY f.id{}",
        if album.is_none() { " FOR UPDATE" } else { "" }
    );
    let rows = sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(&ids)
        .bind(mimes())
        .fetch_all(tx.connection())
        .await?;
    if rows.len() != chosen.len() {
        return Err(CHANGED);
    }
    for row in &rows {
        let id: Uuid = row.try_get("id")?;
        if chosen[&id] != i64::from(row.try_get::<i32, _>("revision")?) {
            return Err(CHANGED);
        }
    }
    if let Some(album) = album {
        let mut changed = 0;
        for row in &rows {
            if row.try_get::<bool, _>("trashed")? {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Fotos im Papierkorb zuerst wiederherstellen.",
                ));
            }
            let id: Uuid = row.try_get("id")?;
            let family: Uuid = row.try_get("family")?;
            let result = if action == "album-add" {
                sqlx::query("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT DO NOTHING").bind(album).bind(Owner::row(row)?.sql()).bind(family).bind(id).execute(tx.connection()).await?
            } else {
                sqlx::query("DELETE FROM photo_album_items WHERE album_id=$1 AND family=$2")
                    .bind(album)
                    .bind(family)
                    .execute(tx.connection())
                    .await?
            };
            changed += result.rows_affected();
        }
        if changed > 0 {
            sqlx::query("UPDATE photo_albums SET revision=revision+1 WHERE id=$1")
                .bind(album)
                .execute(tx.connection())
                .await?;
        }
    } else {
        let trash = action == "trash";
        for row in &rows {
            let id: Uuid = row.try_get("id")?;
            let family: Uuid = row.try_get("family")?;
            let owner = Owner::row(row)?;
            if !trash && let Some(folder) = row.try_get::<Option<Uuid>, _>("folder_id")? {
                let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM file_folders WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND NOT trashed)").bind(folder).bind(owner.sql()).fetch_one(tx.connection()).await?;
                if !exists {
                    return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
                }
                let allowed: bool = sqlx::query_scalar(
                    "SELECT lumen_drive_folder_write($1::text::lumen_data_owner,$2)",
                )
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
            sqlx::query("UPDATE files SET trashed=$1,revision=revision+1,updated=now() WHERE data_owner=$2::text::lumen_data_owner AND family=$3").bind(trash).bind(owner.sql()).bind(family).execute(tx.connection()).await.map_err(conflict)?;
            drive_edit::event(
                &mut tx,
                &owner,
                if trash {
                    "file.trashed"
                } else {
                    "file.restored"
                },
                json!({"id":id,"family":family}),
            )
            .await?;
        }
    }
    tx.commit().await?;
    Ok(Json(json!({"updated":rows.len()})))
}
