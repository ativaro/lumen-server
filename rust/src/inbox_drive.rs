//! Inbox's Drive picker and copies retain the source's real file and device grants.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    inbox_drafts,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

pub(crate) async fn grant(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|v| !v.iter().any(|g| g == "drive"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    Ok(())
}

pub(crate) async fn browse(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::GET, &uri).await?;
    grant(&mut tx).await?;
    crate::drive::inventory(tx, &uri, true).await.map(Json)
}

pub(crate) async fn source(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i32,
    origin: &str,
) -> Result<Value, ApiError> {
    grant(tx).await?;
    let (owner, initial) = crate::drive_edit::row(tx, id, false, false).await?;
    if initial["purpose"] != "user" || initial["current"] != true || initial["trashed"] != false {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Die Drive-Datei ist nicht mehr verfügbar.",
        ));
    }
    let direct: bool =
        sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner) IS NOT NULL")
            .bind(owner.sql())
            .fetch_one(tx.connection())
            .await?;
    if direct {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await?;
        sqlx::query("SELECT id FROM files WHERE id=$1 FOR SHARE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."))?;
    } else {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(tx.connection())
            .await?;
    }
    let binding = crate::file_read::binding(tx, id).await?;
    let (row, _) = crate::file_read::file(tx, id, binding, origin).await?;
    if row["data_owner"] != initial["data_owner"]
        || row["revision"] != revision
        || row["current"] != true
        || row["trashed"] != false
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Drive-Datei wurde geändert. Bitte erneut auswählen.",
        ));
    }
    crate::drive_edit::mobile(tx, &owner, crate::drive_edit::id(&row, "folder_id")?).await?;
    Ok(row)
}

#[derive(Deserialize)]
pub(crate) struct Version {
    revision: i32,
}

pub(crate) async fn link(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    Query(query): Query<Version>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    if query.revision < 1 {
        return Err(invalid());
    }
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::GET, &uri).await?;
    let row = source(&mut tx, id, query.revision, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"url":format!("{}/?app=reader&file={id}",db.origin()),"name":row["name"],"id":id,"revision":row["revision"]}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Attachment {
    operation_id: Uuid,
    revision: i32,
    file_revision: i32,
}

pub(crate) async fn attach(
    State(db): State<Database>,
    Path((draft, file)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Attachment>,
) -> Result<Json<Value>, ApiError> {
    use crate::inbox_attachment_upload::{self as uploads, Upload};
    if body.revision < 1 || body.file_revision < 1 {
        return Err(invalid());
    }
    let id = Uuid::new_v5(
        &draft,
        format!("{}:{file}:{}", body.operation_id, body.file_revision).as_bytes(),
    );
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::POST, &uri).await?;
    grant(&mut tx).await?;
    let current = inbox_drafts::active(&mut tx, draft).await?;
    let old: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_draft_attachments WHERE id=$1 AND draft_id=$2 AND ready AND NOT removed)")
        .bind(id).bind(draft).fetch_one(tx.connection()).await?;
    if old {
        let result = inbox_drafts::public(current, true)?;
        tx.commit().await?;
        return Ok(Json(result));
    }
    if current["state"] != "pending" || current["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Entwurf inzwischen geändert. Bitte neu laden.",
        ));
    }
    tx.commit().await?;
    let slot = db.upload_slot()?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(std::time::Duration::from_secs(240), async {
            let mut tx = inbox_drafts::begin(&db, &headers, &Method::POST, &uri).await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                .execute(tx.connection())
                .await?;
            let row = source(&mut tx, file, body.file_revision, db.origin()).await?;
            let size = row["size"].as_u64().ok_or_else(invalid)?;
            let target = tx.app_data_target().await?;
            uploads::capacity(&mut tx, &target, size, false).await?;
            let _processing = db.pdf_read_slot().await?.ok_or(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.",
            ))?;
            let temporary = tokio::task::spawn_blocking(crate::file_content::scratch_file)
                .await
                .map_err(|_| invalid())??;
            let object =
                crate::file_storage::Object::open(tx.file_storage(file).await?, false).await?;
            let mut output = crate::file_copy::verified(object, &row, Some(temporary), true)
                .await?
                .ok_or_else(invalid)?;
            let mime = uploads::image(&mut output, size).await?;
            // The source owner/file locks remain held until its private copy is published.
            let result = uploads::save(
                &db,
                &headers,
                &uri,
                Upload {
                    draft,
                    id,
                    revision: body.revision,
                    name: crate::file_upload::filename(row["name"].as_str().ok_or_else(invalid)?)?,
                    size,
                    sha: row["sha256"].as_str().ok_or_else(invalid)?.into(),
                    inline: false,
                    mime,
                    source: Some(
                        json!({"id":file,"revision":row["revision"],"version":row["version"]}),
                    ),
                },
                output,
            )
            .await?;
            tx.commit().await?;
            Ok(result)
        })
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Datei konnte nicht rechtzeitig übernommen werden.",
            )
        })?
    })
    .await
}
