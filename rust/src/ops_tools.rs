//! Operations tools of the assistant: host counters, app prerequisites, the caller's devices and
//! backups, and requests to explicitly authorized desktops. Read-only metadata and the same
//! receipts, grants and queue as the web client; never a shell, a repair or file contents.
use crate::{
    access::{Database, Device, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn caller(call: &ToolCall) -> Option<Uuid> {
    match call.request.session.device {
        Device::Paired(device) | Device::Mobile(device) => Some(device),
        _ => None,
    }
}
fn capable(call: &ToolCall, capability: &str) -> bool {
    call.request
        .session
        .capabilities
        .iter()
        .any(|held| held == capability)
}
/// Another desktop than the calling device needs the explicit device-control grant.
pub(crate) fn target(call: &ToolCall, id: Uuid) -> Result<(), ApiError> {
    permitted_target(&call.request.session, id)
}
pub(crate) fn permitted_target(session: &crate::access::Session, id: Uuid) -> Result<(), ApiError> {
    if matches!(&session.device, Device::Paired(device)|Device::Mobile(device)|Device::Desktop{id:device,..} if *device != id)
        && !session.capabilities.iter().any(|c| c == "device_control")
    {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    Ok(())
}
fn empty(value: &Value) -> Result<(), ApiError> {
    if value.as_object().is_some_and(|fields| fields.is_empty()) {
        Ok(())
    } else {
        Err(invalid())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Identity {
    id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    id: Uuid,
    #[serde(default = "services")]
    operation: String,
}
fn services() -> String {
    "services".into()
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct App {
    app: String,
}

async fn diagnose(call: &mut ToolCall, app: &str) -> Result<Value, ApiError> {
    // The apps and their data areas are those of the shared description of Lumen (`lumen_about`).
    let plan = crate::about::diagnosis(app).ok_or_else(invalid)?;
    let area = plan["area"].as_str().ok_or_else(invalid)?;
    let stores: Vec<&str> = plan["stores"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    if caller(call).is_some() && !capable(call, area) {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let user = call.request.session.id;
    let engines = plan["engine"] == true;
    let mut checks = vec![
        json!({"component":"session","state":"ready","evidence":"authenticated_current_caller"}),
    ];
    let conn = call.request.registry().await?;
    sqlx::query("SET LOCAL statement_timeout='2s'")
        .execute(&mut *conn)
        .await?;
    let checked: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(clock_timestamp())")
        .fetch_one(&mut *conn)
        .await?;
    checks.push(json!({"component":"database","state":"ready","evidence":"query_completed"}));
    if engines {
        let age: Option<f64> = sqlx::query_scalar("SELECT extract(epoch FROM clock_timestamp()-seen)::float8 FROM service_health WHERE name='worker'")
            .fetch_optional(&mut *conn).await?;
        let ready = age.is_some_and(|age| (0.0..30.0).contains(&age));
        checks.push(json!({"component":"worker","state":if ready {"ready"} else {"unavailable"},"evidence":"heartbeat",
            "age_seconds":age.map(|age| (age * 10.).round() / 10.)}));
    }
    for &category in &stores {
        let row: Option<(SqlJson<Value>, bool)> = sqlx::query_as("SELECT to_jsonb(t.checked_at),(SELECT coalesce(sum(size + CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0) FROM storage_objects WHERE target_id=t.id)>=t.budget_bytes FROM storage_classes c JOIN storage_targets t ON t.id=c.target_id WHERE c.name=$1")
            .bind(category).fetch_optional(&mut *conn).await?;
        let (state, evidence) = match &row {
            None => ("not_configured", "not_assigned"),
            Some((_, true)) => ("unavailable", "budget_exhausted"),
            Some(_) => ("not_checked", "assignment_only"),
        };
        checks.push(
            json!({"component":"storage","category":category,"state":state,"evidence":evidence,
            "last_checked_at":row.map(|row| row.0.0)}),
        );
    }
    if engines {
        let cipher: Option<String> =
            sqlx::query_scalar("SELECT config_cipher FROM providers WHERE user_id=$1")
                .bind(user)
                .fetch_optional(&mut *conn)
                .await?;
        let cfg = crate::file_storage::config(cipher.as_deref())?;
        let configured =
            !crate::provider::text(&cfg, "model").is_empty() && !crate::provider::anonymous(&cfg);
        checks.push(json!({"component":"text_engine","state":if configured {"configured"} else {"not_configured"},
            "evidence":"account_configuration_only","inference":"not_tested"}));
    }
    call.request.actor_role().await?;
    if plan["speech"] == true {
        for (component, ready) in [
            ("speech_recognition", crate::media_catalog::speech_ready()),
            ("speech_output", crate::media_catalog::voice_ready()),
        ] {
            let (state, evidence) = if ready {
                ("ready", "binary_and_model_size")
            } else {
                ("unavailable", "binary_or_model_missing")
            };
            checks.push(
                json!({"component":component,"state":state,"evidence":evidence,"local":true,
                "inference":"not_tested","integrity":"not_checked"}),
            );
        }
    }
    let origin = std::env::var("LUMEN_ORIGIN").unwrap_or_default();
    let origin = origin.trim_end_matches('/');
    for check in &mut checks {
        if !matches!(
            check["state"].as_str(),
            Some("not_configured" | "unavailable")
        ) {
            continue;
        }
        let (message, setup): (String, &str) = match check["component"].as_str() {
            Some("text_engine") => (
                "Für dein Konto ist noch kein Textmodell ausgewählt.".into(),
                "?app=settings&section=provider",
            ),
            Some("worker") => (
                "Der Server-Worker meldet sich gerade nicht. Die Serververwaltung kann seinen Zustand prüfen.".into(),
                "?app=settings&section=administration",
            ),
            Some("storage") => (
                format!(
                    "{} Die Serververwaltung kann den Speicher einrichten.",
                    if check["state"] == "not_configured" {
                        "Für diesen Datenbereich ist kein Speicherziel zugewiesen."
                    } else {
                        "Das zugewiesene Speicherbudget ist ausgeschöpft."
                    }
                ),
                "?app=settings&section=storage",
            ),
            Some(component @ ("speech_recognition" | "speech_output")) => (
                format!(
                    "{} Die Serververwaltung kann die fehlenden Komponenten in Audio Studio prüfen.",
                    if component == "speech_recognition" {
                        "Die lokale Spracherkennung ist nicht bereit."
                    } else {
                        "Die lokale Sprachausgabe ist nicht bereit."
                    }
                ),
                "?app=media",
            ),
            _ => continue,
        };
        check["message"] = json!(message);
        check["setup_url"] = json!(format!("{origin}/{setup}"));
    }
    Ok(json!({"scope":"server","app":app,"checked_at":checked.0,"checks":checks}))
}

async fn devices(call: &mut ToolCall) -> Result<Value, ApiError> {
    let user = call.request.session.id;
    let conn = call.request.registry().await?;
    let mut rows = crate::device_management::managed_of(conn, user).await?;
    if let Some(device) = caller(call) {
        if !capable(call, "device_control") {
            rows.retain(|row| row["id"] == device.to_string());
        }
    } else {
        // Mobile entries are sign-ins, not proof of online presence.
        let conn = call.request.registry().await?;
        let sessions: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',device_id,'created',created,'expires',expires,'name','Lumen Mobile','kind','mobile','status','signed_in','owned',true,'last_seen',NULL,'operations','[]'::jsonb) FROM sessions WHERE user_id=$1 AND mobile_id IS NOT NULL AND expires>now() ORDER BY expires DESC")
            .bind(user).fetch_all(conn).await?;
        rows.extend(sessions.into_iter().map(|row| row.0));
    }
    call.request.actor_role().await?;
    Ok(json!(rows))
}

pub(crate) async fn execute(
    _db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let arguments = call.arguments.clone();
    let parse = |value: Value| serde_json::from_value::<Identity>(value).map_err(|_| invalid());
    let result = match call.name.as_str() {
        "lumen_system_status" => {
            empty(&arguments)?;
            crate::backups_admin::admin::counters()
        }
        "lumen_app_diagnose" => {
            let args: App = serde_json::from_value(arguments).map_err(|_| invalid())?;
            diagnose(call, &args.app).await?
        }
        "lumen_devices_list" => {
            empty(&arguments)?;
            devices(call).await?
        }
        "lumen_backups_status" => {
            empty(&arguments)?;
            let (user, device) = (call.request.session.id, caller(call));
            let conn = call.request.registry().await?;
            let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'last_backup',last_backup,'last_check',last_check,'last_restore',last_restore,'backup_seen',backup_seen) FROM devices WHERE user_id=$1 AND NOT revoked AND ($2::uuid IS NULL OR id=$2) ORDER BY name")
                .bind(user).bind(device).fetch_all(conn).await?;
            json!(rows.into_iter().map(|row| row.0).collect::<Vec<_>>())
        }
        "lumen_desktop_diagnose" => {
            let id = parse(arguments)?.id;
            target(call, id)?;
            let user = call.request.session.id;
            let conn = call.request.registry().await?;
            let rows = crate::device_management::managed_of(conn, user).await?;
            let Some(found) = rows
                .iter()
                .find(|row| row["id"] == id.to_string() && row["owned"] == true)
            else {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Desktop ist nicht für deine Systemabfrage freigegeben.",
                ));
            };
            if found["recently_seen"] != true {
                json!({"state":"unreachable","device_id":id,"last_seen":found["last_seen"]})
            } else {
                let request = operation.ok_or_else(invalid)?;
                crate::device_actions::diagnose_as(
                    &mut call.request,
                    &json!({"request_id":request,"devices":[id]}),
                )
                .await?
            }
        }
        "lumen_desktop_diagnostic_result" | "lumen_desktop_result" => {
            let id = parse(arguments)?.id;
            let result = if call.name == "lumen_desktop_result" {
                match crate::computer_effect::status(call, id).await? {
                    Some(status) => status,
                    None => crate::device_management::status_as(&mut call.request, id).await?,
                }
            } else {
                crate::device_actions::diagnostic_status_as(&mut call.request, id).await?
            };
            for action in result["actions"].as_array().into_iter().flatten() {
                let device = action["device_id"]
                    .as_str()
                    .and_then(|device| device.parse().ok())
                    .ok_or_else(invalid)?;
                target(call, device)?;
            }
            result
        }
        "lumen_desktop_check" => {
            let args: Check = serde_json::from_value(arguments).map_err(|_| invalid())?;
            if !matches!(args.operation.as_str(), "services" | "update-check") {
                return Err(invalid());
            }
            target(call, args.id)?;
            let request = operation.ok_or_else(invalid)?;
            crate::device_management::manage_as(
                &mut call.request,
                &json!({"request_id":request,"devices":[args.id],"operation":args.operation,"revision":null}),
            )
            .await?
        }
        "lumen_desktop_wake" => {
            let id = parse(arguments)?.id;
            target(call, id)?;
            let request = operation.ok_or_else(invalid)?;
            crate::device_actions::wake_as(&mut call.request, id, &json!({"request_id":request}))
                .await?
        }
        _ => return Err(invalid()),
    };
    call.request.actor_role().await?;
    Ok(result)
}
