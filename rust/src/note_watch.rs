//! Source fences and preparation identity for atomic native observation writes.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Quellen oder Freigaben wurden während der Vorbereitung geändert. Bitte erneut prüfen.",
);
pub(crate) struct Watch {
    pub routine: Uuid,
    pub revision: i32,
    pub project: Option<Uuid>,
    pub preparation: Value,
    pub snapshot: Value,
    sources: Value,
    prompt: String,
    local: Vec<Uuid>,
    calendars: Vec<Uuid>,
    accounts: Vec<Uuid>,
    tasks: Vec<Uuid>,
    services: Vec<Uuid>,
}
fn identities(value: &Value, key: &str) -> Result<Uuid, ApiError> {
    value[key]
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)
}
impl Watch {
    pub fn permits_mail(&self, arguments: &Value) -> bool {
        self.preparation["mail_drafts"] == true
            && self.sources.as_array().is_some_and(|sources| {
                sources.iter().any(|source| {
                    if source["kind"] != "inbox" || source["account_id"] != arguments["account_id"]
                    {
                        return false;
                    }
                    let identity = Uuid::new_v5(
                        &Uuid::NAMESPACE_URL,
                        format!("lumen:project-watch:{}", source).as_bytes(),
                    )
                    .to_string();
                    self.snapshot["external"]
                        .as_array()
                        .is_some_and(|external| {
                            external.iter().any(|item| {
                                item["id"] == identity
                                    && item["entries"].as_array().is_some_and(|entries| {
                                        entries.iter().any(|entry| {
                                            entry["id"].is_string()
                                                && entry["id"] == arguments["source_id"]
                                        })
                                    })
                            })
                        })
                })
            })
    }

