use std::collections::{BTreeMap, BTreeSet, HashMap};

use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Serialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, Postgres, QueryBuilder, Row, types::Json as SqlJson};
use uuid::Uuid;

use crate::{
    access::{Database, Device, RequestTransaction, Scope, ToolCall},
    api::{ApiError, carried, invalid},
    photo_catalog::{CAPTURE_DAY, FACE, TILE, mimes},
};

pub async fn browse(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<impl axum::response::IntoResponse, ApiError> {
    let mut request = database
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let scope = params.get("scope").map(String::as_str).unwrap_or("all");
    if !["all", "recent", "favorites", "shared", "trash"].contains(&scope) {
        return Err(invalid());
    }
    let order = match params.get("sort").map(String::as_str).unwrap_or("updated") {
        "updated" => "f.updated DESC,f.id",
        "name" => "lower(f.name),f.id",
        "size" => "f.size DESC,f.id",
        _ => return Err(invalid()),
    };
    let filter = params.get("filter").map(String::as_str).unwrap_or("all");
    if !["all", "images", "docs"].contains(&filter) {
        return Err(invalid());
    }
    let query = params.get("query").map(String::as_str).unwrap_or("");
    if query.chars().count() > 200 {
        return Err(invalid());
    }
    let folder = params
        .get("folder")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let offset = params
        .get("offset")
        .map(|v| v.parse::<i32>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if offset < 0 {
        return Err(invalid());
    }
    let personal_trash = scope == "trash" && crate::purge::person(&mut request).await.is_ok();
    // Her own trash and that of the projects she manages, without their photo folders.
    let mut owners = Vec::new();
    let mut protected = Vec::new();
    if personal_trash {
        for (owner, _) in crate::drive_edit::trash::owners(&mut request, None).await? {
            protected
                .extend(crate::drive_edit::trash::protected_folders(&mut request, &owner).await?);
            owners.push(owner.sql());
        }
    }
    let can_empty = personal_trash && sqlx::query_scalar::<_,bool>(
        "SELECT EXISTS(SELECT 1 FROM files WHERE data_owner=ANY($1::text[]::lumen_data_owner[]) AND trashed
           AND current AND purpose='user' AND (folder_id IS NULL OR NOT folder_id=ANY($2)))
         OR EXISTS(SELECT 1 FROM file_folders WHERE data_owner=ANY($1::text[]::lumen_data_owner[]) AND trashed AND NOT id=ANY($2))"
    ).bind(&owners).bind(&protected).fetch_one(request.connection()).await?;
    let hide_photos = request.session.device.phone_like()
        && !request.session.capabilities.iter().any(|c| c == "photos");
    let pattern = format!(
        "%{}%",
        query
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    // Keep the existing page end per owner before the global merge. A later row
    // already has a whole page ahead of it in the same total order. This lets
    // files_drive_recent stop early, including when a share adds another owner.
    let mut sql = QueryBuilder::<Postgres>::new(
        r#"SELECT to_jsonb(page) FROM (
        SELECT f.id,f.family,f.name,f.mime,f.size,f.created,f.updated,
        f.version,f.revision,f.current,f.folder_id,f.trashed,
        ($10 AND f.trashed AND coalesce(CASE WHEN (f.data_owner).project_id IS NULL THEN (f.data_owner).user_id=lumen_uid()
            ELSE lumen_data_role(f.data_owner)='manager' END,false)
          AND (f.folder_id IS NULL OR NOT f.folder_id=ANY($11))) AS can_purge,
        (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false)
         OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write,
        (f.data_owner).user_id<>lumen_uid() AS shared_with_me,
        EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()) AS favorite
        FROM (
            SELECT (d.data_owner).user_id AS owner FROM (SELECT lumen_data_destinations() AS data_owner) d
            UNION SELECT owner_id FROM drive_shares WHERE recipient_id=lumen_uid()
        ) owners CROSS JOIN LATERAL (
        SELECT f.* FROM files f WHERE f.purpose='user' AND f.current AND f.trashed=$1
        AND (f.data_owner).user_id=owners.owner
        AND ($2::uuid IS NULL OR f.folder_id=$2)
        AND ($3!='all' OR (f.data_owner).user_id=lumen_uid())
        AND ($3!='shared' OR (f.data_owner).user_id<>lumen_uid())
        AND ($3!='favorites' OR EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()))
        AND ($4='all' OR (f.mime LIKE 'image/%')=($4='images'))
        AND (f.name ILIKE $5 OR ($6 AND f.id IN(SELECT s.file_id FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files d ON d.id=s.file_id WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(d.revision) AND s.search @@ websearch_to_tsquery('simple',$7))))
        AND (NOT $8 OR (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
        ORDER BY "#,
    );
    sql.push(order)
        .push(" LIMIT 101::bigint+$9::int) f ORDER BY ")
        .push(order)
        .push(" LIMIT 101 OFFSET $9) page");
    let rows: Vec<SqlJson<Value>> = sql
        .build_query_scalar()
        .bind(scope == "trash")
        .bind(folder)
        .bind(scope)
        .bind(filter)
        .bind(pattern)
        .bind(!query.is_empty() && scope != "trash")
        .bind(query)
        .bind(hide_photos)
        .bind(offset)
        .bind(personal_trash)
        .bind(&protected)
        .fetch_all(request.connection())
        .await?;
    let next = if rows.len() > 100 {
        Some(i64::from(offset) + 100)
    } else {
        None
    };
    let items: Vec<Value> = rows.into_iter().take(100).map(public_row).collect();
    let folders: Vec<SqlJson<Value>> = sqlx::query_scalar(r#"SELECT to_jsonb(folder) FROM (
        SELECT d.id,d.name,d.parent_id,d.revision,d.trashed,
        (d.data_owner=ANY(ARRAY(SELECT owner FROM (SELECT lumen_data_destinations() AS owner) s
           WHERE lumen_data_role(owner) IN ('manager','editor')))
         OR d.id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write,
        (d.data_owner).user_id<>lumen_uid() AS shared_with_me,coalesce(c.n,0) AS count
        FROM file_folders d LEFT JOIN LATERAL (
            SELECT count(*) AS n FROM files WHERE folder_id=d.id AND purpose='user' AND current AND NOT trashed
        ) c ON true WHERE NOT $1 OR (d.id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE
        ORDER BY d.id LIMIT 100001) folder"#).bind(hide_photos).fetch_all(request.connection()).await?;
    if folders.len() > 100000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Drive-Bestand zu groß für diese Ansicht.",
        ));
    }
    let trash: i64 = sqlx::query_scalar("SELECT count(*) FROM files WHERE purpose='user' AND current AND trashed AND (NOT $1 OR (folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)").bind(hide_photos).fetch_one(request.connection()).await?;
    let ids: Vec<Uuid> = items
        .iter()
        .map(|r| {
            r["id"]
                .as_str()
                .unwrap_or_default()
                .parse()
                .map_err(|_| ApiError::from(crate::access::Error::Database))
        })
        .collect::<Result<_, _>>()?;
    let matches = if !query.is_empty() && scope != "trash" {
        matches(request.connection(), &ids, query).await?
    } else {
        vec![]
    };
    request.commit().await?;
    Ok((
        [("cache-control", "no-store")],
        Json(
            json!({"items":items,"folders":folders.into_iter().map(|v|v.0).collect::<Vec<_>>(),"trash_count":trash,"can_empty":can_empty,"next_offset":next,"matches":matches}),
        ),
    ))
}

pub fn public_row(SqlJson(mut row): SqlJson<Value>) -> Value {
    // Direct responses to project and photo creation also pass through this projection.
    if row.get("generation").is_some() {
        crate::task_read::hide_sources(&mut row);
    }
    // PostgreSQL trims fractional trailing zeros; the existing JSON contract keeps six digits.
    for key in [
        "created",
        "checked_at",
        "updated",
        "synced",
        "processed_at",
        "analyzed_at",
        "expires",
        "lease_until",
        "due",
        "snoozed_until",
        "followup_at",
        "next_run",
        "last_used",
        "saved_at",
        "recorded_at",
    ] {
        if let Some(Value::String(value)) = row.get_mut(key) {
            if let Some(dot) = value.find('.') {
                if let Some(digits) = value[dot + 1..].find(['+', '-', 'Z'])
                    && (1..6).contains(&digits)
                {
                    value.insert_str(dot + 1 + digits, &"0".repeat(6 - digits));
                }
            } else if let Some(zone) = value.get(19..).and_then(|tail| tail.find(['+', '-', 'Z'])) {
                value.insert_str(19 + zone, ".000000");
            }
        }
    }
    row
}

pub async fn web_inventory(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let request = database
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    inventory(request, &uri, false).await.map(Json)
}

pub async fn bridge_inventory(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let request = database.begin_device(&headers, "drive").await?;
    inventory(request, &uri, false).await.map(Json)
}

async fn change_position(
    tx: &mut RequestTransaction,
    cursor: &str,
) -> Result<(String, i64, i64), ApiError> {
    let reset = || {
        ApiError(
            StatusCode::CONFLICT,
            "Drive-Bestand erneut vollständig laden.",
        )
    };
    let parts: Vec<_> = cursor.split(':').collect();
    if parts.len() != 3 || parts[0] != "3" {
        return Err(reset());
    }
    let after = parts[2]
        .trim()
        .parse::<i64>()
        .ok()
        .filter(|n| *n >= 0)
        .ok_or_else(reset)?;
    let stamp = account_stamp(tx).await?;
    if stamp != parts[1] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Drive-Freigaben geändert. Bestand erneut vollständig laden.",
        ));
    }
    let high: i64 = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
        .fetch_one(tx.connection())
        .await?;
    if after > high {
        return Err(reset());
    }
    Ok((stamp, after, high))
}

