pub const FORMATS: &[(&str, &str)] = &[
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
pub const ALIASES: &[(&str, &str)] = &[
    ("image/x-ms-bmp", "image/bmp"),
    ("image/x-tiff", "image/tiff"),
    ("image/dng", "image/x-adobe-dng"),
    ("image/x-dng", "image/x-adobe-dng"),
    ("image/x-fujifilm-raf", "image/x-fuji-raf"),
    ("video/x-m4v", "video/mp4"),
];

pub fn mimes() -> Vec<&'static str> {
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

pub const CATALOG: &str = "f.current AND f.purpose='user' AND f.mime=ANY($2) AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))";
pub const ANALYSIS_MODEL: &str = "dlib-resnet-v1-siglip2-b16-224-v1";
pub const CATEGORIES: &[&str] = &[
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
pub const ELIGIBLE: &str = "f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND lumen_photo_contains(f.data_owner,f.folder_id)";
/// `ELIGIBLE` for queries over the whole library in a person's request: the folders are asked for once,
/// not once per photo.
pub const TILE: &str = include_str!("photo_tile.sql");
pub const LISTED: &str = concat!(
    "f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) AND ",
    include_str!("photo_tile.sql")
);

/// A visible face of one of the people bound right after it, followed by `))`; on a query whose files are `f`.
pub(crate) const FACE: &str = "EXISTS(SELECT 1 FROM photo_faces x WHERE x.file_id=f.id AND x.data_owner=f.data_owner AND NOT x.hidden AND x.person_id=ANY(";

pub const PROJECTION: &str = "SELECT f.id,coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),CASE WHEN f.folder_id IN (SELECT id FROM lumen_drive_shared_folders(true)) THEN true WHEN EXISTS(SELECT FROM drive_shares WHERE recipient_id=lumen_uid() AND role='editor') THEN f.family IN (SELECT family FROM lumen_drive_shared_families(true)) ELSE false END) AS can_write,f.name,f.mime,f.size,f.created,f.owner_project_id IS NOT NULL AS in_project,f.taken,coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS display_time,f.version,f.family,f.revision,f.folder_id,f.trashed,EXISTS(SELECT FROM file_favorites v WHERE v.family=f.family) AS favorite,p.width,p.height,p.metadata,p.processed_at,p.thumbnail_id IS NOT NULL AS ready FROM lumen_visible_photos f LEFT JOIN photos p ON p.file_id=f.id";

/// The folders whose photos she sees, hers and the shared ones she shows, as one indexable set. The view's own rule
/// (`lumen_visible_photos`) cannot use an index: a read without this looks at every file of the server.
pub const SEEN: &str = "f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders() UNION ALL SELECT folder_id FROM lumen_photo_shares() WHERE visible))";
pub const CAPTURE_DAY: &str = "f.taken::date";
// A day without a time is no burst: an old reader's text may name no more than the day.
pub const SERIES: &str = "CASE WHEN f.taken<>f.taken::date AND p.metadata->>'captured_source' IS DISTINCT FROM 'name' THEN md5(jsonb_build_array(f.storage_target,f.folder_id,f.taken,p.width,p.height,coalesce(p.metadata->>'make',''),coalesce(p.metadata->>'model',''))::text) END";
const DISPLAY: &str = "coalesce(f.taken,f.created AT TIME ZONE 'UTC')";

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

/// The photo models are ready with their program (`lumen-photo-ai`), its ONNX Runtime library and the
/// model files of the analysis or of editing.
pub fn models_ready(editing: bool) -> bool {
    use std::path::PathBuf;
    let path = |variable: &str, fallback: &str| {
        PathBuf::from(std::env::var_os(variable).unwrap_or_else(|| fallback.into()))
    };
    let (root, names): (_, &[&str]) = if editing {
        (
            path("LUMEN_PHOTO_EDIT_MODELS", "/opt/photo-edit-models"),
            &["birefnet-lite.onnx", "realesr.onnx", "edit.json"],
        )
    } else {
        (
            path("LUMEN_PHOTO_MODELS", "/opt/photo-models"),
            &[
                "shape_predictor_5_face_landmarks.dat",
                "dlib_face_recognition_resnet_model_v1.dat",
                "siglip2-vision.onnx",
                "siglip2.json",
            ],
        )
    };
    path("LUMEN_PHOTO_AI_BIN", "/usr/local/bin/lumen-photo-ai").is_file()
        && path(
            "LUMEN_ONNX_RUNTIME",
            "/opt/onnxruntime/libonnxruntime.so.1.30.0",
        )
        .is_file()
        && names.iter().all(|name| root.join(name).is_file())
}

pub async fn editing(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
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

pub async fn library(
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
    if boolean(params.get("warm"))? {
        tx.commit().await?;
        tokio::spawn(crate::photo_vector::warm());
        return Ok(Json(json!({})));
    }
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
    let before = uuid("before")?;
    let at = uuid("at")?;
    let counts = boolean(params.get("months"))?;
    let month = params.get("month");
    if usize::from(before.is_some())
        + usize::from(after.is_some())
        + usize::from(at.is_some())
        + usize::from(month.is_some())
        > 1
    {
        return Err(invalid());
    }
    if let Some(m) = month
        && (m.len() != 7
            || !matches!(format!("{m}-01").parse::<jiff::civil::Date>(),Ok(day) if day.year()>0 && day.strftime("%Y-%m").to_string()==*m))
    {
        return Err(invalid());
    }
    let album = uuid("album")?;
    if let Some(id) = album
        && !sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT FROM photo_albums WHERE id=$1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden."));
    }
    let trash = boolean(params.get("trash"))?;
    // Existing clients use this list for bulk selection. Only an explicit search
    // may add other matches and continue beyond the last page in capture order.
    let searching = boolean(params.get("sense"))?
        && !term.trim().is_empty()
        && !trash
        && month.is_none()
        && before.is_none()
        && at.is_none();
    if !searching
        && let Some(id) = after.or(before).or(at)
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
    let year = number("year", 9999)?;
    let anniversary = params.get("anniversary");
    if let Some(v) = anniversary {
        let valid: bool = sqlx::query_scalar(
            "SELECT $1::text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid($1,'date')",
        )
        .bind(v)
        .fetch_one(tx.connection())
        .await?;
        if !valid {
            return Err(invalid());
        }
    }
    let undated = boolean(params.get("undated"))?;
    let favorites = boolean(params.get("favorites"))?;
    let person = uuid("person")?;
    let mut embedding = None;
    loop {
        let albums = !tx.session.device.phone_like();
        // We only wait for an embedding after an empty literal page. On page
        // one that rules out *all* exact hits. A cursor can have earlier ones.
        // Re-read permissions, filters and full name mentions in either case.
        let check_words = embedding.is_none() || after.is_some();
        let terms = if searching {
            crate::photo_search::Terms::load(
                tx.connection(),
                term.trim(),
                None,
                albums,
                check_words,
            )
            .await?
        } else {
            Default::default()
        };
        // One entry per library the caller sees: the personal one and each project's. A last one without an owner
        // stands for the folders shared with them, where this selection includes those.
        let unfiltered = !trash
            && term.is_empty()
            && album.is_none()
            && person.is_none()
            && ["category", "place", "series", "digest"]
                .iter()
                .all(|k| !params.contains_key(*k));
        let found: Vec<(Option<Uuid>, Option<Uuid>)> = sqlx::query_as(
            "SELECT owner_user_id,owner_project_id FROM photo_libraries WHERE enabled UNION ALL SELECT NULL,NULL WHERE $1 AND EXISTS(SELECT FROM drive_shares WHERE recipient_id=lumen_uid() AND resource_kind='folder')",
        )
        .bind(unfiltered)
        .fetch_all(tx.connection())
        .await?;
        let incoming = found.iter().any(|(owner, _)| owner.is_none());
        let spaces: Vec<(Uuid, Option<Uuid>)> = found
            .into_iter()
            .filter_map(|(owner, project)| Some((owner?, project)))
            .collect();
        let version = if incoming {
            Some(share_version(tx.connection()).await?)
        } else {
            None
        };
        // Both queries use exactly the same selection. Only the page has a cursor.
        // Each library can stop its index walk after one page, in either direction.
        let build = |counting: bool, ranking: bool| {
            let order = if before.is_some() {
                " ASC,id ASC"
            } else {
                " DESC,id DESC"
            };
            let mut sql = QueryBuilder::<Postgres>::new("WITH ");
            if ranking {
                sql.push("candidates AS (");
            } else if counting {
                sql.push("matches AS (");
            } else {
                sql.push("page AS MATERIALIZED (SELECT * FROM (");
            }
            if ranking && spaces.is_empty() {
                terms.candidates(&mut sql, check_words);
                sql.push(" WHERE false");
            }
            for (index, space) in spaces
                .iter()
                .map(Some)
                .chain(incoming.then_some(None))
                .enumerate()
            {
                let shared = space.is_none();
                if index > 0 {
                    sql.push(" UNION ALL ");
                }
                sql.push("(");
                if ranking {
                    terms.candidates(&mut sql, check_words);
                    if params.contains_key("series") || params.contains_key("place") {
                        sql.push(" LEFT JOIN photos p ON p.file_id=f.id");
                    }
                } else if counting {
                    sql.push("SELECT date_trunc('month',")
                        .push(DISPLAY)
                        .push(") AS month FROM lumen_visible_photos f");
                    if params.contains_key("series") || params.contains_key("place") {
                        sql.push(" LEFT JOIN photos p ON p.file_id=f.id");
                    }
                } else if !shared {
                    sql.push(PROJECTION);
                }
                if let Some((owner, project)) = space {
                    sql.push(" WHERE f.owner_user_id=").push_bind(*owner);
                    match project {
                        Some(id) => sql.push(" AND f.owner_project_id=").push_bind(*id),
                        None => sql.push(" AND f.owner_project_id IS NULL"),
                    };
                    if ranking {
                        sql.push(" AND f.current AND f.purpose='user' AND f.folder_id IN (SELECT lumen_photo_folders())");
                    }
                } else if counting {
                    sql.push(" WHERE f.folder_id IN (SELECT folder_id FROM lumen_photo_shares() WHERE visible)");
                } else {
                    // Gather only IDs and clocks until one page remains across all shared folders.
                    sql.push("SELECT picked.* FROM (SELECT part.id FROM (SELECT DISTINCT folder_id FROM lumen_photo_shares() WHERE visible) s CROSS JOIN LATERAL (SELECT f.id,f.display_time FROM lumen_visible_photos f WHERE f.folder_id=s.folder_id");
                }
                sql.push(" AND f.mime=ANY(")
                    .push_bind(
                        FORMATS
                            .iter()
                            .map(|v| v.1)
                            .chain(ALIASES.iter().map(|v| v.0))
                            .collect::<Vec<_>>(),
                    )
                    .push(") AND f.trashed=")
                    .push_bind(trash);
                // A still that is still live must not hide a trashed movie from its owner.
                if !trash {
                    sql.push(" AND ").push(TILE);
                }
                if !term.is_empty() && !ranking {
                    if searching {
                        sql.push(" AND ");
                        terms.literal(&mut sql);
                    } else {
                        sql.push(" AND (f.name || ' ' || coalesce((SELECT l.caption FROM photo_labels l WHERE l.family=f.family),'')) ILIKE ").push_bind(format!("%{term}%"));
                    }
                }
                if !counting && !ranking {
                    if let Some(id) = after.or(before).or(at) {
                        sql.push(" AND (").push(DISPLAY).push(",f.id)")
                    .push(if before.is_some() {">"} else if at.is_some() {"<="} else {"<"})
                    .push("(SELECT coalesce(taken,created AT TIME ZONE 'UTC'),id FROM files WHERE id=")
                    .push_bind(id).push(")");
                    } else if let Some(m) = month {
                        sql.push(" AND ")
                            .push(DISPLAY)
                            .push("<(")
                            .push_bind(format!("{m}-01"))
                            .push("::date+interval '1 month')");
                    }
                }
                if let Some(year) = year {
                    sql.push(" AND extract(year FROM (")
                        .push(CAPTURE_DAY)
                        .push("))=")
                        .push_bind(year);
                }
                if let Some(v) = anniversary {
                    sql.push(" AND to_char((")
                        .push(CAPTURE_DAY)
                        .push("),'MM-DD')=to_char(")
                        .push_bind(v.clone())
                        .push("::date,'MM-DD') AND extract(year FROM (")
                        .push(CAPTURE_DAY)
                        .push("))<extract(year FROM ")
                        .push_bind(v.clone())
                        .push("::date)");
                }
                if undated {
                    sql.push(" AND (").push(CAPTURE_DAY).push(") IS NULL");
                }
                if let Some(v) = params.get("digest") {
                    sql.push(" AND f.sha256=").push_bind(v.clone());
                }
                if let Some(v) = params.get("series") {
                    sql.push(" AND (")
                        .push(SERIES)
                        .push(")=")
                        .push_bind(v.clone());
                }
                if favorites {
                    sql.push(" AND EXISTS(SELECT FROM file_favorites v WHERE v.family=f.family)");
                }
                if let Some(id) = album {
                    sql.push(" AND EXISTS(SELECT FROM photo_album_items a WHERE a.family=f.family AND a.data_owner=f.data_owner AND a.album_id=").push_bind(id).push(")");
                }
                if let Some(id) = person {
                    sql.push(" AND ").push(FACE).push_bind(vec![id]).push("))");
                }
                if let Some(v) = params.get("category") {
                    sql.push(" AND EXISTS(SELECT FROM photo_analysis a CROSS JOIN LATERAL jsonb_array_elements(a.categories)c WHERE a.file_id=f.id AND c->>'category'=").push_bind(v.clone()).push(")");
                }
                if let Some(v) = params.get("place") {
                    sql.push(" AND p.cell=").push_bind(v.clone());
                }
                if !counting && !ranking {
                    if shared {
                        sql.push(" ORDER BY display_time")
                            .push(order)
                            .push(" LIMIT ")
                            .push_bind(limit + 1)
                            .push(") part ORDER BY display_time")
                            .push(order)
                            .push(" LIMIT ")
                            .push_bind(limit + 1)
                            .push(") chosen CROSS JOIN LATERAL (")
                            .push(PROJECTION)
                            .push(" WHERE f.id=chosen.id LIMIT 1) picked");
                    } else {
                        sql.push(if before.is_some() {
                            " ORDER BY f.owner_project_id DESC,display_time"
                        } else {
                            " ORDER BY f.owner_project_id,display_time"
                        })
                        .push(order)
                        .push(" LIMIT ")
                        .push_bind(limit + 1);
                    }
                }
                sql.push(")");
            }
            if ranking {
                sql.push(") SELECT * FROM candidates ORDER BY moment DESC NULLS LAST,id DESC");
            } else if counting {
                sql.push(") SELECT jsonb_build_object('month',to_char(month,'YYYY-MM'),'count',count(*)) FROM matches GROUP BY month ORDER BY month DESC");
            } else {
                sql.push(") spaces ORDER BY display_time")
                    .push(order)
                    .push(" LIMIT ")
                    .push_bind(limit + 1)
                    .push(include_str!("photo_page_details.sql"));
            }
            sql
        };
        if let Some(reply) = embedding.take() {
            let ranked =
                crate::photo_search::rank(tx.connection(), &mut build(false, true), reply).await?;
            let start = after
                .and_then(|id| ranked.hits.iter().position(|(found, _)| *found == id))
                .map_or(0, |i| i + 1);
            let slice = &ranked.hits[start..ranked.hits.len().min(start + limit as usize)];
            let ids: Vec<_> = slice.iter().map(|(id, _)| *id).collect();
            let mut items = Vec::new();
            if !ids.is_empty() {
                let mut details = QueryBuilder::<Postgres>::new("WITH page AS MATERIALIZED (");
                details
                    .push(PROJECTION)
                    .push(" WHERE f.id=ANY(")
                    .push_bind(ids)
                    .push(")")
                    .push(include_str!("photo_page_details.sql"));
                let rows: Vec<SqlJson<Value>> = details
                    .build_query_scalar()
                    .fetch_all(tx.connection())
                    .await?;
                let mut by_id: HashMap<_, _> = rows
                    .into_iter()
                    .map(public_row)
                    .map(|v| (v["id"].as_str().unwrap_or_default().to_owned(), v))
                    .collect();
                for (id, group) in slice {
                    if let Some(mut row) = by_id.remove(&id.to_string()) {
                        row["match"] = json!(group);
                        items.push(row);
                    }
                }
            }
            tx.commit().await?;
            let next = if ranked.starting() {
                after
            } else if start + slice.len() < ranked.hits.len() {
                slice.last().map(|h| h.0)
            } else {
                None
            };
            return Ok(Json(
                json!({"items":items,"next_cursor":next,"previous_cursor":null,
            "processor_ready":processor_ready(),"sense":ranked.sense}),
            ));
        }
        // Only a literal cursor may resume the capture-time walk.
        let literal_page = if searching && let Some(id) = after {
            let mut check =
                QueryBuilder::<Postgres>::new("SELECT EXISTS(SELECT 1 FROM files f WHERE f.id=");
            check.push_bind(id).push(" AND f.current AND f.purpose='user' AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) AND ");
            terms.literal(&mut check);
            check.push(")");
            check
                .build_query_scalar::<bool>()
                .persistent(false)
                .fetch_one(tx.connection())
                .await?
        } else {
            true
        };
        let months: Vec<SqlJson<Value>> = if counts && (incoming || !spaces.is_empty()) {
            build(true, false)
                .build_query_scalar()
                .persistent(false)
                .fetch_all(tx.connection())
                .await?
        } else {
            Vec::new()
        };
        let rows: Vec<SqlJson<Value>> = if !literal_page || (!incoming && spaces.is_empty()) {
            Vec::new()
        } else {
            build(false, false)
                .build_query_scalar()
                .persistent(false)
                .fetch_all(tx.connection())
                .await?
        };
        if let Some(version) = version {
            let now = share_version(tx.connection()).await?;
            if version.iter().any(|folder| !now.contains(folder)) {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Fotoauswahl ist nicht mehr verfügbar. Bitte neu laden.",
                ));
            }
        }
        tx.commit().await?;
        if searching && rows.is_empty() {
            embedding = Some(
                crate::photo_vector::embed(term.trim(), std::time::Duration::from_secs(10)).await,
            );
            // Permissions and library selection may have changed during the wait.
            tx = db
                .begin(&headers, &Method::GET, Scope::Area("photos"))
                .await?;
            continue;
        }
        let more = rows.len() > limit as usize;
        // Details are always returned newest first, including a backwards walk.
        let items: Vec<_> = rows
            .into_iter()
            .skip(usize::from(before.is_some() && more))
            .take(limit as usize)
            .map(public_row)
            .map(|mut row| {
                if searching {
                    row["match"] = json!("words");
                }
                row
            })
            .collect();
        let newer = if before.is_some() {
            more
        } else {
            after.is_some()
                || at.is_some()
                || month.is_some_and(|m| {
                    !counts
                        || months
                            .first()
                            .and_then(|v| v["month"].as_str())
                            .is_some_and(|latest| latest > m.as_str())
                })
        };
        let mut result = json!({"items":items,"next_cursor":if before.is_some() || more || searching {items.last().map(|v|&v["id"])}else{None},
        "previous_cursor":if newer {items.first().map(|v|&v["id"])}else{None}, "processor_ready":processor_ready()});
        if counts {
            result["months"] = json!(months);
        }
        return Ok(Json(result));
    }
}

// A folder that went away between counting and delivery invalidates both results, even for an empty page. One that
// came takes nothing from her: the next read shows it.
async fn share_version(db: &mut sqlx::PgConnection) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT folder_id FROM lumen_photo_shares() WHERE visible ORDER BY folder_id,root_id",
    )
    .fetch_all(db)
    .await?)
}

pub async fn original(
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

pub async fn detail(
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
    crate::file_read::same_binding(&mut tx, identity, None).await?;
    // SQL fragments are compiled constants; IDs and MIME values stay bind parameters.
    let sql = format!(
        "WITH page AS MATERIALIZED ({PROJECTION} WHERE f.id=$1 AND f.current AND f.purpose='user' AND NOT f.trashed AND f.mime=ANY($2){}",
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
