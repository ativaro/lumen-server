//! Every followup retains its project boundary; new files need an explicit decision.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
    project_collections,
    task_sources::Source,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die gewählte Projektquelle wurde geändert oder entzogen.",
);
fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Diese Quelle gehört nicht zum freigegebenen Projektkontext.",
    )
}
fn project(scope: &Value) -> Result<Uuid, ApiError> {
    scope["project_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}

/// Who else reads what a task's conversation produces.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Readers {
    Nobody,
    /// A project conversation, whose result goes into the project.
    Project,
    /// A question that stands in this chat, asked of Lumen there (`chat_runs`).
    Chat(Uuid),
    /// The same in a chat where a guest from outside reads along: nothing of a project may go there.
    Guests(Uuid),
}
impl Readers {
    /// A guest may see neither the content nor the title of an item lent to Lumen.
    pub(crate) fn may_read_lent(self) -> bool {
        !matches!(self, Self::Guests(_))
    }

    /// Whether anyone besides the person reads it.
    pub(crate) fn others(self) -> bool {
        match self {
            Self::Nobody => false,
            Self::Project | Self::Chat(_) | Self::Guests(_) => true,
        }
    }

    /// Where others read, only tools that carry nothing of the person's own (`shared` in the contract) are
    /// offered and answer; the chat tools (`chat`) serve a question in a chat as well, for that chat alone.
    /// A guest is in no project: of the `shared` tools those that read one (capability `projects`) are shut.
    pub(crate) fn allows(self, tool: &str) -> bool {
        match self {
            Self::Nobody => true,
            Self::Project => crate::tool_contract::shared(tool),
            // The two note tools open nothing there but a note the chat lets the asking person write
            // (`chat_note::only_in_run`); a wake set there starts only on a time or on that chat, and comes back under
            // the question with the same limits (`wake::publish`).
            Self::Chat(_) => {
                crate::tool_contract::shared(tool)
                    || crate::tool_contract::chat(tool)
                    || matches!(
                        tool,
                        "lumen_notes_read" | "lumen_notes_propose_edit" | "lumen_wake"
                    )
            }
            Self::Guests(_) => {
                crate::tool_contract::chat(tool)
                    || crate::tool_contract::get(tool).is_ok_and(|spec| {
                        spec["shared"] == true && spec["capability"] != "projects"
                    })
            }
        }
    }
}

pub(crate) async fn readers(tx: &mut RequestTransaction, task: Uuid) -> Result<Readers, ApiError> {
    let (project, chat): (bool, Option<Uuid>) = sqlx::query_as(
        "SELECT EXISTS(SELECT 1 FROM project_chat_contexts WHERE task_id=$1),(SELECT chat_id FROM chat_runs WHERE task_id=$1 AND message_id IS NOT NULL)",
    )
    .bind(task)
    .fetch_one(tx.connection())
    .await?;
    Ok(match chat {
        _ if project => Readers::Project,
        Some(chat) => chat_readers(tx, chat).await?,
        None => Readers::Nobody,
    })
}

/// Known before a public question has a task, and checked again whenever its tools read.
pub(crate) async fn chat_readers(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Readers, ApiError> {
    let guests = crate::chat_guests::reading_along(tx, chat).await?;
    Ok(if guests.is_empty() {
        Readers::Chat(chat)
    } else {
        Readers::Guests(chat)
    })
}

/// Whether others read what this task's conversation produces.
pub(crate) async fn shared(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(readers(tx, task).await?.others())
}

pub(crate) async fn lookup(
    tx: &mut RequestTransaction,
    parent: Uuid,
) -> Result<Option<Value>, ApiError> {
    Ok(sqlx::query_scalar::<_, Json<Value>>(
        "SELECT to_jsonb(p) FROM project_chat_contexts p WHERE task_id=$1",
    )
    .bind(parent)
    .fetch_optional(tx.connection())
    .await?
    .map(|v| v.0))
}

/// A source of the conversation as it stands, held for this change (`project_tool::standing`).
async fn held(
    tx: &mut RequestTransaction,
    id: Uuid,
    kind: &str,
    revision: &Value,
) -> Result<Value, ApiError> {
    let given = revision.as_i64().ok_or_else(invalid)?;
    let source = crate::project_source::Source {
        id,
        kind: kind.to_owned(),
        revision: revision.clone(),
    };
    crate::project_source::hold(tx, None, &source, (kind != "note").then_some(given)).await
}

pub(crate) async fn inputs(
    tx: &mut RequestTransaction,
    parent: Uuid,
    origin: &str,
    refs: &[Source],
) -> Result<Option<Value>, ApiError> {
    let Some(scope) = lookup(tx, parent).await? else {
        return Ok(None);
    };
    let id = project(&scope)?;
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|v| !v.iter().any(|s| s == "projects"))
    {
        return Err(crate::access::Error::Scope.into());
    }
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,'projects')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    project_collections::editable_or_current(tx, id).await?;
    sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
        .bind(parent)
        .bind(origin)
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let sources = scope["sources"].as_array().ok_or_else(invalid)?;
    let mut versions = None;
    for source in refs {
        if source.mode != "reference" {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Projektgespräche erlauben nur widerrufbare Quellenverweise.",
            ));
        }
        let previous = sources
            .iter()
            .find(|s| s["id"] == json!(source.id) && s["kind"] == source.kind);
        if source.kind == "file" && previous.is_none_or(|s| s["request_only"] == true) {
            if versions.is_none() {
                versions =
                    Some(crate::project_file_updates::versions(tx, origin, id, parent).await?);
            }
            if !versions.as_ref().unwrap().iter().any(|s| {
                s["id"] == json!(source.id)
                    && s["revision"] == source.revision
                    && s["choice"] != "skip"
            }) {
                return Err(denied());
            }
        } else if previous.is_none_or(|s| s["eligible"] != true) {
            return Err(denied());
        }
        let value = json!({"id":source.id,"kind":source.kind,"revision":source.revision});
        let visible =
            crate::project_tool::source_versions(tx, id, std::slice::from_ref(&value)).await?;
        crate::project_tool::standing(&visible, &source.kind, source.id, &source.revision)
            .ok_or(CHANGED)?;
        held(tx, source.id, &source.kind, &source.revision).await?;
    }
    Ok(Some(scope))
}