// An absent row is not proof of a deletion. The desktop must already know
// the exact version or folder, and may only confirm its own private events.
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Missing {
    cursor: String,
    files: Vec<Uuid>,
    folders: Vec<Uuid>,
}

pub async fn confirm_purges(
    State(database): State<Database>,
    headers: HeaderMap,
    Json(mut query): Json<Missing>,
) -> Result<impl axum::response::IntoResponse, ApiError> {
    let mut tx = database.begin_device(&headers, "drive").await?;
    let count = query.files.len() + query.folders.len();
    if !(1..=256).contains(&count) || query.cursor.len() > 150 {
        return Err(invalid());
    }
    for ids in [&mut query.files, &mut query.folders] {
        ids.sort_unstable();
        ids.dedup();
    }
    if query.files.len() + query.folders.len() != count {
        return Err(invalid());
    }
    let (_, at, _) = change_position(&mut tx, &query.cursor).await?;
    let mut result = json!({"cursor":query.cursor});
    for (key, kind, ids) in [
        ("files", "file.purged", query.files),
        ("folders", "folder.purged", query.folders),
    ] {
        let requested = ids.iter().map(Uuid::to_string).collect::<Vec<_>>();
        let confirmed: Vec<String> = sqlx::query_scalar(
            "SELECT DISTINCT subject FROM events
             WHERE subject=ANY($1) AND kind=$2 AND id<=$3
             AND CASE WHEN (data_owner).project_id IS NULL THEN (data_owner).user_id=lumen_uid()
                ELSE lumen_data_role(data_owner) IS NOT NULL END
             ORDER BY subject",
        )
        .bind(requested)
        .bind(kind)
        .bind(at)
        .fetch_all(tx.connection())
        .await?;
        result[key] = json!(confirmed);
    }
    tx.commit().await?;
    Ok(([("cache-control", "no-store")], Json(result)))
}

