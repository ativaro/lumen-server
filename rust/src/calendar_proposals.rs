//! Private immutable change proposals use the current calendar authority at approval.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_events::{self as events, Event},
    calendar_shared::{self as shared, Access},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn public(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    let mut result = [
        "id",
        "account_id",
        "native_calendar_id",
        "state",
        "created",
        "expires",
        "detail",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect::<serde_json::Map<_, _>>();
    for key in ["before", "after"] {
        result.insert(key.into(), row["payload"][key].clone());
    }
    result.insert(
        "source_id".into(),
        row["payload"]
            .get("source_id")
            .filter(|v| !v.is_null())
            .unwrap_or(&row["payload"]["after"]["source_id"])
            .clone(),
    );
    result.into()
}
async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    Ok(())
}
pub(crate) async fn prepare_local(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    body: Event,
    operation: Option<Uuid>,
    target: Option<Uuid>,
    whole_series: bool,
) -> Result<Value, ApiError> {
    let body = body.normalized()?;
    let id = operation.unwrap_or(body.id);
    let part = target.map_or_else(String::new, |id| {
        format!("{id}{}", if whole_series { "True" } else { "False" })
    });
    let serialized = format!(
        "{calendar}{part}{}",
        serde_json::to_string(&body).map_err(|_| invalid())?
    );
    let digest = Sha256::digest(serialized.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    shared::guard(tx, calendar, Access::Write, false).await?;
    lock(tx).await?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let conflict = ApiError(
        StatusCode::CONFLICT,
        "Diese Vorschlagskennung wurde bereits anders verwendet.",
    );
    if let Some(old) = old {
        if old.0["request_hash"] != digest {
            return Err(conflict);
        }
        return Ok(public(old.0));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM calendar_proposals WHERE user_id=lumen_uid() AND created>now()-interval '1 day'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Terminvorschläge pro Tag.",
        ));
    }
    let before = if let Some(id) = target {
        let row = events::row(tx, calendar, id)
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."))?;
        if row["payload"]["_trashed"] == true {
            return Err(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."));
        }
        if row["revision"] != body.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Termin inzwischen geändert. Beide Fassungen bleiben erhalten.",
            ));
        }
        if row["payload"]["_closed"] == true || row["payload"]["repeat"] != "none" && !whole_series
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Änderungen einer ganzen Serie ausdrücklich auswählen; einzelne Vorkommen in Inbox bearbeiten.",
            ));
        }
        events::public(&row, tx.session.id)?
    } else {
        Value::Null
    };
    let (_, revision, after, _, _) = body.payload()?;
    if let Some(id) = crate::drive_edit::id(&after, "source_id")? {
        crate::inbox_messages::reference(tx, id, false).await?;
    }
    let mut payload = json!({"before":before,"after":after});
    if let Some(id) = target {
        payload["target_id"] = json!(id);
        payload["expected_revision"] = json!(revision);
    }
    let owner = crate::file_upload::Owner(tx.session.id, None);
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO calendar_proposals(id,user_id,data_owner,native_calendar_id,request_hash,payload) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING to_jsonb(calendar_proposals)")
        .bind(id).bind(owner.sql()).bind(calendar).bind(digest).bind(SqlJson(payload)).fetch_optional(tx.connection()).await?.ok_or(conflict)?;
    Ok(public(row.0))
}
pub(crate) async fn propose_local(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Event>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST, &uri).await?;
    let result = prepare_local(&mut tx, calendar, body, None, None, false).await?;
    tx.commit().await?;
    Ok(Json(result))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Change {
    request_id: Uuid,
    event: Event,
    #[serde(default)]
    whole_series: bool,
}
pub(crate) async fn propose_change(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Change>,
) -> Result<Json<Value>, ApiError> {
    if body.event.id != id {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die Zielkennung stimmt nicht zum Termin.",
        ));
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST, &uri).await?;
    let result = prepare_local(
        &mut tx,
        calendar,
        body.event,
        Some(body.request_id),
        Some(id),
        body.whole_series,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::GET, &uri).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    sqlx::query("UPDATE calendar_proposals SET state='uncertain' WHERE user_id=lumen_uid() AND state='sending' AND started<now()-interval '2 minutes'")
        .execute(tx.connection()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE user_id=lumen_uid() ORDER BY created DESC LIMIT 100").fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(|row| public(row.0))
            .collect::<Vec<_>>()
    )))
}
pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST, &uri).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    if sqlx::query("UPDATE calendar_proposals SET state='declined' WHERE id=$1 AND user_id=lumen_uid() AND state='pending'").bind(id).execute(tx.connection()).await?.rows_affected() != 1 {
        return Err(ApiError(StatusCode::CONFLICT, "Dieser Vorschlag ist nicht mehr offen."));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST, &uri).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM calendar_proposals p WHERE id=$1 AND user_id=lumen_uid() AND state='pending' AND expires>now() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist nicht mehr offen.",
        ))?
        .0;
    let calendar = crate::drive_edit::id(&row, "native_calendar_id")?.ok_or_else(invalid)?;
    if let Some(source) = crate::drive_edit::id(&row["payload"], "source_id")? {
        crate::inbox_messages::reference(&mut tx, source, false).await?;
    }
    let target = crate::drive_edit::id(&row["payload"], "target_id")?;
    let revision = row["payload"]
        .get("expected_revision")
        .and_then(Value::as_i64)
        .unwrap_or(1);
    let event = Event::from_payload(
        &row["payload"]["after"],
        target.unwrap_or(id),
        i32::try_from(revision).map_err(|_| invalid())?,
    )?;
    events::save(&mut tx, calendar, event, target.is_some()).await?;
    sqlx::query("UPDATE calendar_proposals SET state='accepted' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id,"state":"accepted"})))
}
