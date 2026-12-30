//! Album pages aggregate only currently visible originals, with one bounded page of album IDs.
use crate::{
    access::{Database, Error, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    file_read,
    photo_catalog::mimes,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// The photo of an album item `m` as the app's album page counts it.
macro_rules! shown {
    () => {
        concat!("f.family=m.family AND f.data_owner=m.data_owner AND f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) AND ",include_str!("photo_tile.sql"))
    };
}

pub async fn albums(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let detail = uri.path().strip_prefix("/api/photos/albums/");
    if detail.is_some() && tx.session.device.phone_like() {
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
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(
        include_str!("photo_album_page.sql").replace("{tile}", crate::photo_catalog::TILE),
    ))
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

pub async fn collections(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let browser = matches!(tx.session.device, crate::access::Device::Browser);
    let counts:SqlJson<Value>=sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object(
            'library',count(*) FILTER(WHERE NOT f.trashed),
            'trash',count(*) FILTER(WHERE f.trashed),
            'can_empty',$2::boolean AND count(*) FILTER(WHERE f.trashed AND f.owner_user_id=lumen_uid() AND f.owner_project_id IS NULL)>0,
            'favorites',count(*) FILTER(WHERE NOT f.trashed AND EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family)))
         FROM files f WHERE f.purpose='user' AND f.current AND f.mime=ANY($1)
            AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) AND (f.trashed OR ",include_str!("photo_tile.sql"),")"))
        .bind(mimes()).bind(browser).fetch_one(tx.connection()).await?;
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
pub fn title(body: &Value) -> Result<&str, ApiError> {
    let text = body["title"].as_str().ok_or_else(invalid)?;
    let clean = text.trim();
    if text.chars().count() > 200 || clean.is_empty() || clean.chars().any(|c| c < ' ') {
        return Err(invalid());
    }
    Ok(clean)
}

pub async fn edit(
    State(db): State<Database>,
    request: axum::extract::Request,
) -> Result<Json<Value>, ApiError> {
    use crate::drive_edit;
    let headers = request.headers().clone();
    let method = request.method().clone();
    let uri = request.uri().clone();
    let access = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if access.session.device.phone_like() {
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
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let result = apply(&mut tx, &method, identity, name, expected, &ids, remove).await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// What the app and a run do to an album, in one place: POST makes one of her own, PATCH renames it at `expected`,
/// DELETE removes it, PUT puts `ids` in or, with `remove`, takes them out.
async fn apply(
    tx: &mut RequestTransaction,
    method: &Method,
    identity: Option<Uuid>,
    name: Option<&str>,
    expected: Option<i64>,
    ids: &[Uuid],
    remove: bool,
) -> Result<Value, ApiError> {
    use crate::file_upload::Owner;
    use sqlx::Row;
    if *method == Method::POST {
        let record:SqlJson<Value>=sqlx::query_scalar("INSERT INTO photo_albums(id,data_owner,title) VALUES($1,ROW(lumen_uid(),NULL)::lumen_data_owner,$2) RETURNING to_jsonb(photo_albums)||jsonb_build_object('can_write',true)")
            .bind(Uuid::new_v4()).bind(name).fetch_one(tx.connection()).await?;
        return Ok(file_read::public(record.0));
    }
    let identity = identity.ok_or_else(invalid)?;
    let current_revision = i64::from(locked_revision(tx, identity).await?);
    if expected.is_some_and(|v| v != current_revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Album wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    let result = if *method == Method::PATCH {
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE photo_albums SET title=$1,revision=revision+1 WHERE id=$2 RETURNING to_jsonb(photo_albums)||jsonb_build_object('can_write',true)").bind(name).bind(identity).fetch_one(tx.connection()).await?;
        file_read::public(row.0)
    } else if *method == Method::DELETE {
        sqlx::query("DELETE FROM photo_albums WHERE id=$1")
            .bind(identity)
            .execute(tx.connection())
            .await?;
        json!({"deleted":true})
    } else {
        let rows=sqlx::query("SELECT id,family,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM files f WHERE id=ANY($1) AND f.current AND f.purpose='user' AND f.mime=ANY($2) AND NOT f.trashed AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))").bind(ids).bind(mimes()).fetch_all(tx.connection()).await?;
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
    Ok(result)
}

/// `lumen_drive_folders` with `albums`: her photo albums. What one holds `lumen_files_search` finds (`album`), which
/// marks the names as it does those of every file.
pub(crate) async fn listing(call: &mut ToolCall) -> Result<Value, ApiError> {
    call.document_area("photos").await?;
    let owners = call.file_owners().await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!("SELECT jsonb_build_object('id',a.id,'title',a.title,'revision',a.revision,'photos',count(f.id)) FROM photo_albums a LEFT JOIN photo_album_items m ON m.album_id=a.id LEFT JOIN files f ON ", shown!(), " WHERE $2::text[] IS NULL OR a.data_owner=ANY(ARRAY(SELECT unnest($2::text[])::lumen_data_owner)) GROUP BY a.id ORDER BY a.created DESC,a.id"))
        .bind(mimes())
        .bind(owners)
        .fetch_all(call.request.connection())
        .await?;
    Ok(json!(rows.into_iter().map(|row| row.0).collect::<Vec<_>>()))
}

/// The album is one she sees and whose names every reader of the conversation may see.
pub(crate) async fn visible(call: &mut ToolCall, id: Uuid) -> Result<(), ApiError> {
    let owners = call.file_owners().await?;
    let there: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_albums WHERE id=$1 AND ($2::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($2::text[])::lumen_data_owner))))")
        .bind(id)
        .bind(owners)
        .fetch_one(call.request.connection())
        .await?;
    if !there {
        return Err(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."));
    }
    Ok(())
}

/// `lumen_drive_edit` with `kind` album: the same operations and permissions as in the app.
pub(crate) async fn change(call: &mut ToolCall) -> Result<Value, ApiError> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Change {
        #[serde(rename = "kind")]
        _kind: String,
        action: String,
        id: Option<Uuid>,
        name: Option<String>,
        revision: Option<i64>,
        #[serde(default)]
        files: Vec<Uuid>,
    }
    let args: Change = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    call.document_area("photos").await?;
    if call.request.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let name = args
        .name
        .as_deref()
        .map(|name| title(&json!({"title":name})).map(str::to_owned))
        .transpose()?;
    let name = name.as_deref();
    let files = &args.files;
    if let Some(id) = args.id {
        visible(call, id).await?;
    }
    match (args.action.as_str(), args.id, name, args.revision) {
        ("create", None, Some(name), None) => {
            let tx = &mut call.request;
            let album = apply(tx, &Method::POST, None, Some(name), None, &[], false).await?;
            if !files.is_empty() {
                let id = album["id"].as_str().and_then(|id| id.parse().ok());
                apply(tx, &Method::PUT, id, None, None, files, false).await?;
            }
            let photos = files.iter().collect::<std::collections::HashSet<_>>().len();
            Ok(json!({"id":album["id"],"title":album["title"],"photos":photos}))
        }
        ("rename", Some(id), Some(name), Some(revision)) if files.is_empty() => {
            // After other steps of one card on this album it counts from where they left it.
            let (at, _) = crate::acts::chain(call, id, revision).await?;
            let tx = &mut call.request;
            let mut album = apply(
                tx,
                &Method::PATCH,
                Some(id),
                Some(name),
                Some(at),
                &[],
                false,
            )
            .await?;
            crate::acts::way_back(
                call.allowed(),
                &mut album,
                |album| json!({"target":id,"from":at,"to":album["revision"]}),
            );
            Ok(album)
        }
        (action @ ("add" | "remove"), Some(id), None, None) if !files.is_empty() => {
            let tx = &mut call.request;
            let at = i64::from(locked_revision(tx, id).await?);
            apply(
                tx,
                &Method::PUT,
                Some(id),
                None,
                None,
                files,
                action == "remove",
            )
            .await?;
            let now = locked_revision(tx, id).await?;
            let mut answer = json!({"id":id,"revision":now,"updated":true});
            crate::acts::way_back(call.allowed(), &mut answer, |_| {
                let mut moved = json!({"target":id,"from":at,"to":now});
                if action == "add" {
                    moved["before"] = json!({});
                }
                moved
            });
            Ok(answer)
        }
        _ => Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, NEEDS)),
    }
}

const NEEDS: &str = "Ein Album braucht bei create name, bei rename id, name und revision, bei add und remove id und files.";

pub async fn locked_revision(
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