pub async fn changes(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = database.begin_device(&headers, "drive").await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let cursor = params
        .get("cursor")
        .filter(|v| v.chars().count() <= 150)
        .ok_or_else(invalid)?;
    let (stamp, after, high) = change_position(&mut tx, cursor).await?;
    let events =
        sqlx::query("SELECT id,kind,payload FROM events WHERE id>$1 ORDER BY id LIMIT 201")
            .bind(after)
            .fetch_all(tx.connection())
            .await?;
    let mut families = Vec::new();
    let mut folders = Vec::new();
    let mut files = Vec::new();
    let mut next = high;
    for event in events.iter().take(200) {
        next = event.try_get("id")?;
        let kind: &str = event.try_get("kind")?;
        let payload: SqlJson<Value> = event.try_get("payload")?;
        let parse = |value: &Value| {
            value
                .as_str()
                .and_then(|v| Uuid::parse_str(v).ok())
                .ok_or_else(|| ApiError::from(crate::access::Error::Database))
        };
        if kind.starts_with("file.") {
            if !payload.0["family"].is_null() {
                families.push(parse(&payload.0["family"])?);
            } else if !payload.0["id"].is_null() {
                files.push(parse(&payload.0["id"])?);
            }
        } else if kind.starts_with("folder.") {
            folders.push(parse(&payload.0["id"])?);
        }
    }
    // Resolve historical ID-only events once for the page, not once per event.
    if !files.is_empty() {
        families.extend(
            sqlx::query_scalar::<_, Uuid>("SELECT family FROM files WHERE id=ANY($1)")
                .bind(files)
                .fetch_all(tx.connection())
                .await?,
        );
    }
    let hidden =
        tx.session.device.phone_like() && !tx.session.capabilities.iter().any(|v| v == "photos");
    let items:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id'-'taken')||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE purpose='user' AND current AND family=ANY($1) AND (NOT $2 OR (folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)")
        .bind(families).bind(hidden).fetch_all(tx.connection()).await?;
    let dirs:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id')||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR id IN(SELECT id FROM lumen_drive_shared_folders(true))) FROM file_folders f WHERE id=ANY($1) AND (NOT $2 OR (id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)")
        .bind(folders).bind(hidden).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"items":items.into_iter().map(public_row).collect::<Vec<_>>(),"folders":dirs.into_iter().map(public_row).collect::<Vec<_>>(),"cursor":format!("3:{stamp}:{next}"),"more":events.len()>200}),
    ))
}

pub(crate) async fn inventory(
    mut request: RequestTransaction,
    uri: &Uri,
    browse: bool,
) -> Result<Value, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(uri).map_err(|_| invalid())?;
    let after = params
        .get("after")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let limit = params
        .get("limit")
        .map(|v| v.parse::<i32>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(200);
    if !(1..=500).contains(&limit) {
        return Err(invalid());
    }
    let search = params.get("query").map(String::as_str).unwrap_or("");
    if search.chars().count() > 200 {
        return Err(invalid());
    }
    let folder = params
        .get("folder")
        .map(|v| v.parse::<Uuid>())
        .transpose()
        .map_err(|_| invalid())?;
    let pattern = format!(
        "%{}%",
        search
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    let hide_photos = request.session.device.phone_like()
        && !request.session.capabilities.iter().any(|c| c == "photos");
    let stamp = account_stamp(&mut request).await?;
    let cursor: i64 = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
        .fetch_one(request.connection())
        .await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(r#"SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id'-'taken') || jsonb_build_object(
        'can_write',coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true)),
        'shared_with_me',(f.data_owner).user_id<>lumen_uid(),
        'favorite',EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()))
        FROM files f WHERE purpose='user' AND current AND family>$1
        AND (NOT $2 OR (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
        AND (NOT $4 OR (NOT trashed AND ($5<>'' OR folder_id IS NOT DISTINCT FROM $6::uuid) AND name ILIKE $7))
        ORDER BY family LIMIT $3"#)
        .bind(after.unwrap_or(Uuid::nil())).bind(hide_photos).bind(limit+1).bind(browse).bind(search).bind(folder).bind(pattern).fetch_all(request.connection()).await?;
    let next = if rows.len() > limit as usize {
        rows[limit as usize - 1].0["family"].clone()
    } else {
        Value::Null
    };
    let folders: Vec<SqlJson<Value>> = if after.is_none() {
        sqlx::query_scalar(r#"SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id') || jsonb_build_object(
            'can_write',coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.id IN(SELECT id FROM lumen_drive_shared_folders(true)),
            'shared_with_me',(f.data_owner).user_id<>lumen_uid()) FROM file_folders f
            WHERE NOT $1 OR (id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE ORDER BY id LIMIT 100001"#)
            .bind(hide_photos).fetch_all(request.connection()).await?
    } else {
        vec![]
    };
    if folders.len() > 100000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Drive-Bestand zu groß für diesen Abgleich.",
        ));
    }
    request.commit().await?;
    Ok(
        json!({"items":rows.into_iter().take(limit as usize).map(public_row).collect::<Vec<_>>(),
        "folders":folders.into_iter().map(public_row).collect::<Vec<_>>(),"next":next,"cursor":format!("3:{stamp}:{cursor}")}),
    )
}

