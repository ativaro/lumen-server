//! Signed internal observation jobs. Source I/O precedes every scheduler/row lock.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
};
use axum::{
    Json as ResponseJson,
    extract::State,
    http::{HeaderMap, StatusCode},
};
use jiff::Timestamp;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

const UNAVAILABLE: &str =
    "Thema oder Quellen nicht mehr verfügbar. Auswahl prüfen und erneut aktivieren.";
const TEMPORARY: &str = "Eine Quelle ist vorübergehend nicht erreichbar. Die nächste Prüfung folgt im gewählten Intervall.";
const RETRIES: &str = "Prüfung nach drei Versuchen nicht abgeschlossen. Lumen prüft bei einer Quellenänderung oder nach erneutem Aktivieren weiter.";
static PUBLICATIONS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    purpose: String,
    operation: String,
    id: Uuid,
    revision: i32,
}

pub(crate) async fn internal(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<ResponseJson<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger Beobachtungsauftrag.");
    let mut all = headers.get_all("authorization").iter();
    let token = all
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if all.next().is_some() {
        return Err(denied());
    }
    let input: Input =
        serde_json::from_value(crate::service_config::ticket(token, 60)?).map_err(|_| denied())?;
    if input.purpose != "routine-job" || input.operation != "probe" || input.revision < 1 {
        return Err(denied());
    }
    // The persistent process owns ephemeral Vault grants; a child process cannot carry them safely.
    crate::telemetry::owned_request(async move {
        tokio::time::timeout(
            std::time::Duration::from_secs(70),
            probe(&db, input.id, input.revision),
        )
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Die Quellen antworten nicht rechtzeitig.",
            )
        })?
    })
    .await
    .map(|task| ResponseJson(json!({"task_id":task})))
}

async fn probe(db: &Database, id: Uuid, revision: i32) -> Result<Option<Uuid>, ApiError> {
    let Some(seed) = db.watch_seed(id, revision).await? else {
        return Ok(None);
    };
    let actor = policy::id(&seed, "user_id")?;
    let capture = crate::project_watch::capture_background(db, &seed).await;
    // Wait without occupying a pool connection; the active publisher needs a scoped one too.
    let _publication = PUBLICATIONS.lock().await;
    let _gate = db.routine_gate().await?;
    let mut tx = db.mcp_actor(actor).await?;
    // Editors lock the project/source first, then the routine. Preserve that order at publication.
    if let Ok((snapshot, _)) = &capture {
        let project = seed["project_id"]
            .as_str()
            .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
            .transpose()?;
        if let Err(error) =
            crate::project_watch::validate_snapshot(db, &mut tx, project, &seed, snapshot).await
        {
            if error.0.is_server_error() {
                return Err(error);
            }
            return Ok(None);
        }
    }
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.revision=$2 AND r.enabled AND r.watch_project AND r.user_id=$3 AND lumen_data_role(r.data_owner) IN ('manager','editor') FOR UPDATE OF r")
        .bind(id).bind(revision).bind(actor).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|v| v.0) else {
        return Ok(None);
    };
    let (snapshot, sources) = match capture {
        Ok(value) => value,
        Err(error) => {
            if error.0.is_server_error() || error.0 == axum::http::StatusCode::TOO_MANY_REQUESTS {
                sqlx::query("UPDATE routines SET project_error=$2 WHERE id=$1")
                    .bind(id)
                    .bind(TEMPORARY)
                    .execute(tx.connection())
                    .await?;
            } else {
                policy::pause(&mut tx, &row, UNAVAILABLE).await?;
            }
            tx.commit().await?;
            return Ok(None);
        }
    };
    let now = Timestamp::now();
    if crate::routine_clock::quiet(&row, now)?.is_some() {
        return Ok(None);
    }
    let active: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running'))",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if active {
        return Ok(None);
    }
    let latest = source_event(&mut tx, &row).await?;
    let result = enqueue(&mut tx, &row, &snapshot, &sources, latest, now).await?;
    tx.commit().await?;
    Ok(result)
}

