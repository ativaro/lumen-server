//! Document writes retain the existing rows, CAS and durable receipt preimages.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

fn policy(error: sqlx::Error) -> ApiError {
    if error.as_database_error().and_then(|e| e.code()).as_deref() == Some("23505") {
        ApiError(
            StatusCode::CONFLICT,
            "In dieser Sammlung gibt es bereits eine Notiz mit demselben Dateinamen.",
        )
    } else {
        crate::task_read::policy(error, "Dieser Bereich ist nicht freigegeben.")
    }
}
pub(crate) struct Write {
    payload: Value,
    operation: Option<Uuid>,
    override_present: bool,
}
impl Write {
    pub(crate) fn parse(value: Value, create: bool) -> Result<Self, ApiError> {
        let fields = value.as_object().ok_or_else(invalid)?;
        let allowed = [
            "operation_id",
            "memory_kind",
            "kind",
            "title",
            "body",
            "confirmed",
            "collection",
            "ai_allowed",
            "ai_override",
        ];
        if create && fields.keys().any(|k| !allowed.contains(&k.as_str())) {
            return Err(invalid());
        }
        let operation = value
            .get("operation_id")
            .filter(|v| !v.is_null())
            .map(|v| {
                v.as_str()
                    .and_then(|v| Uuid::parse_str(v).ok())
                    .ok_or_else(invalid)
            })
            .transpose()?;
        let text = |key, default: Option<&str>, limit: usize| -> Result<String, ApiError> {
            let text = match value.get(key) {
                Some(Value::String(s)) => s.as_str(),
                None => default.ok_or_else(invalid)?,
                _ => return Err(invalid()),
            };
            if text.chars().count() > limit || text.contains('\0') {
                return Err(invalid());
            }
            Ok(text.to_owned())
        };
        let title = text("title", None, 200)?;
        if title.is_empty() {
            return Err(invalid());
        }
        let body = text("body", create.then_some(""), 200000)?;
        let kind = if create {
            text("kind", Some("note"), 7)?
        } else {
            "note".into()
        };
        crate::documents::area(&kind)?;
        let memory_kind = if create {
            json!(text("memory_kind", Some("fact"), 10)?)
        } else {
            value.get("memory_kind").cloned().unwrap_or(Value::Null)
        };
        if !memory_kind.is_null()
            && !matches!(
                memory_kind.as_str(),
                Some("fact" | "preference" | "decision" | "solution")
            )
        {
            return Err(invalid());
        }
        let collection = match value.get("collection") {
            None | Some(Value::Null) => Value::Null,
            Some(Value::String(s)) => {
                if !s.is_empty()
                    && (s.trim_matches(crate::note_unicode::whitespace) != s
                        || s.split('/')
                            .any(|p| p.trim_matches(crate::note_unicode::whitespace) != p)
                        || !crate::notes::valid_path(&format!("{s}/note.md")))
                {
                    return Err(invalid());
                }
                json!(s)
            }
            _ => return Err(invalid()),
        };
        let optional_bool = |key| -> Result<Value, ApiError> {
            if value.get(key).is_none_or(Value::is_null) {
                Ok(Value::Null)
            } else {
                Ok(json!(crate::drive_edit::boolean(&value, key, None)?))
            }
        };
        let mut payload = json!({"title":title,"body":body,"confirmed":crate::drive_edit::boolean(&value,"confirmed",Some(false))?,"collection":collection,"ai_allowed":optional_bool("ai_allowed")?,"ai_override":optional_bool("ai_override")?,"memory_kind":memory_kind});
        if create {
            payload["kind"] = json!(kind);
        } else {
            let revision = match &value["revision"] {
                Value::Bool(v) => Some(i64::from(*v)),
                Value::Number(v) => v.as_i64().or_else(|| {
                    v.as_f64()
                        .filter(|v| v.fract() == 0.0 && *v >= 1.0 && *v < (i64::MAX as f64))
                        .map(|v| v as i64)
                }),
                Value::String(v) => v
                    .trim_matches(crate::note_unicode::whitespace)
                    .parse::<i64>()
                    .ok(),
                _ => None,
            }
            .filter(|v| *v >= 1)
            .ok_or_else(invalid)?;
            payload["revision"] = json!(revision);
        }
        Ok(Self {
            payload,
            operation,
            override_present: fields.contains_key("ai_override"),
        })
    }
    fn fingerprint(&self, id: Option<Uuid>, legacy: Option<Uuid>) -> String {
        let mut payload = self.payload.clone();
        if let Some(legacy) = legacy {
            payload
                .as_object_mut()
                .expect("normalized payload")
                .remove("data_owner");
            payload["workspace_id"] = json!(legacy);
        }
        crate::file_upload::python_digest(&crate::file_upload::python_json(&json!([
            id.map(|v| v.to_string()).unwrap_or("None".into()),
            payload
        ])))
    }
}
async fn receipt(
    tx: &mut RequestTransaction,
    body: &Write,
    id: Option<Uuid>,
    owner: &Owner,
) -> Result<Option<Value>, ApiError> {
    let Some(operation) = body.operation else {
        return Ok(None);
    };
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("note-receipts:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let record=sqlx::query("SELECT fingerprint,document_id,legacy_create_owner,(legacy_create_data_owner).user_id AS owner,(legacy_create_data_owner).project_id AS project FROM note_receipts WHERE operation_id=$1").bind(operation).fetch_optional(tx.connection()).await?;
    if let Some(record) = record {
        let fingerprint: String = record.try_get("fingerprint")?;
        let legacy: Option<Uuid> = record.try_get("legacy_create_owner")?;
        let original: Option<Uuid> = record.try_get("owner")?;
        let project: Option<Uuid> = record.try_get("project")?;
        let legacy = if id.is_none() && original == Some(owner.0) && project == owner.1 {
            legacy
        } else {
            None
        };
        if fingerprint != body.fingerprint(id, None)
            && !legacy.is_some_and(|v| fingerprint == body.fingerprint(id, Some(v)))
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Übertragungskennung wurde bereits anders verwendet.",
            ));
        }
        let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND ($2::text IS NULL OR data_owner=$2::text::lumen_data_owner)")
            .bind(record.try_get::<Uuid,_>("document_id")?).bind(legacy.map(|_|owner.sql())).fetch_optional(tx.connection()).await?;
        return row.map(|v| v.0).map(Some).ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Die Freigabe dieses Eintrags wurde entzogen.",
        ));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM note_receipts")
        .fetch_one(tx.connection())
        .await?;
    if count >= 50000 {
        return Err(ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Zu viele gespeicherte Übertragungsquittungen. Serververwaltung kontaktieren.",
        ));
    }
    Ok(None)
}
async fn finish(
    tx: &mut RequestTransaction,
    body: &Write,
    id: Option<Uuid>,
    row: &Value,
) -> Result<(), ApiError> {
    if let Some(operation) = body.operation {
        let actor = tx.session.id;
        sqlx::query("INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id) VALUES($1,$2,$3,$4)")
            .bind(actor).bind(operation).bind(body.fingerprint(id,None)).bind(Uuid::parse_str(row["id"].as_str().ok_or_else(invalid)?).map_err(|_|invalid())?).execute(tx.connection()).await?;
    }
    Ok(())
}
async fn lock(tx: &mut RequestTransaction, owner: &Owner) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-sync:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(policy)?;
    Ok(())
}
async fn row(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<(Owner, Value), ApiError> {
    let record=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) AS document FROM documents d WHERE id=$1 AND NOT deleted").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    let value: SqlJson<Value> = record.try_get("document")?;
    if write && value.0["can_write"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    Ok((Owner::row(&record)?, value.0))
}
async fn path(
    tx: &mut RequestTransaction,
    owner: &Owner,
    id: Uuid,
    collection: Option<&str>,
    previous: Option<&str>,
) -> Result<Option<String>, ApiError> {
    let Some(collection) = collection else {
        return Ok(previous.map(str::to_owned));
    };
    let filename = previous
        .and_then(|v| v.rsplit('/').next())
        .map(str::to_owned)
        .unwrap_or(format!("{id}.md"));
    let path = if collection.is_empty() {
        filename
    } else {
        format!("{collection}/{filename}")
    };
    if !crate::notes::valid_path(&path) {
        return Err(invalid());
    }
    let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND note_path=$2 AND id!=$3)").bind(owner.sql()).bind(&path).bind(id).fetch_one(tx.connection()).await?;
    if exists {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "In dieser Sammlung gibt es bereits eine Notiz mit demselben Dateinamen.",
        ));
    }
    Ok(Some(path))
}
fn memory_size(kind: &str, payload: &Value) -> Result<(), ApiError> {
    if kind == "memory" && payload["body"].as_str().unwrap_or("").chars().count() > 16000 {
        Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Erinnerungen sind auf 16.000 Zeichen begrenzt.",
        ))
    } else {
        Ok(())
    }
}
async fn response(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    area: &str,
    row: Value,
    slot: tokio::sync::SemaphorePermit<'static>,
) -> Result<Json<Value>, ApiError> {
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = crate::file_read::public(row);
        if row["kind"] == "note" {
            row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
        }
        row
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Eintrag konnte nicht verarbeitet werden.",
        )
    })?;
    let mut tx = db.begin(headers, method, Scope::Area(area)).await?;
    let visible: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1)")
        .bind(
            result["id"]
                .as_str()
                .and_then(|v| Uuid::parse_str(v).ok())
                .ok_or_else(invalid)?,
        )
        .fetch_one(tx.connection())
        .await?;
    if !visible {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Freigabe dieses Eintrags wurde entzogen.",
        ));
    }
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::document_input(&db, request).await?;
    let body = Write::parse(value, true)?;
    let kind = body.payload["kind"]
        .as_str()
        .ok_or_else(invalid)?
        .to_owned();
    let area = crate::documents::area(&kind)?;
    let mut tx = db.begin(&headers, &Method::POST, Scope::Area(area)).await?;
    if matches!(&tx.session.device,Device::Desktop{app,..} if app!="notes" || kind!="note") {
        return Err(crate::access::Error::Scope.into());
    }
    let (row, _) = create_in(&mut tx, body).await?;
    tx.commit().await?;
    response(&db, &headers, &Method::POST, area, row, slot).await
}

