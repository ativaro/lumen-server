//! One ranking path for authorized notes and memories; vectors never grant access.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use lumen_memory::Ranking;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kind {
    Note,
    Memory,
}
impl Kind {
    fn name(self) -> &'static str {
        if self == Self::Note { "note" } else { "memory" }
    }
}
#[derive(Clone, Copy)]
pub(crate) enum Shape {
    Metadata,
    Context,
    Prompt,
    Human,
}
pub(crate) struct Selection<'a> {
    pub query: &'a str,
    pub offset: usize,
    pub limit: usize,
    pub category: Option<&'a str>,
    pub shape: Shape,
}
pub(crate) struct Matches {
    pub rows: Vec<Value>,
    pub mode: String,
}

fn category_matches(meta: &Value, category: Option<&str>) -> bool {
    let kind = meta["kind"].as_str().unwrap_or("fact");
    match category {
        None => true,
        Some("profile") => {
            matches!(kind, "fact" | "preference" | "decision")
                && meta["scope"].as_str().unwrap_or("global") == "global"
        }
        Some("correction") => meta["correction"] == true,
        Some(other) => kind == other,
    }
}
fn failure() -> ApiError {
    ApiError(
        StatusCode::INTERNAL_SERVER_ERROR,
        "Die Suche konnte nicht verarbeitet werden.",
    )
}

#[derive(Deserialize)]
struct GeneralQuery {
    q: String,
}
pub(crate) async fn general(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    // Python authorized the session before validating the query.
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    crate::code_content_preferences::browser(&tx)?;
    let Query(query) = Query::<GeneralQuery>::try_from_uri(&uri).map_err(|_| invalid())?;
    if !(2..=200).contains(&query.q.chars().count()) {
        return Err(invalid());
    }
    let pattern = format!("%{}%", query.q);
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM (SELECT id,title,kind FROM documents WHERE NOT deleted AND (title ILIKE $1 OR body ILIKE $1) UNION ALL SELECT id,name AS title,'file' AS kind FROM files WHERE purpose='user' AND current AND NOT trashed AND name ILIKE $1 LIMIT 8) r")
        .bind(pattern).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|row| row.0).collect::<Vec<_>>()
    )))
}

/// The rows a search may rank, as its transaction read them.
struct Candidates {
    preferences: Value,
    ranking: Ranking<(Uuid, i64)>,
    metadata: HashMap<Uuid, Value>,
    model: Vec<Value>,
}

/// The shared locks a search reads under, and the memory settings it reads with.
async fn fence(tx: &mut RequestTransaction, kind: Kind) -> Result<Value, ApiError> {
    let actor = tx.session.id;
    if kind == Kind::Memory {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(format!("memory-preferences:{actor}"))
            .execute(tx.connection())
            .await?;
    }
    let preferences = crate::memory_preferences::load(tx).await?;
    let boundaries=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)").fetch_all(tx.connection()).await?;
    for row in boundaries {
        sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
            .bind(Owner::row(&row)?.key())
            .execute(tx.connection())
            .await?;
    }
    Ok(preferences)
}

const FILTER: &str = "kind=$1 AND NOT deleted AND (CASE WHEN kind='memory' THEN confirmed AND ($2 OR memory_meta->>'kind' IS DISTINCT FROM 'solution') ELSE ai_allowed END) AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND ($3::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT value::lumen_data_owner FROM unnest($3::text[]) AS value)))";