async fn account_stamp(request: &mut RequestTransaction) -> Result<String, ApiError> {
    let grants = sqlx::query("WITH destinations AS (SELECT lumen_data_destinations() AS id) SELECT lumen_data_key(id) AS id,lumen_data_role(id) AS role FROM destinations ORDER BY lumen_data_key(id)")
        .fetch_all(request.connection()).await?;
    let mut values = Vec::with_capacity(grants.len());
    for grant in grants {
        let id: String = grant.try_get("id")?;
        let role: Option<String> = grant.try_get("role")?;
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(&id)
            .execute(request.connection())
            .await?;
        values.push(json!([id, role]));
    }
    let shares: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM drive_shares WHERE recipient_id=lumen_uid() ORDER BY id",
    )
    .fetch_all(request.connection())
    .await?;
    let mut families: Vec<Uuid> = vec![];
    let mut folders: Vec<Uuid> = vec![];
    if !shares.is_empty() {
        families =
            sqlx::query_scalar("SELECT family FROM lumen_drive_shared_families() ORDER BY family")
                .fetch_all(request.connection())
                .await?;
        folders = sqlx::query_scalar("SELECT id FROM lumen_drive_shared_folders() ORDER BY id")
            .fetch_all(request.connection())
            .await?;
    }
    let mut capabilities = request.session.capabilities.clone();
    capabilities.sort();
    // Purged rows cannot be reconstructed by the delta reader. Invalidate even
    // a cursor more than one event page behind, without changing the wire format.
    // Her own Drive and those of her projects, whoever emptied them (`events_drive_purged`).
    let epoch: Option<i64> = sqlx::query_scalar(
        "SELECT max(id) FROM events WHERE kind='drive.purged'
           AND subject=ANY(ARRAY(SELECT (d).user_id::text FROM (SELECT lumen_data_destinations() AS d) o))
           AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations()))",
    )
    .fetch_one(request.connection())
    .await?;
    if let Some(epoch) = epoch {
        values.push(json!(["drive.purged", epoch]));
    }
    let value = json!([
        request.session.id.to_string(),
        values,
        capabilities,
        shares.iter().map(Uuid::to_string).collect::<Vec<_>>(),
        families.iter().map(Uuid::to_string).collect::<Vec<_>>(),
        folders.iter().map(Uuid::to_string).collect::<Vec<_>>()
    ]);
    let mut bytes = Vec::new();
    value
        .serialize(&mut serde_json::Serializer::with_formatter(
            &mut bytes,
            CursorFormat,
        ))
        .map_err(|_| ApiError::from(crate::access::Error::Database))?;
    Ok(Sha256::digest(&bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect())
}

// Cursor v3 hashes Python's existing ASCII JSON, including spaces between array values.
struct CursorFormat;
#[cfg(test)]
#[test]
fn cursor_json_matches_existing_ascii_contract() {
    let value = json!(["Öl, ü 🦀\u{7f}\n", ["a\\b", "\""], null]);
    let mut bytes = Vec::new();
    value
        .serialize(&mut serde_json::Serializer::with_formatter(
            &mut bytes,
            CursorFormat,
        ))
        .unwrap();
    assert_eq!(
        String::from_utf8(bytes).unwrap(),
        r#"["\u00d6l, \u00fc \ud83e\udd80\u007f\n", ["a\\b", "\""], null]"#
    );
}
impl serde_json::ser::Formatter for CursorFormat {
    fn begin_array_value<W: ?Sized + std::io::Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> std::io::Result<()> {
        if first {
            Ok(())
        } else {
            writer.write_all(b", ")
        }
    }
    fn write_string_fragment<W: ?Sized + std::io::Write>(
        &mut self,
        writer: &mut W,
        fragment: &str,
    ) -> std::io::Result<()> {
        for c in fragment.chars() {
            if c < '\u{7f}' {
                write!(writer, "{c}")?;
            } else {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    write!(writer, "\\u{unit:04x}")?;
                }
            }
        }
        Ok(())
    }
}

