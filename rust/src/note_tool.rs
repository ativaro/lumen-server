//! AI note access is narrower than the human Notes app and checks the whole audience.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    id: Uuid,
}

pub(crate) async fn read(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    read_note(call, args.id).await
}
async fn read_note(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    let result:Option<(SqlJson<Value>,bool)>=sqlx::query_as(r#"
        SELECT jsonb_build_object('id',id,'title',title,'body',left(body,16000),'revision',revision),
          NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient
            WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(d.data_owner) allowed WHERE allowed.user_id=recipient.user_id))
        FROM documents d WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted
    "#).bind(id).bind(&call.destination).fetch_optional(call.request.connection()).await?;
    let (result, allowed) = result.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Notiz nicht für Lumen freigegeben.",
    ))?;
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    Ok(result.0)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    id: Uuid,
    revision: i64,
    title: String,
    body: String,
    #[serde(default)]
    reason: String,
    #[serde(default)]
    manual_review: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Connections {
    id: Uuid,
    revision: i64,
    targets: Vec<Uuid>,
    reason: String,
}

async fn audience(call: &mut ToolCall, source: &str, destination: &str) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner) IS NOT NULL AND lumen_data_role($2::text::lumen_data_owner) IS NOT NULL AND NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) allowed WHERE allowed.user_id=recipient.user_id))")
        .bind(source).bind(destination).fetch_one(call.request.connection()).await?)
}

