//! Shared calendar view with the existing private, encrypted range cache.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode},
};
use jiff::{
    Timestamp,
    civil::Date,
    tz::{Offset, TimeZone},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
pub struct Window {
    pub start: String,
    pub end: String,
    pub after: Option<Uuid>,
    #[serde(default = "utc")]
    pub timezone: String,
    pub fresh: Option<String>,
}
fn utc() -> String {
    "UTC".into()
}
async fn cache_lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("calendar-cache:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    Ok(())
}
/// The event at `path` of a connected calendar as it was last read, in the version `etag` names: a write goes over that
/// one only. From the stored periods alone, no calendar's server is asked; `None` where none of them holds it.
pub(crate) async fn stored(
    tx: &mut RequestTransaction,
    account: Uuid,
    calendar: &str,
    path: &str,
    etag: &str,
) -> Result<Option<Value>, ApiError> {
    let kept: Vec<String> = sqlx::query_scalar("SELECT r.config_cipher FROM calendar_external_ranges r JOIN calendar_external_collections c ON c.id=r.collection_id AND c.account_revision=r.account_revision WHERE c.account_id=$1 AND c.path=$2 ORDER BY r.refreshed_at DESC")
        .bind(account)
        .bind(calendar)
        .fetch_all(tx.connection())
        .await?;
    Ok(kept
        .iter()
        .filter_map(|cipher| crate::service_config::decrypt(cipher).ok())
        .find_map(|period| {
            // The times of a series share its path.
            period["rows"]
                .as_array()?
                .iter()
                .find(|row| row["path"] == path && row["etag"] == etag && row["recurring"] != true)
                .cloned()
        }))
}
pub(crate) async fn collection(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Option<Value>, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(c)||jsonb_build_object('provider',a.provider,'service_id',a.service_id,'connection_error',a.connection_error,'sign_in_ended',lumen_sign_in_ended(a.id,'calendar')) FROM calendar_external_collections c JOIN calendar_accounts a ON a.id=c.account_id WHERE c.id=$1 AND c.active AND NOT a.revoked AND c.account_revision=a.revision FOR SHARE OF c,a").bind(id).fetch_optional(tx.connection()).await?;
    let Some(row) = row else { return Ok(None) };
    let account = row.0["account_id"]
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)?;
    crate::calendar_remote::state(tx, account).await?;
    if crate::account_sign_in::moved(&row.0) {
        return Err(crate::account_sign_in::MOVED);
    }
    if row.0["sign_in_ended"] == true {
        return Err(crate::account_sign_in::ENDED);
    }
    if row.0["connection_error"]
        .as_str()
        .is_some_and(|s| !s.is_empty())
    {
        return Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Kalenderabgleich fehlgeschlagen. Die Kontoverbindung erneut abgleichen.",
        ));
    }
    Ok(Some(row.0))
}
fn dates(window: &Window) -> Result<(Date, Date, TimeZone, bool), ApiError> {
    let start = window.start.parse::<Date>().map_err(|_| invalid())?;
    let end = window.end.parse::<Date>().map_err(|_| invalid())?;
    if start.year() < 1
        || end.year() < 1
        || !(1..=366).contains(
            &start
                .until((jiff::Unit::Day, end))
                .map_err(|_| invalid())?
                .get_days(),
        )
    {
        return Err(invalid());
    }
    let zone = TimeZone::get(&window.timezone).map_err(|_| invalid())?;
    let fresh = match &window.fresh {
        Some(v) => crate::drive_edit::boolean(&json!({"fresh":v}), "fresh", None)?,
        None => false,
    };
    Ok((start, end, zone, fresh))
}
fn bounded_rows(rows: &Value) -> Result<(), ApiError> {
    if rows.as_array().is_none_or(|v| v.len() > 500) {
        return Err(invalid());
    }
    Ok(())
}
fn normalize(mut rows: Value, start: Date, end: Date, zone: &TimeZone) -> Result<Value, ApiError> {
    bounded_rows(&rows)?;
    let lower = start
        .at(0, 0, 0, 0)
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp();
    let upper = end
        .at(0, 0, 0, 0)
        .to_zoned_datetime(zone.clone())
        .map_err(|_| invalid())?
        .timestamp();
    let mut selected = vec![];
    for mut row in rows.as_array_mut().ok_or_else(invalid)?.drain(..) {
        let first = row["start"].as_str().ok_or_else(invalid)?;
        let last = row["end"].as_str().ok_or_else(invalid)?;
        let include = if first.len() == 10 {
            first < end.to_string().as_str() && last > start.to_string().as_str()
        } else {
            let mut stamps = vec![];
            for key in ["start", "end"] {
                let value = row[key].as_str().ok_or_else(invalid)?;
                let (time, offset) = if let Ok(time) = value.parse::<Timestamp>() {
                    let parsed = crate::note_capture::local_time(&json!(value))?;
                    (
                        time,
                        Offset::from_seconds(parsed.time.tz_offset.ok_or_else(invalid)?)
                            .map_err(|_| invalid())?,
                    )
                } else {
                    let civil = value
                        .parse::<jiff::civil::DateTime>()
                        .map_err(|_| invalid())?;
                    let time = civil
                        .to_zoned_datetime(zone.clone())
                        .map_err(|_| invalid())?;
                    if time.datetime() != civil {
                        return Err(invalid());
                    }
                    (time.timestamp(), time.offset())
                };
                row[key] = json!(crate::calendar_recurrence::iso(time, offset));
                stamps.push(time);
            }
            stamps[0] < upper && stamps[1] > lower
        };
        if include {
            selected.push(row);
        }
    }
    Ok(json!(selected))
}
fn iso(value: &Value) -> Result<String, ApiError> {
    let stamp = value
        .as_str()
        .ok_or_else(invalid)?
        .replace(' ', "T")
        .parse::<Timestamp>()
        .map_err(|_| invalid())?;
    Ok(crate::calendar_recurrence::iso(stamp, Offset::UTC))
}
pub(crate) async fn read(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    window: Window,
) -> Result<Value, ApiError> {
    // Searches and availability checks need the whole period, even from the cache.
    let page = read_mode(db, principal, id, window, false).await?;
    if page["skipped"].as_u64().unwrap_or_default() > 0 {
        return Err(crate::calendar_provider::invalid());
    }
    Ok(page)
}
pub(crate) async fn read_mode(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    window: Window,
    background: bool,
) -> Result<Value, ApiError> {
    let (start, end, zone, fresh) = dates(&window)?;
    let mut tx = principal.begin(db).await?;
    cache_lock(&mut tx).await?;
    let Some(selected) = collection(&mut tx, id).await? else {
        let result =
            crate::calendar_read::read(&mut tx, id, start, end, window.after, &zone).await?;
        tx.commit().await?;
        return Ok(result);
    };
    if window.after.is_some()
        || start
            .until((jiff::Unit::Day, end))
            .map_err(|_| invalid())?
            .get_days()
            > 90
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Externe Termine benötigen einen vollständigen Zeitraum von höchstens 90 Tagen.",
        ));
    }
    let binding = json!({"collection":id,"user":tx.session.id,"account":selected["account_id"],"revision":selected["account_revision"],"start":window.start,"end":window.end,"timezone":window.timezone});
    let previous:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)||jsonb_build_object('fresh',refreshed_at>clock_timestamp()-interval '5 minutes') FROM calendar_external_ranges r WHERE collection_id=$1 AND start_date=$2::text::date AND end_date=$3::text::date AND timezone=$4").bind(id).bind(start.to_string()).bind(end.to_string()).bind(&window.timezone).fetch_optional(tx.connection()).await?;
    // Google counts every call of a connection: there „fresh“ is what is not older than five minutes.
    let cached = (!fresh || !selected["service_id"].is_null())
        && previous.as_ref().is_some_and(|r| {
            r.0["fresh"] == true
                && r.0["last_error"] == ""
                && r.0["account_revision"] == selected["account_revision"]
        });
    let (rows, as_of, skipped) = if cached {
        let old = &previous.as_ref().ok_or_else(invalid)?.0;
        let value =
            crate::service_config::decrypt(old["config_cipher"].as_str().ok_or_else(invalid)?)?;
        if value["binding"] != binding {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Kalendercache stimmt nicht zur aktuellen Quelle.",
            ));
        }
        bounded_rows(&value["rows"])?;
        if !background {
            tx.record_if_possible(async |tx| {
                sqlx::query("UPDATE calendar_external_ranges SET requested_at=now() WHERE collection_id=$1 AND start_date=$2::text::date AND end_date=$3::text::date AND timezone=$4 AND requested_at<now()-interval '1 minute'").bind(id).bind(start.to_string()).bind(end.to_string()).bind(&window.timezone).execute(tx.connection()).await?;
                Ok(())
            }).await?;
        }
        let skipped = value["skipped"].as_u64().unwrap_or_default();
        (value["rows"].clone(), iso(&old["refreshed_at"])?, skipped)
    } else {
        tx.commit().await?;
        let account = selected["account_id"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .ok_or_else(invalid)?;
        let (raw, skipped) = crate::calendar_remote::read_counted(
            db,
            principal,
            account,
            Some(crate::calendar_remote::Window {
                calendar: selected["path"].as_str().ok_or_else(invalid)?.into(),
                start: start.to_string(),
                end: end.to_string(),
            }),
        )
        .await?;
        let rows = normalize(raw, start, end, &zone)?;
        let value = json!({"binding":binding,"rows":rows,"skipped":skipped});
        let raw = crate::file_upload::python_compact(&value);
        if crate::file_upload::python_ascii(&raw).len() > 8 * 1024 * 1024 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Kalenderzeitraum zu groß. Zeitraum verkleinern.",
            ));
        }
        let digest = crate::file_upload::python_digest(&raw);
        tx = principal.begin(db).await?;
        cache_lock(&mut tx).await?;
        let current = collection(&mut tx, id).await?.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Externer Kalender nicht verfügbar.",
        ))?;
        if current["account_id"] != selected["account_id"]
            || current["path"] != selected["path"]
            || current["account_revision"] != selected["account_revision"]
            || current["writable"] != selected["writable"]
            || current["rights_known"] != selected["rights_known"]
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Kalenderkonto geändert. Erneut laden.",
            ));
        }
        let previous:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM calendar_external_ranges r WHERE collection_id=$1 AND start_date=$2::text::date AND end_date=$3::text::date AND timezone=$4 FOR UPDATE").bind(id).bind(start.to_string()).bind(end.to_string()).bind(&window.timezone).fetch_optional(tx.connection()).await?;
        let cipher = if let Some(old) = previous.as_ref().filter(|r| r.0["sha256"] == digest) {
            old.0["config_cipher"]
                .as_str()
                .ok_or_else(invalid)?
                .to_owned()
        } else {
            crate::service_config::encrypt(&value)?
        };
        if cipher.len() > 12 * 1024 * 1024 {
            return Err(invalid());
        }
        let save = async |tx: &mut RequestTransaction| {
            let stamp:SqlJson<Value>=sqlx::query_scalar("INSERT INTO calendar_external_ranges(collection_id,start_date,end_date,timezone,user_id,account_revision,config_cipher,sha256,bytes) VALUES($1,$2::text::date,$3::text::date,$4,lumen_uid(),$5,$6,$7,$8) ON CONFLICT(collection_id,start_date,end_date,timezone) DO UPDATE SET account_revision=excluded.account_revision,config_cipher=CASE WHEN calendar_external_ranges.sha256=excluded.sha256 THEN calendar_external_ranges.config_cipher ELSE excluded.config_cipher END,sha256=excluded.sha256,bytes=excluded.bytes,refreshed_at=now(),requested_at=CASE WHEN $9 THEN calendar_external_ranges.requested_at ELSE now() END,refresh_after=now()+interval '1 minute',last_error='' RETURNING to_jsonb(refreshed_at)").bind(id).bind(start.to_string()).bind(end.to_string()).bind(&window.timezone).bind(selected["account_revision"].as_i64().ok_or_else(invalid)? as i32).bind(&cipher).bind(&digest).bind(cipher.len() as i32).bind(background).fetch_one(tx.connection()).await?;
            if previous
                .as_ref()
                .is_none_or(|r| r.0["sha256"] != digest || r.0["last_error"] != "")
            {
                sqlx::query("UPDATE calendar_external_collections SET content_revision=content_revision+1 WHERE id=$1").bind(id).execute(tx.connection()).await?;
            }
            sqlx::query("DELETE FROM calendar_external_ranges WHERE (collection_id,start_date,end_date,timezone) IN (SELECT collection_id,start_date,end_date,timezone FROM (SELECT *,row_number() OVER(ORDER BY requested_at DESC,collection_id,start_date) n,sum(bytes) OVER(ORDER BY requested_at DESC,collection_id,start_date) total FROM calendar_external_ranges WHERE user_id=lumen_uid()) r WHERE n>12 OR total>33554432)").execute(tx.connection()).await?;
            iso(&stamp.0)
        };
        // A background refresh must report failure. In a live read these rows already came
        // from the source, and we have rechecked the same account and grants above.
        let as_of = if background {
            save(&mut tx).await?
        } else {
            tx.record_if_possible(save)
                .await?
                .unwrap_or_else(|| crate::calendar_recurrence::iso(Timestamp::now(), Offset::UTC))
        };
        (rows, as_of, skipped)
    };
    let mut items = vec![];
    let mut refs = vec![];
    for row in rows.as_array().ok_or_else(invalid)? {
        let path = row["path"].as_str().ok_or_else(invalid)?;
        let occurrence = row["occurrence_key"].as_str().unwrap_or("");
        let item_id = Uuid::new_v5(&id, format!("{path}|{occurrence}").as_bytes());
        let day = row["start"]
            .as_str()
            .and_then(|s| s.get(..10))
            .ok_or_else(invalid)?;
        day.parse::<Date>().map_err(|_| invalid())?;
        refs.push(json!({"id":item_id,"path":path,"occurrence":occurrence,"day":day}));
        let mut item = row.clone();
        for (k, v) in [
            ("id", json!(item_id)),
            ("calendar_id", json!(id)),
            ("revision", json!(1)),
            ("repeat", json!("none")),
            ("timezone", json!(window.timezone)),
            ("reminder_minutes", json!(0)),
            ("can_invite", json!(false)),
            (
                "attendees",
                row.get("attendees").cloned().unwrap_or_else(|| json!([])),
            ),
        ] {
            item[k] = v;
        }
        item["external"] = json!({"account_id":selected["account_id"],"collection":selected["path"],"path":path,"etag":row.get("etag").cloned().unwrap_or_else(||json!("")),"readonly":selected["writable"]!=true||row["recurring"]==true||row["invited"]==true||row["truncated"]==true});
        items.push(item);
    }
    let references = async |tx: &mut RequestTransaction| {
        sqlx::query("INSERT INTO calendar_external_refs(id,collection_id,user_id,source_path,occurrence,day) SELECT (v->>'id')::uuid,$1,lumen_uid(),v->>'path',v->>'occurrence',(v->>'day')::date FROM jsonb_array_elements($2) v ON CONFLICT(id) DO UPDATE SET day=excluded.day WHERE calendar_external_refs.day IS DISTINCT FROM excluded.day").bind(id).bind(SqlJson(json!(refs))).execute(tx.connection()).await?;
        Ok::<_, ApiError>(())
    };
    if background {
        references(&mut tx).await?;
    } else {
        tx.record_if_possible(references).await?;
    }
    tx.commit().await?;
    Ok(json!({"items":items,"next":null,"as_of":as_of,"cached":cached,"skipped":skipped}))
}
pub async fn events(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(window): Query<Window>,
) -> Result<Json<Value>, ApiError> {
    read_mode(&db, Principal::Inbox(&headers), id, window, false)
        .await
        .map(Json)
}