pub async fn search(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut request = database.begin_device(&headers, "drive").await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let query = params.get("query").map(String::as_str).unwrap_or("");
    let offset = params
        .get("offset")
        .map(|v| v.parse::<i32>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if query.chars().count() > 200 || !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    let result = search_files(&mut request, query, Page::at(offset), None, None).await?;
    request.commit().await?;
    Ok(Json(result))
}

/// Which part of the found files: how many from `offset` on, and from when to when they were last changed.
pub(crate) struct Page {
    pub offset: i64,
    pub most: i64,
    pub from: Option<String>,
    pub to: Option<String>,
    pub only: Only,
}

/// What a search is narrowed to besides its words: a kind as Drive does, a person, a place and the day taken as
/// Photos does. Nothing of it narrows nothing.
#[derive(Default)]
pub(crate) struct Only {
    /// The pictures, or everything else.
    pub images: Option<bool>,
    /// The first and the last day: a photo counts by the day it was taken, every other file by the day of its last
    /// change in `zone`.
    pub first: Option<String>,
    pub last: Option<String>,
    pub zone: Option<String>,
    pub people: Option<Vec<Uuid>>,
    /// Cells of the Places view (`photos.cell`).
    pub places: Option<Vec<String>>,
    /// The photos an album holds, as its page counts them.
    pub album: Option<Uuid>,
    /// Whether what Photos knows of a file counts (captions, the day taken); never for Drive's own search.
    pub photos: bool,
    tool: bool,
    embedding: Option<crate::photo_vector::Reply>,
}

impl Page {
    /// A page of Drive's own search, at any time.
    pub(crate) fn at(offset: impl Into<i64>) -> Self {
        Self {
            offset: offset.into(),
            most: 50,
            from: None,
            to: None,
            only: Only::default(),
        }
    }
}

pub(crate) async fn search_files(
    request: &mut RequestTransaction,
    query: &str,
    page: Page,
    owners: Option<Vec<String>>,
    folder: Option<Uuid>,
) -> Result<Value, ApiError> {
    let hidden = request.session.device.phone_like()
        && !request.session.capabilities.iter().any(|v| v == "photos");
    let only = page.only;
    // What Photos shows her, hers and shared: the rows asked about here are current and not thrown away.
    let library = crate::photo_catalog::SEEN;
    let albums = !request.session.device.phone_like();
    let terms = if only.photos && !query.trim().is_empty() {
        Some(
            crate::photo_search::Terms::load(
                request.connection(),
                query,
                owners.as_deref(),
                albums,
                true,
            )
            .await?,
        )
    } else {
        None
    };
    let mimes = crate::photo_catalog::mimes();
    let select = |sql: &mut QueryBuilder<Postgres>| {
        sql.push(" WHERE f.current AND NOT f.trashed AND f.purpose='user'");
        if let Some(ids) = &owners {
            sql.push(" AND f.data_owner=ANY(ARRAY(SELECT unnest(")
                .push_bind(ids)
                .push("::text[])::lumen_data_owner))");
        }
        if hidden {
            // Her own library alone: a shared folder she browses without Photos, so she may find in it too.
            sql.push(" AND (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE");
        }
        if let Some(folder) = folder {
            sql.push(" AND f.folder_id=").push_bind(folder);
        }
        if let Some(from) = &page.from {
            sql.push(" AND f.updated>=")
                .push_bind(from)
                .push("::timestamptz");
        }
        if let Some(to) = &page.to {
            sql.push(" AND f.updated<")
                .push_bind(to)
                .push("::timestamptz");
        }
        if let Some(images) = only.images {
            sql.push(" AND (f.mime LIKE 'image/%')=").push_bind(images);
        }
        if only.photos {
            if only.tool && only.images == Some(true) {
                sql.push(" AND ((f.folder_id=ANY(ARRAY(SELECT folder_id FROM lumen_photo_shares() WHERE NOT visible))) IS NOT TRUE OR ")
                    .push(library)
                    .push(")");
            }
            sql.push(" AND ((")
                .push(library)
                .push(") IS NOT TRUE OR ")
                .push(TILE)
                .push(")");
        }
        if only.first.is_some() || only.last.is_some() {
            sql.push(" AND CASE WHEN ")
                .push_bind(only.photos)
                .push(" AND f.mime=ANY(")
                .push_bind(&mimes)
                .push(") AND ")
                .push(library)
                .push(" THEN ")
                .push(CAPTURE_DAY)
                .push(" ELSE (f.updated AT TIME ZONE coalesce(")
                .push_bind(&only.zone)
                .push(",'UTC'))::date END BETWEEN coalesce(")
                .push_bind(&only.first)
                .push("::date,'-infinity') AND coalesce(")
                .push_bind(&only.last)
                .push("::date,'infinity')");
        }
        if let Some(people) = &only.people {
            sql.push(" AND ")
                .push(library)
                .push(" AND ")
                .push(FACE)
                .push_bind(people)
                .push("))");
        }
        if let Some(places) = &only.places {
            sql.push(" AND ")
                .push(library)
                .push(" AND f.id IN (SELECT p.file_id FROM photos p WHERE p.cell=ANY(")
                .push_bind(places)
                .push("))");
        }
        if let Some(album) = only.album {
            sql.push(" AND ").push(library).push(" AND f.mime=ANY(").push_bind(&mimes)
                .push(") AND (f.family,f.data_owner) IN (SELECT family,data_owner FROM photo_album_items WHERE album_id=").push_bind(album).push(")");
        }
    };
    let mut sql = QueryBuilder::new("SELECT f.id FROM files f");
    select(&mut sql);
    if !query.is_empty() {
        sql.push(" AND (f.name ILIKE ").push_bind(crate::photo_search::pattern(query))
            .push(" OR f.id IN(SELECT s.file_id FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files d ON d.id=s.file_id WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(d.revision) AND s.search @@ websearch_to_tsquery('simple',")
            .push_bind(query).push("))");
        if let Some(terms) = &terms {
            sql.push(" OR ")
                .push(library)
                .push(" AND f.mime=ANY(")
                .push_bind(&mimes)
                .push(") AND ");
            terms.literal(&mut sql);
        }
        sql.push(")");
    }
    sql.push(" ORDER BY CASE WHEN ")
        .push_bind(only.photos)
        .push(" AND f.mime=ANY(")
        .push_bind(&mimes)
        .push(") AND ")
        .push(library)
        .push(" THEN f.taken ELSE f.updated AT TIME ZONE coalesce(")
        .push_bind(&only.zone)
        .push(",'UTC') END DESC NULLS LAST,f.id DESC");
    if !only.tool {
        sql.push(" LIMIT ")
            .push_bind(page.most)
            .push(" OFFSET ")
            .push_bind(page.offset);
    }
    let literal: Vec<Uuid> = sql
        .build_query_scalar()
        .persistent(false)
        .fetch_all(request.connection())
        .await?;
    let total = literal.len();
    let offset = if only.tool { page.offset as usize } else { 0 };
    let mut selected: Vec<_> = literal
        .iter()
        .skip(offset)
        .take(page.most as usize)
        .map(|id| (*id, "words"))
        .collect();
    let mut sense = None;
    if let (Some(terms), Some(reply)) = (terms, only.embedding) {
        let mut sql = QueryBuilder::new("");
        // The tool already has every literal ID (including document hits)
        // and excludes that set below, before applying the page offset.
        terms.candidates(&mut sql, false);
        select(&mut sql);
        sql.push(" AND ")
            .push(library)
            .push(" AND f.mime=ANY(")
            .push_bind(&mimes)
            .push(") ORDER BY moment DESC NULLS LAST, f.id DESC");
        let ranked = crate::photo_search::rank(request.connection(), &mut sql, reply).await?;
        let words: std::collections::HashSet<_> = literal.into_iter().collect();
        selected.extend(
            ranked
                .hits
                .into_iter()
                .filter(|(id, _)| !words.contains(id))
                .skip(offset.saturating_sub(total))
                .take(page.most as usize - selected.len()),
        );
        sense = Some(ranked.sense);
    }
    let ids: Vec<_> = selected.iter().map(|r| r.0).collect();
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(page) FROM (SELECT id,name,mime,size,version,revision,folder_id,updated FROM files
         WHERE id=ANY($1) AND current AND NOT trashed AND purpose='user' ORDER BY array_position($1,id)) page")
        .bind(&ids).fetch_all(request.connection()).await?;
    let mut items: Vec<Value> = rows.into_iter().map(public_row).collect();
    if only.tool {
        for row in &mut items {
            let group = selected
                .iter()
                .find(|(id, _)| row["id"] == id.to_string())
                .ok_or_else(invalid)?
                .1;
            row["match"] = json!(group);
        }
        if let Some(first) = items.first_mut() {
            first["total"] = json!(total);
            if let Some(sense) = sense {
                first["sense"] = sense;
            }
        } else if let Some(sense) = sense {
            // Keep coverage without inventing a file (the rows also serve as sources).
            return Ok(json!({"items":[],"total":total,"sense":sense}));
        }
    }
    let passages = if query.is_empty() || ids.is_empty() {
        vec![]
    } else {
        matches(request.connection(), &ids, query).await?
    };
    for row in &mut items {
        let id = row["id"]
            .as_str()
            .ok_or_else(|| ApiError::from(crate::access::Error::Database))?
            .to_owned();
        row["open_url"] = json!(format!("/?app=reader&file={id}"));
        row["download_url"] = json!(format!("/api/files/{id}/content"));
        row["matches"] = passages
            .iter()
            .find(|p| p["id"] == id)
            .map(|p| p["matches"].clone())
            .unwrap_or_else(|| json!([]));
    }
    Ok(json!(items))
}

const NO_SUCH_PLACE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Kein Foto trägt diesen Ortsnamen. Orte heißen wie in den Treffern, etwa „Nice, FR“: Suche ohne Ort und nimm den Namen von dort.",
);

