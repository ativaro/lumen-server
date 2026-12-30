//! File families and folder trees mutate under the same owner fence as uploads and shares.
pub mod trash;
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    drive::public_row,
    file_read,
    file_upload::{self, Owner},
};
use axum::{
    Json,
    extract::{MatchedPath, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::{
    collections::{HashMap, HashSet},
    time::Duration,
};
use uuid::Uuid;

const WRITE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
);
const FILE: ApiError = ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden.");
const FOLDER: ApiError = ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden.");
const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Datei wurde inzwischen geändert. Bitte neu laden.",
);

pub(crate) fn name(body: &Value) -> Result<&str, ApiError> {
    let value = body["name"].as_str().ok_or_else(invalid)?;
    let name = value.trim();
    if value.chars().count() > 200
        || name.is_empty()
        || matches!(name, "." | "..")
        || name.chars().any(|c| c < ' ' || c == '/' || c == '\\')
    {
        return Err(invalid());
    }
    Ok(name)
}
pub fn id(body: &Value, key: &str) -> Result<Option<Uuid>, ApiError> {
    if body[key].is_null() {
        return Ok(None);
    }
    body[key]
        .as_str()
        .and_then(|s| Uuid::parse_str(s).ok())
        .map(Some)
        .ok_or_else(invalid)
}
pub fn revision(body: &Value) -> Result<i64, ApiError> {
    body["revision"]
        .as_i64()
        .filter(|n| *n >= 1)
        .ok_or_else(invalid)
}
pub fn boolean(body: &Value, key: &str, default: Option<bool>) -> Result<bool, ApiError> {
    match body.get(key) {
        None => default.ok_or_else(invalid),
        Some(Value::Bool(v)) => Ok(*v),
        Some(Value::Number(n)) if n.as_i64() == Some(0) => Ok(false),
        Some(Value::Number(n)) if n.as_i64() == Some(1) => Ok(true),
        Some(Value::String(s)) => match s.to_ascii_lowercase().as_str() {
            "0" | "false" | "f" | "off" | "no" | "n" => Ok(false),
            "1" | "true" | "t" | "on" | "yes" | "y" => Ok(true),
            _ => Err(invalid()),
        },
        _ => Err(invalid()),
    }
}
fn conflict(error: sqlx::Error, folder: bool) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| e.code().as_deref() == Some("23505"))
    {
        ApiError(
            StatusCode::CONFLICT,
            if folder {
                "Ein Ordner mit diesem Namen ist bereits vorhanden."
            } else {
                "Im Zielordner existiert bereits eine Datei mit diesem Namen."
            },
        )
    } else {
        error.into()
    }
}
async fn actor(
    database: &Database,
    headers: &HeaderMap,
    method: &Method,
    bridge: bool,
    folder: bool,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        return Ok(database.begin_device(headers, "drive").await?);
    }
    let tx = database
        .begin(
            headers,
            method,
            if folder {
                Scope::Area("drive")
            } else {
                Scope::File { inbox_copy: false }
            },
        )
        .await?;
    if folder
        && matches!(
            tx.session.device,
            Device::Desktop { .. } | Device::Paired(_)
        )
    {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}
async fn lock(tx: &mut RequestTransaction, owner: &Owner) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    file_upload::lock_project_owner(tx, owner).await
}
async fn folder_access(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
) -> Result<(), ApiError> {
    let allowed: bool =
        sqlx::query_scalar("SELECT lumen_drive_folder_write($1::text::lumen_data_owner,$2)")
            .bind(owner.sql())
            .bind(folder)
            .fetch_one(tx.connection())
            .await?;
    if !allowed {
        return Err(WRITE);
    }
    Ok(())
}
pub(crate) async fn mobile(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
) -> Result<(), ApiError> {
    if matches!(
        tx.session.device,
        Device::Mobile(_) | Device::Desktop { .. }
    ) {
        let photos = file_upload::is_photo(tx, owner, folder).await?;
        file_upload::mobile_lock(tx, photos).await?;
    }
    Ok(())
}
pub(crate) async fn row(
    tx: &mut RequestTransaction,
    identity: Uuid,
    folder: bool,
    locked: bool,
) -> Result<(Owner, Value), ApiError> {
    let table = if folder { "file_folders" } else { "files" };
    let suffix = if locked { " FOR UPDATE" } else { "" };
    let row=sqlx::QueryBuilder::new("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,to_jsonb(t) AS value FROM ")
        .push(table).push(" t WHERE id=").push_bind(identity).push(suffix).build()
        .fetch_optional(tx.connection()).await?.ok_or(if folder {FOLDER} else {FILE})?;
    Ok((
        Owner::row(&row)?,
        row.try_get::<SqlJson<Value>, _>("value")?.0,
    ))
}
pub async fn event(
    tx: &mut RequestTransaction,
    owner: &Owner,
    kind: &str,
    payload: Value,
) -> Result<(), ApiError> {
    let payload = tx.event_payload(payload);
    sqlx::query(
        "INSERT INTO events(data_owner,kind,payload) VALUES($1::text::lumen_data_owner,$2,$3)",
    )
    .bind(owner.sql())
    .bind(kind)
    .bind(SqlJson(payload))
    .execute(tx.connection())
    .await?;
    Ok(())
}
fn public(mut row: Value) -> Value {
    for key in ["data_owner", "owner_user_id", "owner_project_id"] {
        row.as_object_mut().expect("database row").remove(key);
    }
    public_row(SqlJson(row))
}