/// `None` while the memory is switched off.
async fn candidates(
    tx: &mut RequestTransaction,
    kind: Kind,
    owners: Option<&[String]>,
    query: &str,
) -> Result<Option<Candidates>, ApiError> {
    let actor = tx.session.id;
    let preferences = fence(tx, kind).await?;
    if kind == Kind::Memory && preferences["enabled"] != true {
        return Ok(None);
    }
    let solutions = preferences["solutions"] == true;
    let count: i64 = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT count(*) FROM documents WHERE {FILTER}"
    )))
    .bind(kind.name())
    .bind(solutions)
    .bind(owners)
    .fetch_one(tx.connection())
    .await?;
    if count > 5000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Gedächtnissuche ist auf 5000 aktive Erinnerungen begrenzt.",
        ));
    }
    let mut ranking = Ranking::new(query);
    let mut metadata = HashMap::new();
    let mut model = Vec::new();
    let mut budget = 64000usize;
    let mut after = None::<Uuid>;
    loop {
        let rows:Vec<(Uuid,String,String,i32,f64,SqlJson<Value>)>=sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT id,title,left(body,20000),revision,extract(epoch from updated)::double precision,memory_meta FROM documents WHERE {FILTER} AND ($4::uuid IS NULL OR id>$4) ORDER BY id LIMIT 50")))
            .bind(kind.name()).bind(solutions).bind(owners).bind(after).fetch_all(tx.connection()).await?;
        let more = rows.len() == 50;
        after = rows.last().map(|r| r.0);
        let wants_model = !query
            .trim_matches(lumen_memory::unicode::whitespace)
            .is_empty();
        (ranking,metadata,model,budget)=tokio::task::spawn_blocking(move || {
            for (id,title,text,revision,updated,SqlJson(meta)) in rows {
                ranking.push((id,i64::from(revision)),&title,&text,updated,meta["correction"]==true);
                budget=budget.saturating_add(title.len()+text.len()+1000);
                if budget<=16*1024*1024 && wants_model {
                    model.push(json!({"id":id,"title":title,"text":text,"revision":revision.to_string(),"boundary":actor.to_string(),"kind":if kind==Kind::Note{"note"}else{meta["kind"].as_str().unwrap_or("fact")},"allowed":true,"updated":updated}));
                } else {model.clear();}
                metadata.insert(id,meta);
            }
            (ranking,metadata,model,budget)
        }).await.map_err(|_|failure())?;
        if !more {
            break;
        }
    }
    Ok(Some(Candidates {
        preferences,
        ranking,
        metadata,
        model,
    }))
}

type Scored = (
    crate::memory_model::Scores,
    crate::memory_model::Excerpts,
    String,
);

/// The local model's scores and excerpts of the candidates, and the search mode.
async fn scored(actor: Uuid, kind: Kind, query: &str, candidates: &mut Candidates) -> Scored {
    let model = std::mem::take(&mut candidates.model);
    if model.is_empty() {
        (HashMap::new(), HashMap::new(), "text".into())
    } else {
        crate::memory_model::retrieve(actor, kind.name(), query, model).await
    }
}

/// The selected rows as they are now; a row changed since it was ranked is left out.
async fn selected(
    tx: &mut RequestTransaction,
    kind: Kind,
    owners: Option<&[String]>,
    selection: Selection<'_>,
    candidates: Candidates,
    (scores, excerpts, mode): Scored,
) -> Result<Matches, ApiError> {
    let Candidates {
        preferences,
        ranking,
        metadata,
        ..
    } = candidates;
    let solutions = preferences["solutions"] == true;
    let category = selection.category.map(str::to_owned);
    let offset = selection.offset;
    let limit = selection.limit;
    let (ranking, selected) = tokio::task::spawn_blocking(move || {
        let selected = ranking
            .ordered((!scores.is_empty()).then_some(&scores), &[], true)
            .into_iter()
            .filter(|i| category_matches(&metadata[&ranking.rows[*i].key.0], category.as_deref()))
            .skip(offset)
            .take(limit)
            .collect::<Vec<_>>();
        (ranking, selected)
    })
    .await
    .map_err(|_| failure())?;
    let ids: Vec<_> = selected.iter().map(|i| ranking.rows[*i].key.0).collect();
    let snippets: Vec<_> = ids
        .iter()
        .filter(|id| excerpts.keys().any(|(key, _)| key == *id))
        .copied()
        .collect();
    let fields = match selection.shape {
        Shape::Metadata => {
            "jsonb_build_object('id',id,'title',title,'revision',revision,'collection',collection,'updated',updated)"
        }
        Shape::Context => {
            "jsonb_build_object('id',id,'title',title,'body',body,'kind',kind,'revision',revision,'collection',collection,'updated',updated)"
        }
        Shape::Prompt => {
            "jsonb_build_object('id',id,'title',title,'body',left(body,1900),'kind',kind,'revision',revision,'collection',collection,'updated',updated)"
        }
        Shape::Human => {
            "to_jsonb(documents)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor'))"
        }
    };
    // Optional recall must not select a busy source that would later block its strict receipt.
    let locking = if matches!(selection.shape, Shape::Prompt) {
        " FOR SHARE SKIP LOCKED"
    } else {
        ""
    };
    let rows:Vec<(Uuid,SqlJson<Value>,Option<String>)>=sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT id,{fields},CASE WHEN id=ANY($5) THEN body ELSE NULL END FROM documents WHERE {FILTER} AND id=ANY($4){locking}")))
        .bind(kind.name()).bind(solutions).bind(owners).bind(&ids).bind(&snippets).fetch_all(tx.connection()).await?;
    if kind == Kind::Memory && crate::memory_preferences::load(tx).await? != preferences {
        return Ok(Matches {
            rows: vec![],
            mode: "disabled".into(),
        });
    }
    let mut rows: HashMap<_, _> = rows.into_iter().map(|(id, v, b)| (id, (v.0, b))).collect();
    let query = selection.query.to_owned();
    // A memory given along to a run comes with its text: the excerpt of the search model spans about 126 tokens,
    // and a guide cut to that has lost its steps.
    let whole = kind == Kind::Memory && matches!(selection.shape, Shape::Prompt);
    let result = tokio::task::spawn_blocking(move || {
        let mut result = Vec::new();
        for index in selected {
            let entry = &ranking.rows[index];
            if let Some((row, body)) = rows.remove(&entry.key.0) {
                if row["revision"] != entry.key.1 {
                    continue;
                }
                let mut row = crate::file_read::public(row);
                if let Some(snippet) = excerpts.get(&entry.key).filter(|v| !whole && !v.is_empty())
                {
                    let contains = body
                        .as_ref()
                        .map(|body| lumen_memory::mentions(body, &query))
                        .unwrap_or(entry.literal_body);
                    if !contains {
                        row["excerpt"] = json!(snippet);
                    }
                }
                result.push(row);
            }
        }
        result
    })
    .await
    .map_err(|_| failure())?;
    Ok(Matches { rows: result, mode })
}