/// The arguments of `lumen_files_search`.
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Find {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
    folder: Option<Uuid>,
    kind: Option<String>,
    from: Option<String>,
    to: Option<String>,
    person: Option<String>,
    place: Option<Vec<String>>,
    /// The photos of this album of hers.
    album: Option<Uuid>,
}

/// Whether `asked` is the name or whole words of it: "anna" finds "Anna Berg", not "Johanna".
pub(crate) fn named(name: &str, asked: &str) -> bool {
    let words = |text: &str| {
        let mut spaced = String::from(" ");
        for word in text
            .to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|word| !word.is_empty())
        {
            spaced.push_str(word);
            spaced.push(' ');
        }
        spaced
    };
    let asked = words(asked);
    asked.len() > 1 && words(name).contains(&asked)
}

fn sees_photos(call: &ToolCall) -> bool {
    let session = &call.request.session;
    matches!(session.device, Device::Browser | Device::Worker)
        || session.capabilities.iter().any(|c| c == "photos")
}

/// The same condition gates both the embedding and model-free readers.
pub(crate) fn photo_query(arguments: &Value) -> Option<String> {
    let args: Find = serde_json::from_value(arguments.clone()).ok()?;
    let filter = args.person.is_some() || args.place.is_some() || args.album.is_some();
    (args.kind.as_deref() != Some("docs")
        && (filter || args.kind.as_deref() == Some("images"))
        && !args.query.trim().is_empty()
        && args.query.chars().count() <= 200)
        .then_some(args.query)
}

pub(crate) fn search_text(call: &ToolCall) -> Option<String> {
    if !sees_photos(call)
        || (call.request.session.device.phone_like() && !call.arguments["album"].is_null())
    {
        return None;
    }
    photo_query(&call.arguments)
}