    pub async fn load(call: &mut ToolCall) -> Result<Option<Self>, ApiError> {
        let task = call.task_id().ok_or_else(invalid)?;
        let row=sqlx::query("SELECT t.watch_snapshot,r.id,r.user_id,r.enabled,r.revision,t.routine_revision,r.project_id,r.preparation,r.source_ids,r.prompt FROM tasks t LEFT JOIN routines r ON r.id=t.routine_id WHERE t.id=$1")
            .bind(task).fetch_one(call.request.connection()).await?;
        let snapshot: Option<SqlJson<Value>> = row.try_get("watch_snapshot")?;
        let Some(SqlJson(snapshot)) =
            snapshot.filter(|v| !v.0.is_null() && v.0.as_object().is_none_or(|v| !v.is_empty()))
        else {
            return Ok(None);
        };
        if row.try_get::<Option<bool>, _>("enabled")? != Some(true)
            || row.try_get::<Option<Uuid>, _>("user_id")? != Some(call.request.session.id)
            || row.try_get::<Option<i32>, _>("revision")?
                != row.try_get::<Option<i32>, _>("routine_revision")?
        {
            return Err(CHANGED);
        }
        let SqlJson(sources): SqlJson<Value> = row.try_get("source_ids")?;
        let SqlJson(preparation): SqlJson<Value> = row.try_get("preparation")?;
        let mut result = Self {
            routine: row.try_get("id")?,
            revision: row.try_get("revision")?,
            project: row.try_get("project_id")?,
            snapshot,
            preparation,
            sources,
            prompt: row.try_get("prompt")?,
            local: vec![],
            calendars: vec![],
            accounts: vec![],
            tasks: vec![],
            services: vec![],
        };
        let list = result.sources.as_array().ok_or_else(invalid)?;
        if list.len() > 100 {
            return Err(invalid());
        }
        for source in list {
            if let Some(value) = source.as_str() {
                result
                    .local
                    .push(Uuid::parse_str(value).map_err(|_| invalid())?);
                continue;
            }
            match source["kind"].as_str() {
                Some("inbox") => result.accounts.push(identities(source, "account_id")?),
                Some("calendar") => result.calendars.push(identities(source, "calendar_id")?),
                Some("inbox_task") => result.tasks.push(identities(source, "task_id")?),
                Some("mcp") => result.services.push(identities(source, "connection_id")?),
                _ => return Err(invalid()),
            }
        }
        Ok(Some(result))
    }
    pub async fn lock(&self, call: &mut ToolCall) -> Result<(), ApiError> {
        // Project first, then external sources, then sorted content owners; readers use this order too.
        if let Some(project) = self.project {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("project:{project}"))
                .execute(call.request.connection())
                .await?;
        }
        for id in BTreeSet::from_iter(self.calendars.iter()) {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("shared-calendar:{id}"))
                .execute(call.request.connection())
                .await?;
        }
        if !self.accounts.is_empty() {
            sqlx::query("SELECT id FROM mail_accounts WHERE id=ANY($1) ORDER BY id FOR SHARE")
                .bind(&self.accounts)
                .fetch_all(call.request.connection())
                .await?;
        }
        if !self.tasks.is_empty() {
            sqlx::query("SELECT lumen_lock_inbox_task(NULL)")
                .execute(call.request.connection())
                .await?;
            sqlx::query("SELECT id FROM inbox_tasks WHERE id=ANY($1) ORDER BY id FOR SHARE")
                .bind(&self.tasks)
                .fetch_all(call.request.connection())
                .await?;
        }
        sqlx::query("SELECT key FROM routine_findings WHERE routine_id=$1 ORDER BY key FOR SHARE")
            .bind(self.routine)
            .fetch_all(call.request.connection())
            .await?;
        if !self.calendars.is_empty() {
            sqlx::query("SELECT a.id FROM calendar_accounts a WHERE EXISTS(SELECT 1 FROM calendar_external_collections c WHERE c.account_id=a.id AND c.id=ANY($1)) ORDER BY a.id FOR SHARE").bind(&self.calendars).fetch_all(call.request.connection()).await?;
        }
        if !self.services.is_empty() {
            sqlx::query("SELECT id FROM service_access WHERE id=ANY($1) ORDER BY id FOR SHARE")
                .bind(&self.services)
                .fetch_all(call.request.connection())
                .await?;
            let actor = call.request.session.id;
            sqlx::query("RESET ROLE")
                .execute(call.request.connection())
                .await?;
            let locked=async {
                sqlx::query("SELECT token_hash FROM sessions WHERE user_id=$1 ORDER BY token_hash FOR SHARE").bind(actor).fetch_all(call.request.connection()).await?;
                sqlx::query("SELECT id FROM devices WHERE user_id=$1 ORDER BY id FOR SHARE").bind(actor).fetch_all(call.request.connection()).await?;
                Ok::<_,sqlx::Error>(())
            }.await;
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(call.request.connection())
                .await?;
            locked?;
        }
        let rows=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=ANY($1) UNION SELECT (data_owner).user_id,(data_owner).project_id FROM files WHERE id=ANY($1)").bind(&self.local).fetch_all(call.request.connection()).await?;
        let mut owners = BTreeMap::new();
        let own = Owner(call.request.session.id, None);
        owners.insert(own.key(), own);
        for row in rows {
            let owner = Owner::row(&row)?;
            owners.insert(owner.key(), owner);
        }
        if let Some(project) = self.project
            && let Some(user) = sqlx::query_scalar::<_, Uuid>(
                "SELECT owner_id FROM project_collections WHERE id=$1",
            )
            .bind(project)
            .fetch_optional(call.request.connection())
            .await?
        {
            let owner = Owner(user, Some(project));
            owners.insert(owner.key(), owner);
        }
        for key in owners.keys() {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("memory-sync:{key}"))
                .execute(call.request.connection())
                .await?;
        }
        for owner in owners.values() {
            sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,false)")
                .bind(owner.sql())
                .execute(call.request.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, CHANGED.1))?;
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(owner.key())
                .execute(call.request.connection())
                .await?;
        }
        Ok(())
    }
    pub async fn validate(
        &self,
        db: &crate::access::Database,
        call: &mut ToolCall,
    ) -> Result<(), ApiError> {
        crate::project_watch::validate_snapshot(
            db,
            &mut call.request,
            self.project,
            &json!({"source_ids":self.sources,"prompt":self.prompt}),
            &self.snapshot,
        )
        .await
    }
    pub async fn operation(&self, call: &mut ToolCall) -> Result<Uuid, ApiError> {
        let revision:Option<String>=sqlx::query_scalar("SELECT payload->>'preparation_revision' FROM events WHERE data_owner=ROW($1,NULL)::lumen_data_owner AND kind='observation.rescheduled' AND payload->>'id'=$2 AND payload->>'revision'=$3 ORDER BY id DESC LIMIT 1")
            .bind(call.request.session.id).bind(self.routine.to_string()).bind(self.revision.to_string()).fetch_optional(call.request.connection()).await?.flatten();
        let revision = revision.unwrap_or_else(|| self.revision.to_string());
        let fingerprint =
            crate::file_upload::python_digest(&crate::file_upload::python_json(&self.snapshot));
        let source = if call.name == "lumen_inbox_draft" {
            call.arguments["source_id"].as_str().unwrap_or("None")
        } else {
            "None"
        };
        Ok(Uuid::new_v5(
            &self.routine,
            format!("{revision}:{}:{source}:{fingerprint}", call.name).as_bytes(),
        ))
    }
}
