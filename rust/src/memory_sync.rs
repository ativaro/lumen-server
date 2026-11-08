//! Personal replication keeps the existing operation hashes and never grants AI consent.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid, reject_retired_scope},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, StatusCode, Uri},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

const FIELDS: &str = "id,title,body,revision,deleted,confirmed,memory_meta,updated";

#[derive(Default, Deserialize)]
struct Cursor {
    #[serde(default)]
    after: i64,
}

pub(crate) async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(cursor) = Query::<Cursor>::try_from_uri(&uri).map_err(|_| invalid())?;
    if cursor.after < 0 {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory_sync").await?;
    let actor = tx.session.id;
    let owner = Owner(actor, None);
    sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    let latest:i64=sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events WHERE data_owner=$1::text::lumen_data_owner AND payload->>'kind'='memory'").bind(owner.sql()).fetch_one(tx.connection()).await?;
    if cursor.after > latest {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Serverstand liegt vor dem Abgleich-Cursor. Vollständigen Abgleich prüfen.",
        ));
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',d.id,'title',d.title,'body',d.body,'revision',d.revision,'deleted',d.deleted,'confirmed',d.confirmed,'memory_meta',d.memory_meta,'updated',d.updated,'cursor',e.cursor) FROM (SELECT (payload->>'id')::uuid id,max(id) cursor FROM events WHERE data_owner=$1::text::lumen_data_owner AND payload->>'kind'='memory' AND id>$2 GROUP BY payload->>'id') e JOIN documents d ON d.id=e.id AND d.data_owner=$1::text::lumen_data_owner AND d.kind='memory' ORDER BY e.cursor LIMIT 101")
        .bind(owner.sql()).bind(cursor.after).fetch_all(tx.connection()).await?;
    let more = rows.len() > 100;
    let cursor = if more {
        rows[99].0["cursor"].as_i64().ok_or_else(invalid)?
    } else {
        latest
    };
    tx.commit().await?;
    Ok(Json(
        json!({"protocol":2,"user_id":actor,"items":rows.into_iter().take(100).map(crate::drive::public_row).collect::<Vec<_>>(),"cursor":cursor,"more":more}),
    ))
}

async fn current(
    tx: &mut RequestTransaction,
    owner: &Owner,
    id: Uuid,
    lock: bool,
) -> Result<Option<Value>, ApiError> {
    let query = format!(
        "SELECT to_jsonb(d) FROM (SELECT {FIELDS} FROM documents WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND kind='memory'{}) d",
        if lock { " FOR UPDATE" } else { "" }
    );
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(query))
        .bind(id)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?;
    Ok(row.map(crate::drive::public_row))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin_device(&headers, "memory_sync").await?;
    let owner = Owner(tx.session.id, None);
    let row = current(&mut tx, &owner, id, false).await?.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Erinnerung nicht gefunden.",
    ))?;
    tx.commit().await?;
    Ok(Json(row))
}

