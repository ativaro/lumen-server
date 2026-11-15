//! Existing file metadata contracts, including task provenance and object/device grants.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    drive::public_row,
    task_read,
};
use axum::{
    Json,
    extract::{MatchedPath, Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden.");
const AMBIGUOUS: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Ergebnisdatei ist keinem eindeutigen Auftrag zugeordnet.",
);

pub(crate) async fn read(
    State(database): State<Database>,
    Path(identity): Path<String>,
    route: MatchedPath,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = database
        .begin(
            &headers,
            &Method::GET,
            Scope::File {
                inbox_copy: route.as_str() == "/api/files/{identity}",
            },
        )
        .await?;
    let identity = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let path = route.as_str();
    authorize(&mut request, identity, path == "/api/files/{identity}").await?;
    let expected = binding(&mut request, identity).await?;
    let (row, bound) = file(&mut request, identity, expected, database.origin()).await?;
    let value = match path {
        "/api/files/{identity}/versions" => versions(&mut request, row, bound).await?,
        "/api/files/{identity}/activity" => {
            let rows = sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('kind',kind,'created',created) FROM events WHERE data_owner=(SELECT data_owner FROM files WHERE id=$1) AND kind LIKE 'file.%' AND (family=$2 OR subject=ANY(ARRAY(SELECT id::text FROM files WHERE family=$3 AND data_owner=(SELECT data_owner FROM files WHERE id=$1)))) ORDER BY id DESC LIMIT 50")
                .bind(identity).bind(row["family"].as_str()).bind(uuid(&row,"family")?).fetch_all(request.connection()).await?;
            if bound {
                file(&mut request, identity, expected, database.origin()).await?;
            }
            json!(rows.into_iter().map(public_row).collect::<Vec<_>>())
        }
        "/api/files/{identity}/access" => {
            if row["purpose"] == "user" && row["trashed"] == false {
                // Share revocation and folder moves use this same owner lock.
                sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended((data_owner).user_id::text||coalesce('/'||(data_owner).project_id::text,''),0)) FROM files WHERE id=$1")
                    .bind(identity).execute(request.connection()).await?;
                let available = sqlx::query("SELECT lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=$1 AND purpose='user' AND NOT trashed")
                    .bind(identity).fetch_optional(request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Datei oder Ordner nicht verfügbar."))?;
                if let Device::Mobile(device) = request.session.device {
                    let area = if available.try_get::<bool, _>("photo")? {
                        "photos"
                    } else {
                        "drive"
                    };
                    sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                        .bind(device)
                        .bind(area)
                        .execute(request.connection())
                        .await
                        .map_err(|e| task_read::policy(e, "Die Gerätefreigabe wurde entzogen."))?;
                }
            }
            json!(request.file_people(identity).await?)
        }
        _ => {
            let source: Option<Uuid> = sqlx::query_scalar("SELECT message_id FROM inbox_handoff_receipts WHERE result->>'id'=$1 AND result->>'source_id'=message_id::text ORDER BY created LIMIT 1")
                .bind(identity.to_string()).fetch_optional(request.connection()).await?;
            let mut value = public(row);
            if let Some(source) = source {
                value["inbox_source"] = json!(source);
            }
            value
        }
    };
    same_binding(&mut request, identity, expected).await?;
    request.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn versions(
    request: &mut RequestTransaction,
    row: Value,
    bound: bool,
) -> Result<Value, ApiError> {
    if bound {
        return Ok(json!([public(row)]));
    }
    let rows = sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('can_write',coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE family=$1 AND data_owner=(SELECT data_owner FROM files WHERE id=$2) ORDER BY version DESC")
        .bind(uuid(&row,"family")?).bind(uuid(&row,"id")?).fetch_all(request.connection()).await?;
    Ok(json!(
        rows.into_iter().map(|r| public(r.0)).collect::<Vec<_>>()
    ))
}

pub(crate) async fn authorize(
    request: &mut RequestTransaction,
    identity: Uuid,
    inbox_copy: bool,
) -> Result<(), ApiError> {
    match &request.session.device {
        Device::Browser => {}
        Device::Mobile(_) | Device::Desktop { .. }
            if matches!(&request.session.device, Device::Mobile(_))
                || matches!(&request.session.device, Device::Desktop { app, .. } if app == "photos") =>
        {
            let row = sqlx::query("SELECT purpose,lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=$1")
                .bind(identity).fetch_optional(request.connection()).await?.ok_or(MISSING)?;
            let purpose: &str = row.try_get("purpose")?;
            let area = if row.try_get::<bool, _>("photo")? || purpose == "photo_locked" {
                "photos"
            } else {
                match purpose {
                    "note_asset" => "notes",
                    "task_result" => "artifacts",
                    "context" => "tasks",
                    _ => "drive",
                }
            };
            if !request.session.capabilities.iter().any(|v| v == area) {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Diese Gerätefähigkeit ist nicht freigegeben.",
                ));
            }
        }
        Device::Desktop { id, app } if app == "inbox" && inbox_copy => {
            let device = *id;
            sqlx::query("SELECT lumen_lock_inbox_task($1)")
                .bind(device)
                .execute(request.connection())
                .await
                .map_err(|e| {
                    task_read::policy(e, "Diese Gerätefähigkeit ist nicht freigegeben.")
                })?;
            let visible: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_handoff_receipts WHERE result->>'id'=$1 AND result->>'source_id'=message_id::text)")
                .bind(identity.to_string()).fetch_one(request.connection()).await?;
            if !visible {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Diese Datei gehört nicht zu einer bestätigten Inbox-Kopie.",
                ));
            }
        }
        _ => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ));
        }
    }
    Ok(())
}