pub(crate) async fn query(
    tx: &mut RequestTransaction,
    kind: Kind,
    owners: Option<&[String]>,
    selection: Selection<'_>,
) -> Result<Matches, ApiError> {
    let Some(mut candidates) = candidates(tx, kind, owners, selection.query).await? else {
        return Ok(Matches {
            rows: vec![],
            mode: "disabled".into(),
        });
    };
    let scores = scored(tx.session.id, kind, selection.query, &mut candidates).await;
    selected(tx, kind, owners, selection, candidates, scores).await
}

/// Projects and project tasks as the notes search ranks them, the newest 5000. The row rules decide which
/// projects the person sees, as for the project tools; a task in the trash is left out.
const PROJECTS: &str = "SELECT r.id,r.title,r.text,extract(epoch from r.updated)::double precision,r.hit FROM (SELECT p.id,p.title,left(p.notes,20000) AS text,p.updated,jsonb_build_object('kind','project','id',p.id,'title',p.title,'notes',left(p.notes,200)) AS hit FROM project_collections p UNION ALL SELECT i.id,i.title,p.title||' '||left(i.notes,20000),i.updated,jsonb_build_object('kind','project_task','id',i.id,'project_id',p.id,'project',p.title,'title',i.title,'done',i.done,'due',i.due,'notes',left(i.notes,200)) FROM project_items i JOIN project_collections p ON p.id=i.project_id WHERE i.kind='manual' AND NOT i.archived) r ORDER BY r.updated DESC,r.id LIMIT 5000";

/// The at most ten projects and project tasks that match the words of `query`, best first.
// words only and read in one piece; a meaning search needs an index of its own.
async fn projects(tx: &mut RequestTransaction, query: &str) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<(Uuid, String, String, f64, SqlJson<Value>)> =
        sqlx::query_as(PROJECTS).fetch_all(tx.connection()).await?;
    let mut ranking = Ranking::new(query);
    tokio::task::spawn_blocking(move || {
        let mut hits = Vec::new();
        for (index, (id, title, text, updated, SqlJson(hit))) in rows.into_iter().enumerate() {
            // The ranking leaves out rows of equal text: the ID keeps two equal tasks apart.
            let text = format!("{text}\n{}", id.simple());
            ranking.push(index, &title, &text, updated, false);
            hits.push(hit);
        }
        let best = ranking.ordered(None, &[], false).into_iter().take(10);
        best.map(|index| hits[index].take()).collect()
    })
    .await
    .map_err(|_| failure())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
}