pub(crate) async fn prepared(
    tx: &mut RequestTransaction,
    refs: &[Source],
) -> Result<Value, ApiError> {
    let mut values = vec![];
    for source in refs {
        let row = held(tx, source.id, &source.kind, &source.revision).await?;
        let (title, revision) = if source.kind == "file" {
            ("name", "version")
        } else {
            ("title", "revision")
        };
        values.push(json!({"id":source.id,"kind":source.kind,"revision":row[revision],"mode":"reference","title":row[title]}));
    }
    Ok(json!(values))
}

pub(crate) async fn inherit(
    tx: &mut RequestTransaction,
    id: Uuid,
    parent: &Value,
    refs: &[Source],
    origin: &str,
    rerun: bool,
) -> Result<(), ApiError> {
    if lookup(tx, id).await?.is_some() {
        return Ok(());
    }
    let project = project(parent)?;
    let current = project_collections::editable_or_current(tx, project).await?;
    let conversation: Uuid = sqlx::query_scalar("SELECT conversation_id FROM tasks WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    for source in refs.iter().filter(|s| s.kind == "file") {
        sqlx::query("INSERT INTO project_chat_file_choices(conversation_id,actor_id,file_id,revision,choice) VALUES($1,$2,$3,$4,'include') ON CONFLICT(conversation_id,actor_id,file_id,revision) DO UPDATE SET choice='include'").bind(conversation).bind(tx.session.id).bind(source.id).bind(source.revision.as_i64().ok_or_else(invalid)? as i32).execute(tx.connection()).await?;
    }
    let selected = parent["selected"] == true;
    let mut chosen = parent["sources"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter(|s| s["request_only"] != true)
        .cloned()
        .collect::<Vec<_>>();
    let files = chosen
        .iter()
        .filter(|s| s["kind"] == "file")
        .filter_map(|s| s["id"].as_str()?.parse::<Uuid>().ok())
        .chain(refs.iter().filter(|s| s.kind == "file").map(|s| s.id))
        .collect::<Vec<_>>();
    let families: Vec<(Uuid, String, Uuid)> =
        sqlx::query_as("SELECT id,data_owner::text,family FROM files WHERE id=ANY($1)")
            .bind(files)
            .fetch_all(tx.connection())
            .await?;
    let family = |id: Uuid| families.iter().find(|r| r.0 == id).map(|r| (&r.1, r.2));
    for source in &mut chosen {
        let old: Uuid = source["id"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .ok_or_else(invalid)?;
        if let Some(new) = refs.iter().find(|r| {
            (source["kind"] == r.kind && old == r.id)
                || (source["kind"] == "file"
                    && r.kind == "file"
                    && family(old).is_some()
                    && family(old) == family(r.id))
        }) {
            source["id"] = json!(new.id);
            source["revision"] = new.revision.clone();
        }
    }
    let root = id == conversation;
    let changed = root
        || chosen
            != parent["sources"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .filter(|s| s["request_only"] != true)
                .cloned()
                .collect::<Vec<_>>();
    let mut initial = Value::Null;
    // A follow-up of "all except …" keeps the same sources out, a left-out file in every version.
    let left: Vec<crate::project_questions::Excluded> =
        serde_json::from_value(parent["metadata"]["excluded"].clone()).unwrap_or_default();
    let excluded = crate::project_questions::excluded(tx, &left, true).await?;
    let mut sources = if !selected || changed {
        let page = crate::project_questions::page(tx, project, 0, 5000).await?;
        if !page["next_offset"].is_null() {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 5.000 Projektquellen pro Gespräch.",
            ));
        }
        let rows = page["items"].as_array().ok_or_else(invalid)?;
        if root && selected {
            initial = json!(
                rows.iter()
                    .filter(|r| r["kind"] == "file" && r["eligible"] == true)
                    .filter_map(|r| Some((r["id"].as_str()?.to_owned(), r["revision"].clone())))
                    .collect::<serde_json::Map<_, _>>()
            );
        }
        if selected {
            chosen
                .iter()
                .map(|s| {
                    rows.iter()
                        .find(|r| {
                            r["id"] == s["id"]
                                && r["kind"] == s["kind"]
                                && (s["kind"] == "note" || r["revision"] == s["revision"])
                                && r["eligible"] == true
                        })
                        .map(crate::project_questions::kept)
                        .ok_or(CHANGED)
                })
                .collect::<Result<Vec<_>, _>>()?
        } else {
            rows.iter()
                .filter(|s| {
                    s["id"] != json!(conversation)
                        && !crate::project_questions::left_out(&excluded, s)
                })
                .map(crate::project_questions::kept)
                .collect()
        }
    } else {
        let visible = crate::project_tool::source_versions(tx, project, &chosen).await?;
        for source in &mut chosen {
            let source_id: Uuid = source["id"]
                .as_str()
                .and_then(|s| s.parse().ok())
                .ok_or_else(invalid)?;
            let kind = source["kind"].as_str().ok_or_else(invalid)?;
            let now = crate::project_tool::standing(&visible, kind, source_id, &source["revision"])
                .filter(|_| source["eligible"] == true)
                .ok_or(CHANGED)?;
            held(tx, source_id, kind, &source["revision"])
                .await
                .map_err(|e| {
                    if matches!(
                        e.0,
                        StatusCode::FORBIDDEN | StatusCode::NOT_FOUND | StatusCode::CONFLICT
                    ) {
                        CHANGED
                    } else {
                        e
                    }
                })?;
            source["revision"] = json!(now);
        }
        chosen
    };
    // Query against the persisted parent until this turn's scope has been inserted.
    let previous: Uuid = parent["task_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let updates = if root {
        vec![]
    } else {
        crate::project_file_updates::versions(tx, origin, project, previous).await?
    };
    if selected {
        for update in updates.iter().filter(|v| v["choice"] == "include") {
            if !sources.iter().any(|s| s["id"] == update["id"]) {
                sources.push(json!({"id":update["id"],"kind":"file","revision":update["revision"],"title":update["title"],"eligible":true,"reason":""}));
            }
        }
    }
    sources.retain(|s| {
        !updates
            .iter()
            .any(|u| s["kind"] == "file" && s["id"] == u["id"] && u["choice"] == "skip")
    });
    for source in &mut sources {
        if updates.iter().any(|u| {
            source["kind"] == "file"
                && source["id"] == u["id"]
                && u["read"] != true
                && u["choice"] != "include"
        }) {
            source["request_only"] = json!(true);
        }
    }
    // Only a new conversation becomes a source; a follow-up keeps a removal as source.
    if root
        && matches!(current["role"].as_str(), Some("manager" | "editor"))
        && current["archived"] != true
    {
        let linked=sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,'conversation',$2) ON CONFLICT DO NOTHING").bind(project).bind(conversation).execute(tx.connection()).await?.rows_affected()>0;
        if linked {
            sqlx::query(
                "UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1",
            )
            .bind(project)
            .execute(tx.connection())
            .await?;
            project_collections::changed(tx, project, project).await?;
        }
    }
    let current = project_collections::current(tx, project).await?;
    let mut metadata = json!({"title":current["title"],"notes":current["notes"],"purpose":parent["metadata"]["purpose"].as_str().unwrap_or("conversation")});
    if !rerun
        && matches!(
            parent["metadata"]["format"].as_str(),
            Some("gaps" | "explainer")
        )
    {
        metadata["purpose"] = json!("conversation");
    } else if !parent["metadata"]["format"].is_null() {
        metadata["format"] = parent["metadata"]["format"].clone();
        metadata["length"] = parent["metadata"]["length"].clone();
    }
    // A follow-up keeps a narrowed choice of web links and drops what was unlinked meanwhile.
    let kept = selected.then(|| {
        parent["metadata"]["web_links"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|link| link["id"].as_str()?.parse::<Uuid>().ok())
            .collect::<Vec<_>>()
    });
    let mut links = crate::project_links::readable(tx, project, kept.as_deref()).await?;
    links.retain(|link| {
        !excluded.contains(&(
            "url".to_owned(),
            link["id"].as_str().unwrap_or_default().to_owned(),
        ))
    });
    if !left.is_empty() {
        metadata["excluded"] = json!(left);
    }
    if !links.is_empty() {
        metadata["web_links"] = json!(links);
    }
    if rerun && parent["metadata"]["format"] == "living" {
        for key in ["previous_output", "living_root"] {
            if let Some(value) = parent["metadata"].get(key) {
                metadata[key] = value.clone();
            }
        }
    }
    sqlx::query("INSERT INTO project_chat_contexts(task_id,project_id,project_revision,metadata,sources,selected,initial_files) VALUES($1,$2,$3,$4,$5,$6,$7)").bind(id).bind(project).bind(current["revision"].as_i64().ok_or_else(invalid)? as i32).bind(Json(metadata)).bind(Json(sources)).bind(selected).bind((!initial.is_null()).then_some(Json(initial))).execute(tx.connection()).await?;
    if let Device::Desktop { id: device, .. } = tx.session.device {
        let revision: i32 = sqlx::query_scalar("SELECT lumen_lock_project_chat_device($1,NULL)")
            .bind(device)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        sqlx::query("SELECT lumen_bind_project_chat_task($1,$2,$3,$4)")
            .bind(id)
            .bind(device)
            .bind(revision)
            .bind(origin)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::Readers;

    #[test]
    fn a_guest_narrows_what_a_chat_question_reaches_and_no_other_rights_change() {
        let chat = uuid::Uuid::nil();
        let mut guest = Vec::new();
        for name in crate::tool_contract::names() {
            // Every `shared` tool answers everyone else, so asking the rule for them changes nothing there.
            if crate::tool_contract::shared(name) {
                for readers in [Readers::Nobody, Readers::Project, Readers::Chat(chat)] {
                    assert!(readers.allows(name), "{name}");
                }
            }
            if Readers::Guests(chat).allows(name) {
                guest.push(name);
            }
        }
        guest.sort_unstable();
        // Written out so that a new tool a guest would read along with is looked at here.
        assert_eq!(
            guest,
            [
                "lumen_chat_read",
                "lumen_chat_write",
                "lumen_conversation_read",
                "lumen_wait",
                "lumen_web_read",
                "lumen_web_search",
            ]
        );
    }
}
