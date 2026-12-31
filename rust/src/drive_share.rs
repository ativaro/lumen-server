//! Personal, revision-bound Drive grants; paired clients cannot manage other users' access.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, Session},
    api::{ApiError, invalid},
    drive::public_row,
    drive_edit::{event, id, mobile, revision, row},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::HashMap, time::Duration};
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Datei oder Ordner nicht verfügbar.");
const NOT_OWNER: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nur der Eigentümer kann diese Freigaben ändern.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Freigabe inzwischen geändert. Bitte neu laden.",
);

async fn actor(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("drive")).await?;
    gate(&mut tx, method).await?;
    Ok(tx)
}

/// Drive's sharing is hers in the browser, and on a phone with the rights for it; no desktop and no paired computer
/// changes it. Chat's „Zum Lesen freigeben“ passes the same gate.
pub(crate) async fn gate(tx: &mut RequestTransaction, method: &Method) -> Result<(), ApiError> {
    if matches!(
        tx.session.device,
        Device::Desktop { .. } | Device::Paired(_)
    ) {
        return Err(crate::access::Error::Scope.into());
    }
    if let Device::Mobile(device) = tx.session.device {
        for area in if *method == Method::GET {
            &["drive"][..]
        } else {
            &["drive", "drive_sharing"][..]
        } {
            sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                .bind(device)
                .bind(area)
                .execute(tx.connection())
                .await
                .map_err(|_| ApiError::from(crate::access::Error::Device))?;
        }
    }
    Ok(())
}

/// Whether this session passes the gate for a change: then it is offered one.
pub(crate) fn changes(session: &Session) -> bool {
    match session.device {
        Device::Browser => true,
        Device::Mobile(_) => ["drive", "drive_sharing"]
            .iter()
            .all(|right| session.capabilities.iter().any(|v| v == right)),
        _ => false,
    }
}
async fn target(
    tx: &mut RequestTransaction,
    identity: Uuid,
    folder: bool,
    locked: bool,
) -> Result<(Owner, Value, Uuid), ApiError> {
    let (owner, value) = row(tx, identity, folder, locked).await.map_err(|e| {
        if e.0 == StatusCode::NOT_FOUND {
            MISSING
        } else {
            e
        }
    })?;
    if value["trashed"] != false || (!folder && value["purpose"] != "user") {
        return Err(MISSING);
    }
    let resource = if folder {
        identity
    } else {
        id(&value, "family")?.ok_or(MISSING)?
    };
    mobile(
        tx,
        &owner,
        if folder {
            Some(identity)
        } else {
            id(&value, "folder_id")?
        },
    )
    .await?;
    Ok((owner, value, resource))
}
async fn allowed(
    tx: &mut RequestTransaction,
    kind: &str,
    resource: Uuid,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT lumen_drive_can_share($1,$2)")
        .bind(kind)
        .bind(resource)
        .fetch_one(tx.connection())
        .await?)
}

/// Whether the caller may let others read this folder: then its owner.
pub(crate) async fn grantable(
    tx: &mut RequestTransaction,
    identity: Uuid,
) -> Result<Option<Owner>, ApiError> {
    let (owner, _, resource) = target(tx, identity, true, false).await?;
    Ok(allowed(tx, "folder", resource).await?.then_some(owner))
}

/// Lets these accounts read it, by the same rows and event as „Teilen“ in Drive. Whoever has a grant keeps it.
pub(crate) async fn let_read(
    tx: &mut RequestTransaction,
    identity: Uuid,
    people: &[Uuid],
) -> Result<(), ApiError> {
    let owner = grantable(tx, identity).await?.ok_or(NOT_OWNER)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    // Asked again under the lock; a folder is its own grant's resource.
    let owner = grantable(tx, identity).await?.ok_or(NOT_OWNER)?;
    for person in people {
        sqlx::query("INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role) VALUES($1,'folder',$2,lumen_uid(),$3,'reader') ON CONFLICT(resource_kind,resource_id,recipient_id) DO NOTHING")
            .bind(Uuid::new_v4())
            .bind(identity)
            .bind(person)
            .execute(tx.connection())
            .await?;
    }
    event(
        tx,
        &owner,
        "drive.share_changed",
        json!({"kind":"folder","id":identity}),
    )
    .await
}

