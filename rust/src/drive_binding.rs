//! Previously approved historical binding receipts; legacy IDs assert provenance, never destinations.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    drive_edit::{id, parent},
    drive_upload::{self, authority},
    file_read,
    file_upload::{self, Owner},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Bestand, Freigaben oder Übertragungen geändert. Neue Vorschau erforderlich.",
);
const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die ursprüngliche Gerätefreigabe ist nicht mehr verfügbar.",
);
const BUSY: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Eine Übertragung läuft noch. Erst ihren Abschluss klären.",
);
fn conflict(message: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, message)
}
fn uuid(v: &Value) -> Result<Uuid, ApiError> {
    v.as_str().and_then(|s| s.parse().ok()).ok_or_else(invalid)
}
fn string<'a>(v: &'a Value, key: &str) -> Result<&'a str, ApiError> {
    v[key].as_str().ok_or_else(invalid)
}
fn checksum(v: &Value) -> bool {
    v.as_str().is_some_and(|s| {
        s.len() == 64
            && s.bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    })
}
fn only(v: &Value, keys: &[&str]) -> Result<(), ApiError> {
    if v.as_object()
        .is_none_or(|m| m.keys().any(|k| !keys.contains(&k.as_str())))
    {
        Err(invalid())
    } else {
        Ok(())
    }
}
fn owner(row: &Value) -> Result<Owner, ApiError> {
    Ok(Owner(
        uuid(&row["data_owner"]["user_id"])?,
        id(&row["data_owner"], "project_id")?,
    ))
}
fn ids(value: &mut Value, key: &str, limit: usize) -> Result<Vec<Uuid>, ApiError> {
    let values = value[key]
        .as_array()
        .filter(|a| a.len() <= limit)
        .ok_or_else(invalid)?;
    let list = values.iter().map(uuid).collect::<Result<Vec<_>, _>>()?;
    if list.iter().collect::<BTreeSet<_>>().len() != list.len() {
        return Err(invalid());
    }
    value[key] = json!(list);
    Ok(list)
}
struct Plan {
    value: Value,
    legacy: Uuid,
    folder: Uuid,
    adopt: bool,
    files: Vec<Uuid>,
    folders: Vec<Uuid>,
}
impl Plan {
    fn parse(mut value: Value) -> Result<Self, ApiError> {
        only(
            &value,
            &[
                "binding_fingerprint",
                "legacy_target",
                "folder",
                "adopt",
                "new_name",
                "files",
                "folders",
                "uploads",
            ],
        )?;
        if !checksum(&value["binding_fingerprint"]) {
            return Err(invalid());
        }
        let legacy = uuid(&value["legacy_target"])?;
        let folder = uuid(&value["folder"])?;
        value["legacy_target"] = json!(legacy);
        value["folder"] = json!(folder);
        let adopt = match value.get("adopt") {
            None => false,
            Some(v) => v.as_bool().ok_or_else(invalid)?,
        };
        value["adopt"] = json!(adopt);
        if value.get("new_name").is_none() {
            value["new_name"] = Value::Null;
        }
        if !value["new_name"].is_null()
            && value["new_name"]
                .as_str()
                .is_none_or(|s| s.is_empty() || s.chars().count() > 200)
        {
            return Err(invalid());
        }
        let files = ids(&mut value, "files", 10000)?;
        let folders = ids(&mut value, "folders", 10000)?;
        let uploads = value["uploads"]
            .as_array_mut()
            .filter(|a| a.len() <= 128)
            .ok_or_else(invalid)?;
        let mut requests = BTreeSet::new();
        for item in uploads {
            only(item, &["request_id", "transfer_id", "body"])?;
            let request = uuid(&item["request_id"])?;
            if !requests.insert(request) {
                return Err(invalid());
            }
            item["request_id"] = json!(request);
            item["transfer_id"] = json!(id(item, "transfer_id")?);
            let body = &mut item["body"];
            only(
                body,
                &[
                    "name",
                    "size",
                    "sha256",
                    "mime",
                    "folder",
                    "replaces",
                    "revision",
                    "workspace",
                    "workspace_id",
                ],
            )?;
            let name = string(body, "name")?;
            if name.is_empty()
                || name.chars().count() > 200
                || body["size"].as_i64().is_none_or(|v| v < 0)
                || !checksum(&body["sha256"])
            {
                return Err(invalid());
            }
            if body.get("mime").is_none() {
                body["mime"] = json!("application/octet-stream");
            }
            let mime = string(body, "mime")?;
            let parts = mime.split('/').collect::<Vec<_>>();
            if mime.chars().count() > 200
                || parts.len() != 2
                || parts.iter().any(|p| {
                    p.is_empty() || !p.chars().all(|c| c.is_alphanumeric() || "_.+-".contains(c))
                })
            {
                return Err(invalid());
            }
            for key in ["folder", "replaces"] {
                body[key] = json!(id(body, key)?);
            }
            if body.get("revision").is_none() {
                body["revision"] = Value::Null;
            }
            if !body["revision"].is_null() && body["revision"].as_i64().is_none_or(|v| v < 1) {
                return Err(invalid());
            }
            // Keep original serialized legacy fields for proof equality; they cannot select an owner.
            let a = id(body, "workspace")?;
            let b = id(body, "workspace_id")?;
            if a.is_some() && b.is_some() && a != b {
                return Err(CHANGED);
            }
            if a.or(b).is_some_and(|v| v != legacy) {
                return Err(CHANGED);
            }
        }
        Ok(Self {
            value,
            legacy,
            folder,
            adopt,
            files,
            folders,
        })
    }
}
async fn body(database: &Database, request: Request) -> Result<(HeaderMap, Value), ApiError> {
    let headers = request.headers().clone();
    database
        .begin_device(&headers, "drive")
        .await?
        .commit()
        .await?;
    let raw = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 2 * 1024 * 1024),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    Ok((
        headers,
        serde_json::from_slice(&raw).map_err(|_| invalid())?,
    ))
}
fn applied(value: Value) -> Result<(Plan, String), ApiError> {
    only(&value, &["plan", "fingerprint"])?;
    if !checksum(&value["fingerprint"]) {
        return Err(invalid());
    }
    Ok((
        Plan::parse(value["plan"].clone())?,
        string(&value, "fingerprint")?.into(),
    ))
}
async fn lock(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,1))")
        .bind(format!("drive-migration:{id}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}
async fn receipt(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<Value>, ApiError> {
    let user = tx.session.id;
    let device = drive_upload::principal(&tx.session);
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(r) FROM drive_binding_receipts r WHERE id=$1 AND user_id=$2 AND device_id=$3").bind(id).bind(user).bind(device).fetch_optional(tx.connection()).await?.map(|r|r.0))
}
async fn store(
    tx: &mut RequestTransaction,
    id: Uuid,
    plan: Option<&Value>,
    fingerprint: Option<&str>,
    result: &Value,
) -> Result<(), ApiError> {
    let user = tx.session.id;
    let device = drive_upload::principal(&tx.session);
    sqlx::query("INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(id) DO NOTHING")
 .bind(id).bind(user).bind(device).bind(fingerprint).bind(plan.map(SqlJson)).bind(SqlJson(result)).execute(tx.connection()).await?;
    if receipt(tx, id).await?.is_none() {
        return Err(CHANGED);
    }
    Ok(())
}
pub(crate) async fn status(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = database.begin_device(&headers, "drive").await?;
    lock(&mut tx, identity).await?;
    let value = receipt(&mut tx, identity).await?.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Keine bestätigte Umstellung vorhanden.",
    ))?["result"]
        .clone();
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn cancel(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = database.begin_device(&headers, "drive").await?;
    lock(&mut tx, identity).await?;
    let value = if let Some(row) = receipt(&mut tx, identity).await? {
        row["result"].clone()
    } else {
        let result = json!({"cancelled":true});
        store(&mut tx, identity, None, None, &result).await?;
        result
    };
    tx.commit().await?;
    Ok(Json(value))
}
struct View {
    value: Value,
    owner: Owner,
    files: Vec<Value>,
    folders: Vec<Value>,
}
fn descendants(
    tree: &BTreeMap<Uuid, Value>,
    mut selected: BTreeSet<Uuid>,
) -> Result<BTreeSet<Uuid>, ApiError> {
    loop {
        let mut extra = BTreeSet::new();
        for (id, row) in tree {
            if row["trashed"] == false
                && crate::drive_edit::id(row, "parent_id")?.is_some_and(|p| selected.contains(&p))
            {
                extra.insert(*id);
            }
        }
        let count = selected.len();
        selected.extend(extra);
        if selected.len() == count {
            return Ok(selected);
        }
    }
}
fn fingerprint(owner: &str, body: &Value) -> Result<String, ApiError> {
    Ok(file_upload::fingerprint_fields(
        owner,
        string(body, "name")?,
        id(body, "folder")?,
        id(body, "replaces")?,
        body["revision"].as_i64(),
        string(body, "sha256")?,
    ))
}
async fn inspect(tx: &mut RequestTransaction, plan: &Plan) -> Result<View, ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(plan.legacy.to_string())
        .execute(tx.connection())
        .await?;
    let mut files=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE id=ANY($1) AND purpose='user' AND current AND NOT trashed").bind(&plan.files).fetch_all(tx.connection()).await?.into_iter().map(|r|r.0).collect::<Vec<_>>();
    let folders = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(f) FROM file_folders f WHERE id=ANY($1) AND NOT trashed",
    )
    .bind(&plan.folders)
    .fetch_all(tx.connection())
    .await?
    .into_iter()
    .map(|r| r.0)
    .collect::<Vec<_>>();
    if files.len() != plan.files.len() || folders.len() != plan.folders.len() {
        return Err(CHANGED);
    }
    let mut owners = Vec::new();
    for row in files.iter().chain(&folders) {
        owners.push(owner(row)?);
    }
    let mut destination = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(f) FROM file_folders f WHERE id=$1 AND NOT trashed",
    )
    .bind(plan.folder)
    .fetch_optional(tx.connection())
    .await?
    .map(|r| r.0);
    if let Some(row) = &destination {
        owners.push(owner(row)?);
        if !plan.value["new_name"].is_null() {
            return Err(CHANGED);
        }
    } else if plan.value["new_name"].is_null() {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Zielordner nicht verfügbar.",
        ));
    }
    let device = drive_upload::principal(&tx.session);
    let mut rows = Vec::new();
    for item in plan.value["uploads"].as_array().ok_or_else(invalid)? {
        let request = uuid(&item["request_id"])?;
        let key = id(item, "transfer_id")?.unwrap_or_else(|| {
            Uuid::new_v5(&device, format!("{}:{request}", plan.legacy).as_bytes())
        });
        let stage = sqlx::query_scalar::<_, SqlJson<Value>>(
            "SELECT to_jsonb(u) FROM lumen_drive_migration_upload($1,$2) u",
        )
        .bind(key)
        .bind(device)
        .fetch_optional(tx.connection())
        .await?
        .map(|r| r.0);
        let completed =
            sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE id=$1")
                .bind(key)
                .fetch_optional(tx.connection())
                .await?
                .map(|r| r.0);
        if !item["transfer_id"].is_null() && stage.is_none() {
            return Err(CHANGED);
        }
        for row in stage.iter().chain(&completed) {
            owners.push(owner(row)?);
        }
        rows.push((item, key, stage, completed));
    }
    let target=owners.first().cloned().ok_or(conflict("Die ursprüngliche Freigabe ist nicht mehr belegbar. Bitte einen bestehenden freigegebenen Zielordner ausdrücklich wählen."))?;
    if owners.iter().any(|o| *o != target) {
        return Err(conflict(
            "Das Ziel hat andere Freigaben als die ursprünglichen Dateien. Keine Umleitung erfolgt.",
        ));
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(target.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, DENIED.1))?;
    let tree=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM file_folders f WHERE data_owner=$1::text::lumen_data_owner LIMIT 10001").bind(target.sql()).fetch_all(tx.connection()).await?;
    if tree.len() > 10000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Zu viele Drive-Ordner.",
        ));
    }
    let tree = tree
        .into_iter()
        .map(|r| Ok((uuid(&r.0["id"])?, r.0)))
        .collect::<Result<BTreeMap<_, _>, ApiError>>()?;
    if let Some(name) = plan.value["new_name"].as_str() {
        let data = json!({"name":name});
        let name = crate::drive_edit::name(&data)?;
        if tree.len() >= 10000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Zu viele Drive-Ordner.",
            ));
        }
        if tree
            .values()
            .any(|v| v["parent_id"].is_null() && v["trashed"] == false && v["name"] == name)
        {
            return Err(conflict(
                "Dieser Ordnername existiert bereits. Vorhandenen leeren Ordner auswählen.",
            ));
        }
        destination = Some(
            json!({"id":plan.folder,"name":name,"parent_id":null,"trashed":false,"revision":1}),
        );
    } else if !plan.adopt {
        let has_files:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE folder_id=$1 AND current AND NOT trashed AND purpose='user')").bind(plan.folder).fetch_one(tx.connection()).await?;
        if has_files
            || tree
                .values()
                .any(|r| r["parent_id"] == plan.folder.to_string() && r["trashed"] == false)
        {
            return Err(conflict(
                "Der Zielordner ist nicht leer. Bestehende Inhalte werden nicht zusammengeführt.",
            ));
        }
    }
    if plan.adopt && !plan.value["new_name"].is_null() {
        return Err(invalid());
    }
    let destination = destination.ok_or(CHANGED)?;
    let selected = plan.folders.iter().copied().collect::<BTreeSet<_>>();
    let boundary = |v: &Value| v.is_null() || (plan.adopt && *v == plan.folder.to_string());
    let top_dirs = folders
        .iter()
        .filter(|r| boundary(&r["parent_id"]))
        .cloned()
        .collect::<Vec<_>>();
    let moving_dirs = top_dirs
        .iter()
        .filter(|r| r["parent_id"].is_null())
        .cloned()
        .collect::<Vec<_>>();
    for row in &folders {
        if !boundary(&row["parent_id"])
            && !id(row, "parent_id")?.is_some_and(|p| selected.contains(&p))
        {
            return Err(CHANGED);
        }
    }
    let child_ids = descendants(
        &tree,
        top_dirs
            .iter()
            .map(|r| uuid(&r["id"]))
            .collect::<Result<_, _>>()?,
    )?;
    if child_ids.contains(&plan.folder) {
        return Err(conflict(
            "Der Zielordner gehört selbst zum bisherigen Abgleich.",
        ));
    }
    let mut candidate = tree
        .iter()
        .map(|(k, r)| Ok((*k, (id(r, "parent_id")?, r["trashed"] == true))))
        .collect::<Result<crate::drive_edit::Tree, ApiError>>()?;
    candidate.insert(plan.folder, (id(&destination, "parent_id")?, false));
    for row in &top_dirs {
        candidate.insert(uuid(&row["id"])?, (Some(plan.folder), false));
    }
    for key in &child_ids {
        parent(&candidate, *key, candidate[key].0)?;
    }
    let mut uploads = Vec::new();
    for (item, key, stage, completed) in &rows {
        let body = &item["body"];
        let mut meta = body.clone();
        meta["request_id"] = item["request_id"].clone();
        if stage.as_ref().is_some_and(|v| v["metadata"] != meta) {
            return Err(conflict(
                "Der gespeicherte Upload-Body stimmt nicht mit dem Server überein.",
            ));
        }
        let state = if let Some(completed) = completed {
            if owner(completed)? != target
                || completed["purpose"] != "user"
                || completed["current"] != true
                || completed["trashed"] != false
                || ![
                    fingerprint(&target.key(), body)?,
                    fingerprint(&plan.legacy.to_string(), body)?,
                ]
                .contains(&string(completed, "upload_fingerprint")?.to_owned())
            {
                return Err(CHANGED);
            }
            if !files.iter().any(|v| v["id"] == completed["id"]) {
                files.push(completed.clone());
            }
            "completed"
        } else if stage.is_some() {
            "uploading"
        } else {
            "not_started"
        };
        let mut replacement_revision = Value::Null;
        if state == "not_started"
            && let Some(replaces) = id(body, "replaces")?
        {
            let previous = sqlx::query_scalar::<_, SqlJson<Value>>(
                "SELECT to_jsonb(f) FROM files f WHERE id=$1 AND current AND NOT trashed",
            )
            .bind(replaces)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(CHANGED)?
            .0;
            if owner(&previous)? != target {
                return Err(CHANGED);
            }
            if previous["revision"] != body["revision"] {
                let user = tx.session.id;
                let proof:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM drive_binding_receipts r,jsonb_array_elements(coalesce(r.result->'files','[]'::jsonb)) f WHERE r.user_id=$1 AND f->>'id'=$2 AND (f->>'revision')::bigint=$3 AND f->>'folder_id'=$4 AND f->>'sha256'=$5)")
      .bind(user).bind(replaces.to_string()).bind(previous["revision"].as_i64()).bind(plan.folder.to_string()).bind(previous["sha256"].as_str()).fetch_one(tx.connection()).await?;
                if !plan.adopt
                    || previous["revision"].as_i64()
                        != body["revision"].as_i64().and_then(|v| v.checked_add(1))
                    || !proof
                {
                    return Err(CHANGED);
                }
                replacement_revision = previous["revision"].clone();
            }
        }
        if id(body, "folder")?.is_some_and(|p| !child_ids.contains(&p)) {
            return Err(CHANGED);
        }
        uploads.push(json!({"request_id":item["request_id"],"id":key,"state":state,"offset":stage.as_ref().map(|v|v["received"].clone()).unwrap_or(json!(0)),"file":completed.clone().map(file_read::public),"replacement_revision":replacement_revision}));
    }
    for row in &files {
        if !boundary(&row["folder_id"])
            && !id(row, "folder_id")?.is_some_and(|p| child_ids.contains(&p))
        {
            return Err(CHANGED);
        }
    }
    let child_vec = child_ids.iter().copied().collect::<Vec<_>>();
    let nested=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE folder_id=ANY($1) AND purpose='user' AND current AND NOT trashed ORDER BY id LIMIT 10001").bind(&child_vec).fetch_all(tx.connection()).await?;
    let mut affected = BTreeMap::new();
    for row in files.iter().cloned().chain(nested.into_iter().map(|r| r.0)) {
        affected.insert(uuid(&row["id"])?, row);
    }
    if affected.len() > 10000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Zu viele Dateien für eine einzelne Umstellung.",
        ));
    }
    if plan.adopt {
        let current=sqlx::query_scalar::<_,Uuid>("SELECT id FROM files WHERE (folder_id=$1 OR folder_id=ANY($2)) AND purpose='user' AND current AND NOT trashed").bind(plan.folder).bind(&child_vec).fetch_all(tx.connection()).await?;
        if current.iter().any(|id| !affected.contains_key(id))
            || tree.iter().any(|(id, r)| {
                r["parent_id"] == plan.folder.to_string()
                    && r["trashed"] == false
                    && !selected.contains(id)
            })
        {
            return Err(CHANGED);
        }
    }
    let top_files = files
        .into_iter()
        .filter(|r| r["folder_id"].is_null())
        .collect::<Vec<_>>();
    if !top_files.is_empty() || !moving_dirs.is_empty() {
        let excluded = rows.iter().map(|r| r.1).collect::<Vec<_>>();
        let busy: bool =
            sqlx::query_scalar("SELECT lumen_drive_migration_busy($1::text::lumen_data_owner,$2)")
                .bind(target.sql())
                .bind(excluded)
                .fetch_one(tx.connection())
                .await?;
        if busy {
            return Err(BUSY);
        }
    }
    let names = top_dirs
        .iter()
        .chain(affected.values().filter(|r| boundary(&r["folder_id"])))
        .map(|r| string(r, "name").map(str::to_owned))
        .collect::<Result<Vec<_>, _>>()?;
    // Use the already shipped PostgreSQL 18 Unicode fold, including ß/ligatures, in one query.
    let duplicates:bool=sqlx::query_scalar("SELECT count(*)!=count(DISTINCT casefold(n COLLATE pg_unicode_fast)) FROM unnest($1::text[]) n").bind(names).fetch_one(tx.connection()).await?;
    if duplicates {
        return Err(conflict(
            "Mehrere Originale tragen denselben Namen. Vor der Umstellung einzeln prüfen.",
        ));
    }
    let moving_tree = descendants(
        &tree,
        moving_dirs
            .iter()
            .map(|r| uuid(&r["id"]))
            .collect::<Result<_, _>>()?,
    )?;
    let moving_files = affected
        .iter()
        .filter_map(|(id, r)| {
            if r["folder_id"].is_null()
                || crate::drive_edit::id(r, "folder_id")
                    .ok()
                    .flatten()
                    .is_some_and(|p| moving_tree.contains(&p))
            {
                Some(*id)
            } else {
                None
            }
        })
        .collect::<Vec<_>>();
    let mut result = json!({"folder":file_read::public(destination),"files":affected.into_values().map(file_read::public).collect::<Vec<_>>(),"folders":child_ids.iter().map(|id|file_read::public(tree[id].clone())).collect::<Vec<_>>(),"uploads":uploads,"adopt":plan.adopt,"moving":{"folders":moving_tree,"files":moving_files},"ready":uploads.iter().all(|r|r["state"]!="uploading")});
    let grants:SqlJson<Value>=sqlx::query_scalar("SELECT coalesce(jsonb_agg(to_jsonb(m) ORDER BY user_id),'[]'::jsonb) FROM lumen_data_members($1::text::lumen_data_owner) m").bind(target.sql()).fetch_one(tx.connection()).await?;
    result["fingerprint"] = json!(authority::digest(&json!([
        tx.session.id,
        device,
        plan.value,
        result,
        grants.0
    ])));
    Ok(View {
        value: result,
        owner: target,
        files: top_files,
        folders: moving_dirs,
    })
}

