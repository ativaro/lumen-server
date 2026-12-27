//! Private address-book records retain identifiers, revisions and reversible trash state.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Kontakt nicht gefunden.");
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Kontakt inzwischen geändert. Bitte neu laden.",
);

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Contact {
    #[serde(skip_serializing)]
    pub(crate) id: Uuid,
    #[serde(default, skip_serializing)]
    pub(crate) revision: i32,
    name: String,
    #[serde(default)]
    email: String,
    #[serde(default)]
    organization: String,
    #[serde(default)]
    phone: String,
    #[serde(default)]
    note: String,
    #[serde(default)]
    favorite: bool,
    #[serde(default)]
    trashed: bool,
}
impl Contact {
    fn payload(mut self) -> Result<(Uuid, i32, Value), ApiError> {
        if self.revision < 0 || self.name.is_empty() {
            return Err(invalid());
        }
        for (text, max) in [
            (&mut self.name, 200),
            (&mut self.organization, 300),
            (&mut self.phone, 100),
            (&mut self.note, 12000),
        ] {
            if text.chars().count() > max || text.contains('\0') {
                return Err(invalid());
            }
            *text = text.trim().to_owned();
        }
        if self.name.is_empty() || self.email.chars().count() > 254 {
            return Err(invalid());
        }
        self.email = self.email.trim().to_owned();
        if !self.email.is_empty() {
            crate::inbox_identity::address(&self.email)?;
        }
        Ok((
            self.id,
            self.revision,
            serde_json::to_value(self).map_err(|_| invalid())?,
        ))
    }
}
pub(crate) fn record(SqlJson(row): SqlJson<Value>) -> Result<Value, ApiError> {
    let mut payload = row["payload"].as_object().cloned().ok_or_else(invalid)?;
    payload.entry("trashed").or_insert(json!(false));
    payload.insert("id".into(), row["id"].clone());
    payload.insert("revision".into(), row["revision"].clone());
    Ok(payload.into())
}
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = crate::inbox_preferences::begin(db, headers, method).await?;
    if method != Method::GET {
        write_lock(&mut tx).await?;
    }
    Ok(tx)
}
pub(crate) async fn write_lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("inbox-organize:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    Ok(())
}
pub(crate) async fn row(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Option<SqlJson<Value>>, ApiError> {
    Ok(sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision,'payload',payload) FROM inbox_contacts WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?)
}