/// Lumen's search: Drive's own, narrowed as Drive and Photos narrow, in what everybody who reads the answer may
/// see. The model judges the rest ("at the sea") from what the rows of photos say.
pub(crate) async fn find(
    call: &mut ToolCall,
    embedding: Option<crate::photo_vector::Reply>,
) -> Result<Value, ApiError> {
    let args: Find = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let day = |day: &Option<String>| {
        day.as_deref()
            .is_none_or(|day| day.parse::<jiff::civil::Date>().is_ok())
    };
    if args.query.chars().count() > 200
        || args.offset < 0
        || !args
            .kind
            .as_deref()
            .is_none_or(|kind| matches!(kind, "images" | "docs"))
        || !day(&args.from)
        || !day(&args.to)
    {
        return Err(invalid());
    }
    let owners = call.file_owners().await?;
    if let Some(folder) = args.folder {
        call.folder(folder).await?;
    }
    // A paired computer or a phone learns what Photos knows only where it may use Photos.
    let session = &call.request.session;
    let photos = sees_photos(call);
    // What an album holds the app shows no phone.
    let phone = session.device.phone_like();
    if !photos && (args.person.is_some() || args.place.is_some() || args.album.is_some())
        || phone && args.album.is_some()
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Photos ist für dieses Gerät nicht freigegeben.",
        ));
    }
    if let Some(album) = args.album {
        crate::photo_albums::visible(call, album).await?;
    }
    let people = match &args.person {
        None => None,
        Some(asked) => {
            let known: Vec<(Uuid, String)> = sqlx::query_as("SELECT id,name FROM photo_people WHERE $1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($1::text[])::lumen_data_owner))")
                .bind(&owners)
                .fetch_all(call.request.connection())
                .await?;
            let ids: Vec<Uuid> = known
                .into_iter()
                .filter(|(_, name)| named(name, asked))
                .map(|(id, _)| id)
                .collect();
            if ids.is_empty() {
                return Err(ApiError(
                    StatusCode::NOT_FOUND,
                    "In Photos ist niemand mit diesem Namen benannt.",
                ));
            }
            Some(ids)
        }
    };
    // A photo carries the nearest town of its cell, in a city often a district: beside the cells named as asked, the
    // other names around the named towns are said, and the model picks those that belong.
    let (mut places, mut around, mut known) = (None, BTreeSet::new(), None);
    if let Some(asked) = &args.place {
        let towns = crate::photo_places::towns(
            call.request.connection(),
            owners.as_deref(),
            crate::photo_places::Lookup::Named(asked),
        )
        .await?;
        let mut cells = Vec::new();
        for town in &towns {
            if asked.iter().any(|asked| named(&town.name, asked)) {
                cells.push(town.cell.clone());
            } else if town.around {
                around.insert(town.name.clone());
            }
        }
        if cells.is_empty() && around.is_empty() {
            return Err(NO_SUCH_PLACE);
        }
        places = Some(cells);
        known = Some(towns);
    }
    // The days of her files are those of her own time zone, as her notices name them.
    let zone = match args.from.is_some() || args.to.is_some() {
        true => crate::notification_delivery::settings(&mut call.request)
            .await
            .ok()
            .map(|delivery| delivery.zone().to_owned()),
        false => None,
    };
    let mut page = Page::at(args.offset);
    page.only = Only {
        images: args.kind.map(|kind| kind == "images"),
        first: args.from,
        last: args.to,
        zone,
        people,
        places,
        photos,
        tool: true,
        embedding: embedding.filter(|_| photos),
        album: args.album,
    };
    let mut found = search_files(
        &mut call.request,
        &args.query,
        page,
        owners.clone(),
        args.folder,
    )
    .await?;
    pictures(call.request.connection(), &mut found).await?;
    if photos {
        facts(
            call.request.connection(),
            &mut found,
            owners.as_deref(),
            known,
        )
        .await?;
    }
    if !around.is_empty() {
        let around: Vec<String> = around.into_iter().collect();
        // The rows stay the files found (their sources are read from them), so the names go with the first one.
        match &mut found {
            Value::Object(_) => found["places_nearby"] = json!(around),
            Value::Array(rows) if !rows.is_empty() => rows[0]["places_nearby"] = json!(around),
            _ if args.offset == 0 => {
                return Err(carried(
                    StatusCode::NOT_FOUND,
                    &format!(
                        "Unter diesem Ortsnamen ist hier nichts gefunden. Orte in der Nähe heißen: {}. Nimm die dazugehörigen in „place“ dazu und suche noch einmal.",
                        around.join("; ")
                    ),
                    NO_SUCH_PLACE.1,
                ));
            }
            _ => {}
        }
    }
    Ok(found)
}

/// Adds to every found photo of the library what Photos knows of it: the day taken, the town, who is on it and its
/// caption.
async fn facts(
    connection: &mut PgConnection,
    found: &mut Value,
    owners: Option<&[String]>,
    known: Option<Vec<crate::photo_places::Town>>,
) -> Result<(), ApiError> {
    let Some(rows) = found.as_array_mut() else {
        return Ok(());
    };
    let id = |row: &Value| row["id"].as_str()?.parse::<Uuid>().ok();
    let ids: Vec<Uuid> = rows.iter().filter_map(id).collect();
    let sql = format!(
        "SELECT f.id,({CAPTURE_DAY})::text AS taken,p.cell,s.shared_by,
        CASE WHEN s.shared_by IS NOT NULL THEN jsonb_build_array(p.metadata->'latitude',p.metadata->'longitude') END AS coordinates,
        ARRAY(SELECT DISTINCT n.name FROM photo_faces x JOIN photo_people n ON n.id=x.person_id AND n.data_owner=x.data_owner WHERE x.file_id=f.id AND x.data_owner=f.data_owner AND NOT x.hidden AND n.name<>'' ORDER BY 1) AS people,
        (SELECT nullif(left(l.caption,300),'') FROM photo_labels l WHERE l.family=f.family) AS caption
        FROM lumen_visible_photos f LEFT JOIN lumen_photo_data p ON p.file_id=f.id AND p.file_id=ANY($2)
        LEFT JOIN (SELECT DISTINCT ON (folder_id) folder_id,shared_by FROM lumen_photo_shares() WHERE visible) s ON s.folder_id=f.folder_id
        WHERE NOT f.trashed AND f.mime=ANY($1) AND {TILE} AND f.id=ANY($2)"
    );
    let photos = sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(ids)
        .fetch_all(&mut *connection)
        .await?;
    let cell = |row: &sqlx::postgres::PgRow| row.try_get::<Option<String>, _>("cell");
    // The towns of the found photos' cells alone, where a search by place has not resolved every cell already.
    let towns = match known {
        Some(towns) => towns,
        None => {
            let cells = photos
                .iter()
                .filter_map(|row| cell(row).ok().flatten())
                .collect::<Vec<_>>();
            match cells.is_empty() {
                true => vec![],
                false => {
                    crate::photo_places::towns(
                        connection,
                        owners,
                        crate::photo_places::Lookup::Cells(&cells),
                    )
                    .await?
                }
            }
        }
    };
    let towns: HashMap<String, String> = towns
        .into_iter()
        .map(|town| (town.cell, town.name))
        .collect();
    for photo in &photos {
        let file: Uuid = photo.try_get("id")?;
        let Some(row) = rows.iter_mut().find(|row| id(row) == Some(file)) else {
            continue;
        };
        row["taken"] = json!(photo.try_get::<Option<String>, _>("taken")?);
        if let Some(name) = photo.try_get::<Option<String>, _>("shared_by")? {
            row["shared_by"] = json!(name);
            if let Some(point) = photo.try_get::<Option<SqlJson<Value>>, _>("coordinates")?
                && point.0[0].is_number()
                && point.0[1].is_number()
            {
                row["coordinates"] = point.0;
            }
        }
        if let Some(town) = cell(photo)?.and_then(|cell| towns.get(&cell)) {
            row["place"] = json!(town);
        }
        let people: Vec<String> = photo.try_get("people")?;
        if !people.is_empty() {
            row["people"] = json!(people);
        }
        if let Some(caption) = photo.try_get::<Option<String>, _>("caption")? {
            row["caption"] = json!(caption);
        }
    }
    Ok(())
}

