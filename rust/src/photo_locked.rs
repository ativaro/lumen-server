//! Opaque envelopes remain opaque; folder metadata is personal and revision-bound.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    drive::public_row,
    drive_edit, drive_listing, file_read,
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use base64::Engine;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::collections::HashMap;
use uuid::Uuid;

const FOLDER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Gesperrter Ordner noch nicht eingerichtet.",
);
const ASSET: ApiError = ApiError(StatusCode::NOT_FOUND, "Geschütztes Foto nicht gefunden.");

pub(crate) async fn snapshot(
    tx: &mut crate::access::RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('_header_size',a.header_size,'_photo_stamp',jsonb_build_array(a.lock_id,a.revision,a.header_size)) FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=$1 AND f.purpose='photo_locked'")
        .bind(id).fetch_optional(tx.connection()).await?.map(|v|v.0).ok_or(ASSET)
}

pub(crate) async fn read(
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
    let folder = sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(l) FROM photo_locks l")
        .fetch_optional(tx.connection())
        .await?;
    if uri.path() == "/api/photos/locked" {
        return Ok(Json(folder.map_or(Value::Null, |v| file_read::public(v.0))));
    }
    if folder.is_none() {
        return Err(FOLDER);
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let trashed = drive_listing::boolean(params.get("trash"))?;
    let after = params
        .get("after")
        .map(|s| Uuid::parse_str(s))
        .transpose()
        .map_err(|_| invalid())?;
    if let Some(id) = after {
        let exists: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !exists {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Fotoauswahl nicht mehr verfügbar.",
            ));
        }
    }
    let mut rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',id,'created',created,'trashed',trashed,'revision',revision) FROM photo_locked_assets WHERE trashed=$1 AND ($2::uuid IS NULL OR (created,id)<(SELECT created,id FROM photo_locked_assets WHERE id=$2)) ORDER BY created DESC,id DESC LIMIT 31")
        .bind(trashed).bind(after).fetch_all(tx.connection()).await?.into_iter().map(public_row).collect::<Vec<_>>();
    let next = if rows.len() > 30 {
        rows.truncate(30);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}

fn passkey(body: &Value) -> Result<&Value, ApiError> {
    let value = &body["passkey"];
    if value.as_object().is_none_or(|o| {
        o.keys().any(|k| {
            !matches!(
                k.as_str(),
                "version" | "credential" | "salt" | "iv" | "ciphertext"
            )
        })
    }) || value["version"] != 1
    {
        return Err(invalid());
    }
    for (key, min, max, limit) in [
        ("credential", 1, 1024, 2048),
        ("salt", 32, 32, 64),
        ("iv", 12, 12, 24),
        ("ciphertext", 48, 1024, 2048),
    ] {
        let text = value[key]
            .as_str()
            .filter(|s| s.len() <= limit)
            .ok_or_else(invalid)?;
        let decoded = base64::engine::general_purpose::STANDARD
            .decode(text)
            .map_err(|_| invalid())?;
        if !(min..=max).contains(&decoded.len()) {
            return Err(invalid());
        }
    }
    Ok(value)
}

fn decoded(
    value: &Value,
    key: &str,
    min: usize,
    max: usize,
    limit: usize,
) -> Result<Vec<u8>, ApiError> {
    let text = value[key]
        .as_str()
        .filter(|s| s.len() <= limit)
        .ok_or_else(invalid)?;
    let raw = base64::engine::general_purpose::STANDARD
        .decode(text)
        .map_err(|_| invalid())?;
    if !(min..=max).contains(&raw.len()) {
        return Err(invalid());
    }
    Ok(raw)
}

fn fields(value: &Value, allowed: &[&str]) -> Result<(), ApiError> {
    if value
        .as_object()
        .is_none_or(|v| v.keys().any(|k| !allowed.contains(&k.as_str())))
    {
        return Err(invalid());
    }
    Ok(())
}