pub(crate) async fn propose(call: &mut ToolCall) -> Result<Value, ApiError> {
    use crate::file_upload::Owner;
    use serde_json::json;
    use sqlx::Row;
    let (edit, targets) = if call.name == "lumen_notes_propose_connections" {
        let args: Connections =
            serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
        if args.targets.is_empty()
            || args.targets.len() > 8
            || args.reason.is_empty()
            || args.reason.chars().count() > 2000
        {
            return Err(invalid());
        }
        let source = read_note(call, args.id).await?;
        let mut links = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for target in &args.targets {
            if !seen.insert(*target) {
                continue;
            }
            let target = read_note(call, *target).await?;
            let url = format!("/?document={}", target["id"].as_str().ok_or_else(invalid)?);
            if !source["body"].as_str().unwrap_or("").contains(&url) {
                let title = target["title"]
                    .as_str()
                    .unwrap_or("")
                    .replace('\\', "\\\\")
                    .replace('[', "\\[")
                    .replace(']', "\\]")
                    .replace('\n', " ");
                links.push(format!("- [{title}]({url})"));
            }
        }
        if links.is_empty() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Verknüpfungen bestehen bereits.",
            ));
        }
        (
            Edit {
                id: args.id,
                revision: args.revision,
                title: source["title"].as_str().unwrap_or("").into(),
                body: format!(
                    "{}\n\n{}",
                    source["body"]
                        .as_str()
                        .unwrap_or("")
                        .trim_end_matches(crate::note_unicode::whitespace),
                    links.join("\n")
                ),
                reason: args.reason,
                manual_review: true,
            },
            args.targets,
        )
    } else {
        (
            serde_json::from_value::<Edit>(call.arguments.clone()).map_err(|_| invalid())?,
            vec![],
        )
    };
    if edit.revision < 1
        || edit.title.is_empty()
        || edit.title.chars().count() > 200
        || edit.body.chars().count() > 16000
        || edit.reason.chars().count() > 2000
        || edit.title.contains('\0')
        || edit.body.contains('\0')
    {
        return Err(invalid());
    }
    let task = call.task_id().ok_or_else(invalid)?;
    let source=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='note' AND NOT deleted").bind(edit.id).fetch_optional(call.request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Freigegebener Eintrag nicht gefunden."))?;
    let owner = Owner::row(&source)?;
    let destination = call.destination.clone();
    if !audience(call, &owner.sql(), &destination).await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    let expanded = !audience(call, &destination, &owner.sql()).await?;
    // Same quota fence as the API; no task-row upgrade across the existing caller's read fence.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{task}"))
        .execute(call.request.connection())
        .await?;
    let destination_owner=sqlx::query("SELECT (o).user_id AS owner,(o).project_id AS project FROM (SELECT $1::text::lumen_data_owner o) d").bind(&destination).fetch_one(call.request.connection()).await?;
    let destination_owner = Owner::row(&destination_owner)?;
    for key in std::collections::BTreeSet::from([owner.key(), destination_owner.key()]) {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{key}"))
            .execute(call.request.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(call.request.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, "Dieser Bereich ist nicht freigegeben."))?;
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM proposals WHERE task_id=$1")
        .bind(task)
        .fetch_one(call.request.connection())
        .await?;
    if count >= 10 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal zehn Änderungsvorschläge pro Auftrag.",
        ));
    }
    let before:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('title',title,'body',body,'revision',revision,'kind',kind,'source_task',source_task,'ai_allowed',ai_allowed,'confirmed',confirmed) FROM documents WHERE id=$1 AND kind='note' AND NOT deleted AND data_owner=$2::text::lumen_data_owner").bind(edit.id).bind(owner.sql()).fetch_optional(call.request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Freigegebener Eintrag nicht gefunden."))?;
    let mut before = before.0;
    if before["ai_allowed"] != true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Eintrag ist nicht für Lumen freigegeben.",
        ));
    }
    if before["revision"] != edit.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Notiz inzwischen geändert. Aktuelle Fassung laden.",
        ));
    }
    if edit.manual_review || !targets.is_empty() || !edit.reason.is_empty() || expanded {
        let mut saved = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for target in targets {
            if !seen.insert(target) {
                continue;
            }
            let row=sqlx::query("SELECT data_owner::text AS owner,jsonb_build_object('id',id,'title',title,'revision',revision) AS target FROM documents WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted").bind(target).fetch_optional(call.request.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Verknüpfungsziel fehlt oder ist nicht freigegeben."))?;
            let target_owner: String = row.try_get("owner")?;
            if target == edit.id {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Verknüpfungsziel fehlt oder ist nicht freigegeben.",
                ));
            }
            if !audience(call, &target_owner, &destination).await?
                || !audience(call, &target_owner, &owner.sql()).await?
            {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
                ));
            }
            saved.push(row.try_get::<SqlJson<Value>, _>("target")?.0);
        }
        before["review"] = json!({"reason":edit.reason,"manual":edit.manual_review || !saved.is_empty() || expanded,"targets":saved,"audience_expanded":expanded});
    }
    let id = Uuid::new_v4();
    let actor = call.request.session.id;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,memory_meta,operation) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,'{}','remember') RETURNING to_jsonb(proposals)")
        .bind(id).bind(task).bind(destination).bind(actor).bind(edit.id).bind(edit.revision).bind(edit.title).bind(edit.body).bind(SqlJson(before)).fetch_one(call.request.connection()).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(destination_owner.key())
        .execute(call.request.connection())
        .await?;
    crate::drive_edit::event(
        &mut call.request,
        &destination_owner,
        "proposal.created",
        json!({"id":id,"task_id":task}),
    )
    .await?;
    Ok(crate::file_read::public(row.0))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
}
pub(crate) async fn search(call: &mut ToolCall) -> Result<Value, ApiError> {
    use crate::{file_upload::Owner, memory_rank::Ranking};
    use serde_json::json;
    use std::collections::HashMap;
    let args: Search = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.query.chars().count() > 200 || !(0..=5000).contains(&args.offset) {
        return Err(invalid());
    }
    let boundaries=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)").fetch_all(call.request.connection()).await?;
    for row in boundaries {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(Owner::row(&row)?.key())
            .execute(call.request.connection())
            .await?;
    }
    let owners = call.file_owners().await?;
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM documents WHERE kind='note' AND ai_allowed AND NOT deleted AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND ($1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT value::lumen_data_owner FROM unnest($1::text[]) AS value)))")
        .bind(owners.as_ref()).fetch_one(call.request.connection()).await?;
    if count > 5000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Gedächtnissuche ist auf 5000 aktive Erinnerungen begrenzt.",
        ));
    }
    let actor = call.request.session.id;
    let mut ranking = Ranking::new(&args.query);
    let mut model = Vec::new();
    let mut budget = 64000usize;
    let mut after = None::<Uuid>;
    loop {
        let rows:Vec<(Uuid,String,String,i32,f64)>=sqlx::query_as("SELECT id,title,left(body,20000),revision,extract(epoch from updated)::double precision FROM documents WHERE kind='note' AND ai_allowed AND NOT deleted AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND ($1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT value::lumen_data_owner FROM unnest($1::text[]) AS value))) AND ($2::uuid IS NULL OR id>$2) ORDER BY id LIMIT 50")
            .bind(owners.as_ref()).bind(after).fetch_all(call.request.connection()).await?;
        let more = rows.len() == 50;
        after = rows.last().map(|r| r.0);
        let query = args.query.clone();
        (ranking,model,budget)=tokio::task::spawn_blocking(move || {
            for (id,title,text,revision,updated) in rows {
                ranking.push(id,i64::from(revision),&title,&text,updated);
                budget=budget.saturating_add(title.len()+text.len()+1000);
                if budget<=16*1024*1024 && !query.trim_matches(crate::note_unicode::whitespace).is_empty() {
                    model.push(json!({"id":id,"title":title,"text":text,"revision":revision.to_string(),"boundary":actor.to_string(),"kind":"note","allowed":true,"updated":updated}));
                } else {model.clear();}
            }
            (ranking,model,budget)
        }).await.map_err(|_|ApiError(StatusCode::INTERNAL_SERVER_ERROR,"Notizsuche konnte nicht verarbeitet werden."))?;
        if !more {
            break;
        }
    }
    let (scores, excerpts) = if model.is_empty() {
        (HashMap::new(), HashMap::new())
    } else {
        crate::memory_model::retrieve(actor, &args.query, model).await
    };
    let offset = args.offset as usize;
    let (ranking, selected) = tokio::task::spawn_blocking(move || {
        let selected = ranking
            .ordered(&scores)
            .into_iter()
            .skip(offset)
            .take(50)
            .collect::<Vec<_>>();
        (ranking, selected)
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notizsuche konnte nicht verarbeitet werden.",
        )
    })?;
    let ids: Vec<_> = selected.iter().map(|i| ranking.rows[*i].id).collect();
    let snippet_ids: Vec<_> = ids
        .iter()
        .filter(|id| excerpts.keys().any(|(key, _)| key == *id))
        .copied()
        .collect();
    let rows:Vec<(Uuid,SqlJson<Value>,Option<String>)>=sqlx::query_as("SELECT id,jsonb_build_object('id',id,'title',title,'revision',revision,'collection',collection,'updated',updated),CASE WHEN id=ANY($2) THEN body ELSE NULL END FROM documents WHERE id=ANY($1) AND kind='note' AND ai_allowed AND NOT deleted")
        .bind(&ids).bind(&snippet_ids).fetch_all(call.request.connection()).await?;
    let allowed = call.file_owners().await?;
    if allowed != owners {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Der Leserkreis hat sich während der Suche geändert.",
        ));
    }
    let mut rows: HashMap<_, _> = rows
        .into_iter()
        .map(|(id, value, body)| (id, (value.0, body)))
        .collect();
    let result = tokio::task::spawn_blocking(move || {
        use caseless::Caseless;
        let mut result = Vec::new();
        for i in selected {
            let entry = &ranking.rows[i];
            if let Some((row, body)) = rows.remove(&entry.id) {
                if row["revision"] != entry.revision {
                    continue;
                }
                let mut row = crate::file_read::public(row);
                if let Some(snippet) = excerpts
                    .get(&(entry.id, entry.revision))
                    .filter(|v| !v.is_empty())
                {
                    let contains = body
                        .as_ref()
                        .map(|v| {
                            v.chars().default_case_fold().collect::<String>().contains(
                                &args
                                    .query
                                    .trim_matches(crate::note_unicode::whitespace)
                                    .chars()
                                    .default_case_fold()
                                    .collect::<String>(),
                            )
                        })
                        .unwrap_or(entry.literal_body);
                    if !contains {
                        row["excerpt"] = json!(snippet);
                    }
                }
                result.push(row);
            }
        }
        Value::Array(result)
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notizsuche konnte nicht verarbeitet werden.",
        )
    })?;
    Ok(result)
}
