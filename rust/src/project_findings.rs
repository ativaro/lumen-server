//! Findings remain bound to the current personal routine and its selected source versions.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections, project_watch,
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

async fn routine(
    tx: &mut RequestTransaction,
    project: Uuid,
    lock: bool,
) -> Result<Option<Value>, ApiError> {
    let query = if lock {
        "SELECT jsonb_build_object('id',id,'revision',revision,'enabled',enabled,'source_ids',source_ids,'prompt',prompt) FROM routines WHERE project_id=$1 AND user_id=lumen_uid() AND watch_project FOR UPDATE"
    } else {
        "SELECT jsonb_build_object('id',id,'revision',revision,'enabled',enabled,'source_ids',source_ids,'prompt',prompt) FROM routines WHERE project_id=$1 AND user_id=lumen_uid() AND watch_project FOR SHARE"
    };
    Ok(sqlx::query_scalar::<_, SqlJson<Value>>(query)
        .bind(project)
        .fetch_optional(tx.connection())
        .await?
        .map(|row| row.0))
}

pub(crate) async fn list(
    State(db): State<Database>,
    Path(project): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let routine = routine(&mut tx, project, false).await?;
    project_collections::current(&mut tx, project).await?;
    let Some(routine) = routine.filter(|r| r["enabled"] == true) else {
        return Ok(Json(json!([])));
    };
    let id = routine["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f)||jsonb_build_object('watch_snapshot',t.watch_snapshot,'routine_revision',t.routine_revision) FROM routine_findings f JOIN tasks t ON t.id=f.task_id WHERE f.routine_id=$1 AND f.active ORDER BY f.updated DESC LIMIT 5").bind(id).fetch_all(tx.connection()).await?;
    let Some(first) = rows.first() else {
        return Ok(Json(json!([])));
    };
    if rows.iter().any(|r| {
        r.0["routine_revision"] != routine["revision"]
            || r.0["watch_snapshot"] != first.0["watch_snapshot"]
    }) {
        return Ok(Json(json!([])));
    }
    if let Err(error) = project_watch::validate_snapshot(
        &db,
        &mut tx,
        Some(project),
        &routine,
        &first.0["watch_snapshot"],
    )
    .await
    {
        if error.0.is_client_error() {
            return Ok(Json(json!([])));
        }
        return Err(error);
    }
    let rows = rows
        .into_iter()
        .map(|row| {
            let mut value = crate::drive::public_row(row);
            if let Some(fields) = value.as_object_mut() {
                for key in ["data_owner", "watch_snapshot", "routine_revision"] {
                    fields.remove(key);
                }
            }
            value
        })
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(rows)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Action {
    key: String,
    revision: Value,
    feedback: Option<String>,
    title: Option<String>,
    #[serde(default)]
    notes: String,
}

async fn current(
    db: &Database,
    tx: &mut RequestTransaction,
    project: Uuid,
    routine: &Value,
    identity: Uuid,
    body: &Action,
) -> Result<Value, ApiError> {
    if routine["id"] != json!(identity) || routine["enabled"] != true {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Vorschlag nicht verfügbar.",
        ));
    }
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(f)||jsonb_build_object('watch_snapshot',t.watch_snapshot,'routine_revision',t.routine_revision,'context_revision',t.context_revision) FROM routine_findings f JOIN tasks t ON t.id=f.task_id WHERE f.routine_id=$1 AND f.key=$2 AND f.active FOR UPDATE OF f").bind(identity).bind(&body.key).fetch_optional(tx.connection()).await?;
    let row = row
        .filter(|r| {
            r.0["revision"].as_i64() == project_collections::revision(&body.revision).ok()
                && r.0["routine_revision"] == routine["revision"]
        })
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag inzwischen geändert. Bitte neu laden.",
        ))?
        .0;
    project_watch::validate_snapshot(db, tx, Some(project), routine, &row["watch_snapshot"])
        .await
        .map_err(|error| {
            if error.0.is_client_error() {
                ApiError(
                    StatusCode::CONFLICT,
                    "Quellen inzwischen geändert. Bitte die nächste Prüfung abwarten.",
                )
            } else {
                error
            }
        })?;
    Ok(row)
}

