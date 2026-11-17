//! Immutable project documents, authorized with the conversation and its live source grants.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_output_data::Output,
    project_output_render::{Artifact, markdown},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

pub(crate) struct Prepared {
    pub document: Output,
    pub text: String,
    pub artifact: Artifact,
}
pub(crate) async fn prepare(
    db: &Database,
    task: &Value,
    raw: &str,
    guard: &impl crate::taskexec_engine::Guard,
) -> Result<Option<Prepared>, crate::taskexec_engine::Failure> {
    use crate::taskexec_engine::Failure;
    let id = task["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or(Failure::Other)?;
    let actor = task["actor_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or(Failure::Other)?;
    let mut tx = db.mcp_actor(actor).await?;
    let scope = crate::project_chat::lookup(&mut tx, id)
        .await
        .map_err(crate::taskexec_engine::shown)?;
    let Some(scope) = scope else {
        return Ok(None);
    };
    let Some(format) = scope["metadata"].get("format").filter(|f| !f.is_null()) else {
        return Ok(None);
    };
    let format = serde_json::from_value(format.clone()).map_err(|_| Failure::Other)?;
    let receipts:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('url',result->'url','requested_url',result->'requested_url','source',result->'source','readable',result->>'content_status' IS DISTINCT FROM 'metadata_only' AND (coalesce(result->>'text','')<>'' OR result ? '_image')) FROM assistant_tool_calls WHERE task_id=$1 AND state='completed' AND name IN ('lumen_web_read','lumen_project_source_read')").bind(id).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let web = receipts
        .iter()
        .flat_map(|r| [r.0["url"].as_str(), r.0["requested_url"].as_str()])
        .flatten()
        .map(str::to_owned)
        .collect::<HashSet<_>>();
    let document =
        Output::parse(format, raw, &scope, &web).map_err(|s| Failure::Shown(s.into()))?;
    for source in document
        .header()
        .2
        .iter()
        .map(|c| c.reference())
        .filter(|r| r["kind"] != "web")
    {
        if !receipts.iter().any(|r| {
            r.0["readable"] == true
                && r.0["source"]["kind"] == source["kind"]
                && r.0["source"]["id"] == source["id"]
                && r.0["source"]["revision"] == source["revision"]
        }) {
            return Err(Failure::Shown("Eine zitierte Quelle wurde nicht inhaltlich gelesen. Bitte die Ausarbeitung erneut erstellen.".into()));
        }
    }
    guard.check().await?;
    guard
        .progress("Ausarbeitung wird geprüft und als Datei erstellt …")
        .await?;
    let project = scope["project_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(Failure::Other)?;
    let live = EvidenceGuard {
        db,
        actor,
        project,
        document: &document,
        outer: guard,
    };
    let artifact = crate::project_output_media::render(db, task, &document, &live).await?;
    Ok(Some(Prepared {
        text: markdown(&document),
        document,
        artifact,
    }))
}

/// Check current access while retaining the immutable old evidence. Publication also requires the original revision.
pub(crate) async fn evidence(
    tx: &mut RequestTransaction,
    project: Uuid,
    output: &Output,
    strict: bool,
) -> Result<(), ApiError> {
    let refs = output
        .header()
        .2
        .iter()
        .map(|c| c.reference())
        .filter(|r| r["kind"] != "web")
        .collect::<Vec<_>>();
    let visible = crate::project_tool::source_versions(tx, project, &refs).await?;
    for r in refs {
        let kind = r["kind"].as_str().ok_or_else(invalid)?.to_owned();
        let id = r["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let current = visible.get(&(kind.clone(), id)).copied().ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle der Ausarbeitung ist nicht mehr freigegeben.",
        ))?;
        if strict && r["revision"].as_i64() != Some(i64::from(current)) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Eine Quelle wurde während der Ausarbeitung geändert. Bitte neu erstellen.",
            ));
        }
        crate::project_source::check(
            tx,
            None,
            &crate::project_source::Source {
                id,
                kind,
                revision: json!(current),
            },
            i64::from(current),
        )
        .await?;
    }
    Ok(())
}
struct EvidenceGuard<'a, G> {
    db: &'a Database,
    actor: Uuid,
    project: Uuid,
    document: &'a Output,
    outer: &'a G,
}
impl<G: crate::taskexec_engine::Guard> crate::taskexec_engine::Guard for EvidenceGuard<'_, G> {
    async fn check(&self) -> Result<(), crate::taskexec_engine::Failure> {
        self.outer.check().await?;
        let mut tx = self.db.mcp_actor(self.actor).await?;
        evidence(&mut tx, self.project, self.document, true)
            .await
            .map_err(crate::taskexec_engine::shown)?;
        tx.commit().await?;
        Ok(())
    }
    async fn progress(&self, text: &str) -> Result<(), crate::taskexec_engine::Failure> {
        self.outer.progress(text).await
    }
}

