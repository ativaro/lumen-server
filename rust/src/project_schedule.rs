//! Project schedules use the same prepared source plan as an immediate run.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
    project_collections, project_item_edit, project_runs,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
struct Configuration {
    revision: Value,
    #[serde(default = "zero")]
    routine_revision: Value,
    enabled: bool,
}

fn zero() -> Value {
    json!(0)
}

async fn current(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    revision: i64,
    routine_revision: i64,
) -> Result<(Value, Option<Value>), ApiError> {
    project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let item: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(p) FROM project_items p WHERE project_id=$1 AND id=$2")
            .bind(project)
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let item = item
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projekteintrag nicht gefunden.",
        ))?
        .0;
    if item["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    if !matches!(
        item["kind"].as_str(),
        Some("automation" | "analysis" | "research")
    ) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Nur Recherche-, Analyse- und Automation-Aufgaben haben einen Zeitplan.",
        ));
    }
    let routine: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM routines r WHERE project_item_id=$1 FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    if routine
        .as_ref()
        .and_then(|r| r.0["revision"].as_i64())
        .unwrap_or(0)
        != routine_revision
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zeitplan inzwischen geändert. Bitte neu laden.",
        ));
    }
    Ok((item, routine.map(|r| r.0)))
}

pub(crate) async fn configure(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, mut value, slot) =
        crate::notes::input(&db, request, 16 * 1024, scope, "projects").await?;
    value["enabled"] = json!(crate::drive_edit::boolean(&value, "enabled", None)?);
    let body: Configuration = serde_json::from_value(value).map_err(|_| invalid())?;
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    let routine_revision = project_collections::item_revision(&body.routine_revision)?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        project_collections::paired_tasks(&tx,&uri)?;
        // Python never admitted app sessions here; only browsers and paired task devices schedule.
        if !uri.path().starts_with("/bridge/") && tx.session.device != crate::access::Device::Browser {
            return Err(crate::access::Error::Scope.into());
        }
        let (mut item, mut routine) = current(&mut tx, project, id, revision, routine_revision).await?;
        if body.enabled {
            let original = project_runs::plan(&mut tx, project, id, revision, false).await?;
            let (next, _) = match project_item_edit::prepare(&db, tx, (&headers, &method, &uri), &original.sources).await {
                Ok(value) => value,
                Err(error) => return crate::project_source::decoder(error),
            };
            tx = next;
            project_collections::paired_tasks(&tx,&uri)?;
            (item, routine) = current(&mut tx, project, id, revision, routine_revision).await?;
            let final_plan = project_runs::plan(&mut tx, project, id, revision, false).await?;
            if original.snapshot != final_plan.snapshot || original.prompt != final_plan.prompt || original.sources != final_plan.sources {
                return Err(ApiError(StatusCode::CONFLICT, "Der Projektkontext wurde während des Lesens geändert. Bitte neu laden."));
            }
            for source in &final_plan.sources {
                crate::project_source::check(&mut tx, None, &source.source(), project_collections::revision(&source.revision)?).await?;
            }
        }
        if !body.enabled && routine.is_none() {
            tx.commit().await?;
            return Ok(Json(Value::Null).into_response());
        }
        let user = tx.session.id;
        let owner = Owner(user, None).sql();
        let interval = item["interval_minutes"].as_i64().ok_or_else(invalid)? as i32;
        let title = item["title"].as_str().ok_or_else(invalid)?.chars().take(100).collect::<String>();
        let routine_id = if let Some(routine) = &routine {
            routine["id"].as_str().and_then(|v| v.parse::<Uuid>().ok()).ok_or_else(invalid)?
        } else {
            let routine = Uuid::new_v4();
            sqlx::query("INSERT INTO routines(id,data_owner,project_id,user_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,quiet_start,quiet_end,project_item_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,'assistant','','interval',$6,'0 9 * * *','Europe/Zurich',0,0,$7)")
                .bind(routine).bind(&owner).bind(project).bind(user).bind(&title).bind(interval).bind(id).execute(tx.connection()).await?;
            routine
        };
        let saved: SqlJson<Value> = sqlx::query_scalar("UPDATE routines SET enabled=$1,user_id=CASE WHEN $1 THEN $2 ELSE user_id END,data_owner=CASE WHEN $1 THEN $3::text::lumen_data_owner ELSE data_owner END,name=$4,interval_minutes=$5,next_run=now()+make_interval(mins=>$5),revision=revision+1,project_error='' WHERE id=$6 RETURNING jsonb_build_object('project_item_id',project_item_id,'enabled',enabled,'next_run',next_run,'revision',revision,'user_id',user_id,'project_error',project_error)")
            .bind(body.enabled).bind(user).bind(owner).bind(title).bind(interval).bind(routine_id).fetch_one(tx.connection()).await?;
        project_collections::changed(&mut tx, project, id).await?;
        tx.commit().await?;
        Ok(Json(crate::drive::public_row(saved)).into_response())
    }).await
}
