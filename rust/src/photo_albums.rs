//! Album pages aggregate only currently visible originals, with one bounded page of album IDs.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
    photo_catalog::mimes,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn albums(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let detail = uri.path().strip_prefix("/api/photos/albums/");
    if detail.is_some() && matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let anchor = detail
        .or_else(|| params.get("after").map(String::as_str))
        .map(Uuid::parse_str)
        .transpose()
        .map_err(|_| invalid())?;
    if let Some(id) = anchor {
        let visible: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_albums WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !visible {
            return Err(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."));
        }
    }
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(include_str!("photo_album_page.sql"))
        .bind(anchor)
        .bind(mimes())
        .bind(detail.is_some())
        .fetch_all(tx.connection())
        .await?;
    let mut rows = rows
        .into_iter()
        .map(|v| file_read::public(v.0))
        .collect::<Vec<_>>();
    if detail.is_some() {
        return rows
            .pop()
            .map(Json)
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."));
    }
    let next = if rows.len() > 60 {
        rows.truncate(60);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}

pub(crate) async fn collections(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let counts:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('library',count(*) FILTER(WHERE NOT f.trashed),'trash',count(*) FILTER(WHERE f.trashed),'favorites',count(*) FILTER(WHERE NOT f.trashed AND EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family))) FROM files f WHERE f.purpose='user' AND f.current AND f.mime=ANY($1) AND lumen_photo_contains(f.data_owner,f.folder_id)")
        .bind(mimes()).fetch_one(tx.connection()).await?;
    Ok(Json(counts.0))
}

fn revision(value: Option<&Value>) -> Result<i64, ApiError> {
    value
        .and_then(|v| {
            v.as_i64()
                .or_else(|| v.as_str().and_then(|s| s.parse().ok()))
        })
        .filter(|v| *v >= 1)
        .ok_or_else(invalid)
}
pub(crate) fn title(body: &Value) -> Result<&str, ApiError> {
    let text = body["title"].as_str().ok_or_else(invalid)?;
    let clean = text.trim();
    if text.chars().count() > 200 || clean.is_empty() || clean.chars().any(|c| c < ' ') {
        return Err(invalid());
    }
    Ok(clean)
}

pub(crate) async fn edit(
    State(db): State<Database>,
    request: axum::extract::Request,
) -> Result<Json<Value>, ApiError> {
    use crate::{drive_edit, file_upload::Owner};
    use sqlx::Row;
    let headers = request.headers().clone();
    let method = request.method().clone();
    let uri = request.uri().clone();
    reject_retired_scope(&uri)?;
    let access = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(access.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let body: Value = if method == Method::DELETE {
        Value::Null
    } else {
        let bytes = tokio::time::timeout(
            std::time::Duration::from_secs(60),
            axum::body::to_bytes(request.into_body(), 16384),
        )
        .await
        .map_err(|_| invalid())?
        .map_err(|_| invalid())?;
        serde_json::from_slice(&bytes).map_err(|_| invalid())?
    };
    if method != Method::DELETE && !body.is_object() {
        return Err(invalid());
    }
    let name = if method == Method::POST || method == Method::PATCH {
        Some(title(&body)?)
    } else {
        None
    };
    let identity = if method == Method::POST {
        None
    } else {
        Some(
            uri.path()
                .strip_prefix("/api/photos/albums/")
                .and_then(|s| s.split('/').next())
                .and_then(|s| Uuid::parse_str(s).ok())
                .ok_or_else(invalid)?,
        )
    };
    let expected = if method == Method::PATCH {
        Some(revision(body.get("revision"))?)
    } else if method == Method::DELETE {
        let Query(params) =
            Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
        Some(revision(
            params
                .get("revision")
                .map(|s| Value::String(s.clone()))
                .as_ref(),
        )?)
    } else {
        None
    };
    let ids = if method == Method::PUT {
        let files = body["files"]
            .as_array()
            .filter(|v| !v.is_empty() && v.len() <= 200)
            .ok_or_else(invalid)?;
        files
            .iter()
            .map(|v| {
                v.as_str()
                    .and_then(|s| Uuid::parse_str(s).ok())
                    .ok_or_else(invalid)
            })
            .collect::<Result<Vec<_>, _>>()?
    } else {
        vec![]
    };
    let remove = if method == Method::PUT {
        drive_edit::boolean(&body, "remove", Some(false))?
    } else {
        false
    };
    let mut tx = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    if method == Method::POST {
        let record:SqlJson<Value>=sqlx::query_scalar("INSERT INTO photo_albums(id,data_owner,title) VALUES($1,ROW(lumen_uid(),NULL)::lumen_data_owner,$2) RETURNING to_jsonb(photo_albums)||jsonb_build_object('can_write',true)")
            .bind(Uuid::new_v4()).bind(name).fetch_one(tx.connection()).await?;
        tx.commit().await?;
        return Ok(Json(file_read::public(record.0)));
    }
    let identity = identity.ok_or_else(invalid)?;
    let current_revision = i64::from(locked_revision(&mut tx, identity).await?);
    if expected.is_some_and(|v| v != current_revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Album wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    let result = if method == Method::PATCH {
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE photo_albums SET title=$1,revision=revision+1 WHERE id=$2 RETURNING to_jsonb(photo_albums)||jsonb_build_object('can_write',true)").bind(name).bind(identity).fetch_one(tx.connection()).await?;
        file_read::public(row.0)
    } else if method == Method::DELETE {
        sqlx::query("DELETE FROM photo_albums WHERE id=$1")
            .bind(identity)
            .execute(tx.connection())
            .await?;
        json!({"deleted":true})
    } else {
        let rows=sqlx::query("SELECT id,family,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM files f WHERE id=ANY($1) AND f.current AND f.purpose='user' AND f.mime=ANY($2) AND NOT f.trashed AND lumen_photo_contains(f.data_owner,f.folder_id)").bind(&ids).bind(mimes()).fetch_all(tx.connection()).await?;
        if rows.len() != ids.iter().collect::<std::collections::HashSet<_>>().len() {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Ein Foto ist nicht mehr verfügbar.",
            ));
        }
        let mut changed = 0;
        for row in rows {
            let source: Uuid = row.try_get("id")?;
            let family: Uuid = row.try_get("family")?;
            let result = if remove {
                sqlx::query("DELETE FROM photo_album_items WHERE album_id=$1 AND family=$2")
                    .bind(identity)
                    .bind(family)
                    .execute(tx.connection())
                    .await?
            } else {
                sqlx::query("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT DO NOTHING").bind(identity).bind(Owner::row(&row)?.sql()).bind(family).bind(source).execute(tx.connection()).await?
            };
            changed += result.rows_affected();
        }
        if changed > 0 {
            sqlx::query("UPDATE photo_albums SET revision=revision+1 WHERE id=$1")
                .bind(identity)
                .execute(tx.connection())
                .await?;
        }
        json!({"updated":true})
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn locked_revision(
    tx: &mut crate::access::RequestTransaction,
    identity: Uuid,
) -> Result<i32, ApiError> {
    use crate::file_upload::{self, Owner};
    use sqlx::Row;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) AS writable FROM photo_albums WHERE id=$1")
        .bind(identity).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Album nicht gefunden."))?;
    if !row.try_get::<bool, _>("writable")? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    let owner = Owner::row(&row)?;
    file_upload::lock_project_owner(tx, &owner).await?;
    let row = sqlx::query("SELECT revision FROM photo_albums WHERE id=$1 FOR UPDATE")
        .bind(identity)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."))?;
    let current_revision = row.try_get::<i32, _>("revision")?;
    Ok(current_revision)
}
