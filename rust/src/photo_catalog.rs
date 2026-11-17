pub(crate) const FORMATS: &[(&str, &str)] = &[
    (".jpg", "image/jpeg"),
    (".jpeg", "image/jpeg"),
    (".png", "image/png"),
    (".gif", "image/gif"),
    (".bmp", "image/bmp"),
    (".tif", "image/tiff"),
    (".tiff", "image/tiff"),
    (".webp", "image/webp"),
    (".heic", "image/heic"),
    (".heif", "image/heif"),
    (".avif", "image/avif"),
    (".jxl", "image/jxl"),
    (".dng", "image/x-adobe-dng"),
    (".cr2", "image/x-canon-cr2"),
    (".cr3", "image/x-canon-cr3"),
    (".nef", "image/x-nikon-nef"),
    (".arw", "image/x-sony-arw"),
    (".raf", "image/x-fuji-raf"),
    (".orf", "image/x-olympus-orf"),
    (".rw2", "image/x-panasonic-rw2"),
    (".mp4", "video/mp4"),
    (".mov", "video/quicktime"),
    (".m4v", "video/mp4"),
    (".webm", "video/webm"),
    (".avi", "video/x-msvideo"),
    (".mkv", "video/x-matroska"),
];
pub(crate) const ALIASES: &[(&str, &str)] = &[
    ("image/x-ms-bmp", "image/bmp"),
    ("image/x-tiff", "image/tiff"),
    ("image/dng", "image/x-adobe-dng"),
    ("image/x-dng", "image/x-adobe-dng"),
    ("image/x-fujifilm-raf", "image/x-fuji-raf"),
    ("video/x-m4v", "video/mp4"),
];

pub(crate) fn mimes() -> Vec<&'static str> {
    FORMATS
        .iter()
        .map(|v| v.1)
        .chain(ALIASES.iter().map(|v| v.0))
        .collect()
}

use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    drive::public_row,
    drive_listing::boolean,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{Postgres, QueryBuilder, types::Json as SqlJson};
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) const CATALOG: &str = "f.current AND f.purpose='user' AND f.mime=ANY($2) AND lumen_photo_contains(f.data_owner,f.folder_id)";
pub(crate) const CATEGORIES: &[&str] = &[
    "pet",
    "vehicle",
    "food",
    "landscape",
    "night",
    "wedding",
    "document",
    "receipt",
    "portrait",
    "screenshot",
];
pub(crate) const ELIGIBLE: &str = "f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND lumen_photo_contains(f.data_owner,f.folder_id)";

pub(crate) const PROJECTION: &str = "SELECT f.id,lumen_data_role(f.data_owner) IN ('manager','editor') AS can_write,f.name,f.mime,f.size,f.created,f.version,f.family,f.revision,f.folder_id,f.trashed,EXISTS(SELECT FROM file_favorites v WHERE v.family=f.family) AS favorite,p.width,p.height,p.metadata,p.processed_at,p.thumbnail_id IS NOT NULL AS ready FROM files f LEFT JOIN photos p ON p.file_id=f.id";

pub(crate) const CAPTURE_DAY: &str = "CASE WHEN left(p.metadata->>'captured_local',10) ~ '^[0-9]{4}[:-][0-9]{2}[:-][0-9]{2}$' AND pg_input_is_valid(replace(left(p.metadata->>'captured_local',10),':','-'),'date') THEN replace(left(p.metadata->>'captured_local',10),':','-')::date END";
pub(crate) const SERIES: &str = "CASE WHEN p.metadata->>'captured_local' ~ '^[0-9]{4}[:-][0-9]{2}[:-][0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}$' AND pg_input_is_valid(replace(left(p.metadata->>'captured_local',10),':','-') || substring(p.metadata->>'captured_local',11),'timestamp') THEN md5(jsonb_build_array(f.storage_target,f.folder_id,replace(left(p.metadata->>'captured_local',10),':','-') || replace(substring(p.metadata->>'captured_local',11),'T',' '),p.width,p.height,coalesce(p.metadata->>'make',''),coalesce(p.metadata->>'model',''))::text) END";

pub(crate) fn processor_ready() -> bool {
    let path = std::path::PathBuf::from(
        std::env::var_os("LUMEN_PHOTO_BIN").unwrap_or_else(|| "/usr/local/bin/lumen-media".into()),
    );
    path.is_file() && rustix::fs::access(&path, rustix::fs::Access::EXEC_OK).is_ok()
}

pub(crate) fn ocr_ready() -> bool {
    let binary =
        std::env::var_os("LUMEN_PHOTO_OCR_BIN").unwrap_or_else(|| "/usr/bin/tesseract".into());
    std::path::Path::new(&binary).is_file()
}