async fn source_event(tx: &mut RequestTransaction, row: &Value) -> Result<i64, ApiError> {
    let ids = row["source_ids"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter_map(Value::as_str)
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .collect::<Result<Vec<_>, _>>()?;
    let strings = ids.iter().map(ToString::to_string).collect::<Vec<_>>();
    let project = row["project_id"]
        .as_str()
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    Ok(sqlx::query_scalar("SELECT coalesce(max(e.id),0) FROM events e WHERE (e.project_id=$1 AND e.kind='project.changed') OR (e.kind='document.changed' AND e.payload->>'id'=ANY($2::text[])) OR (e.kind LIKE 'file.%' AND EXISTS(SELECT 1 FROM files f WHERE f.id=ANY($3::uuid[]) AND (e.payload->>'family'=f.family::text OR e.payload->>'id'=f.id::text)))")
        .bind(project).bind(strings).bind(ids).fetch_one(tx.connection()).await?)
}

async fn cursor(
    tx: &mut RequestTransaction,
    id: Uuid,
    latest: i64,
    error: &str,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET last_event=$2,project_error=$3 WHERE id=$1")
        .bind(id)
        .bind(latest)
        .bind(error)
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn enqueue(
    tx: &mut RequestTransaction,
    row: &Value,
    snapshot: &Value,
    sources: &[Value],
    latest: i64,
    now: Timestamp,
) -> Result<Option<Uuid>, ApiError> {
    let id = policy::id(row, "id")?;
    let previous:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('state',state,'watch_snapshot',watch_snapshot,'watch_review_at',watch_review_at,'idempotency_key',idempotency_key) FROM tasks WHERE routine_id=$1 AND routine_revision=$2 ORDER BY created DESC,id DESC LIMIT 1")
        .bind(id).bind(row["revision"].as_i64().ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    let mut review = policy::time(row, "next_review_at")?.filter(|v| *v <= now);
    if previous
        .as_ref()
        .is_some_and(|p| p.0["state"] == "completed" && p.0["watch_snapshot"] == *snapshot)
        && review.is_none()
    {
        cursor(tx, id, latest, "").await?;
        return Ok(None);
    }
    let parent = if previous.is_some() && latest > row["last_event"].as_i64().ok_or_else(invalid)? {
        policy::event_origin(tx, latest).await?
    } else {
        vec![]
    };
    let origin = match policy::origin(&parent, tx.session.id, id) {
        Ok(path) => path,
        Err(reason) => {
            policy::pause(tx, row, reason).await?;
            return Ok(None);
        }
    };
    if review.is_some() && policy::repeated_review(tx, row, snapshot, now).await? {
        policy::pause(tx, row, policy::REVIEW_LOOP).await?;
        return Ok(None);
    }
    if policy::burst(tx, row, now).await? || !policy::admitted(tx, row, now).await? {
        return Ok(None);
    }
    let external = row["source_ids"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .any(Value::is_object);
    let version = if external {
        crate::file_upload::python_digest(&crate::file_upload::python_ascii(
            &crate::file_upload::python_json(snapshot),
        ))[..32]
            .to_owned()
    } else {
        latest.to_string()
    };
    let mut occurrence = format!("watch:{id}:{}:{version}", row["revision"]);
    if let Some(time) = review {
        occurrence.push_str(&format!(
            ":review:{}",
            crate::project_watch::timestamp(time, jiff::tz::TimeZone::UTC)
        ));
    } else if let Some(previous) = previous.filter(|p| {
        matches!(p.0["state"].as_str(), Some("failed" | "interrupted"))
            && p.0["watch_snapshot"] == *snapshot
    }) {
        let key = previous.0["idempotency_key"].as_str().ok_or_else(invalid)?;
        let (base, attempt) = match key.split_once(":retry:") {
            Some((base, attempt)) => (base, attempt.parse::<u32>().map_err(|_| invalid())?),
            None => (key, 1),
        };
        if attempt >= 3 {
            cursor(tx, id, latest, RETRIES).await?;
            return Ok(None);
        }
        occurrence = format!("{base}:retry:{}", attempt + 1);
        review = policy::time(&previous.0, "watch_review_at")?;
    }
    let task = Uuid::new_v4();
    let actor = tx.session.id;
    let notes = sources
        .iter()
        .filter(|s| s["kind"] == "note")
        .map(|s| s["id"].clone())
        .collect::<Vec<_>>();
    let tools = row["preparation"]["mail_drafts"] == true
        || !row["preparation"]["note_collection"].is_null();
    let inserted:Option<Uuid>=sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,routine_id,routine_revision,context_ids,conversation_id,watch_snapshot,watch_review_at,tools_enabled) VALUES($1,$2::text::lumen_data_owner,$3,'Lumen Mitdenken',$4,'assistant',$5,$5,$6,$7,$8,$1,$9,$10::text::timestamptz,$11) ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id")
        .bind(task).bind(crate::file_upload::Owner(actor,None).sql()).bind(actor).bind(row["prompt"].as_str().ok_or_else(invalid)?).bind(occurrence).bind(id).bind(row["revision"].as_i64().ok_or_else(invalid)? as i32).bind(Json(notes)).bind(Json(snapshot)).bind(review.map(|v|v.to_string())).bind(tools).fetch_optional(tx.connection()).await?;
    if inserted.is_some() {
        policy::bind(tx, task, &origin).await?;
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
        if let Some(review) = review {
            sqlx::query("UPDATE routines SET next_review_at=NULL WHERE id=$1 AND next_review_at=$2::text::timestamptz").bind(id).bind(review.to_string()).execute(tx.connection()).await?;
        }
    }
    cursor(tx, id, latest, "").await?;
    Ok(inserted)
}