pub(crate) async fn preview(
    State(database): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value) = body(&database, request).await?;
    let plan = Plan::parse(value)?;
    let mut tx = database.begin_device(&headers, "drive").await?;
    let result = inspect(&mut tx, &plan).await?.value;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn resume(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value) = body(&database, request).await?;
    let (plan, fingerprint) = applied(value)?;
    let mut tx = database.begin_device(&headers, "drive").await?;
    let transfer = tx.transfer(identity).await?;
    let view = inspect(&mut tx, &plan).await?;
    if view.value["fingerprint"] != fingerprint
        || !view.value["uploads"]
            .as_array()
            .ok_or(CHANGED)?
            .iter()
            .any(|v| {
                v["id"] == identity.to_string()
                    && ["uploading", "completed"].iter().any(|s| v["state"] == *s)
            })
    {
        return Err(CHANGED);
    }
    let key = Uuid::new_v5(&identity, format!("resume:{fingerprint}").as_bytes());
    let proof = authority::resume_proof(&mut tx, &transfer).await?;
    let result = json!({"resume_upload":{"id":identity,"proof":proof},"upload":transfer.result()});
    store(&mut tx, key, Some(&plan.value), Some(&fingerprint), &result).await?;
    authority::check(&mut tx, &transfer, &headers).await?;
    tx.commit().await?;
    Ok(Json(json!({"upload":transfer.result()})))
}
pub(crate) async fn apply(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value) = body(&database, request).await?;
    let (plan, fingerprint) = applied(value)?;
    let mut tx = database.begin_device(&headers, "drive").await?;
    lock(&mut tx, identity).await?;
    if let Some(prior) = receipt(&mut tx, identity).await? {
        if prior["fingerprint"] != fingerprint || prior["request"] != plan.value {
            return Err(CHANGED);
        }
        tx.commit().await?;
        return Ok(Json(prior["result"].clone()));
    }
    let device = drive_upload::principal(&tx.session);
    let mut pending = plan.value["uploads"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .collect::<Vec<_>>();
    pending.sort_by_key(|v| v["request_id"].as_str());
    for item in pending {
        let request = uuid(&item["request_id"])?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,1))")
            .bind(format!("drive-request:{device}:{request}"))
            .execute(tx.connection())
            .await?;
        let key = id(item, "transfer_id")?.unwrap_or_else(|| {
            Uuid::new_v5(&device, format!("{}:{request}", plan.legacy).as_bytes())
        });
        for lock in [key.to_string(), format!("file-upload:{key}")] {
            let free: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))")
                    .bind(lock)
                    .fetch_one(tx.connection())
                    .await?;
            if !free {
                return Err(BUSY);
            }
        }
    }
    let mut view = inspect(&mut tx, &plan).await?;
    if view.value["ready"] != true || view.value["fingerprint"] != fingerprint {
        return Err(CHANGED);
    }
    if !plan.value["new_name"].is_null() {
        sqlx::query(
            "INSERT INTO file_folders(id,data_owner,name) VALUES($1,$2::text::lumen_data_owner,$3)",
        )
        .bind(plan.folder)
        .bind(view.owner.sql())
        .bind(view.value["folder"]["name"].as_str())
        .execute(tx.connection())
        .await
        .map_err(unique)?;
        crate::drive_edit::event(
            &mut tx,
            &view.owner,
            "folder.created",
            json!({"id":plan.folder}),
        )
        .await?;
    }
    let mut dirs = Vec::new();
    let mut files = Vec::new();
    for row in &view.folders {
        let key = uuid(&row["id"])?;
        let changed=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE file_folders SET parent_id=$1,revision=revision+1 WHERE id=$2 AND revision=$3 RETURNING to_jsonb(file_folders)").bind(plan.folder).bind(key).bind(row["revision"].as_i64()).fetch_optional(tx.connection()).await.map_err(unique)?.ok_or(CHANGED)?.0;
        dirs.push(file_read::public(changed));
        crate::drive_edit::event(&mut tx, &view.owner, "folder.changed", json!({"id":key})).await?;
    }
    for row in &view.files {
        let key = uuid(&row["id"])?;
        let versions=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE files SET folder_id=$1,revision=revision+1,updated=now() WHERE family=(SELECT family FROM files WHERE id=$2 AND revision=$3 AND current) AND data_owner=$4::text::lumen_data_owner RETURNING to_jsonb(files)").bind(plan.folder).bind(key).bind(row["revision"].as_i64()).bind(view.owner.sql()).fetch_all(tx.connection()).await.map_err(unique)?;
        let changed = versions
            .into_iter()
            .find(|r| r.0["id"] == key.to_string())
            .ok_or(CHANGED)?
            .0;
        files.push(file_read::public(changed));
        crate::drive_edit::event(
            &mut tx,
            &view.owner,
            "file.changed",
            json!({"id":key,"family":row["family"]}),
        )
        .await?;
    }
    for upload in view.value["uploads"].as_array_mut().ok_or(CHANGED)? {
        if upload["state"] != "not_started" {
            continue;
        }
        let item = plan.value["uploads"]
            .as_array()
            .ok_or(CHANGED)?
            .iter()
            .find(|v| v["request_id"] == upload["request_id"])
            .ok_or(CHANGED)?;
        let request = uuid(&item["request_id"])?;
        let mut next = item["body"].clone();
        next.as_object_mut()
            .ok_or(CHANGED)?
            .retain(|k, _| k != "workspace" && k != "workspace_id");
        upload["id"] = json!(Uuid::new_v5(
            &device,
            format!("{}:{request}", view.owner.key()).as_bytes()
        ));
        if next["folder"].is_null() {
            next["folder"] = json!(plan.folder);
        }
        if let Some(replaced) = files.iter().find(|r| r["id"] == next["replaces"]) {
            next["revision"] = replaced["revision"].clone();
        } else if !upload["replacement_revision"].is_null() {
            next["revision"] = upload["replacement_revision"].clone();
        }
        upload["approved_upload_fingerprint"] = json!(self::fingerprint(&view.owner.key(), &next)?);
        upload["next_body"] = next;
    }
    let result = json!({"applied":true,"folder":view.value["folder"],"files":files,"folders":dirs,"uploads":view.value["uploads"],"fingerprint":fingerprint});
    store(
        &mut tx,
        identity,
        Some(&plan.value),
        Some(&fingerprint),
        &result,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
fn unique(error: sqlx::Error) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| e.code().as_deref() == Some("23505"))
    {
        CHANGED
    } else {
        error.into()
    }
}