#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Metadata {
    pub kind: String,
    pub scope: String,
    pub source: String,
    pub evidence: String,
    pub automatic: bool,
    pub correction: bool,
    pub verification: String,
}
impl Default for Metadata {
    fn default() -> Self {
        Self {
            kind: "fact".into(),
            scope: "global".into(),
            source: String::new(),
            evidence: String::new(),
            automatic: false,
            correction: false,
            verification: String::new(),
        }
    }
}
impl Metadata {
    pub(crate) fn valid(&self) -> bool {
        matches!(
            self.kind.as_str(),
            "fact" | "preference" | "decision" | "solution"
        ) && self.scope == "global"
            && self.source.chars().count() <= 2000
            && self.evidence.chars().count() <= 500
            && matches!(self.verification.as_str(), "" | "user")
            && !self.source.contains('\0')
            && !self.evidence.contains('\0')
    }
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Change {
    operation_id: Uuid,
    revision: i64,
    title: String,
    body: String,
    #[serde(default)]
    deleted: bool,
    #[serde(default)]
    metadata: Metadata,
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 128 * 1024, None, "memory_sync").await?;
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0
        || body.title.is_empty()
        || body.title.chars().count() > 200
        || body.body.chars().count() > 16000
        || body.title.contains('\0')
        || body.body.contains('\0')
        || !body.metadata.valid()
    {
        return Err(invalid());
    }
    let checksum: String = Sha256::digest(
        format!(
            "{id}{}",
            serde_json::to_string(&body).map_err(|_| invalid())?
        )
        .as_bytes(),
    )
    .iter()
    .map(|v| format!("{v:02x}"))
    .collect();
    let mut tx = db.begin_device(&headers, "memory_sync").await?;
    let actor = tx.session.id;
    let owner = Owner(actor, None);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-sync:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    let claimed:Option<Uuid>=sqlx::query_scalar("INSERT INTO memory_operations(user_id,operation_id,document_id,request_hash) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING operation_id").bind(actor).bind(body.operation_id).bind(id).bind(&checksum).fetch_optional(tx.connection()).await?;
    if claimed.is_none() {
        let previous=sqlx::query("SELECT request_hash,applied,revision FROM memory_operations WHERE user_id=$1 AND operation_id=$2").bind(actor).bind(body.operation_id).fetch_one(tx.connection()).await?;
        if previous.try_get::<String, _>("request_hash")? != checksum {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Operationskennung wurde mit anderem Inhalt wiederverwendet.",
            ));
        }
        let memory = current(&mut tx, &owner, id, false).await?;
        let result = json!({"applied":previous.try_get::<bool,_>("applied")?,"replayed":true,"revision":previous.try_get::<i32,_>("revision")?,"memory":memory});
        tx.commit().await?;
        return Ok(Json(result));
    }
    let operations: i64 =
        sqlx::query_scalar("SELECT count(*) FROM memory_operations WHERE user_id=$1")
            .bind(actor)
            .fetch_one(tx.connection())
            .await?;
    if operations > 100000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Grenze der gespeicherten Abgleich-Operationen erreicht.",
        ));
    }
    let old = current(&mut tx, &owner, id, true).await?;
    let mut applied = false;
    let row = if let Some(old) = &old {
        if old["deleted"] == true {
            applied = body.deleted;
            old.clone()
        } else if old["revision"] == body.revision {
            let metadata = if body.deleted {
                json!({})
            } else {
                serde_json::to_value(&body.metadata).map_err(|_| invalid())?
            };
            let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET title=$1,body=$2,deleted=$3,confirmed=false,memory_meta=$4,revision=revision+1,updated=now() WHERE id=$5 RETURNING jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'deleted',deleted,'confirmed',confirmed,'memory_meta',memory_meta,'updated',updated)")
                .bind(if body.deleted{""}else{&body.title}).bind(if body.deleted{""}else{&body.body}).bind(body.deleted).bind(SqlJson(metadata)).bind(id).fetch_one(tx.connection()).await?;
            applied = true;
            crate::drive::public_row(row)
        } else {
            old.clone()
        }
    } else if body.revision == 0 {
        let count:i64=sqlx::query_scalar("SELECT count(*) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='memory'").bind(owner.sql()).fetch_one(tx.connection()).await?;
        if count >= 5000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 5000 Erinnerungskennungen pro Konto.",
            ));
        }
        let metadata = if body.deleted {
            json!({})
        } else {
            serde_json::to_value(&body.metadata).map_err(|_| invalid())?
        };
        let row:Option<SqlJson<Value>>=sqlx::query_scalar("INSERT INTO documents(id,data_owner,author_id,kind,title,body,deleted,confirmed,memory_meta) VALUES($1,$2::text::lumen_data_owner,$3,'memory',$4,$5,$6,false,$7) ON CONFLICT(id) DO NOTHING RETURNING jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'deleted',deleted,'confirmed',confirmed,'memory_meta',memory_meta,'updated',updated)")
            .bind(id).bind(owner.sql()).bind(actor).bind(if body.deleted{""}else{&body.title}).bind(if body.deleted{""}else{&body.body}).bind(body.deleted).bind(SqlJson(metadata)).fetch_optional(tx.connection()).await?;
        applied = true;
        crate::drive::public_row(row.ok_or(ApiError(
            StatusCode::CONFLICT,
            "Erinnerungskennung ist nicht verfügbar.",
        ))?)
    } else {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Erinnerung fehlt. Vollständigen Abgleich prüfen.",
        ));
    };
    if applied {
        if row["deleted"] == true
            && let Some(old) = &old
        {
            crate::memory_lifecycle::forget(&mut tx, &owner, old).await?;
        }
        crate::notes::document_event(
            &mut tx,
            &owner,
            if row["deleted"] == true {
                "document.deleted"
            } else {
                "document.changed"
            },
            &json!({"id":id,"kind":"memory","revision":row["revision"]}),
        )
        .await?;
    }
    let revision = row["revision"].as_i64().ok_or_else(invalid)?;
    sqlx::query(
        "UPDATE memory_operations SET applied=$1,revision=$2 WHERE user_id=$3 AND operation_id=$4",
    )
    .bind(applied)
    .bind(revision as i32)
    .bind(actor)
    .bind(body.operation_id)
    .execute(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(
        json!({"applied":applied,"replayed":false,"revision":revision,"memory":row}),
    ))
}