pub(crate) async fn act(
    State(db): State<Database>,
    Path((project, identity)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let task = uri.path().ends_with("/task");
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        64 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Action = serde_json::from_value(value).map_err(|_| invalid())?;
    project_collections::revision(&body.revision)?;
    if body.key.is_empty()
        || body.key.chars().count() > 160
        || body.key.contains('\0')
        || body.notes.chars().count() > 12000
        || body.notes.contains('\0')
    {
        return Err(invalid());
    }
    if task {
        if body.feedback.is_some() || body.title.is_none() {
            return Err(invalid());
        }
    } else if body.title.is_some()
        || !body.notes.is_empty()
        || !matches!(
            body.feedback.as_deref(),
            Some("open" | "done" | "dismissed" | "later")
        )
    {
        return Err(invalid());
    }
    let title = body
        .title
        .as_deref()
        .map(project_collections::title)
        .transpose()?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        let routine=routine(&mut tx,project,true).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Vorschlag nicht verfügbar."))?;
        project_collections::writable(&mut tx,project).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("project:{project}")).execute(tx.connection()).await?;
        let result=if task {
            let id=Uuid::new_v5(&identity,format!("finding:{}",body.key).as_bytes());
            let existing:Option<bool>=sqlx::query_scalar("SELECT i.archived FROM project_items i JOIN events e ON e.project_id=i.project_id AND e.kind='project.suggestion-task' AND e.payload->>'item_id'=i.id::text WHERE i.project_id=$1 AND i.id=$2 LIMIT 1").bind(project).bind(id).fetch_optional(tx.connection()).await?;
            if let Some(archived)=existing {
                if archived {return Err(ApiError(StatusCode::CONFLICT,"Die übernommene Aufgabe liegt im Papierkorb. Bitte dort wiederherstellen."))}
                json!({"id":id,"created":false})
            } else {
                let finding=current(&db,&mut tx,project,&routine,identity,&body).await?;
                let occupied:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_items WHERE id=$1)").bind(id).fetch_one(tx.connection()).await?;
                if occupied {return Err(ApiError(StatusCode::CONFLICT,"Diese Eintrags-ID ist bereits vergeben."))}
                crate::project_items::insert(&mut tx,project,&crate::project_items::Create{id,parent_id:project,kind:"manual".into(),title:title.ok_or_else(invalid)?}).await?;
                sqlx::query("UPDATE project_items SET notes=$2 WHERE id=$1").bind(id).bind(&body.notes).execute(tx.connection()).await?;
                let payload=tx.event_payload(json!({"item_id":id,"source_task":finding["task_id"],"source_revision":finding["context_revision"],"key":body.key}));
                sqlx::query("INSERT INTO events(project_id,kind,payload) VALUES($1,'project.suggestion-task',$2)").bind(project).bind(SqlJson(payload)).execute(tx.connection()).await?;
                json!({"id":id,"created":true})
            }
        } else {
            current(&db,&mut tx,project,&routine,identity,&body).await?;
            let later=body.feedback.as_deref()==Some("later");
            let feedback=if later {"open"} else {body.feedback.as_deref().ok_or_else(invalid)?};
            let row:SqlJson<Value>=sqlx::query_scalar("UPDATE routine_findings SET feedback=$3,snoozed_until=CASE WHEN $4 THEN clock_timestamp()+interval '1 hour' ELSE NULL END,revision=revision+1 WHERE routine_id=$1 AND key=$2 RETURNING jsonb_build_object('key',key,'feedback',feedback,'snoozed_until',snoozed_until,'revision',revision)").bind(identity).bind(&body.key).bind(feedback).bind(later).fetch_one(tx.connection()).await?;
            sqlx::query("WITH states AS (SELECT bool_and(feedback!='open') AS resolved,CASE WHEN bool_and(feedback!='open' OR snoozed_until IS NOT NULL) THEN min(snoozed_until) FILTER (WHERE feedback='open') ELSE NULL END AS deferred FROM routine_findings WHERE routine_id=$1 AND active HAVING count(*)>0) UPDATE notifications SET resolved=states.resolved,snoozed_until=states.deferred FROM states WHERE task_id IN (SELECT task_id FROM routine_findings WHERE routine_id=$1)").bind(identity).execute(tx.connection()).await?;
            crate::file_read::public(row.0)
        };
        tx.commit().await?;Ok(result)
    }).await.map(Json)
}