/// Analysis: the native program, its library and models. Editing: the Python environment and weights.
pub(crate) fn models_ready(editing: bool) -> bool {
    use std::path::PathBuf;
    let (variable, fallback, names): (&str, &str, &[&str]) = if editing {
        (
            "LUMEN_PHOTO_EDIT_MODELS",
            "/opt/photo-edit-models",
            &[
                "u2net.pth",
                "realesr-general-x4v3.pth",
                "realesr-general-wdn-x4v3.pth",
            ],
        )
    } else {
        (
            "LUMEN_PHOTO_MODELS",
            "/opt/photo-models",
            &[
                "shape_predictor_5_face_landmarks.dat",
                "dlib_face_recognition_resnet_model_v1.dat",
                "clip-image.onnx",
                "clip.json",
            ],
        )
    };
    let path = |variable: &str, fallback: &str| {
        PathBuf::from(std::env::var_os(variable).unwrap_or_else(|| fallback.into()))
    };
    let programs = if editing {
        vec![path("LUMEN_PHOTO_AI_PYTHON", "/opt/photo-ai/bin/python")]
    } else {
        vec![
            path("LUMEN_PHOTO_AI_BIN", "/usr/local/bin/lumen-photo-ai"),
            path(
                "LUMEN_ONNX_RUNTIME",
                "/opt/onnxruntime/libonnxruntime.so.1.30.0",
            ),
        ]
    };
    let root = path(variable, fallback);
    programs.iter().all(|path| path.is_file()) && names.iter().all(|name| root.join(name).is_file())
}

pub(crate) async fn editing(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, crate::access::Device::Mobile(_)) {
        return Err(crate::access::Error::Scope.into());
    }
    let mut inputs = mimes()
        .into_iter()
        .filter(|v| v.starts_with("image/"))
        .collect::<Vec<_>>();
    inputs.sort_unstable();
    inputs.dedup();
    Ok(Json(
        json!({"models_ready":models_ready(true),"input_megapixels":8,"output_megapixels":40,"working_megapixels":8,"output_mime":"image/png","advanced_adjustments":["flip_horizontal","warmth","straighten"],"supported_mimes":inputs}),
    ))
}

