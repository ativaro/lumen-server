//! App-result copies release reader locks during source I/O, then publish under fresh authority.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, reject_retired_scope},
    file_copy, file_read,
    file_storage::Object,
    file_upload,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Ergebnisdatei wurde während des Speicherns geändert.",
);
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Speicher ist nicht verfügbar. Bitte erneut versuchen.",
);
const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Dateikennung wurde bereits anders verwendet.",
);
const FIELDS: &[&str] = &[
    "id",
    "family",
    "version",
    "revision",
    "purpose",
    "author_id",
    "data_owner",
    "name",
    "mime",
    "current",
    "trashed",
    "size",
    "sha256",
    "storage_target",
    "storage_key",
];

async fn validate(
    database: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    original: &Value,
    bound: bool,
    binding: Option<Uuid>,
) -> Result<(), ApiError> {
    file_read::authorize(tx, id, false).await?;
    let (current, current_bound) = file_read::file(tx, id, binding, database.origin()).await?;
    if current_bound != bound || FIELDS.iter().any(|k| current[*k] != original[*k]) {
        return Err(CHANGED);
    }
    Ok(())
}
async fn receipt(
    tx: &mut RequestTransaction,
    id: Uuid,
    source: Uuid,
    bound: bool,
) -> Result<Option<Value>, ApiError> {
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?;
    if let Some(row) = row {
        let row = row.0;
        if bound
            && (row["purpose"] != "user"
                || row["author_id"] != tx.session.id.to_string()
                || row["saved_from"] != source.to_string())
        {
            return Err(CONFLICT);
        }
        return Ok(Some(file_read::public(row)));
    }
    Ok(None)
}

pub(crate) async fn save(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = database
        .begin(&headers, &Method::POST, Scope::File { inbox_copy: false })
        .await?;
    file_read::authorize(&mut tx, identity, false).await?;
    let binding = file_read::binding(&mut tx, identity).await?;
    let (original, bound) = file_read::file(&mut tx, identity, binding, database.origin()).await?;
    if !bound && original["purpose"] == "user" {
        tx.commit().await?;
        return Ok(Json(file_read::public(original)));
    }
    let user = tx.session.id;
    let copy = Uuid::new_v5(
        &Uuid::NAMESPACE_URL,
        format!("lumen-file-copy:{user}:{identity}").as_bytes(),
    );
    if let Some(saved) = receipt(&mut tx, copy, identity, bound).await? {
        validate(&database, &mut tx, identity, &original, bound, binding).await?;
        tx.commit().await?;
        return Ok(Json(saved));
    }
    let location = tx.file_storage(identity).await?;
    tx.commit().await?;
    let slot = database.upload_slot()?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let pdf = bound && original["mime"] == "application/pdf";
            let size = original["size"].as_u64().ok_or(CHANGED)?;
            if bound
                && size
                    > if pdf {
                        64 * 1024 * 1024
                    } else {
                        2 * 1024 * 1024
                    }
                || pdf && size == 0
            {
                return Err(ApiError(
                    if pdf {
                        StatusCode::PAYLOAD_TOO_LARGE
                    } else {
                        StatusCode::CONFLICT
                    },
                    "Die Ergebnisdatei überschreitet die Lesegrenze.",
                ));
            }
            let _processing = if pdf {
                Some(database.pdf_read_slot().await?.ok_or(STORAGE)?)
            } else {
                None
            };
            let temporary = tokio::task::spawn_blocking(move || {
                if pdf {
                    crate::file_content::scratch_file()
                } else if bound {
                    rustix::fs::memfd_create("lumen-save", rustix::fs::MemfdFlags::CLOEXEC)
                        .map(std::fs::File::from)
                        .map_err(|_| STORAGE)
                } else {
                    tempfile::tempfile().map_err(|_| STORAGE)
                }
            })
            .await
            .map_err(|_| STORAGE)??;
            let stored = Object::open(location, false).await?;
            let pinned = file_copy::verified(stored, &original, Some(temporary), !bound || pdf)
                .await?
                .ok_or(STORAGE)?;
            let mut tx = database
                .begin(&headers, &Method::POST, Scope::File { inbox_copy: false })
                .await
                .map_err(|error| {
                    if bound && matches!(error, crate::access::Error::Login) {
                        ApiError(StatusCode::FORBIDDEN, crate::task_read::DENIED)
                    } else {
                        error.into()
                    }
                })?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                .execute(tx.connection())
                .await?;
            validate(&database, &mut tx, identity, &original, bound, binding).await?;
            let owner = file_upload::Owner(user, None);
            if bound && original["data_owner"] != json!({"user_id":user,"project_id":null}) {
                return Err(CHANGED);
            }
            // Reruns lock their task before taking the event/quota key: never wait in reverse order.
            let free: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(owner.key())
                    .fetch_one(tx.connection())
                    .await?;
            if !free {
                return Err(ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Speicher ist beschäftigt. Bitte später erneut versuchen.",
                ));
            }
            tx.upload_quota(&owner, 0, file_upload::quota()?).await?;
            if let Some(saved) = receipt(&mut tx, copy, identity, bound).await? {
                validate(&database, &mut tx, identity, &original, bound, binding).await?;
                tx.commit().await?;
                return Ok(Json(saved));
            }
            tx.upload_quota(&owner, size, file_upload::quota()?).await?;
            let target = tx.upload_target(false).await?;
            database.register_upload(&target, copy).await?;
            tx.upload_publication_lock(&target, copy).await?;
            database
                .write_upload(&target, copy, pinned.into_std().await, false)
                .await?;
            let name = original["name"].as_str().ok_or(CHANGED)?;
            sqlx::query("SAVEPOINT save_file_name")
                .execute(tx.connection())
                .await?;
            let saved = match file_copy::insert(&mut tx, copy, name, &original, &target).await {
                Ok(row) => row,
                Err(error) => {
                    let collision = error
                        .as_database_error()
                        .is_some_and(|e| e.constraint() == Some("files_current_name"));
                    if !collision {
                        return Err(insert_error(error));
                    }
                    sqlx::query("ROLLBACK TO SAVEPOINT save_file_name")
                        .execute(tx.connection())
                        .await?;
                    validate(&database, &mut tx, identity, &original, bound, binding).await?;
                    let path = std::path::Path::new(name);
                    let stem = path
                        .file_stem()
                        .and_then(|v| v.to_str())
                        .unwrap_or(name)
                        .chars()
                        .take(145)
                        .collect::<String>();
                    let suffix = path
                        .extension()
                        .and_then(|v| v.to_str())
                        .map(|v| format!(".{v}").chars().take(15).collect::<String>())
                        .unwrap_or_default();
                    let name = format!("{stem} · {}{suffix}", &copy.to_string()[..8]);
                    file_copy::insert(&mut tx, copy, &name, &original, &target)
                        .await
                        .map_err(insert_error)?
                }
            };
            sqlx::query("RELEASE SAVEPOINT save_file_name")
                .execute(tx.connection())
                .await?;
            crate::drive_edit::event(&mut tx, &owner, "file.created", json!({"id":copy})).await?;
            tx.complete_upload(&target, copy).await?;
            validate(&database, &mut tx, identity, &original, bound, binding).await?;
            tx.commit().await?;
            Ok(Json(file_upload::public(saved)))
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}
fn insert_error(error: sqlx::Error) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| e.code().as_deref() == Some("23505"))
    {
        CONFLICT
    } else {
        error.into()
    }
}
