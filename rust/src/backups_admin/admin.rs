//! Server administration: read-only host counters and the resumable first-owner setup.
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
};

async fn browser(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    reject_retired_scope(uri)?;
    let tx = db.begin(headers, method, Scope::Profile).await?;
    // Device sessions have their own route grants; none covers administration.
    if tx.session.device != Device::Browser {
        return Err(Error::Scope.into());
    }
    Ok(tx)
}

pub(crate) async fn admin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    let tx = browser(db, headers, method, uri).await?;
    if !tx.session.admin {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die Serververwaltung.",
        ));
    }
    Ok(tx)
}

/// Host totals from /proc (not container limits); no process names or per-user values.
fn host(stat: &str, meminfo: &str) -> Option<Value> {
    let cpu: Vec<u64> = stat
        .lines()
        .next()?
        .split_whitespace()
        .skip(1)
        .take(8)
        .map(str::parse)
        .collect::<Result<_, _>>()
        .ok()?;
    if cpu.len() < 5 {
        return None;
    }
    let field = |name: &str| -> Option<u64> {
        let line = meminfo
            .lines()
            .find(|l| l.split(':').next() == Some(name))?;
        Some(
            line.split(':')
                .nth(1)?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()?
                * 1024,
        )
    };
    let (total, available) = (field("MemTotal")?, field("MemAvailable")?);
    let sum: u64 = cpu.iter().sum();
    Some(json!({
        "scope": "host",
        "cpu_total": sum,
        "cpu_busy": sum - cpu[3] - cpu[4],
        "memory_total": total,
        "memory_used": total.checked_sub(available)?,
    }))
}

pub(crate) async fn system(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    browser(&db, &headers, &Method::GET, &uri)
        .await?
        .commit()
        .await?;
    let read = |path| std::fs::read_to_string(path).unwrap_or_default();
    Ok(Json(
        host(&read("/proc/stat"), &read("/proc/meminfo"))
            .unwrap_or_else(|| json!({"scope": "host", "unavailable": true})),
    ))
}

const NO_SETUP: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Für dieses Konto ist keine Ersteinrichtung offen.",
);

pub(crate) async fn installation(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(&db, &headers, &Method::GET, &uri).await?;
    let user = tx.session.id;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT json_build_object('step',step,'completed',completed,'revision',revision) FROM installation_setup WHERE user_id=$1",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(row.ok_or(NO_SETUP)?.0))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    revision: i64,
    step: i32,
    #[serde(default)]
    complete: bool,
}

pub(crate) async fn advance(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(&db, &headers, &Method::PUT, &uri).await?;
    let body: Change = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if body.revision < 1 || !(0..=2).contains(&body.step) {
        return Err(invalid());
    }
    let user = tx.session.id;
    let row: Option<(i32, bool, i64)> = sqlx::query_as(
        "SELECT step,completed,revision::bigint FROM installation_setup WHERE user_id=$1 FOR UPDATE",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    let (step, completed, revision) = row.ok_or(NO_SETUP)?;
    if completed
        || revision != body.revision
        || (step - body.step).abs() > 1
        || (body.complete && (step != 2 || body.step != 2))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Einrichtung wurde inzwischen geändert. Bitte erneut laden.",
        ));
    }
    let row: SqlJson<Value> = sqlx::query_scalar(
        "WITH changed AS (UPDATE installation_setup SET step=$1,completed=$2,revision=revision+1 WHERE user_id=$3 RETURNING step,completed,revision) SELECT row_to_json(changed) FROM changed",
    )
    .bind(body.step)
    .bind(body.complete)
    .bind(user)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(row.0))
}

#[cfg(test)]
mod tests {
    #[test]
    fn host_counters_fail_closed_on_unexpected_proc_content() {
        let stat = "cpu  10 0 5 80 5 0 0 0 0 0\ncpu0 1 2";
        let memory = "MemTotal:       1000 kB\nMemFree: 1 kB\nMemAvailable:    400 kB\n";
        let value = super::host(stat, memory).unwrap();
        assert_eq!(value["cpu_total"], 100);
        assert_eq!(value["cpu_busy"], 15);
        assert_eq!(value["memory_used"], 600 * 1024);
        assert!(super::host("", memory).is_none());
        assert!(super::host("cpu x", memory).is_none());
        assert!(super::host(stat, "MemTotal: 1 kB\n").is_none());
    }
}
