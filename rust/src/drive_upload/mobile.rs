//! Existing Mobile review/adopt contracts; confirmation never changes saved transfer metadata.
use super::{actor, authority};
use crate::{
    access::{Database, Device, RequestTransaction},
    api::ApiError,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderValue, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Vorschau hat sich geändert. Erneut prüfen.",
);
const INVALID: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ungültige Bestätigung der Übertragung.",
);
fn expected(value: &Value) -> Result<(), ApiError> {
    let object = value.as_object().ok_or(INVALID)?;
    if object.len() != 4
        || !["name", "size", "sha256", "mime"]
            .iter()
            .all(|key| object.contains_key(*key))
    {
        return Err(INVALID);
    }
    for key in ["name", "mime"] {
        let text = value[key].as_str().ok_or(INVALID)?;
        if text.is_empty() || text.chars().count() > 200 {
            return Err(INVALID);
        }
    }
    if value["size"].as_i64().is_none_or(|n| n < 0) {
        return Err(INVALID);
    }
    hash(&value["sha256"])?;
    Ok(())
}
fn hash(value: &Value) -> Result<&str, ApiError> {
    value
        .as_str()
        .filter(|v| {
            v.len() == 64
                && v.bytes()
                    .all(|v| v.is_ascii_digit() || (b'a'..=b'f').contains(&v))
        })
        .ok_or(INVALID)
}
async fn mobile(tx: &mut RequestTransaction) -> Result<(Uuid, i32), ApiError> {
    let Device::Mobile(device) = tx.session.device else {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die aktuelle Mobile-Verbindung.",
        ));
    };
    let revision = authority::mobile_authority(tx, device, None, None).await?;
    Ok((device, revision))
}

pub(crate) async fn handle(
    State(database): State<Database>,
    Path(intent): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let mut headers = request.headers().clone();
    let adopting = uri.path().ends_with("/adopt");
    let mut tx = actor(&database, &headers, method.clone(), &uri).await?;
    mobile(&mut tx).await?;
    tx.commit().await?;
    let slot = database.upload_slot()?;
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| super::STAGE)?
    .map_err(|_| INVALID)?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| INVALID)?;
    let expectation = if adopting {
        let object = body.as_object().ok_or(INVALID)?;
        if object.len() != 2
            || !object.contains_key("expected")
            || !object.contains_key("fingerprint")
        {
            return Err(INVALID);
        }
        hash(&body["fingerprint"])?;
        body["expected"].clone()
    } else {
        body.clone()
    };
    expected(&expectation)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        tokio::time::timeout(Duration::from_secs(240),async {
            let mut tx=actor(&database,&headers,method,&uri).await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'").execute(tx.connection()).await?;
            let (device,revision)=mobile(&mut tx).await?;
            let key=tx.previous_transfer(intent,false).await?.ok_or(ApiError(StatusCode::CONFLICT,"Kein eindeutiger ursprünglicher Serverauftrag. Der lokale Auftrag bleibt erhalten."))?;
            let row=tx.transfer(key).await?;
            if ["name","size","sha256","mime"].iter().any(|key|row.metadata[*key]!=expectation[*key]) { return Err(ApiError(StatusCode::CONFLICT,"Die lokale Datei stimmt nicht mit dem ursprünglichen Serverauftrag überein.")); }
            let saved=authority::review_mobile(&mut tx,&row).await?;
            if saved.is_some() && row.received!=row.size { return Err(ApiError(StatusCode::CONFLICT,"Die ursprüngliche Veröffentlichung ist nicht eindeutig.")); }
            let folder=authority::optional_uuid(&row.metadata,"folder")?;
            let folder_name:Option<String>=sqlx::query_scalar("SELECT name FROM file_folders WHERE id=$1").bind(folder).fetch_optional(tx.connection()).await?;
            let project_name:Option<String>=sqlx::query_scalar("SELECT title FROM project_collections WHERE id=$1").bind(row.owner.1).fetch_optional(tx.connection()).await?;
            let mut destination=project_name.unwrap_or("Meine Dateien".into());
            if let Some(name)=folder_name { destination.push_str(" / ");destination.push_str(&name); }
            let proof=authority::resume_proof(&mut tx,&row).await?;
            let proof=authority::mobile_proof(&proof,device,revision,&tx.session.csrf);
            let snapshot=saved.as_ref().map(|v|authority::snapshot(&row,v));
            let file=saved.as_ref().map(|v|json!({"id":v["id"],"folder_id":v["folder_id"],"name":v["name"],"size":v["size"]}));
            let mut view=json!({"request_id":row.metadata["request_id"],"upload":row.result(),"original_metadata":row.metadata,"destination":destination,"file":file});
            let fingerprint=authority::digest(&json!([view,proof,snapshot]));
            view["fingerprint"]=json!(fingerprint);
            if adopting {
                if body["fingerprint"]!=fingerprint { return Err(CHANGED); }
                let user=tx.session.id;
                let result=json!({"mobile_resume":{"id":row.id,"proof":proof,"completed_file":snapshot}});
                sqlx::query("INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(id) DO NOTHING")
                    .bind(Uuid::new_v5(&row.id,fingerprint.as_bytes())).bind(user).bind(device).bind(&fingerprint)
                    .bind(SqlJson(json!({"mobile_request_id":intent,"expected":expectation}))).bind(SqlJson(result)).execute(tx.connection()).await?;
                headers.insert("x-lumen-upload-approval",HeaderValue::from_str(&fingerprint).map_err(|_|INVALID)?);
                authority::approved_mobile(&mut tx,&row,&headers).await?;
            }
            authority::mobile_authority(&mut tx,device,Some(revision),None).await?;
            tx.commit().await?;
            Ok(Json(view))
        }).await.map_err(|_|super::STAGE)?
    }).await
}