pub(crate) async fn document(tx: &mut RequestTransaction, turn: Uuid) -> Result<Output, ApiError> {
    let value:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT o.document FROM project_outputs o JOIN tasks t ON t.id=o.task_id AND t.generation=o.generation WHERE t.id=$1 AND t.state='completed'").bind(turn).fetch_optional(tx.connection()).await?;
    serde_json::from_value(
        value
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Die Ausarbeitung ist noch nicht verfügbar.",
            ))?
            .0,
    )
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Die gespeicherte Ausarbeitung ist beschädigt.",
        )
    })
}
pub(crate) async fn read(
    State(db): State<Database>,
    Path((project, turn)): Path<(Uuid, Uuid)>,
    Query(query): Query<HashMap<String, String>>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let (task, _) =
        crate::project_file_updates::authorize(&mut tx, db.origin(), project, turn, false).await?;
    let document = document(&mut tx, turn).await?;
    evidence(&mut tx, project, &document, false).await?;
    let collapsed = query
        .get("collapsed")
        .filter(|s| !s.is_empty())
        .map(|s| s.split(',').map(str::to_owned).collect())
        .unwrap_or_default();
    let layout = if let Output::Mindmap(v) = &document {
        Some(crate::project_output_render::layout(&v.content, &collapsed).map_err(|_| invalid())?)
    } else {
        if !collapsed.is_empty() {
            return Err(invalid());
        }
        None
    };
    tx.commit().await?;
    Ok(Json(
        json!({"document":document,"layout":layout,"artifact_id":task["artifact_id"],"content_url":format!("/api/project-collections/{project}/outputs/{turn}/content")}),
    ))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Answers {
    answers: Vec<Option<usize>>,
}
fn grade(output: &Output, answers: &[Option<usize>]) -> Result<Value, ApiError> {
    let Output::Quiz(v) = output else {
        return Err(invalid());
    };
    if answers.len() != v.content.questions.len()
        || answers
            .iter()
            .zip(&v.content.questions)
            .any(|(a, q)| a.is_some_and(|i| i >= q.options.len()))
    {
        return Err(invalid());
    }
    let results=v.content.questions.iter().zip(answers).map(|(q,a)|json!({"correct":q.correct,"answered":a,"passed":*a==Some(q.correct),"explanation":q.explanation,"sources":q.sources})).collect::<Vec<_>>();
    Ok(
        json!({"score":results.iter().filter(|r|r["passed"]==true).count(),"total":results.len(),"results":results}),
    )
}
pub(crate) async fn check(
    State(db): State<Database>,
    Path((project, turn)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Answers = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = crate::project_collections::begin(&db, &headers, &method, &uri).await?;
    crate::project_file_updates::authorize(&mut tx, db.origin(), project, turn, false).await?;
    let output = document(&mut tx, turn).await?;
    evidence(&mut tx, project, &output, false).await?;
    let result = grade(&output, &body.answers)?;
    tx.commit().await?;
    Ok(Json(result))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn grading_rejects_malformed_submissions() {
        let output:Output=serde_json::from_value(json!({"format":"quiz","title":"Test","summary":"Kurz","citations":[],"content":{"questions":[{"question":"A?","options":["A","B"],"correct":1,"explanation":"B","sources":[]}]}})).unwrap();
        assert!(grade(&output, &[]).is_err());
        assert!(grade(&output, &[Some(2)]).is_err());
        assert_eq!(grade(&output, &[Some(1)]).ok().unwrap()["score"], 1);
        assert_eq!(grade(&output, &[None]).ok().unwrap()["score"], 0);
    }
}