pub(crate) fn public(mut row: Value) -> Value {
    if let Some(object) = row.as_object_mut() {
        // Generated lookup columns; their values are already in the payload.
        for key in [
            "data_owner",
            "owner_user_id",
            "owner_project_id",
            "subject",
            "family",
        ] {
            object.remove(key);
        }
    }
    public_row(SqlJson(row))
}
fn uuid(row: &Value, key: &str) -> Result<Uuid, ApiError> {
    row[key]
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(|| crate::access::Error::Database.into())
}
pub(crate) async fn binding(
    request: &mut RequestTransaction,
    identity: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    let values = sqlx::query_scalar::<_, Uuid>("SELECT id FROM lumen_file_task_bindings($1)")
        .bind(identity)
        .fetch_all(request.connection())
        .await?;
    if values.len() > 1 {
        return Err(AMBIGUOUS);
    }
    Ok(values.first().copied())
}
pub(crate) async fn same_binding(
    request: &mut RequestTransaction,
    identity: Uuid,
    expected: Option<Uuid>,
) -> Result<(), ApiError> {
    if binding(request, identity).await? != expected {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dateizuordnung wurde während des Lesens geändert.",
        ));
    }
    Ok(())
}

pub(crate) async fn file_row(
    request: &mut RequestTransaction,
    identity: Uuid,
    expected: Option<Uuid>,
) -> Result<Value, ApiError> {
    let row: Value = sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE id=$1 AND (purpose!='photo_locked' OR EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1))")
        .bind(identity).fetch_optional(request.connection()).await?.ok_or(MISSING)?.0;
    same_binding(request, identity, expected).await?;
    if expected.is_none() && row["purpose"] == "task_result" {
        return Err(AMBIGUOUS);
    }
    Ok(row)
}

pub(crate) async fn file(
    request: &mut RequestTransaction,
    identity: Uuid,
    expected: Option<Uuid>,
    origin: &str,
) -> Result<(Value, bool), ApiError> {
    let mut row = file_row(request, identity, expected).await?;
    let mut bound = false;
    if let Some(task) = expected {
        sqlx::query("SAVEPOINT file_reader")
            .execute(request.connection())
            .await?;
        match task_read::result(request, task, origin).await {
            Ok(value) => {
                bound = value;
                sqlx::query("RELEASE SAVEPOINT file_reader")
                    .execute(request.connection())
                    .await?;
            }
            Err(error) => {
                sqlx::query("ROLLBACK TO SAVEPOINT file_reader")
                    .execute(request.connection())
                    .await?;
                same_binding(request, identity, expected).await?;
                return Err(error);
            }
        }
        row = sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE id=$1 FOR SHARE")
            .bind(identity).fetch_optional(request.connection()).await?.ok_or(MISSING)?.0;
        same_binding(request, identity, expected).await?;
        let linked: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t WHERE t.id=$1 AND(t.artifact_id=$2 OR EXISTS(SELECT 1 FROM handoffs h WHERE h.task_id=t.id AND h.artifact_id=$2) OR EXISTS(SELECT 1 FROM files f WHERE f.id=$2 AND lumen_compose_pdf_file_task(f.id)=t.id)))")
            .bind(task).bind(identity).fetch_one(request.connection()).await?;
        if !linked {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Die Datei ist diesem Auftrag nicht mehr zugeordnet.",
            ));
        }
        if bound {
            let job: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('kind',kind,'generation',generation,'actor_id',actor_id,'data_owner',data_owner,'state',state,'artifact_id',artifact_id,'has_result',result IS NOT NULL,'result',CASE WHEN octet_length(result)<=2097152 THEN result END) FROM tasks WHERE id=$1")
                .bind(task).fetch_one(request.connection()).await?;
            let job = job.0;
            if job["kind"] == "compose_pdf" {
                let pdf_task: Option<Uuid> =
                    sqlx::query_scalar("SELECT lumen_compose_pdf_file_task($1)")
                        .bind(identity)
                        .fetch_one(request.connection())
                        .await?;
                if pdf_task != Some(task) || task_read::pdf(request, task, origin).await?.is_none()
                {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die PDF-Datei ist nicht mehr diesem Auftrag zugeordnet.",
                    ));
                }
            } else {
                let generation = job["generation"].as_i64().ok_or_else(invalid)?;
                let suffix = if generation > 1 {
                    format!(":{generation}")
                } else {
                    String::new()
                };
                let result_id = Uuid::new_v5(
                    &Uuid::NAMESPACE_URL,
                    format!("lumen-result:{task}{suffix}").as_bytes(),
                );
                let fields = json!({"id":result_id,"family":result_id,"purpose":"task_result","author_id":job["actor_id"],"data_owner":job["data_owner"],"version":1,"mime":"text/markdown","current":true,"trashed":false});
                if job["state"] != "completed"
                    || job["artifact_id"] != row["id"]
                    || job["has_result"] != true
                    || fields
                        .as_object()
                        .expect("fixed object")
                        .iter()
                        .any(|(key, value)| row[key] != *value)
                {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die Ergebnisdatei gehört nicht zu dieser Auftragsfassung.",
                    ));
                }
                let data = job["result"]
                    .as_str()
                    .ok_or(ApiError(
                        StatusCode::CONFLICT,
                        "Die Ergebnisdatei stimmt nicht mit dem Auftrag überein.",
                    ))?
                    .as_bytes();
                let digest = Sha256::digest(data)
                    .iter()
                    .map(|byte| format!("{byte:02x}"))
                    .collect::<String>();
                if row["size"].as_u64() != Some(data.len() as u64) || row["sha256"] != digest {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die Ergebnisdatei stimmt nicht mit dem Auftrag überein.",
                    ));
                }
            }
        }
        task_read::result(request, task, origin).await?;
        same_binding(request, identity, expected).await?;
    }
    Ok((row, bound))
}
