//! Transfer a read-only watcher check without retaining a foreign transaction during publication.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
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
        let row=sqlx::query("SELECT t.watch_snapshot,r.id,r.user_id,r.enabled,r.revision,t.routine_revision,r.project_id,r.preparation,r.source_ids FROM tasks t LEFT JOIN routines r ON r.id=t.routine_id WHERE t.id=$1")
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
    pub async fn stamp(&self, call: &mut ToolCall) -> Result<String, ApiError> {
        let mut values = vec![
            json!({"routine":self.routine,"revision":self.revision,"project":self.project,"sources":self.sources,"preparation":self.preparation,"snapshot":self.snapshot}),
        ];
        values.push(rows(call,"SELECT key AS sort_key,jsonb_build_array(key,feedback,snoozed_until) AS value FROM routine_findings WHERE routine_id=ANY($1)",&[self.routine]).await?);
        if let Some(project) = self.project {
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,owner_id,title,lumen_data_role(ROW(owner_id,id)::lumen_data_owner)) AS value FROM project_collections WHERE id=ANY($1)",&[project]).await?);
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,revision,archived) AS value FROM project_items WHERE project_id=ANY($1)",&[project]).await?);
        }
        if !self.local.is_empty() {
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,data_owner,kind,revision,ai_allowed,deleted,lumen_data_role(data_owner)) AS value FROM documents WHERE id=ANY($1)",&self.local).await?);
            values.push(rows(call,"SELECT a.id::text||':'||coalesce(f.id::text,'') AS sort_key,jsonb_build_array(a.id,a.data_owner,a.family,a.purpose,a.trashed,f.id,f.version,f.sha256,f.purpose,f.trashed,lumen_data_role(a.data_owner)) AS value FROM files a LEFT JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner AND f.current WHERE a.id=ANY($1)",&self.local).await?);
        }
        if !self.tasks.is_empty() {
            values.push(rows(call,"SELECT id::text AS sort_key,to_jsonb(t) AS value FROM inbox_tasks t WHERE id=ANY($1)",&self.tasks).await?);
        }
        if !self.calendars.is_empty() {
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,owner_id,revision,archived,lumen_calendar_role(id)) AS value FROM inbox_calendars WHERE id=ANY($1)",&self.calendars).await?);
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,revision) AS value FROM inbox_calendar_events WHERE calendar_id=ANY($1)",&self.calendars).await?);
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,account_id,account_revision,active,writable,content_revision,rights_known) AS value FROM calendar_external_collections WHERE id=ANY($1)",&self.calendars).await?);
            values.push(rows(call,"SELECT a.id::text AS sort_key,jsonb_build_array(a.id,a.revision,a.revoked,a.config_cipher) AS value FROM calendar_accounts a JOIN calendar_external_collections c ON c.account_id=a.id WHERE c.id=ANY($1)",&self.calendars).await?);
        }
        if !self.accounts.is_empty() {
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,user_id,revision,revoked,imap_target,config_cipher) AS value FROM mail_accounts WHERE id=ANY($1)",&self.accounts).await?);
            values.push(targets(call, &self.accounts).await?);
            let messages = self.snapshot["external"]
                .as_array()
                .into_iter()
                .flatten()
                .flat_map(|s| s["entries"].as_array().into_iter().flatten())
                .filter_map(|v| v["id"].as_str().and_then(|v| Uuid::parse_str(v).ok()))
                .collect::<Vec<_>>();
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,account_id,folder,validity,uid,metadata) AS value FROM inbox_message_states WHERE id=ANY($1)",&messages).await?);
        }
        if !self.services.is_empty() {
            values.push(rows(call,"SELECT id::text AS sort_key,jsonb_build_array(id,user_id,data_owner,origin,revision,revoked,config_cipher) AS value FROM service_access WHERE id=ANY($1)",&self.services).await?);
            values.push(authority(call).await?);
        }
        Ok(
            Sha256::digest(serde_json::to_vec(&values).map_err(|_| invalid())?)
                .iter()
                .map(|v| format!("{v:02x}"))
                .collect(),
        )
    }
}
async fn authority(call: &mut ToolCall) -> Result<Value, ApiError> {
    let actor = call.request.session.id;
    sqlx::query("RESET ROLE")
        .execute(call.request.connection())
        .await?;
    let result=async {
        let sessions=sqlx::query("SELECT token_hash,device_id,expires>clock_timestamp() AS active FROM sessions WHERE user_id=$1 ORDER BY token_hash").bind(actor).fetch_all(call.request.connection()).await?;
        let devices=sqlx::query("SELECT id,permissions_revision,capabilities,revoked FROM devices WHERE user_id=$1 ORDER BY id").bind(actor).fetch_all(call.request.connection()).await?;
        let mut values=vec![];
        for r in sessions {values.push(json!([r.try_get::<String,_>("token_hash")?,r.try_get::<Option<Uuid>,_>("device_id")?,r.try_get::<bool,_>("active")?]));}
        for r in devices {values.push(json!([r.try_get::<Uuid,_>("id")?,r.try_get::<i32,_>("permissions_revision")?,r.try_get::<Vec<String>,_>("capabilities")?,r.try_get::<bool,_>("revoked")?]));}
        Ok::<_,sqlx::Error>(json!(Sha256::digest(serde_json::to_vec(&values).expect("scalar JSON")).iter().map(|v|format!("{v:02x}")).collect::<String>()))
    }.await;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(call.request.connection())
        .await?;
    Ok(result?)
}
async fn targets(call: &mut ToolCall, accounts: &[Uuid]) -> Result<Value, ApiError> {
    // Target configuration is operator-only; hash only the authenticated actor's selected targets.
    let actor = call.request.session.id;
    sqlx::query("RESET ROLE")
        .execute(call.request.connection())
        .await?;
    let rows=sqlx::query("SELECT t.id,to_jsonb(t)::text AS value FROM mail_targets t WHERE EXISTS(SELECT 1 FROM mail_accounts a WHERE a.imap_target=t.id AND a.id=ANY($1) AND a.user_id=$2) ORDER BY t.id FOR SHARE")
        .bind(accounts).bind(actor).fetch_all(call.request.connection()).await;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(call.request.connection())
        .await?;
    let mut hash = Sha256::new();
    for row in rows? {
        let value: String = row.try_get("value")?;
        hash.update(value.as_bytes());
        hash.update([0]);
    }
    Ok(json!(
        hash.finalize()
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect::<String>()
    ))
}
async fn rows(call: &mut ToolCall, query: &'static str, ids: &[Uuid]) -> Result<Value, ApiError> {
    let mut statement = sqlx::QueryBuilder::new(
        "SELECT encode(sha256(convert_to(coalesce(jsonb_agg(value ORDER BY sort_key)::text,'[]'),'UTF8')),'hex') FROM (",
    );
    statement.push(query).push(") q");
    let value: String = statement
        .build_query_scalar()
        .bind(ids)
        .fetch_one(call.request.connection())
        .await?;
    Ok(Value::String(value))
}