pub(crate) async fn create_in(
    tx: &mut RequestTransaction,
    mut body: Write,
) -> Result<(Value, bool), ApiError> {
    let kind = body.payload["kind"]
        .as_str()
        .ok_or_else(invalid)?
        .to_owned();
    let owner = Owner(tx.session.id, None);
    body.payload["data_owner"] = json!([owner.0, owner.1]);
    memory_size(&kind, &body.payload)?;
    if let Some(row) = receipt(tx, &body, None, &owner).await? {
        return Ok((row, false));
    }
    lock(tx, &owner).await?;
    let id = Uuid::new_v4();
    let path = if kind == "note" {
        path(
            tx,
            &owner,
            id,
            Some(body.payload["collection"].as_str().unwrap_or("")),
            None,
        )
        .await?
    } else {
        None
    };
    let actor = tx.session.id;
    let override_value = if body.override_present {
        body.payload["ai_override"].as_bool()
    } else {
        body.payload["ai_allowed"].as_bool()
    };
    let meta = if kind == "memory" {
        json!({"kind":body.payload["memory_kind"]})
    } else {
        json!({})
    };
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed,note_path,ai_override,memory_meta) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$8,$9,$10) RETURNING to_jsonb(documents)||jsonb_build_object('can_write',true)")
       .bind(id).bind(owner.sql()).bind(actor).bind(&kind).bind(body.payload["title"].as_str()).bind(body.payload["body"].as_str()).bind(body.payload["confirmed"].as_bool()).bind(path).bind(override_value).bind(SqlJson(meta)).fetch_one(tx.connection()).await.map_err(policy)?;
    crate::notes::document_event(tx, &owner, "document.changed", &row.0).await?;
    finish(tx, &body, None, &row.0).await?;
    Ok((row.0, true))
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::document_input(&db, request).await?;
    let body = Write::parse(value.clone(), false)?;
    let (id, area) = crate::documents::context(&db, &headers, &Method::PATCH, &identity).await?;
    let mut tx = db
        .begin(&headers, &Method::PATCH, Scope::Area(area))
        .await?;
    let (owner, old) = row(&mut tx, id, true).await?;
    memory_size(old["kind"].as_str().unwrap_or(""), &body.payload)?;
    if let Some(row) = receipt(&mut tx, &body, Some(id), &owner).await? {
        tx.commit().await?;
        return response(&db, &headers, &Method::PATCH, area, row, slot).await;
    }
    lock(&mut tx, &owner).await?;
    let (current_owner, old) = row(&mut tx, id, true).await?;
    if current_owner != owner {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Inzwischen geändert. Bitte den aktuellen Stand laden.",
        ));
    }
    let path = if old["kind"] == "note" {
        path(
            &mut tx,
            &owner,
            id,
            body.payload["collection"].as_str(),
            old["note_path"].as_str(),
        )
        .await?
    } else {
        old["note_path"].as_str().map(str::to_owned)
    };
    let mut override_value = if body.override_present {
        body.payload["ai_override"].as_bool()
    } else {
        body.payload["ai_allowed"].as_bool()
    };
    if body.payload["ai_allowed"].as_bool().is_some()
        && body.payload["ai_allowed"] != old["ai_allowed"]
    {
        override_value = body.payload["ai_allowed"].as_bool();
    }
    let mut meta = json!({});
    if !body.payload["memory_kind"].is_null() {
        meta["kind"] = body.payload["memory_kind"].clone();
    }
    if body.payload["title"] != old["title"]
        || body.payload["body"] != old["body"]
        || (!body.payload["memory_kind"].is_null()
            && body.payload["memory_kind"]
                != old["memory_meta"]
                    .get("kind")
                    .cloned()
                    .unwrap_or(json!("fact")))
    {
        meta["automatic"] = json!(false);
        meta["verification"] = json!("");
    }
    let changed_override = value.get("ai_allowed").is_some() || value.get("ai_override").is_some();
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET title=$1,body=$2,confirmed=$3,note_path=$4,ai_override=CASE WHEN $5 THEN $6 ELSE ai_override END,memory_meta=CASE WHEN kind='memory' THEN memory_meta||$7 ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=$8 AND revision=$9 AND NOT deleted AND data_owner=$10::text::lumen_data_owner RETURNING to_jsonb(documents)||jsonb_build_object('can_write',true)")
        .bind(body.payload["title"].as_str()).bind(body.payload["body"].as_str()).bind(body.payload["confirmed"].as_bool()).bind(path).bind(changed_override).bind(override_value).bind(SqlJson(meta)).bind(id).bind(body.payload["revision"].as_i64()).bind(owner.sql()).fetch_optional(tx.connection()).await.map_err(policy)?.ok_or(ApiError(StatusCode::CONFLICT,"Inzwischen geändert. Bitte den aktuellen Stand laden."))?;
    crate::notes::document_event(&mut tx, &owner, "document.changed", &row.0).await?;
    finish(&mut tx, &body, Some(id), &row.0).await?;
    tx.commit().await?;
    response(&db, &headers, &Method::PATCH, area, row.0, slot).await
}
pub(crate) async fn delete(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let (id, area) = crate::documents::context(&db, &headers, &Method::DELETE, &identity).await?;
    let Query(params) = Query::<std::collections::HashMap<String, String>>::try_from_uri(&uri)
        .map_err(|_| invalid())?;
    let revision = params
        .get("revision")
        .and_then(|v| v.parse::<i64>().ok())
        .ok_or_else(invalid)?;
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area(area))
        .await?;
    let (owner, _) = row(&mut tx, id, true).await?;
    lock(&mut tx, &owner).await?;
    let (current_owner, old) = row(&mut tx, id, true).await?;
    if current_owner != owner {
        return Err(ApiError(StatusCode::CONFLICT, "Inzwischen geändert."));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET deleted=true,body=CASE WHEN kind='note' THEN body ELSE '' END,title=CASE WHEN kind='note' THEN title ELSE '' END,memory_meta=CASE WHEN kind='memory' THEN '{}'::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=$1 AND revision=$2 AND NOT deleted AND data_owner=$3::text::lumen_data_owner RETURNING to_jsonb(documents)")
        .bind(id).bind(revision).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Inzwischen geändert."))?;
    if old["kind"] == "memory" {
        use caseless::Caseless;
        use sha2::{Digest, Sha256};
        for text in [
            old["title"].as_str(),
            old["body"].as_str(),
            old["memory_meta"]["evidence"].as_str(),
        ]
        .into_iter()
        .flatten()
        .filter(|v| !v.is_empty())
        {
            let folded: String = text.chars().default_case_fold().collect();
            let normalized = folded
                .split(|c| !crate::note_unicode::word(c))
                .filter(|v| !v.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            let digest: String = Sha256::digest(normalized.as_bytes())
                .iter()
                .map(|v| format!("{v:02x}"))
                .collect();
            sqlx::query("INSERT INTO memory_forgotten(data_owner,digest) VALUES($1::text::lumen_data_owner,$2) ON CONFLICT DO NOTHING").bind(owner.sql()).bind(digest).execute(tx.connection()).await?;
        }
        sqlx::query("UPDATE proposals SET title='',body='',before='{}',memory_meta='{}',state=CASE WHEN state='pending' THEN 'revoked' ELSE state END WHERE document_id=$1").bind(id).execute(tx.connection()).await?;
    }
    crate::notes::document_event(&mut tx, &owner, "document.deleted", &row.0).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