fn deposit(value: &Value) -> Result<(), ApiError> {
    use pkcs1::der::Decode;
    fields(value, &["public_key", "private_key"])?;
    let encoded = decoded(value, "public_key", 422, 422, 600)?;
    let info = spki::SubjectPublicKeyInfoRef::from_der(&encoded).map_err(|_| invalid())?;
    if info.algorithm != pkcs1::ALGORITHM_ID {
        return Err(invalid());
    }
    let public =
        pkcs1::RsaPublicKeyRef::from_der(info.subject_public_key.as_bytes().ok_or_else(invalid)?)
            .map_err(|_| invalid())?;
    let modulus = public.modulus.as_bytes();
    if modulus.len() != 384
        || modulus[0] & 0x80 == 0
        || public.public_exponent.as_bytes() != [1, 0, 1]
    {
        return Err(invalid());
    }
    fields(&value["private_key"], &["iv", "ciphertext"])?;
    decoded(&value["private_key"], "iv", 12, 12, 24)?;
    decoded(&value["private_key"], "ciphertext", 1024, 4096, 5500)?;
    Ok(())
}

pub(crate) async fn edit(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    reject_retired_scope(&uri)?;
    let access = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(access.session.device, Device::Mobile(_)) {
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
    let revision = if method == Method::POST {
        0
    } else {
        drive_edit::revision(&body)?
    };
    let mut tx = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let result = if method == Method::POST {
        fields(&body, &["id", "recovery", "passkey", "deposit"])?;
        let identity = drive_edit::id(&body, "id")?.ok_or_else(invalid)?;
        fields(&body["recovery"], &["iv", "ciphertext"])?;
        decoded(&body["recovery"], "iv", 12, 12, 24)?;
        decoded(&body["recovery"], "ciphertext", 48, 48, 80)?;
        passkey(&body)?;
        let sealed = body.get("deposit").filter(|v| !v.is_null());
        if let Some(value) = sealed {
            deposit(value)?;
        }
        let actor = tx.session.id;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("photo-lock:{actor}"))
            .execute(tx.connection())
            .await?;
        let exists: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locks)")
            .fetch_one(tx.connection())
            .await?;
        if exists {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der gesperrte Ordner ist bereits eingerichtet. Bitte neu laden.",
            ));
        }
        let owner = crate::file_upload::Owner(actor, None);
        let row=sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO photo_locks(id,user_id,data_owner,recovery,passkey,deposit) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(photo_locks)")
            .bind(identity).bind(actor).bind(owner.sql()).bind(SqlJson(&body["recovery"])).bind(SqlJson(&body["passkey"])).bind(sealed.map(SqlJson)).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Diese Kennung ist bereits belegt."))?;
        file_read::public(row.0)
    } else if method == Method::PUT {
        fields(&body, &["revision", "deposit"])?;
        deposit(&body["deposit"])?;
        let row=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_locks SET deposit=$1,revision=revision+1 WHERE revision=$2 AND deposit IS NULL RETURNING to_jsonb(photo_locks)")
            .bind(SqlJson(&body["deposit"])).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden."))?;
        file_read::public(row.0)
    } else if uri.path() == "/api/photos/locked" {
        let key = passkey(&body)?;
        let row=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_locks SET passkey=$1,revision=revision+1 WHERE revision=$2 RETURNING to_jsonb(photo_locks)")
            .bind(SqlJson(key)).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden."))?;
        file_read::public(row.0)
    } else {
        let id = uri
            .path()
            .strip_prefix("/api/photos/locked/assets/")
            .and_then(|s| Uuid::parse_str(s).ok())
            .ok_or_else(invalid)?;
        let trashed = drive_edit::boolean(&body, "trashed", None)?;
        let exists: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !exists {
            return Err(ASSET);
        }
        sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_locked_assets SET trashed=$1,revision=revision+1 WHERE id=$2 AND revision=$3 RETURNING jsonb_build_object('id',id,'trashed',trashed,'revision',revision)")
            .bind(trashed).bind(id).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Das Foto wurde inzwischen geändert. Bitte neu laden."))?.0
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn move_asset(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    reject_retired_scope(&uri)?;
    let inward = uri.path().ends_with("/move-in");
    let id = uri
        .path()
        .strip_prefix("/api/photos/locked/assets/")
        .and_then(|v| v.split('/').next())
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let headers = request.headers().clone();
    let mut initial = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if matches!(initial.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    snapshot(&mut initial, id).await?;
    initial.commit().await?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let source =
        drive_edit::id(&body, if inward { "source_id" } else { "file_id" })?.ok_or_else(invalid)?;
    let revision = drive_edit::revision(&body)?;
    let checksum = body["sha256"]
        .as_str()
        .filter(|s| {
            s.len() == 64
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .ok_or_else(invalid)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    snapshot(&mut tx, id).await?;
    let (owner, original) = drive_edit::row(&mut tx, source, false, false).await?;
    let allowed:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)").bind(owner.sql()).fetch_one(tx.connection()).await?;
    if !allowed {
        return Err(Error::Scope.into());
    }
    tx.upload_quota(&owner, 0, crate::file_upload::quota()?)
        .await?;
    let asset =
        sqlx::query("SELECT revision,trashed FROM photo_locked_assets WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ASSET)?;
    let trashed: bool = asset.try_get("trashed")?;
    let sealed = snapshot(&mut tx, id).await?;
    if inward
        && !trashed
        && original["purpose"] == "photo_locked"
        && original["storage_key"] == sealed["storage_key"]
        && original["storage_target"] == sealed["storage_target"]
    {
        tx.commit().await?;
        return Ok(Json(json!({"id":id})));
    }
    let conflict = ApiError(
        StatusCode::CONFLICT,
        if inward {
            "Das Foto wurde inzwischen geändert. Die Quelle bleibt erhalten."
        } else {
            "Das Ziel wurde inzwischen geändert. Das geschützte Foto bleibt erhalten."
        },
    );
    let sql = format!(
        "SELECT to_jsonb(f) FROM files f WHERE f.id=$2 AND {} {}",
        crate::photo_catalog::ELIGIBLE,
        if inward { "FOR UPDATE" } else { "FOR SHARE" }
    );
    let row = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(crate::photo_catalog::mimes())
        .bind(source)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(conflict)?;
    let row = row.0;
    if row["sha256"] != checksum
        || (inward && (trashed || row["revision"] != revision))
        || (!inward
            && (i64::from(asset.try_get::<i32, _>("revision")?) - i64::from(trashed) != revision
                || row["author_id"] != tx.session.id.to_string()))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Fotoauswahl wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    file_read::file(&mut tx, source, None, db.origin()).await?;
    let _slot = db.pdf_read_slot().await?.ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Die Dateiprüfung ist ausgelastet. Bitte erneut versuchen.",
    ))?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='130s'")
        .execute(tx.connection())
        .await?;
    if inward {
        let family = drive_edit::id(&row, "family")?.ok_or_else(invalid)?;
        let versions: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE family=$1 AND id!=$2)")
                .bind(family)
                .bind(source)
                .fetch_one(tx.connection())
                .await?;
        if versions {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Foto hat mehrere Dateiversionen. Das Verschieben ist dafür noch nicht verfügbar; alle Versionen bleiben erhalten.",
            ));
        }
        let busy:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE media_file=$1 AND state NOT IN ('completed','failed','cancelled','interrupted'))").bind(source).fetch_one(tx.connection()).await?;
        if busy {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Für dieses Foto läuft noch ein Auftrag. Bitte zuerst abschließen oder stoppen.",
            ));
        }
        let location = tx.file_storage(id).await?;
        let object = crate::file_storage::Object::open(location, false).await?;
        crate::file_copy::verified(object, &sealed, None, false).await?;
        tx.retire_photo_plaintext(source, id).await?;
    } else {
        let location = tx.file_storage(source).await?;
        let object = crate::file_storage::Object::open(location, false).await?;
        crate::file_copy::verified(object, &row, None, false).await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|_| Error::Scope)?;
        if !trashed {
            sqlx::query(
                "UPDATE photo_locked_assets SET trashed=true,revision=revision+1 WHERE id=$1",
            )
            .bind(id)
            .execute(tx.connection())
            .await?;
        }
    }
    tx.commit().await?;
    Ok(Json(json!({"id":if inward{id}else{source}})))
}
