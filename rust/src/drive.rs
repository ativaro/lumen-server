use std::collections::{BTreeMap, HashMap};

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
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};

pub(crate) async fn browse(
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
    let trash_owner = crate::file_upload::Owner(request.session.id, None);
    let personal_trash = scope == "trash" && matches!(request.session.device, Device::Browser);
    let protected = if personal_trash {
        crate::drive_edit::trash::protected_folders(&mut request, &trash_owner).await?
    } else {
        Vec::new()
    };
    let can_empty = personal_trash && sqlx::query_scalar::<_,bool>(
        "SELECT EXISTS(SELECT 1 FROM files WHERE data_owner=$1::text::lumen_data_owner AND trashed
           AND current AND purpose='user' AND (folder_id IS NULL OR NOT folder_id=ANY($2)))
         OR EXISTS(SELECT 1 FROM file_folders WHERE data_owner=$1::text::lumen_data_owner AND trashed AND NOT id=ANY($2))"
    ).bind(trash_owner.sql()).bind(&protected).fetch_one(request.connection()).await?;
    let hide_photos = request.session.device.phone_like()
        && !request.session.capabilities.iter().any(|c| c == "photos");
    let pattern = format!(
        "%{}%",
        query
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    // Prune unrelated owners via the existing index; RLS still decides every visible row.
    let mut sql = QueryBuilder::<Postgres>::new(
        r#"SELECT to_jsonb(page) FROM (
        SELECT f.id,f.family,f.name,f.mime,f.size,f.created,f.updated,
        f.version,f.revision,f.current,f.folder_id,f.trashed,
        ($10 AND f.trashed AND (f.data_owner).user_id=lumen_uid() AND (f.data_owner).project_id IS NULL
          AND (f.folder_id IS NULL OR NOT f.folder_id=ANY($11))) AS can_purge,
        (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false)
         OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write,
        (f.data_owner).user_id<>lumen_uid() AS shared_with_me,
        EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()) AS favorite
        FROM files f WHERE f.purpose='user' AND f.current AND f.trashed=$1
        AND (f.data_owner).user_id=ANY(ARRAY(
            SELECT (d.data_owner).user_id FROM (SELECT lumen_data_destinations() AS data_owner) d
            UNION SELECT owner_id FROM drive_shares WHERE recipient_id=lumen_uid()
        ))
        AND ($2::uuid IS NULL OR f.folder_id=$2)
        AND ($3!='all' OR (f.data_owner).user_id=lumen_uid())
        AND ($3!='shared' OR (f.data_owner).user_id<>lumen_uid())
        AND ($3!='favorites' OR EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()))
        AND ($4='all' OR (f.mime LIKE 'image/%')=($4='images'))
        AND (f.name ILIKE $5 OR ($6 AND f.id IN(SELECT s.file_id FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files d ON d.id=s.file_id WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(d.revision) AND s.search @@ websearch_to_tsquery('simple',$7))))
        AND (NOT $8 OR (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
        ORDER BY "#,
    );
    sql.push(order).push(" LIMIT 101 OFFSET $9) page");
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
        (coalesce(lumen_data_role(d.data_owner) IN ('manager','editor'),false)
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

pub(crate) fn public_row(SqlJson(mut row): SqlJson<Value>) -> Value {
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

pub(crate) async fn web_inventory(
    State(database): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let request = database
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    inventory(request, &uri, false).await.map(Json)
}

pub(crate) async fn bridge_inventory(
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
pub(crate) struct Missing {
    cursor: String,
    files: Vec<Uuid>,
    folders: Vec<Uuid>,
}

pub(crate) async fn confirm_purges(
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
             AND (data_owner).user_id=lumen_uid() AND (data_owner).project_id IS NULL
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

pub(crate) async fn changes(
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
    let items:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id')||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) FROM files f WHERE purpose='user' AND current AND family=ANY($1) AND (NOT $2 OR NOT lumen_photo_contains(data_owner,folder_id))")
        .bind(families).bind(hidden).fetch_all(tx.connection()).await?;
    let dirs:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id')||jsonb_build_object('can_write',coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR id IN(SELECT id FROM lumen_drive_shared_folders(true))) FROM file_folders f WHERE id=ANY($1) AND (NOT $2 OR NOT lumen_photo_contains(data_owner,id))")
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
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(r#"SELECT (to_jsonb(f)-'data_owner'-'owner_user_id'-'owner_project_id') || jsonb_build_object(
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
    let epoch: Option<i64> = sqlx::query_scalar(
        "SELECT max(id) FROM events WHERE subject=lumen_uid()::text AND kind='drive.purged'
         AND (data_owner).user_id=lumen_uid() AND (data_owner).project_id IS NULL",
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

pub(crate) async fn search(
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
    pub offset: i32,
    pub most: i64,
    pub from: Option<String>,
    pub to: Option<String>,
}

impl Page {
    /// A page of Drive's own search, at any time.
    pub(crate) fn at(offset: i32) -> Self {
        Self {
            offset,
            most: 50,
            from: None,
            to: None,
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
    let pattern = format!(
        "%{}%",
        query
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(r#"SELECT to_jsonb(page) FROM (SELECT id,name,mime,size,version,revision,folder_id,updated FROM files
        WHERE current AND NOT trashed AND purpose='user' AND (name ILIKE $1 OR id IN(SELECT s.file_id FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files d ON d.id=s.file_id WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(d.revision) AND s.search @@ websearch_to_tsquery('simple',$2)))
        AND ($4::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($4::text[])::lumen_data_owner)))
        AND (NOT $5 OR (folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE)
        AND ($6::uuid IS NULL OR folder_id=$6)
        AND ($8::timestamptz IS NULL OR updated>=$8::timestamptz) AND ($9::timestamptz IS NULL OR updated<$9::timestamptz)
        ORDER BY updated DESC,id LIMIT $7 OFFSET $3) page"#).bind(pattern).bind(query).bind(page.offset).bind(owners).bind(hidden).bind(folder).bind(page.most).bind(page.from).bind(page.to).fetch_all(request.connection()).await?;
    let mut items: Vec<Value> = rows.into_iter().map(public_row).collect();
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
