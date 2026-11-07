//! PDF marks belong to an immutable file version and its current account/project grant.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const DENIED: &str = "Dieser Bereich ist nicht freigegeben.";
const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Markierung wurde bereits anders gespeichert.",
);

fn public(mut row: Value) -> Value {
    row["data_owner"] = json!([
        row["data_owner"]["user_id"],
        row["data_owner"]["project_id"]
    ]);
    crate::drive::public_row(SqlJson(row))
}

pub(crate) async fn document(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    write: bool,
) -> Result<(), ApiError> {
    let expected = file_read::binding(tx, id).await?;
    let (row, _) = file_read::file(tx, id, expected, origin).await?;
    let role: Option<String> =
        sqlx::query_scalar("SELECT lumen_data_role(data_owner) FROM files WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if role.is_none() || (write && role.as_deref() == Some("reader")) {
        return Err(ApiError(StatusCode::FORBIDDEN, DENIED));
    }
    let (owner, _) = crate::drive_edit::row(tx, id, false, false).await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,$2)")
        .bind(owner.sql())
        .bind(write)
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, DENIED))?;
    let (current, _) = file_read::file(tx, id, expected, origin).await?;
    if row["data_owner"] != current["data_owner"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Dateibereich wurde während des Lesens geändert.",
        ));
    }
    if current["mime"] != "application/pdf" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Reader benötigt eine PDF-Datei.",
        ));
    }
    Ok(())
}

pub(crate) async fn rows(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(m) FROM reader_marks m WHERE file_id=$1 ORDER BY page,created",
    )
    .bind(id)
    .fetch_all(tx.connection())
    .await?;
    Ok(json!(
        rows.into_iter().map(|v| public(v.0)).collect::<Vec<_>>()
    ))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::File { inbox_copy: false })
        .await?;
    file_read::authorize(&mut tx, id, false).await?;
    document(&mut tx, id, db.origin(), false).await?;
    let value = rows(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
struct Mark {
    id: Uuid,
    page: i64,
    #[serde(default)]
    quote: String,
    #[serde(default)]
    note: String,
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(request.uri())?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = db
        .begin(
            request.headers(),
            &Method::POST,
            Scope::File { inbox_copy: false },
        )
        .await?;
    file_read::authorize(&mut tx, id, false).await?;
    let bytes = axum::body::to_bytes(request.into_body(), 65536)
        .await
        .map_err(|_| invalid())?;
    let mark: Mark = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if !(1..=2000).contains(&mark.page)
        || mark.quote.chars().count() > 4000
        || mark.note.chars().count() > 4000
    {
        return Err(invalid());
    }
    document(&mut tx, id, db.origin(), true).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(id.to_string())
        .execute(tx.connection())
        .await?;
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(m) FROM reader_marks m WHERE id=$1")
            .bind(mark.id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(old) = old {
        if old.0["file_id"] != json!(id)
            || old.0["page"] != mark.page
            || old.0["quote"] != mark.quote
            || old.0["note"] != mark.note
        {
            return Err(CONFLICT);
        }
        tx.commit().await?;
        return Ok(Json(public(old.0)));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM reader_marks WHERE file_id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if count >= 1000 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 1.000 Markierungen pro Dateiversion.",
        ));
    }
    let actor = tx.session.id;
    let result=sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO reader_marks(id,data_owner,file_id,author_id,page,quote,note) SELECT $1,data_owner,id,$2,$3,$4,$5 FROM files WHERE id=$6 RETURNING to_jsonb(reader_marks)")
        .bind(mark.id).bind(actor).bind(mark.page as i32).bind(&mark.quote).bind(&mark.note).bind(id).fetch_one(tx.connection()).await;
    let result = result
        .map_err(|e| {
            if e.as_database_error().and_then(|e| e.code()).as_deref() == Some("23505") {
                CONFLICT
            } else {
                e.into()
            }
        })?
        .0;
    tx.commit().await?;
    Ok(Json(public(result)))
}

pub(crate) async fn delete(
    State(db): State<Database>,
    Path((identity, mark)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mark = Uuid::parse_str(&mark).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::File { inbox_copy: false })
        .await?;
    file_read::authorize(&mut tx, id, false).await?;
    document(&mut tx, id, db.origin(), true).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(id.to_string())
        .execute(tx.connection())
        .await?;
    sqlx::query("DELETE FROM reader_marks WHERE id=$1 AND file_id=$2")
        .bind(mark)
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
