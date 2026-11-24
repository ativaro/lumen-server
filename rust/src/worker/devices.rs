//! Due device schedules. The clock owns the schedule row; each run files one receipt-keyed
//! management request with the same checks as a manual request, in the same transaction.
use crate::api::ApiError;
use axum::http::StatusCode;
use jiff::{Timestamp, tz::TimeZone};
use serde_json::{Value, json};
use sqlx::{PgConnection, Row, types::Json};
use uuid::Uuid;

const OPERATIONS: [&str; 5] = [
    "services",
    "restart-watch",
    "restart-jobs",
    "update-check",
    "update-apply",
];

fn refused(code: u16, detail: &'static str) -> ApiError {
    ApiError(StatusCode::from_u16(code).expect("fixed status"), detail)
}

struct Request {
    devices: Vec<Uuid>,
    operation: String,
    revision: Option<String>,
}

fn request(stored: &Value) -> Option<Request> {
    let fields = stored.as_object()?;
    if !fields.keys().all(|k| {
        matches!(
            k.as_str(),
            "devices" | "operation" | "revision" | "request_id"
        )
    }) {
        return None;
    }
    let devices = fields
        .get("devices")?
        .as_array()?
        .iter()
        .map(|v| v.as_str().and_then(|s| Uuid::parse_str(s).ok()))
        .collect::<Option<Vec<_>>>()?;
    let operation = fields.get("operation")?.as_str()?.to_owned();
    let revision = match fields.get("revision") {
        None | Some(Value::Null) => None,
        Some(value) => Some(value.as_str()?.to_owned()),
    };
    let valid_revision = revision.as_deref().is_none_or(|r| {
        r.len() == 40
            && r.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    });
    ((1..=20).contains(&devices.len())
        && OPERATIONS.contains(&operation.as_str())
        && valid_revision
        && (operation == "update-apply") == revision.is_some())
    .then_some(Request {
        devices,
        operation,
        revision,
    })
}

/// `device_management.authorized`: the device and, for a delegate, the current grant.
async fn authorized(
    db: &mut PgConnection,
    device: Uuid,
    actor: Uuid,
    operation: &str,
) -> Result<(Uuid, Option<(Uuid, i32)>), ApiError> {
    let row = sqlx::query("SELECT d.user_id,d.capabilities FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND NOT d.revoked AND u.active AND 'desktop'=ANY(d.capabilities) FOR UPDATE OF d")
        .bind(device).fetch_optional(&mut *db).await?;
    let Some(row) = row else {
        return Err(refused(403, "Geräteverwaltung nicht freigegeben."));
    };
    let owner: Uuid = row.try_get("user_id")?;
    let capabilities: Vec<String> = row.try_get("capabilities")?;
    let has = |name: &str| capabilities.iter().any(|c| c == name);
    if !(has("manage")
        || owner == actor && has("system_read") && matches!(operation, "services" | "update-check"))
    {
        return Err(refused(403, "Geräteverwaltung nicht freigegeben."));
    }
    if owner == actor {
        return Ok((owner, None));
    }
    let grant: Option<(Uuid, i32)> = sqlx::query_as("SELECT g.id,g.revision FROM device_management_grants g JOIN users u ON u.id=g.delegate_id WHERE device_id=$1 AND delegate_id=$2 AND u.active AND $3=ANY(operations)")
        .bind(device).bind(actor).bind(operation).fetch_optional(&mut *db).await?;
    match grant {
        Some(grant) => Ok((owner, Some(grant))),
        None => Err(refused(
            403,
            "Diese Verwaltungsaktion ist nicht freigegeben.",
        )),
    }
}

/// `device_management.manage` for the schedule owner; replays return the existing receipt.
async fn manage(
    db: &mut PgConnection,
    actor: Uuid,
    request_id: Uuid,
    body: &Request,
) -> Result<(), ApiError> {
    let mut targets = body.devices.clone();
    targets.sort();
    targets.dedup();
    if targets.len() != body.devices.len() {
        return Err(refused(422, "Jeden Desktop nur einmal auswählen."));
    }
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(actor)
        .execute(&mut *db)
        .await?;
    let previous = sqlx::query("SELECT device_id,management FROM desktop_actions WHERE requested_by=$1 AND management->>'request_id'=$2 ORDER BY device_id")
        .bind(actor).bind(request_id.to_string()).fetch_all(&mut *db).await?;
    if !previous.is_empty() {
        let mut devices = Vec::new();
        for row in &previous {
            let device: Uuid = row.try_get("device_id")?;
            let data: Json<Value> = row.try_get("management")?;
            devices.push(device);
            if data.0["operation"].as_str() != Some(body.operation.as_str())
                || data.0["revision"].as_str() != body.revision.as_deref()
            {
                return Err(refused(
                    409,
                    "Diese Anfrage gehört zu einer anderen Verwaltungsaktion.",
                ));
            }
        }
        if devices != targets {
            return Err(refused(
                409,
                "Diese Anfrage gehört zu einer anderen Verwaltungsaktion.",
            ));
        }
        for row in &previous {
            let device: Uuid = row.try_get("device_id")?;
            let data: Json<Value> = row.try_get("management")?;
            let (_, grant) = authorized(db, device, actor, &body.operation).await?;
            if data.0["grant"].as_str().map(str::to_owned) != grant.map(|g| g.0.to_string())
                || data.0["grant_revision"].as_i64() != grant.map(|g| i64::from(g.1))
            {
                return Err(refused(403, "Die Verwaltungsfreigabe hat sich geändert."));
            }
        }
        return Ok(());
    }
    for device in targets {
        let (owner, grant) = authorized(db, device, actor, &body.operation).await?;
        let waiting: i64 = sqlx::query_scalar("SELECT count(*) FROM desktop_actions WHERE device_id=$1 AND state IN ('pending','claimed') AND expires>now()")
            .bind(device).fetch_one(&mut *db).await?;
        if waiting >= 5 {
            return Err(refused(429, "Es warten bereits fünf Desktop-Anfragen."));
        }
        let data = json!({
            "operation": body.operation,
            "revision": body.revision,
            "request_id": request_id.to_string(),
            "grant": grant.map(|g| g.0.to_string()),
            "grant_revision": grant.map(|g| g.1),
        });
        sqlx::query("INSERT INTO desktop_actions(id,user_id,device_id,app,requested_by,management,expires) VALUES($1,$2,$3,'management',$4,$5,now()+interval '30 minutes')")
            .bind(Uuid::new_v4()).bind(owner).bind(device).bind(actor).bind(Json(data))
            .execute(&mut *db).await?;
    }
    Ok(())
}