pub async fn handle(
    State(database): State<Database>,
    route: MatchedPath,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let path = route.as_str();
    let folder = path.contains("folders");
    let bridge = path.starts_with("/bridge/");
    let favorite = path.ends_with("/favorite");
    let identity = if path.contains("{identity}") {
        Some(
            Uuid::parse_str(
                uri.path()
                    .trim_end_matches("/favorite")
                    .rsplit('/')
                    .next()
                    .ok_or_else(invalid)?,
            )
            .map_err(|_| invalid())?,
        )
    } else {
        None
    };
    let headers = request.headers().clone();
    let method = request.method().clone();
    actor(&database, &headers, &method, bridge, folder)
        .await?
        .commit()
        .await?;
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let object = body.as_object().ok_or_else(invalid)?;
    if !folder
        && !favorite
        && object
            .keys()
            .any(|k| !matches!(k.as_str(), "name" | "revision" | "folder_id" | "trashed"))
    {
        return Err(invalid());
    }
    let mut tx = actor(&database, &headers, &method, bridge, folder).await?;
    let result = if folder {
        edit_folder(&mut tx, identity, &body, bridge).await?
    } else {
        if !bridge {
            file_read::authorize(&mut tx, identity.ok_or_else(invalid)?, false).await?;
        }
        edit_file(
            &mut tx,
            identity.ok_or_else(invalid)?,
            &body,
            bridge,
            favorite,
            database.origin(),
        )
        .await?
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn edit_file(
    tx: &mut RequestTransaction,
    identity: Uuid,
    body: &Value,
    bridge: bool,
    favorite: bool,
    origin: &str,
) -> Result<Value, ApiError> {
    let (owner, initial) = row(tx, identity, false, false).await?;
    if initial["purpose"] != "user" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Datei gehört zu einer App. Zuerst in Drive speichern.",
        ));
    }
    lock(tx, &owner).await?;
    let binding = file_read::binding(tx, identity).await?;
    file_read::file(tx, identity, binding, origin).await?;
    if !favorite {
        let allowed: bool = sqlx::query_scalar(
            "SELECT lumen_drive_file_write(data_owner,family) FROM files WHERE id=$1",
        )
        .bind(identity)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(FILE)?;
        if !allowed {
            return Err(WRITE);
        }
    }
    let (_, old) = row(tx, identity, false, !favorite).await?;
    let family = id(&old, "family")?.ok_or(FILE)?;
    let previous = id(&old, "folder_id")?;
    mobile(tx, &owner, previous).await?;
    if favorite {
        let enabled = boolean(body, "favorite", None)?;
        let user = tx.session.id;
        if enabled {
            sqlx::query("INSERT INTO file_favorites(user_id,family,data_owner) VALUES($1,$2,$3::text::lumen_data_owner) ON CONFLICT DO NOTHING")
                .bind(user).bind(family).bind(owner.sql()).execute(tx.connection()).await?;
        } else {
            sqlx::query("DELETE FROM file_favorites WHERE user_id=$1 AND family=$2")
                .bind(user)
                .bind(family)
                .execute(tx.connection())
                .await?;
        }
        return Ok(json!({"favorite":enabled}));
    }
    let name = name(body)?;
    let revision = revision(body)?;
    let folder = id(body, "folder_id")?;
    let trashed = boolean(body, "trashed", Some(false))?;
    if bridge
        && old["current"] == true
        && old["revision"].as_i64().is_some_and(|r| r > revision)
        && old["name"] == name
        && previous == folder
        && old["trashed"] == trashed
    {
        return Ok(file_read::public(
            file_read::file_row(tx, identity, binding).await?,
        ));
    }
    if old["current"] != true || old["revision"] != revision {
        return Err(CONFLICT);
    }
    if folder != previous {
        folder_access(tx, &owner, folder).await?;
        mobile(tx, &owner, folder).await?;
    }
    if let Some(folder) = folder
        && !tx
            .upload_folder_exists(&owner, folder, Some(folder) == previous)
            .await?
    {
        return Err(FOLDER);
    }
    sqlx::query("UPDATE files SET name=$1,folder_id=$2,trashed=$3,revision=revision+1,updated=now() WHERE data_owner=$4::text::lumen_data_owner AND family=$5")
        .bind(name).bind(folder).bind(trashed).bind(owner.sql()).bind(family).execute(tx.connection()).await.map_err(|e|conflict(e,false))?;
    let kind = if old["trashed"] == true && !trashed {
        "file.restored"
    } else if trashed {
        "file.trashed"
    } else {
        "file.updated"
    };
    event(
        tx,
        &owner,
        kind,
        json!({"id":identity,"family":family,"folder_id":folder,"previous_folder_id":previous}),
    )
    .await?;
    // The same projection as GET, including the binding check and omitting internal capture metadata.
    Ok(file_read::public(
        file_read::file_row(tx, identity, binding).await?,
    ))
}

