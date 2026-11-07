//! User labels remain attached to the immutable file family, under a live original-file fence.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
    file_upload::{self, Owner},
    photo_catalog,
};
use axum::{
    Json,
    extract::{Request, State},
    http::Method,
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) async fn labels(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    let method = request.method().clone();
    reject_retired_scope(&uri)?;
    let access = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(access.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let id = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.split('/').next())
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    let body = if method == Method::PUT {
        let raw = tokio::time::timeout(
            std::time::Duration::from_secs(60),
            axum::body::to_bytes(request.into_body(), 65536),
        )
        .await
        .map_err(|_| invalid())?
        .map_err(|_| invalid())?;
        let v: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        let caption = v["caption"]
            .as_str()
            .filter(|s| s.chars().count() <= 5000)
            .ok_or_else(invalid)?;
        let rating = v["rating"]
            .as_i64()
            .filter(|n| (0..=5).contains(n))
            .ok_or_else(invalid)?;
        let revision = v["revision"]
            .as_i64()
            .or_else(|| v["revision"].as_str().and_then(|s| s.parse().ok()))
            .filter(|v| *v >= 0)
            .ok_or_else(invalid)?;
        Some(json!({"caption":caption,"rating":rating,"revision":revision}))
    } else {
        None
    };
    let mut tx = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let original = photo_catalog::original(&mut tx, id, db.origin()).await?;
    let family: Uuid = serde_json::from_value(original["family"].clone()).map_err(|_| invalid())?;
    if let Some(body) = body {
        let owner=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM files WHERE id=$1").bind(id).fetch_one(tx.connection()).await?;
        let owner = Owner::row(&owner)?;
        file_upload::lock_project_owner(&mut tx, &owner).await?;
        let writable:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)").bind(owner.sql()).fetch_one(tx.connection()).await?;
        if !writable {
            return Err(ApiError(
                axum::http::StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
        let current: Option<Uuid> = sqlx::query_scalar(
            "SELECT family FROM files WHERE id=$1 AND current AND NOT trashed FOR UPDATE",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
        if current.is_none() {
            return Err(ApiError(
                axum::http::StatusCode::CONFLICT,
                "Dieses Foto wurde inzwischen ersetzt oder entfernt.",
            ));
        }
        let caption = body["caption"].as_str().ok_or_else(invalid)?;
        let rating = body["rating"].as_i64().ok_or_else(invalid)? as i32;
        let revision = body["revision"].as_i64().ok_or_else(invalid)?;
        let result=if revision==0{
            sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO photo_labels(family,data_owner,caption,rating) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT DO NOTHING RETURNING jsonb_build_object('revision',revision,'updated',updated)")
                .bind(family).bind(owner.sql()).bind(caption).bind(rating).fetch_optional(tx.connection()).await?
        }else{
            sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_labels SET caption=$1,rating=$2,revision=revision+1,updated=now() WHERE family=$3 AND revision=$4 RETURNING jsonb_build_object('revision',revision,'updated',updated)")
                .bind(caption).bind(rating).bind(family).bind(revision).fetch_optional(tx.connection()).await?
        }.ok_or(ApiError(axum::http::StatusCode::CONFLICT,"Bildtext oder Bewertung wurde inzwischen geändert. Bitte neu laden."))?;
        let mut value = body;
        value["revision"] = result.0["revision"].clone();
        value["updated"] = result.0["updated"].clone();
        tx.commit().await?;
        Ok(Json(file_read::public(value)))
    } else {
        let result=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('caption',caption,'rating',rating,'revision',revision,'updated',updated) FROM photo_labels WHERE family=$1")
            .bind(family).fetch_optional(tx.connection()).await?.map_or(json!({"caption":"","rating":0,"revision":0,"updated":null}),|v|v.0);
        Ok(Json(file_read::public(result)))
    }
}
