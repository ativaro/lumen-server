//! Detail-only provenance. All joins use task and source identities. The client
//! receives neither retained text nor internal identifiers from these receipts.
use super::*;
use std::collections::{BTreeMap, BTreeSet};

fn id(value: &Value) -> Option<Uuid> {
    value.as_str()?.parse().ok()
}
fn area(tx: &RequestTransaction, name: &str) -> bool {
    matches!(tx.session.device, Device::Browser)
        || tx.session.capabilities.iter().any(|a| a == name)
}

async fn readable(tx: &mut RequestTransaction, task: Uuid, origin: &str) -> Result<bool, ApiError> {
    sqlx::query("SAVEPOINT source_reader")
        .execute(tx.connection())
        .await?;
    let allowed = match task_read::result_area(tx, task, origin, "tasks").await {
        Ok(_) => true,
        Err(e)
            if matches!(
                e.0,
                StatusCode::FORBIDDEN | StatusCode::NOT_FOUND | StatusCode::CONFLICT
            ) =>
        {
            sqlx::query("ROLLBACK TO SAVEPOINT source_reader")
                .execute(tx.connection())
                .await?;
            false
        }
        Err(e) => return Err(e),
    };
    sqlx::query("RELEASE SAVEPOINT source_reader")
        .execute(tx.connection())
        .await?;
    Ok(allowed)
}

#[derive(Default)]
struct Sources {
    selected: Value,
    used: Vec<Value>,
    active: bool,
    confirmed: bool,
}
impl Sources {
    fn start(row: &Value) -> Self {
        let proof = &row["proof"];
        let confirmed = proof["task"] == row["id"]
            && proof["session"].as_str().is_some_and(|s| !s.is_empty())
            && proof["session"] == row["session"]
            && proof["generation"]
                .as_i64()
                .is_some_and(|n| n > 0 && Some(n) <= row["generation"].as_i64())
            && proof["selection"] == row["selection"]
            && proof["confirmed"] == true;
        let mut used = vec![];
        if confirmed {
            for item in proof["items"].as_array().into_iter().flatten() {
                let mut source = item.clone();
                source["nachweis"] = match item["delivery"].as_str() {
                    Some("text") => json!("start"),
                    Some("excerpt") => json!("auszug"),
                    _ => continue,
                };
                used.push(source);
            }
        }
        Self {
            selected: row["selection"].clone(),
            used,
            confirmed,
            active: matches!(
                row["state"].as_str(),
                Some("running" | "queued" | "waiting_approval" | "paused")
            ),
        }
    }

    fn receipt(&mut self, row: &Value, browser: bool) {
        let result = &row["result"];
        let revisions = &row["refs"];
        // A list of hits is not a set of read documents.
        let action = match row["name"].as_str() {
            Some("lumen_web_search") => Some("web"),
            Some("lumen_notes_search" | "lumen_memory_list" | "lumen_files_search") => {
                Some("suche")
            }
            Some("lumen_inbox_read" | "lumen_inbox_thread" | "lumen_inbox_search") => Some("mail"),
            Some("lumen_infrastructure_run" | "lumen_house_read") => Some("system"),
            _ => None,
        };
        if let Some(action) = action {
            if browser || action == "web" {
                self.used.push(json!({"kind":action,"nachweis":"aktion"}));
            }
            return;
        }
        if matches!(
            row["name"].as_str(),
            Some("lumen_files_read" | "lumen_files_describe")
        ) && let (Some(file), Some(version)) = (id(&result["file"]), result["version"].as_i64())
            && result["content"] == true
        {
            self.used
                .push(json!({"kind":"file","id":file,"revision":version,"nachweis":"werkzeug"}));
        }
        for (key, revision) in revisions.as_object().into_iter().flatten() {
            if let Ok(doc) = key.parse::<Uuid>()
                && revision.is_number()
                && result["id"] == *key
                && result["revision"] == *revision
                && result["content"] == true
            {
                self.used.push(
                    json!({"kind":"context","id":doc,"revision":revision,"nachweis":"werkzeug"}),
                );
            }
            if key == "_conversation" && result["content"] == true {
                for item in revision.as_array().into_iter().flatten() {
                    self.used.push(json!({"kind":"conversation","id":item["id"],"revision":item["revision"],"nachweis":"werkzeug"}));
                }
            }
        }
    }
    fn render(self, visible: &BTreeMap<(String, Uuid), Value>) -> Value {
        let show = |item: &Value| -> Option<Value> {
            if item["nachweis"] == "aktion" {
                return Some(item.clone());
            }
            let key = (item["kind"].as_str()?.to_owned(), id(&item["id"])?);
            let row = visible.get(&key)?;
            let revision = item["revision"].as_i64()?;
            let changed = row["revision"] != revision;
            let mut value = json!({"kind":row["kind"],"revision":revision,"changed":changed});
            if !changed {
                value["title"] = row["title"].clone()
            }
            if item["nachweis"].is_string() {
                value["nachweis"] = item["nachweis"].clone()
            }
            Some(value)
        };
        let selection = if self.selected.is_null() {
            json!("geerbt")
        } else {
            json!(
                self.selected
                    .as_array()
                    .and_then(|values| values.iter().map(show).collect::<Option<Vec<_>>>())
            )
        };
        let mut seen = BTreeSet::new();
        let used: Vec<_> = self
            .used
            .iter()
            .filter(|item| {
                seen.insert((
                    item["kind"].to_string(),
                    item["id"].to_string(),
                    item["revision"].to_string(),
                    item["nachweis"].to_string(),
                ))
            })
            .filter_map(show)
            .collect();
        json!({"auswahl":selection,"verwendet":used,"stand":if self.active{"offen"}else if self.confirmed{"belegt"}else{"unvollständig"},"start":self.confirmed})
    }
}