pub async fn handle(
    State(database): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let parts: Vec<_> = uri.path().split('/').collect();
    let kind = *parts.get(4).ok_or_else(invalid)?;
    let folder = match kind {
        "file" => false,
        "folder" => true,
        _ => return Err(invalid()),
    };
    let identity = Uuid::parse_str(parts.get(5).ok_or_else(invalid)?).map_err(|_| invalid())?;
    let removed = parts
        .get(6)
        .map(|s| Uuid::parse_str(s))
        .transpose()
        .map_err(|_| invalid())?;
    let method = request.method().clone();
    let headers = request.headers().clone();
    let mut tx = actor(&database, &headers, &method).await?;
    let body: Value = if method == Method::POST {
        tx.commit().await?;
        let bytes = tokio::time::timeout(
            Duration::from_secs(60),
            axum::body::to_bytes(request.into_body(), 8192),
        )
        .await
        .map_err(|_| invalid())?
        .map_err(|_| invalid())?;
        let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
        let object = value.as_object().ok_or_else(invalid)?;
        if object
            .keys()
            .any(|key| !matches!(key.as_str(), "email" | "role" | "revision" | "share_id"))
        {
            return Err(invalid());
        }
        revision(&value)?;
        let email = value["email"].as_str().ok_or_else(invalid)?;
        if !(3..=254).contains(&email.chars().count())
            || value
                .get("role")
                .is_some_and(|v| !matches!(v.as_str(), Some("reader" | "editor")))
        {
            return Err(invalid());
        }
        id(&value, "share_id")?;
        tx = actor(&database, &headers, &method).await?;
        value
    } else if method == Method::DELETE {
        let Query(params) =
            Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
        let rev = params
            .get("revision")
            .and_then(|v| v.parse::<i64>().ok())
            .filter(|v| *v >= 1)
            .ok_or_else(invalid)?;
        json!({"revision":rev})
    } else {
        Value::Null
    };
    let (owner, _, _) = target(&mut tx, identity, folder, false).await?;
    if method == Method::GET {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(tx.connection())
            .await?;
    } else {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(tx.connection())
            .await?;
    }
    let (_, value, resource) = target(&mut tx, identity, folder, false).await?;
    let can_manage = allowed(&mut tx, kind, resource).await?;
    let result = if method == Method::GET {
        let mut direct:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'recipient_id',recipient_id,'created',created,'role',role) FROM drive_shares WHERE resource_kind=$1 AND resource_id=$2 ORDER BY created,id")
            .bind(kind).bind(resource).fetch_all(tx.connection()).await?;
        let parent = id(&value, if folder { "parent_id" } else { "folder_id" })?;
        let mut inherited:Vec<SqlJson<Value>>=sqlx::query_scalar("WITH RECURSIVE parents AS (SELECT id,parent_id,name,ARRAY[id] AS path FROM file_folders WHERE id=$1 AND NOT trashed UNION ALL SELECT f.id,f.parent_id,f.name,p.path||f.id FROM file_folders f JOIN parents p ON f.id=p.parent_id WHERE NOT f.trashed AND cardinality(p.path)<32 AND NOT f.id=ANY(p.path)) SELECT jsonb_build_object('id',s.id,'recipient_id',s.recipient_id,'created',s.created,'role',s.role,'folder',jsonb_build_object('id',p.id,'name',p.name)) FROM parents p JOIN drive_shares s ON s.resource_kind='folder' AND s.resource_id=p.id ORDER BY s.created,s.id")
            .bind(parent).fetch_all(tx.connection()).await?;
        let ids = direct
            .iter()
            .chain(&inherited)
            .map(|v| id(&v.0, "recipient_id")?.ok_or(MISSING))
            .collect::<Result<Vec<_>, ApiError>>()?;
        let (owner, names) = tx.share_people(owner.0, &ids).await?;
        for value in direct.iter_mut().chain(&mut inherited) {
            value.0["recipient"] = names
                .iter()
                .find(|n| n["id"] == value.0["recipient_id"])
                .ok_or(MISSING)?
                .clone();
            value
                .0
                .as_object_mut()
                .expect("database grant")
                .remove("recipient_id");
        }
        let photos = folder
            && can_manage
            // Inside a library, or with one of her libraries below it.
            && sqlx::query_scalar::<_, bool>(
                "WITH RECURSIVE above AS (SELECT f.id,f.parent_id,1 AS depth FROM photo_libraries l JOIN file_folders f ON f.id=l.folder_id WHERE l.enabled AND NOT f.trashed UNION ALL SELECT f.id,f.parent_id,a.depth+1 FROM above a JOIN file_folders f ON f.id=a.parent_id WHERE NOT f.trashed AND a.depth<32) SELECT lumen_photo_contains(data_owner,id) OR EXISTS(SELECT FROM above WHERE above.id=$1) FROM file_folders WHERE id=$1",
            )
            .bind(identity)
            .fetch_one(tx.connection())
            .await?;
        json!({"photos":photos,"owner":owner,"can_manage":can_manage&&changes(&tx.session),"revision":value["revision"],"members":direct.into_iter().map(public_row).collect::<Vec<_>>(),"inherited":inherited.into_iter().map(public_row).collect::<Vec<_>>()})
    } else {
        if !can_manage {
            return Err(NOT_OWNER);
        }
        let (_, value, _) = target(&mut tx, identity, folder, true).await?;
        if value["revision"] != revision(&body)? || (!folder && value["current"] != true) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Datei oder Ordner inzwischen geändert. Bitte neu laden.",
            ));
        }
        let result = if method == Method::DELETE {
            let deleted=sqlx::query("DELETE FROM drive_shares WHERE id=$1 AND resource_kind=$2 AND resource_id=$3 RETURNING id").bind(removed.ok_or_else(invalid)?).bind(kind).bind(resource).fetch_optional(tx.connection()).await?;
            if deleted.is_none() {
                return Err(CHANGED);
            }
            json!({"ok":true})
        } else {
            let person = tx
                .share_recipient(
                    &body["email"]
                        .as_str()
                        .ok_or_else(invalid)?
                        .trim()
                        .to_lowercase(),
                )
                .await?
                .filter(|v| v["id"] != tx.session.id.to_string())
                .ok_or(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Aktives anderes Lumen-Konto auf diesem Server erforderlich.",
                ))?;
            let recipient = id(&person, "id")?.ok_or(MISSING)?;
            let role = body["role"].as_str().unwrap_or("reader");
            let existing:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'role',role) FROM drive_shares WHERE resource_kind=$1 AND resource_id=$2 AND recipient_id=$3")
                .bind(kind).bind(resource).bind(recipient).fetch_optional(tx.connection()).await?;
            let share = id(&body, "share_id")?;
            if (share.is_some() && existing.as_ref().is_none_or(|v| v.0["id"] != json!(share)))
                || existing
                    .as_ref()
                    .is_some_and(|v| v.0["role"] != role && v.0["id"] != json!(share))
            {
                return Err(CHANGED);
            }
            let user = tx.session.id;
            let new:SqlJson<Value>=sqlx::query_scalar("INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(resource_kind,resource_id,recipient_id) DO UPDATE SET role=excluded.role,id=CASE WHEN drive_shares.role=excluded.role THEN drive_shares.id ELSE excluded.id END RETURNING jsonb_build_object('id',id,'created',created,'role',role)")
                .bind(Uuid::new_v4()).bind(kind).bind(resource).bind(user).bind(recipient).bind(role).fetch_one(tx.connection()).await?;
            let mut result = public_row(new);
            result["recipient"] = person;
            result
        };
        event(
            &mut tx,
            &owner,
            "drive.share_changed",
            json!({"kind":kind,"id":identity}),
        )
        .await?;
        result
    };
    tx.commit().await?;
    Ok(Json(result))
}