/// `lumen_notes_search` and `lumen_memory_list`.
pub(crate) async fn tool(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let kind = if call.name == "lumen_notes_search" {
        Kind::Note
    } else {
        Kind::Memory
    };
    let args: Search = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.query.chars().count() > 200 || !(0..=5000).contains(&args.offset) {
        return Err(invalid());
    }
    let actor = call.request.session.id;
    let owners = call.file_owners().await?;
    let found = candidates(&mut call.request, kind, owners.as_deref(), &args.query).await?;
    // The model ranks without any task or source lock; the call is proven again after.
    call.finish().await?;
    let Some(mut found) = found else {
        return Ok(json!([]));
    };
    let scores = scored(actor, kind, &args.query, &mut found).await;
    let (mut call, _) = crate::tool::authorize(db, proof).await?;
    fence(&mut call.request, kind).await?;
    let result = selected(
        &mut call.request,
        kind,
        owners.as_deref(),
        Selection {
            query: &args.query,
            offset: args.offset as usize,
            limit: if kind == Kind::Note { 50 } else { 30 },
            category: None,
            shape: if kind == Kind::Note {
                Shape::Metadata
            } else {
                Shape::Context
            },
        },
        found,
        scores,
    )
    .await?;
    if call.file_owners().await? != owners {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Der Leserkreis hat sich während der Suche geändert.",
        ));
    }
    let mut rows = result.rows;
    // The first page of a search with words shows matching projects and project tasks in front of the notes:
    // to a caller who may read them with the project tools, and only for a destination of the person's own,
    // as those tools are private.
    if kind == Kind::Note
        && args.offset == 0
        && owners.is_none()
        && !args
            .query
            .trim_matches(lumen_memory::unicode::whitespace)
            .is_empty()
        && call.allows("lumen_project_tasks")
    {
        rows.splice(0..0, projects(&mut call.request, &args.query).await?);
    }
    call.finish().await?;
    Ok(json!(rows))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    id: Uuid,
}

pub(crate) async fn read(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let mut row = read_current(call, args.id).await?;
    row.as_object_mut().ok_or_else(invalid)?.retain(|key, _| {
        matches!(
            key.as_str(),
            "id" | "title" | "body" | "revision" | "memory_meta"
        )
    });
    Ok(row)
}

pub(crate) async fn read_current(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    lock_preferences(&mut call.request).await?;
    let settings = crate::memory_preferences::load(&mut call.request).await?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'data_owner',to_jsonb(data_owner),'title',title,'body',body,'revision',revision,'memory_meta',memory_meta,'kind',kind,'source_task',source_task,'ai_allowed',ai_allowed,'confirmed',confirmed) FROM documents WHERE id=$1 AND kind='memory' AND confirmed AND NOT deleted FOR SHARE")
        .bind(id).fetch_optional(call.request.connection()).await?;
    let row = row
        .map(|r| r.0)
        .filter(|r| {
            settings["enabled"] == true
                && (settings["solutions"] == true || r["memory_meta"]["kind"] != "solution")
        })
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Erinnerung nicht für Lumen freigegeben.",
        ))?;
    let owner = crate::photo_publish::owner(&row)?;
    crate::task_read::audience(&mut call.request, &owner.sql(), &call.destination).await?;
    Ok(row)
}

pub(crate) async fn lock_preferences(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))")
        .bind(format!("memory-preferences:{actor}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}

#[derive(Deserialize)]
struct Human {
    #[serde(default)]
    q: String,
    #[serde(default)]
    offset: i64,
    category: Option<String>,
}

pub(crate) async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let Query(args) = Query::<Human>::try_from_uri(&uri).map_err(|_| invalid())?;
    if args.q.chars().count() > 200
        || !(0..=5000).contains(&args.offset)
        || args.category.as_deref().is_some_and(|c| {
            !matches!(
                c,
                "profile" | "correction" | "solution" | "preference" | "fact" | "decision"
            )
        })
    {
        return Err(invalid());
    }
    db.begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?
        .commit()
        .await?;
    let _slot = crate::notes::work_slot().await?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let browse = args
        .q
        .trim_matches(lumen_memory::unicode::whitespace)
        .is_empty();
    let mut result = if browse {
        let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE kind='memory' AND NOT deleted AND ($1::text IS NULL OR coalesce(memory_meta->>'kind','fact')=$1 OR ($1='profile' AND coalesce(memory_meta->>'kind','fact') IN ('fact','preference','decision') AND coalesce(memory_meta->>'scope','global')='global') OR ($1='correction' AND memory_meta->>'correction'='true')) ORDER BY updated DESC,id LIMIT 100 OFFSET $2")
            .bind(&args.category).bind(args.offset).fetch_all(tx.connection()).await?;
        Matches {
            rows: rows
                .into_iter()
                .map(|row| crate::file_read::public(row.0))
                .collect(),
            mode: "browse".into(),
        }
    } else {
        query(
            &mut tx,
            Kind::Memory,
            None,
            Selection {
                query: &args.q,
                offset: args.offset as usize,
                limit: 51,
                category: args.category.as_deref(),
                shape: Shape::Human,
            },
        )
        .await?
    };
    let more = if browse {
        result.rows.len() == 100
    } else {
        result.rows.len() > 50
    };
    if !browse {
        result.rows.truncate(50);
    }
    let next = if more && args.offset < 5000 {
        Some(args.offset + result.rows.len() as i64)
    } else {
        None
    };
    tx.commit().await?;
    Ok(Json(
        json!({"items":result.rows,"mode":result.mode,"next_offset":next}),
    ))
}