pub(crate) type Tree = HashMap<Uuid, (Option<Uuid>, bool)>;
pub(crate) fn parent(
    rows: &Tree,
    identity: Uuid,
    mut target: Option<Uuid>,
) -> Result<(), ApiError> {
    let mut seen = HashSet::from([identity]);
    for _ in 0..32 {
        let Some(id) = target else { return Ok(()) };
        if !seen.insert(id) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Ordner dürfen keinen Kreis bilden.",
            ));
        }
        let Some((parent, false)) = rows.get(&id) else {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Zielordner ist nicht verfügbar.",
            ));
        };
        target = *parent;
    }
    Err(ApiError(
        StatusCode::PAYLOAD_TOO_LARGE,
        "Maximal 32 Ordnerebenen.",
    ))
}
pub(crate) async fn edit_folder(
    tx: &mut RequestTransaction,
    identity: Option<Uuid>,
    body: &Value,
    bridge: bool,
) -> Result<Value, ApiError> {
    let name = name(body)?;
    let parent_id = id(body, "parent_id")?;
    let mut target = parent_id;
    let owner = if let Some(identity) = identity {
        row(tx, identity, true, false).await?.0
    } else {
        file_upload::destination(tx, &mut target, None).await?
    };
    lock(tx, &owner).await?;
    mobile(tx, &owner, parent_id).await?;
    if let Some(identity) = identity {
        mobile(tx, &owner, Some(identity)).await?;
    }
    folder_access(tx, &owner, identity.or(parent_id)).await?;
    let mut rows = tx.folder_tree(&owner).await?;
    let created = identity.is_none();
    let identity = identity.or(id(body, "id")?).unwrap_or_else(Uuid::new_v4);
    let result = if created {
        parent(&rows, identity, parent_id)?;
        if rows.contains_key(&identity) {
            let (_, old) = row(tx, identity, true, false)
                .await
                .map_err(|_| ApiError(StatusCode::CONFLICT, "Ordnerkennung nicht verfügbar."))?;
            if old["name"] != name || id(&old, "parent_id")? != parent_id || old["trashed"] != false
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Ordnerkennung bereits anders verwendet.",
                ));
            }
            old
        } else {
            if rows.len() >= 10000 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Maximal 10000 Drive-Ordner pro Bereich.",
                ));
            }
            let value:SqlJson<Value>=sqlx::query_scalar("INSERT INTO file_folders(id,data_owner,name,parent_id) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(file_folders)")
                .bind(identity).bind(owner.sql()).bind(name).bind(parent_id).fetch_optional(tx.connection()).await.map_err(|e|conflict(e,true))?.ok_or(ApiError(StatusCode::CONFLICT,"Ordnerkennung nicht verfügbar."))?;
            if body.get("id").is_some() && tx.retired_folder(identity).await? {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Ordnerkennung nicht verfügbar.",
                ));
            }
            event(tx, &owner, "folder.created", json!({"id":identity})).await?;
            value.0
        }
    } else {
        let revision = revision(body)?;
        let trashed = boolean(body, "trashed", Some(false))?;
        let (_, old) = row(tx, identity, true, true).await?;
        if old["name"] == name && id(&old, "parent_id")? == parent_id && old["trashed"] == trashed {
            old
        } else {
            if old["revision"] != revision {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Ordner inzwischen geändert.",
                ));
            }
            if id(&old, "parent_id")? != parent_id {
                folder_access(tx, &owner, parent_id).await?;
            }
            parent(&rows, identity, parent_id)?;
            let old_trashed = old["trashed"] == true;
            rows.insert(identity, (parent_id, old_trashed));
            for (id, (parent_id, trashed)) in &rows {
                if !trashed {
                    parent(&rows, *id, *parent_id)?;
                }
            }
            if trashed {
                let files:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE folder_id=$1 AND current AND NOT trashed AND purpose='user')").bind(identity).fetch_one(tx.connection()).await?;
                if files
                    || rows
                        .values()
                        .any(|(parent, trashed)| *parent == Some(identity) && !trashed)
                {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Ordner ist nicht leer. Inhalte zuerst verschieben oder in den Papierkorb legen.",
                    ));
                }
            }
            let value:SqlJson<Value>=sqlx::query_scalar("UPDATE file_folders SET name=$1,parent_id=$2,trashed=$3,revision=revision+1 WHERE id=$4 RETURNING to_jsonb(file_folders)")
                .bind(name).bind(parent_id).bind(trashed).bind(identity).fetch_one(tx.connection()).await.map_err(|e|conflict(e,true))?;
            event(tx, &owner, "folder.changed", json!({"id":identity})).await?;
            value.0
        }
    };
    if created && !bridge {
        Ok(file_upload::public(result))
    } else if bridge {
        Ok(public(result))
    } else {
        let mut result = public_row(SqlJson(result));
        // The existing folder PATCH returns the DataOwner tuple, unlike public Drive rows.
        result["data_owner"] = json!([owner.0, owner.1]);
        Ok(result)
    }
}