#[derive(Default, Deserialize)]
pub(crate) struct List {
    #[serde(default)]
    search: String,
    after: Option<Uuid>,
    favorite: Option<String>,
    trash: Option<String>,
}
pub(crate) async fn list(
    State(db): State<Database>,
    Query(input): Query<List>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    if input.search.chars().count() > 300 {
        return Err(invalid());
    }
    let favorite = crate::drive_edit::boolean(
        &json!({"value":input.favorite.unwrap_or_else(||"false".into())}),
        "value",
        None,
    )?;
    let trash = crate::drive_edit::boolean(
        &json!({"value":input.trash.unwrap_or_else(||"false".into())}),
        "value",
        None,
    )?;
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = list_in(&mut tx, input.search, input.after, favorite, trash).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn list_in(
    tx: &mut RequestTransaction,
    search: String,
    after: Option<Uuid>,
    favorite: bool,
    trash: bool,
) -> Result<Value, ApiError> {
    if search.chars().count() > 300 {
        return Err(invalid());
    }
    let anchor: Option<String> = if let Some(id) = after {
        Some(
            sqlx::query_scalar::<_, String>(
                "SELECT lower(payload->>'name') FROM inbox_contacts WHERE id=$1",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Kontaktliste geändert. Bitte neu laden.",
            ))?,
        )
    } else {
        None
    };
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision,'payload',payload) FROM inbox_contacts WHERE coalesce((payload->>'trashed')::boolean,false)=$1 AND (NOT $2 OR (payload->>'favorite')::boolean) AND ($3::uuid IS NULL OR (lower(payload->>'name'),id)>($4,$3)) AND strpos(lower(concat_ws(' ',payload->>'name',payload->>'email',payload->>'organization',payload->>'phone')),lower($5))>0 ORDER BY lower(payload->>'name'),id LIMIT 201")
        .bind(trash).bind(favorite).bind(after).bind(anchor).bind(search).fetch_all(tx.connection()).await?;
    let next = if rows.len() > 200 {
        rows[199].0["id"].clone()
    } else {
        Value::Null
    };
    let items = rows
        .into_iter()
        .take(200)
        .map(record)
        .collect::<Result<Vec<_>, _>>()?;
    Ok(json!({"items":items,"next":next}))
}
pub(crate) async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = record(row(&mut tx, id).await?.ok_or(MISSING)?)?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn save_in(
    tx: &mut RequestTransaction,
    body: Contact,
    target: Option<Uuid>,
) -> Result<Value, ApiError> {
    let (id, revision, payload) = body.payload()?;
    if target.is_some_and(|target| target != id) || target.is_some() && revision < 1 {
        return Err(invalid());
    }
    if payload["trashed"] == true {
        return Err(ApiError(
            if target.is_some() {
                StatusCode::CONFLICT
            } else {
                StatusCode::UNPROCESSABLE_ENTITY
            },
            "Diesen Kontakt zuerst wiederherstellen.",
        ));
    }
    let old = row(tx, id).await?;
    if target.is_none() {
        if let Some(old) = old {
            let record = record(old)?;
            let mut before = record.clone();
            before.as_object_mut().ok_or_else(invalid)?.remove("id");
            before
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("revision");
            if before != payload {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Kontaktkennung wurde bereits verwendet.",
                ));
            }
            return Ok(record);
        }
    } else if old.ok_or(MISSING)?.0["payload"]["trashed"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diesen Kontakt zuerst wiederherstellen.",
        ));
    }
    let saved: Option<SqlJson<Value>> = if target.is_some() {
        sqlx::query_scalar("UPDATE inbox_contacts SET payload=$2,revision=revision+1,updated=now() WHERE id=$1 AND revision=$3 RETURNING jsonb_build_object('id',id,'revision',revision,'payload',payload)")
            .bind(id).bind(SqlJson(payload)).bind(revision).fetch_optional(tx.connection()).await?
    } else {
        sqlx::query_scalar("INSERT INTO inbox_contacts(id,owner_id,payload) VALUES($1,lumen_uid(),$2) ON CONFLICT DO NOTHING RETURNING jsonb_build_object('id',id,'revision',revision,'payload',payload)")
            .bind(id).bind(SqlJson(payload)).fetch_optional(tx.connection()).await?
    };
    record(saved.ok_or(CHANGED)?)
}
async fn write(
    db: Database,
    request: Request,
    target: Option<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, mut value, slot) = crate::notes::input(
        &db,
        request,
        128 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let origin = if target.is_none() {
        crate::chat_links::take_origin(&mut value)?
    } else {
        None
    };
    let body: Contact = serde_json::from_value(value).map_err(|_| invalid())?;
    let id = body.id;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &method).await?;
        let value = save_in(&mut tx, body, target).await?;
        if let Some(message) = origin {
            crate::chat_links::record(&mut tx, message, "contact", id).await?;
        }
        tx.commit().await?;
        Ok(value)
    })
    .await
    .map(Json)
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, request, None).await
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, request, Some(id)).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Revision {
    revision: i32,
}
async fn archive(
    db: Database,
    headers: HeaderMap,
    method: Method,
    id: Uuid,
    revision: i32,
    trashed: bool,
) -> Result<Value, ApiError> {
    if revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let value = archive_in(&mut tx, id, revision, trashed).await?;
    tx.commit().await?;
    Ok(value)
}
pub(crate) async fn archive_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i32,
    trashed: bool,
) -> Result<Value, ApiError> {
    if revision < 1 {
        return Err(invalid());
    }
    let old = record(row(tx, id).await?.ok_or(MISSING)?)?;
    if old["revision"] != revision {
        return Err(CHANGED);
    }
    if old["trashed"].as_bool().unwrap_or(false) == trashed {
        return Ok(old);
    }
    let value: SqlJson<Value> = sqlx::query_scalar("UPDATE inbox_contacts SET payload=jsonb_set(payload,'{trashed}',$2),revision=revision+1,updated=now() WHERE id=$1 RETURNING jsonb_build_object('id',id,'revision',revision,'payload',payload)")
        .bind(id).bind(SqlJson(json!(trashed))).fetch_one(tx.connection()).await?;
    let value = record(value)?;
    Ok(value)
}
pub(crate) async fn remove(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    Query(input): Query<Revision>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(archive(
        db,
        headers,
        Method::DELETE,
        id,
        input.revision,
        true,
    ))
    .await
    .map(Json)
}
pub(crate) async fn restore(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Revision = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        archive(db, headers, Method::POST, id, body.revision, false).await
    })
    .await
    .map(Json)
}