/// Adds `picture` to every row of an answer that names an image file (`id`, or `file_id` where the answer says
/// where a file went): the finished reference that shows it (`web/src/answer.tsx` loads these two addresses and
/// no other) with the name linked under it, which is all that a view without pictures shows. The preview of the
/// photo library where it made one (HEIC too), else the file itself where a browser shows it; no other gets one.
pub(crate) async fn pictures(
    connection: &mut PgConnection,
    answer: &mut Value,
) -> Result<(), ApiError> {
    let rows = match answer {
        Value::Array(rows) => rows.as_mut_slice(),
        row => std::slice::from_mut(row),
    };
    let id = |row: &Value| {
        let value = row["file_id"].as_str().or_else(|| row["id"].as_str())?;
        value.parse::<Uuid>().ok()
    };
    let ids: Vec<Uuid> = rows.iter().filter_map(id).collect();
    let images = sqlx::query(r#"SELECT f.id,f.name,p.file_id IS NOT NULL AS photo FROM files f
        LEFT JOIN lumen_photo_data p ON p.file_id=f.id AND p.file_id=ANY($1) AND p.preview_id IS NOT NULL
        WHERE f.id=ANY($1) AND f.current AND NOT f.trashed AND f.purpose='user' AND f.mime LIKE 'image/%'
        AND (p.file_id IS NOT NULL OR f.mime IN ('image/png','image/jpeg','image/webp','image/gif'))"#)
        .bind(ids)
        .fetch_all(connection)
        .await?;
    for image in images {
        let file: Uuid = image.try_get("id")?;
        let source = if image.try_get("photo")? {
            format!("/api/photos/{file}/preview")
        } else {
            format!("/api/files/{file}/content?preview=true")
        };
        // Whoever named the file does not write Markdown into the answer.
        let mut name = String::new();
        for c in image.try_get::<String, _>("name")?.chars() {
            if matches!(c, '\\' | '[' | ']' | '`' | '<' | '>') {
                name.push('\\');
            }
            name.push(c);
        }
        for row in rows.iter_mut().filter(|row| id(row) == Some(file)) {
            row["picture"] = json!(format!("![]({source})[{name}](/?app=reader&file={file})"));
        }
    }
    Ok(())
}

pub(crate) async fn matches(
    connection: &mut PgConnection,
    ids: &[Uuid],
    query: &str,
) -> Result<Vec<Value>, ApiError> {
    let rows = sqlx::query(
        r#"WITH hits AS (
        SELECT s.*,row_number() OVER(PARTITION BY s.file_id ORDER BY s.offset_start) AS position
        FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files f ON f.id=s.file_id
        WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) AND s.file_id=ANY($1) AND s.search @@ websearch_to_tsquery('simple',$2)
    ) SELECT s.file_id,s.offset_start,coalesce(b.location,'{}') AS location,
      ts_headline('simple',s.payload->>'text',websearch_to_tsquery('simple',$2),
                  'StartSel="", StopSel="", MaxWords=28, MinWords=10') AS snippet
    FROM hits s LEFT JOIN LATERAL (
        SELECT block->'location' AS location FROM jsonb_array_elements(s.payload->'blocks') block
        WHERE to_tsvector('simple',substring(s.payload->>'text'
            FROM greatest(1,(block->>'start')::int-s.offset_start+1)
            FOR greatest(0,(block->>'end')::int-(block->>'start')::int)))
            @@ websearch_to_tsquery('simple',$2) LIMIT 1
    ) b ON true WHERE s.position<=3 ORDER BY s.file_id,s.offset_start"#,
    )
    .bind(ids)
    .bind(query)
    .fetch_all(connection)
    .await?;
    let mut grouped = BTreeMap::<String, Vec<Value>>::new();
    for row in rows {
        let id: Uuid = row.try_get("file_id")?;
        let offset: i32 = row.try_get("offset_start")?;
        let SqlJson(location): SqlJson<Value> = row.try_get("location")?;
        let snippet: String = row.try_get("snippet")?;
        let mut url = format!("/?app=reader&file={id}&offset={offset}");
        if let Some(page) = location.get("page").and_then(Value::as_i64) {
            url.push_str(&format!("&page={page}"));
        }
        grouped
            .entry(id.to_string())
            .or_default()
            .push(json!({"snippet":snippet,"location":location,"offset":offset,"open_url":url}));
    }
    Ok(grouped
        .into_iter()
        .map(|(id, matches)| json!({"id":id,"matches":matches}))
        .collect())
}