/// Read all receipts of the displayed parts together. Only the full detail endpoint
/// needs the record; a list, notification, or tool history never carries it.
pub(crate) async fn attach(
    tx: &mut RequestTransaction,
    row: &mut Value,
    origin: &str,
) -> Result<(), ApiError> {
    let mut ids = vec![];
    if task_read::part(row) {
        ids.push(id(&row["id"]).ok_or_else(invalid)?);
    }
    if let Some(parts) = row["parts"].as_array_mut() {
        for part in std::mem::take(parts) {
            let task = id(&part["id"]).ok_or_else(invalid)?;
            if readable(tx, task, origin).await? {
                ids.push(task);
                parts.push(part);
            }
        }
    }
    if ids.is_empty() {
        return Ok(());
    }
    let starts:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'selection',quellen,'generation',generation,'session',engine_session,'state',state,'proof',engine_trace->'source_start') FROM tasks t WHERE id=ANY($1) AND lumen_awaited(t) AND actor_id=lumen_uid() AND NOT conversation_deleted")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let mut sources = BTreeMap::new();
    for SqlJson(start) in starts {
        sources.insert(
            id(&start["id"]).ok_or_else(invalid)?,
            Sources::start(&start),
        );
    }
    let calls:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT task_id,jsonb_build_object('name',name,'refs',source_revisions,'result',jsonb_build_object(
        'id',result->'id','revision',result->'revision','file',result#>'{evidence,file_id}','version',result#>'{evidence,version}','read',result#>'{evidence,revision}',
        'content',coalesce(length(coalesce(result->>'body',result->>'text',result->>'prompt',result->>'result')),0)>0))
        FROM assistant_tool_calls WHERE task_id=ANY($1) AND state='completed' AND finished IS NOT NULL AND result IS NOT NULL AND error IS NULL
        AND result->>'uncertain' IS DISTINCT FROM 'true' AND result->>'isError' IS DISTINCT FROM 'true' AND result->>'error' IS NULL ORDER BY created,id")
        .bind(&ids).fetch_all(tx.connection()).await?;
    for (task, SqlJson(call)) in calls {
        if let Some(record) = sources.get_mut(&task)
            && record.selected.is_null()
        {
            record.receipt(&call, matches!(tx.session.device, Device::Browser));
            if call["refs"]
                .as_object()
                .is_some_and(|refs| refs.keys().any(|k| k.starts_with("project-source:")))
                && area(tx, "projects")
                && let Some(scope) = crate::project_chat::lookup(tx, task).await?
                && let Some(project) = id(&scope["project_id"])
            {
                let selected: Vec<_> = scope["sources"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|s| {
                        let Some(key) = id(&s["id"]) else {
                            return false;
                        };
                        let kind = s["kind"].as_str().unwrap_or("");
                        s["eligible"] == true
                            && s["request_only"] != true
                            && s["revision"].is_number()
                            && call["refs"][format!("project-source:{kind}:{key}")] == s["revision"]
                    })
                    .cloned()
                    .collect();
                if !selected.is_empty() && sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1 AND NOT archived AND lumen_collection_role(id) IS NOT NULL)").bind(project).fetch_one(tx.connection()).await? {
                    let versions=crate::project_tool::source_versions(tx,project,&selected).await?;
                    for source in selected {
                        let kind=source["kind"].as_str().ok_or_else(invalid)?;
                        let key=id(&source["id"]).ok_or_else(invalid)?;
                        if versions.contains_key(&(kind.to_owned(),key)) {
                            // A note is read as it stands, not in the version the conversation began with.
                            let read=&call["result"]["read"];
                            let revision=if kind=="note" && read.is_number() {read} else {&source["revision"]};
                            record.used.push(json!({"kind":kind,"id":key,"revision":revision,"nachweis":"projekt"}));
                        }
                    }
                }
            }
        }
    }
    let mut docs = BTreeSet::new();
    let mut files = BTreeSet::new();
    let mut turns = BTreeSet::new();
    for record in sources.values() {
        for item in record
            .selected
            .as_array()
            .into_iter()
            .flatten()
            .chain(&record.used)
        {
            let Some(identity) = id(&item["id"]) else {
                continue;
            };
            match item["kind"].as_str() {
                Some("context" | "note") => docs.insert(identity),
                Some("file") => files.insert(identity),
                Some("conversation") => turns.insert(identity),
                _ => continue,
            };
        }
    }
    let mut visible = BTreeMap::new();
    if !docs.is_empty() {
        let prefs = crate::memory_preferences::load(tx).await?;
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind',kind,'revision',revision,'title',title) FROM documents
            WHERE id=ANY($1) AND NOT deleted AND ((kind='note' AND ai_allowed) OR (kind='memory' AND confirmed AND $2 AND ($3 OR memory_meta->>'kind' IS DISTINCT FROM 'solution')) OR kind='project') FOR SHARE")
            .bind(docs.into_iter().collect::<Vec<_>>()).bind(prefs["enabled"]==true).bind(prefs["solutions"]==true).fetch_all(tx.connection()).await?;
        for SqlJson(doc) in rows {
            let key = id(&doc["id"]).ok_or_else(invalid)?;
            let required = match doc["kind"].as_str() {
                Some("memory")
                    if !area(tx, "memory_sync")
                        && !matches!(tx.session.device, Device::Browser) =>
                {
                    continue;
                }
                Some("memory") => "memory",
                Some("note") => "notes",
                _ => "projects",
            };
            if area(tx, required) {
                if doc["kind"] == "note" {
                    visible.insert(("note".to_owned(), key), doc.clone());
                }
                visible.insert(("context".to_owned(), key), doc);
            }
        }
    }
    for key in turns {
        if readable(tx,key,origin).await? && let Some(SqlJson(turn))=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('kind','conversation','title',title,'revision',context_revision) FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'")
            .bind(key).fetch_optional(tx.connection()).await?{
            visible.insert(("conversation".to_owned(),key),turn);
        }
    }
    for key in files {
        sqlx::query("SAVEPOINT source_file")
            .execute(tx.connection())
            .await?;
        let read = async {
            crate::file_read::authorize(tx, key, false).await?;
            let binding = crate::file_read::binding(tx, key).await?;
            crate::file_read::file(tx, key, binding, origin).await
        }
        .await;
        match read {
            Ok((file, _)) if file["trashed"] == false => {
                visible.insert(
                    ("file".to_owned(), key),
                    json!({"kind":"file","title":file["name"],"revision":file["version"]}),
                );
            }
            Ok(_) => (),
            Err(e) if e.0.is_client_error() => {
                sqlx::query("ROLLBACK TO SAVEPOINT source_file")
                    .execute(tx.connection())
                    .await?;
            }
            Err(e) => return Err(e),
        }
        sqlx::query("RELEASE SAVEPOINT source_file")
            .execute(tx.connection())
            .await?;
    }
    let mut fill = |part: &mut Value| {
        if let Some(record) = id(&part["id"]).and_then(|id| sources.remove(&id)) {
            part["quellen"] = record.render(&visible);
        }
    };
    fill(row);
    for part in row["parts"].as_array_mut().into_iter().flatten() {
        fill(part);
    }
    Ok(())
}
