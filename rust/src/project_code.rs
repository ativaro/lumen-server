//! Explicit Code actions keep the to-do, Code revision and private run separate.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    project_collections,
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

fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Code-Aktion wurde geändert. Bitte die Verknüpfung prüfen.",
    )
}
pub(crate) struct CodeTask {
    pub entry: Uuid,
    pub revision: i32,
    pub device: Option<(Uuid, i32)>,
}
impl CodeTask {
    pub(crate) async fn check(
        &self,
        tx: &mut RequestTransaction,
        task: Uuid,
    ) -> Result<bool, ApiError> {
        sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
            .bind(task)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))
    }
    pub(crate) async fn bind(
        &self,
        tx: &mut RequestTransaction,
        task: Uuid,
    ) -> Result<(), ApiError> {
        if let Some((device, revision)) = self.device {
            sqlx::query("SELECT lumen_bind_code_tool_task($1,$2,$3,$4,$5)")
                .bind(task)
                .bind(device)
                .bind(revision)
                .bind(self.entry)
                .bind(self.revision)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        } else {
            self.check(tx, task).await?;
        }
        Ok(())
    }
}
async fn entry(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    write: bool,
) -> Result<(Value, Value, Value, CodeTask), ApiError> {
    if !tx.project_code_access().await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    let sql =
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual'";
    let row: SqlJson<Value> = sqlx::query_scalar(sql)
        .bind(project)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektaufgabe nicht gefunden.",
        ))?;
    let code = row.0["code_entry_id"]
        .as_str()
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst eine Code-Aktion verknüpfen.",
        ))?
        .parse::<Uuid>()
        .map_err(|_| invalid())?;
    let item: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(c) FROM code_library c WHERE id=$1 FOR SHARE")
            .bind(code)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?;
    let item = item.0;
    if item["archived"] == true
        || !matches!(item["kind"].as_str(), Some("tool" | "automation"))
        || item["revision"] != row.0["code_revision"]
    {
        return Err(changed());
    }
    let collection = project_collections::current(tx, project).await?;
    if write && (collection["archived"] == true || collection["role"] == "reader") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt darf keine Aktion starten.",
        ));
    }
    let current: SqlJson<Value> = sqlx::query_scalar(if write {
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual' FOR UPDATE"
    }else{
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual' FOR SHARE"
    })
    .bind(project)
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or_else(changed)?;
    if current.0["code_entry_id"] != row.0["code_entry_id"]
        || current.0["code_revision"] != row.0["code_revision"]
    {
        return Err(changed());
    }
    let device = if let Device::Desktop { id, .. } | Device::Mobile(id) = tx.session.device {
        let revision: i32 = sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,NULL)")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        Some((id, revision))
    } else {
        None
    };
    let proof = CodeTask {
        entry: code,
        revision: item["revision"].as_i64().ok_or_else(invalid)? as i32,
        device,
    };
    Ok((collection, current.0, item, proof))
}
pub(crate) async fn preview(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let (_, todo, code, _) = entry(&mut tx, project, id, false).await?;
    if code["definition"]["flow"]
        .as_str()
        .is_some_and(|s| !s.is_empty())
    {
        return Err(invalid());
    }
    let label = code["definition"]["prompt"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| code["description"].as_str().filter(|s| !s.is_empty()))
        .or_else(|| code["title"].as_str())
        .ok_or_else(invalid)?;
    let result = json!({"title":code["title"],"kind":code["kind"],"labels":[label],"input":format!("{}\n\n{}",todo["title"].as_str().ok_or_else(invalid)?,todo["notes"].as_str().ok_or_else(invalid)?)});
    tx.commit().await?;
    Ok(Json(result))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    revision: i64,
    request_id: Uuid,
}
pub(crate) async fn start(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16000,
        Some(crate::access::Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Start = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.revision > i64::from(i32::MAX) {
        return Err(invalid());
    }
    let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
    let (project_row, todo, code, proof) = entry(&mut tx, project, id, true).await?;
    if todo["revision"] != body.revision || todo["archived"] == true {
        return Err(changed());
    }
    if code["kind"] != "tool" {
        return Err(invalid());
    }
    let goal = code["definition"]["prompt"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(invalid)?;
    let prompt = format!(
        "{goal}\n\nEingabe für diesen Durchlauf:\nProjekt: {} ({project})\nAufgabe: {}\n\n{}",
        project_row["title"].as_str().ok_or_else(invalid)?,
        todo["title"].as_str().ok_or_else(invalid)?,
        todo["notes"].as_str().ok_or_else(invalid)?
    );
    if prompt.chars().count() > 20000 || prompt.contains('\0') {
        return Err(invalid());
    }
    let key = format!(
        "code:{}:{}",
        proof.entry,
        Uuid::new_v5(&id, body.request_id.to_string().as_bytes())
    );
    let task = crate::project_runs::queue(
        &mut tx,
        &prompt,
        &[],
        &json!([]),
        &key,
        db.origin(),
        Some(&proof),
    )
    .await?;
    sqlx::query("UPDATE code_library SET last_used=now(),last_task=$1 WHERE id=$2")
        .bind(task)
        .bind(proof.entry)
        .execute(tx.connection())
        .await?;
    sqlx::query("INSERT INTO project_task_actions(item_id,project_id,user_id,entry_id,kind,run_id) VALUES($1,$2,$3,$4,'task',$5) ON CONFLICT(item_id,user_id) DO UPDATE SET entry_id=excluded.entry_id,kind=excluded.kind,run_id=excluded.run_id").bind(id).bind(project).bind(tx.session.id).bind(proof.entry).bind(task).execute(tx.connection()).await?;
    let run: SqlJson<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(t)-'legacy_receipt_owner'-'photo_background' FROM tasks t WHERE id=$1",
    )
    .bind(task)
    .fetch_one(tx.connection())
    .await?;
    let result = json!({"kind":"task","run":crate::file_read::public(run.0)});
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn result(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let (_, _, _, proof) = entry(&mut tx, project, id, false).await?;
    let task:Option<Uuid>=sqlx::query_scalar("SELECT run_id FROM project_task_actions WHERE item_id=$1 AND user_id=lumen_uid() AND entry_id=$2 AND kind='task'").bind(id).bind(proof.entry).fetch_optional(tx.connection()).await?;
    let task = task.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Kein eigener Durchlauf zugeordnet.",
    ))?;
    proof.check(&mut tx, task).await?;
    let bound = if matches!(tx.session.device, Device::Desktop { .. }) {
        false
    } else {
        crate::task_read::text(&mut tx, task, db.origin()).await?
    };
    let run = crate::task_read::public_row(&mut tx, task, bound).await?;
    tx.commit().await?;
    Ok(Json(json!({"kind":"task","run":run})))
}