/// Python `datetime.isoformat()` of the stored UTC instant: the existing receipt key input.
fn isoformat(at: Timestamp) -> String {
    let zoned = at.to_zoned_datetime(TimeZone::UTC);
    let micros = zoned.subsec_nanosecond() / 1000;
    let base = zoned.strftime("%Y-%m-%dT%H:%M:%S").to_string();
    if micros == 0 {
        format!("{base}+00:00")
    } else {
        format!("{base}.{micros:06}+00:00")
    }
}

pub(crate) async fn tick(db: &crate::access::Database) -> Result<usize, ApiError> {
    let mut tx = db.worker_transaction().await?;
    let rows = sqlx::query("SELECT s.id,s.user_id,s.request,s.interval_minutes,extract(epoch FROM s.next_run)::float8 AS next_run FROM device_schedules s JOIN users u ON u.id=s.user_id WHERE s.enabled AND u.active AND s.next_run<=now() ORDER BY s.next_run LIMIT 20 FOR UPDATE OF s SKIP LOCKED")
        .fetch_all(&mut *tx).await?;
    for row in &rows {
        let id: Uuid = row.try_get("id")?;
        let actor: Uuid = row.try_get("user_id")?;
        let stored: Json<Value> = row.try_get("request")?;
        let seconds: f64 = row.try_get("next_run")?;
        let interval: i32 = row.try_get("interval_minutes")?;
        let at = Timestamp::from_microsecond((seconds * 1_000_000.0).round() as i64)
            .map_err(|_| crate::api::invalid())?;
        let key = Uuid::new_v5(&id, isoformat(at).as_bytes());
        sqlx::query("SAVEPOINT device_schedule")
            .execute(&mut *tx)
            .await?;
        let result = match request(&stored.0) {
            Some(body) => manage(&mut tx, actor, key, &body).await,
            None => Err(crate::api::invalid()),
        };
        match result {
            Ok(()) => {
                sqlx::query("RELEASE SAVEPOINT device_schedule")
                    .execute(&mut *tx)
                    .await?;
                sqlx::query("UPDATE device_schedules SET last_request=$1,last_error=NULL,next_run=now()+make_interval(mins=>$2),updated=now() WHERE id=$3")
                    .bind(key).bind(interval).bind(id).execute(&mut *tx).await?;
            }
            Err(ApiError(_, detail)) => {
                // Permission/full queue failure pauses this schedule; mutations are never retried blindly.
                sqlx::query("ROLLBACK TO SAVEPOINT device_schedule")
                    .execute(&mut *tx)
                    .await?;
                sqlx::query("RELEASE SAVEPOINT device_schedule")
                    .execute(&mut *tx)
                    .await?;
                sqlx::query("UPDATE device_schedules SET enabled=false,last_error=$1,updated=now() WHERE id=$2")
                    .bind(detail).bind(id).execute(&mut *tx).await?;
            }
        }
    }
    tx.commit().await?;
    Ok(rows.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn receipt_key_matches_python_isoformat() {
        let at: Timestamp = "2026-11-13T09:00:00Z".parse().unwrap();
        assert_eq!(isoformat(at), "2026-11-13T09:00:00+00:00");
        let at: Timestamp = "2026-11-13T09:00:00.120000Z".parse().unwrap();
        assert_eq!(isoformat(at), "2026-11-13T09:00:00.120000+00:00");
    }

    #[test]
    fn stored_requests_keep_the_management_contract() {
        let device = Uuid::new_v4().to_string();
        assert!(request(&json!({"devices":[device],"operation":"services"})).is_some());
        assert!(request(&json!({"devices":[device],"operation":"update-apply"})).is_none());
        assert!(request(&json!({"devices":[device],"operation":"wipe"})).is_none());
        assert!(request(&json!({"devices":[],"operation":"services"})).is_none());
        assert!(
            request(
                &json!({"devices":[device],"operation":"update-apply","revision":"a".repeat(40)})
            )
            .is_some()
        );
    }
}