pub(crate) async fn library(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let uuid = |key: &str| {
        params
            .get(key)
            .map(|v| Uuid::parse_str(v))
            .transpose()
            .map_err(|_| invalid())
    };
    let number = |key: &str, max: i32| -> Result<Option<i32>, ApiError> {
        params
            .get(key)
            .map(|v| {
                v.parse::<i32>()
                    .ok()
                    .filter(|n| (1..=max).contains(n))
                    .ok_or_else(invalid)
            })
            .transpose()
    };
    let limit = number("limit", 100)?.unwrap_or(60);
    let term = params.get("q").map_or("", String::as_str);
    if term.chars().count() > 200 {
        return Err(invalid());
    }
    for (key, length) in [("digest", 64), ("series", 32)] {
        if params.get(key).is_some_and(|v| {
            v.len() != length
                || !v
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        }) {
            return Err(invalid());
        }
    }
    if params.get("place").is_some_and(|v| {
        !v.split_once(':').is_some_and(|(a, b)| {
            [a, b].into_iter().all(|s| {
                let n = s.strip_prefix('-').unwrap_or(s);
                (1..=4).contains(&n.len()) && n.bytes().all(|c| c.is_ascii_digit())
            })
        })
    }) {
        return Err(invalid());
    }
    if params
        .get("category")
        .is_some_and(|v| !CATEGORIES.contains(&v.as_str()))
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Unbekanntes Motiv.",
        ));
    }
    let after = uuid("after")?;
    let album = uuid("album")?;
    if let Some(id) = album
        && !sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT FROM photo_albums WHERE id=$1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."));
    }
    if let Some(id) = after
        && !sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT FROM files WHERE id=$1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?
    {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Die Fotoauswahl ist nicht mehr verfügbar. Bitte neu laden.",
        ));
    }
    let mut sql = QueryBuilder::<Postgres>::new(format!(
        "WITH page AS MATERIALIZED ({PROJECTION} WHERE f.current AND f.purpose='user' AND lumen_photo_contains(f.data_owner,f.folder_id) AND f.mime=ANY("
    ));
    sql.push_bind(
        FORMATS
            .iter()
            .map(|v| v.1)
            .chain(ALIASES.iter().map(|v| v.0))
            .collect::<Vec<_>>(),
    )
    .push(") AND f.trashed=")
    .push_bind(boolean(params.get("trash"))?);
    if !term.is_empty() {
        sql.push(" AND (f.name || ' ' || coalesce((SELECT l.caption FROM photo_labels l WHERE l.family=f.family),'')) ILIKE ").push_bind(format!("%{term}%"));
    }
    if let Some(id) = after {
        sql.push(" AND (f.created,f.id)<(SELECT created,id FROM files WHERE id=")
            .push_bind(id)
            .push(")");
    }
    if let Some(year) = number("year", 9999)? {
        sql.push(" AND extract(year FROM (")
            .push(CAPTURE_DAY)
            .push("))=")
            .push_bind(year);
    }
    if let Some(v) = params.get("anniversary") {
        let valid: bool = sqlx::query_scalar(
            "SELECT $1::text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid($1,'date')",
        )
        .bind(v)
        .fetch_one(tx.connection())
        .await?;
        if !valid {
            return Err(invalid());
        }
        sql.push(" AND to_char((")
            .push(CAPTURE_DAY)
            .push("),'MM-DD')=to_char(")
            .push_bind(v)
            .push("::date,'MM-DD') AND extract(year FROM (")
            .push(CAPTURE_DAY)
            .push("))<extract(year FROM ")
            .push_bind(v)
            .push("::date)");
    }
    if boolean(params.get("undated"))? {
        sql.push(" AND (").push(CAPTURE_DAY).push(") IS NULL");
    }
    if let Some(v) = params.get("digest") {
        sql.push(" AND f.sha256=").push_bind(v);
    }
    if let Some(v) = params.get("series") {
        sql.push(" AND (").push(SERIES).push(")=").push_bind(v);
    }
    if boolean(params.get("favorites"))? {
        sql.push(" AND EXISTS(SELECT FROM file_favorites v WHERE v.family=f.family)");
    }
    if let Some(id) = album {
        sql.push(" AND EXISTS(SELECT FROM photo_album_items a WHERE a.family=f.family AND a.data_owner=f.data_owner AND a.album_id=").push_bind(id).push(")");
    }
    if let Some(id) = uuid("person")? {
        sql.push(" AND EXISTS(SELECT FROM photo_faces x WHERE x.file_id=f.id AND x.data_owner=f.data_owner AND NOT x.hidden AND x.person_id=").push_bind(id).push(")");
    }
    if let Some(v) = params.get("category") {
        sql.push(" AND EXISTS(SELECT FROM photo_analysis a CROSS JOIN LATERAL jsonb_array_elements(a.categories)c WHERE a.file_id=f.id AND c->>'category'=").push_bind(v).push(")");
    }
    if let Some(v) = params.get("place") {
        sql.push(" AND (floor((p.metadata->>'latitude')::numeric * 10)::int::text || ':' || floor((p.metadata->>'longitude')::numeric * 10)::int::text)=").push_bind(v);
    }
    sql.push(" ORDER BY f.created DESC,f.id DESC LIMIT ")
        .push_bind(limit + 1)
        .push(include_str!("photo_page_details.sql"));
    let rows: Vec<SqlJson<Value>> = sql.build_query_scalar().fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let more = rows.len() > limit as usize;
    let items: Vec<_> = rows
        .into_iter()
        .take(limit as usize)
        .map(public_row)
        .collect();
    let cursor = if more {
        items.last().and_then(|v| v.get("id"))
    } else {
        None
    };
    Ok(Json(
        json!({"items":items,"next_cursor":cursor,"processor_ready":processor_ready()}),
    ))
}

pub(crate) async fn original(
    tx: &mut crate::access::RequestTransaction,
    identity: Uuid,
) -> Result<Value, ApiError> {
    let row = crate::file_read::file_row(tx, identity, None).await?;
    if row["purpose"] != "user"
        || row["current"] != true
        || row["trashed"] != false
        || row["mime"].as_str().is_none_or(|v| !mimes().contains(&v))
    {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.",
        ));
    }
    let allowed: bool = sqlx::query_scalar(
        "SELECT lumen_photo_contains(data_owner,folder_id) FROM files WHERE id=$1",
    )
    .bind(identity)
    .fetch_one(tx.connection())
    .await?;
    if !allowed {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Dieses Bild liegt außerhalb der Fotobibliothek. Bitte in Lumen Reader öffnen.",
        ));
    }
    Ok(row)
}

pub(crate) async fn detail(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let identity = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    original(&mut tx, identity).await?;
    // SQL fragments are compiled constants; IDs and MIME values stay bind parameters.
    let sql = format!(
        "WITH page AS MATERIALIZED ({PROJECTION} WHERE f.id=$1 AND f.current AND f.purpose='user' AND NOT f.trashed AND f.mime=ANY($2) AND lumen_photo_contains(f.data_owner,f.folder_id){}",
        include_str!("photo_page_details.sql")
    );
    let row = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(identity)
        .bind(mimes())
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.",
        ))?;
    let mut value = crate::file_read::public(row.0);
    value["processor_ready"] = json!(processor_ready());
    Ok(Json(value))
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_analysis_program_scores_the_categories_accepted_here() {
        let scored: Vec<(String, String)> =
            serde_json::from_str(include_str!("../photo-ai/src/categories.json")).unwrap();
        let keys: Vec<&str> = scored.iter().map(|(key, _)| key.as_str()).collect();
        assert_eq!(keys, super::CATEGORIES);
    }
}
