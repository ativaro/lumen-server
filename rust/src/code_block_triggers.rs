//! Automatic block starts: status, activation and their observation inside the one native clock.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
    code_block_runs::{Caller, maintained, record},
    code_content::{Principal, signature},
    code_library::{Route, begin, bound, identity, locked},
    code_plan::{config, parse},
    file_upload::{python_ascii, python_compact, python_digest, python_json},
    project_code::CodeTask,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use jiff::{SignedDuration, Timestamp};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

const NEEDS_V3: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Automatische Bausteinstarts benötigen eine neue Automation.",
);
const OPEN_RUNS: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Bitte zuerst offene Durchläufe abschließen oder abbrechen.",
);
const FOLDER_PAGE: i64 = 100;

fn conflict(text: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, text)
}
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
fn plan(item: &Value) -> Result<Value, ApiError> {
    if item["kind"] != "automation" {
        return Err(NEEDS_V3);
    }
    let flow = item["definition"]["flow"]
        .as_str()
        .filter(|v| !v.is_empty())
        .ok_or(NEEDS_V3)?;
    let plan = parse(flow).map_err(|_| NEEDS_V3)?;
    if plan["version"] != 3 {
        return Err(NEEDS_V3);
    }
    Ok(plan)
}
fn source(plan: &Value) -> Result<Value, ApiError> {
    config(&plan["nodes"][0])
}
fn kind(source: &Value) -> &str {
    source["trigger"]["kind"].as_str().unwrap_or("")
}
async fn trigger(tx: &mut RequestTransaction, item: &Value, lock: bool) -> Result<Value, ApiError> {
    plan(item)?;
    let sql = if lock {
        "SELECT to_jsonb(t) FROM code_block_triggers t WHERE entry_id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(t) FROM code_block_triggers t WHERE entry_id=$1"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(uuid(&item["id"])?)
        .fetch_optional(tx.connection())
        .await?;
    Ok(row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Auslöser nicht gefunden. Bitte den Ablauf erneut speichern.",
        ))?
        .0)
}
async fn open(tx: &mut RequestTransaction, entry: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$1 AND state NOT IN ('completed','cancelled'))")
        .bind(entry).fetch_one(tx.connection()).await?)
}
/// Python's `datetime.isoformat()` for a UTC instant.
fn isoformat(at: Timestamp) -> String {
    let base = at.strftime("%Y-%m-%dT%H:%M:%S").to_string();
    let micros = at.subsec_microsecond();
    if micros == 0 {
        format!("{base}+00:00")
    } else {
        format!("{base}.{micros:06}+00:00")
    }
}
fn next_time(plan: &Value, now: Timestamp) -> Result<Option<Timestamp>, ApiError> {
    let chosen = &source(plan)?["trigger"];
    if chosen["kind"] != "clock" {
        return Ok(Some(now + SignedDuration::from_secs(15)));
    }
    let zone = jiff::tz::TimeZone::get(chosen["timezone"].as_str().unwrap_or("Europe/Zurich"))
        .map_err(|_| invalid())?;
    Ok(
        crate::routine_clock::code_starts(&chosen["clock"], now, &zone, 1)?
            .first()
            .copied(),
    )
}

pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = identity(&id)?;
    let mut tx = begin(&db, &headers, &Method::GET, &uri, Route::Runs).await?;
    bound(&mut tx).await?;
    let item = record(&mut tx, id).await?;
    let row = trigger(&mut tx, &item, false).await?;
    let tested: Option<Uuid> = sqlx::query_scalar("SELECT id FROM code_block_runs WHERE entry_id=$1 AND entry_revision=$2 AND testing AND state='completed' ORDER BY created DESC LIMIT 1")
        .bind(id).bind(item["revision"].as_i64().ok_or_else(invalid)? as i32).fetch_optional(tx.connection()).await?;
    let budget = crate::automation_policy::budget(&mut tx).await?;
    tx.commit().await?;
    let mut value = crate::drive::public_row(SqlJson(row));
    value["test_run_id"] = json!(tested);
    value["daily_budget"] = budget["limit"].clone();
    value["model_budget"] = budget;
    value["max_parallel"] = json!(1);
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Enabled {
    revision: i64,
    trigger_revision: i64,
    enabled: bool,
    #[serde(default)]
    pause_runs: bool,
}
pub(crate) async fn selection(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    trigger_revision: i64,
    enabled: bool,
) -> Result<(Value, Value, Value), ApiError> {
    let item = locked(tx, id).await?;
    let row = trigger(tx, &item, true).await?;
    if item["revision"] != revision || row["revision"] != trigger_revision {
        return Err(conflict("Auslöser inzwischen geändert. Bitte neu laden."));
    }
    if item["archived"] == true {
        return Err(conflict(
            "Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.",
        ));
    }
    if !enabled {
        return Ok((item, row, Value::Null));
    }
    let plan = plan(&item)?;
    if source(&plan)?.get("trigger").is_none() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte zuerst einen automatischen Auslöser auswählen.",
        ));
    }
    let tested: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'remote_proof',value->'remote_proof') FROM code_block_runs WHERE entry_id=$1 AND entry_revision=$2 AND testing AND state='completed' AND value->'plan'=$3 ORDER BY created DESC LIMIT 1")
        .bind(id).bind(revision as i32).bind(SqlJson(&plan)).fetch_optional(tx.connection()).await?;
    let tested = tested
        .ok_or(conflict(
            "Diese gespeicherte Fassung zuerst erfolgreich testen.",
        ))?
        .0;
    if open(tx, id).await? {
        return Err(OPEN_RUNS);
    }
    Ok((item, row, tested))
}

// Resolving labels may open a service account. Keep it on the execution side.
async fn admit(
    tx: &mut RequestTransaction,
    id: Uuid,
    body: &Enabled,
    proof: &CodeTask,
) -> Result<(Value, Value, Value), ApiError> {
    let selected = selection(tx, id, body.revision, body.trigger_revision, body.enabled).await?;
    if body.enabled {
        let plan = plan(&selected.0)?;
        crate::code_plan::labels(tx, &plan, proof)
            .await
            .map_err(|e| {
                if e.0 == StatusCode::UNPROCESSABLE_ENTITY && e.1 == invalid().1 {
                    ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Bitte alle Bausteine und Ziele einrichten.",
                    )
                } else {
                    e
                }
            })?;
    }
    Ok(selected)
}

pub(crate) async fn enable(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = crate::code_authoring::input(&db, request).await?;
    let id = identity(&id)?;
    let body: Enabled = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.trigger_revision < 1 {
        return Err(invalid());
    }
    if body.enabled {
        maintained()?;
        if body.pause_runs {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Durchläufe pausieren und Aktivieren bleiben getrennte Aktionen.",
            ));
        }
    }
    let method = Method::PATCH;
    let mut tx = begin(&db, &headers, &method, &uri, Route::Runs).await?;
    let (principal, grant) = bound(&mut tx).await?;
    let proof = |item: &Value| crate::code_block_runs::proof(item, grant);
    let current = record(&mut tx, id).await?;
    let (mut item, mut row, mut tested) = admit(&mut tx, id, &body, &proof(&current)?).await?;
    let now = Timestamp::now();
    let mut observed = json!({});
    if body.enabled {
        let plan = plan(&item)?;
        let chosen = source(&plan)?;
        let remote = matches!(kind(&chosen), "message" | "calendar");
        if remote || !tested["remote_proof"].is_null() {
            // Provider reads happen before the entry and trigger rows are locked again.
            tx.commit().await?;
            let mut read = begin(&db, &headers, &method, &uri, Route::Runs).await?;
            bound(&mut read).await?;
            let seen = match &tested["remote_proof"] {
                Value::Null => None,
                proof => Some(
                    crate::code_workflow::event_lookup(&mut read, &chosen, proof, principal)
                        .await?,
                ),
            };
            let actor = read.session.id;
            read.commit().await?;
            if let Some(seen) = seen
                && seen.read(&db).await?["proof"] != tested["remote_proof"]
            {
                return Err(crate::code_content::changed());
            }
            if remote {
                observed = observe_remote(&db, actor, &chosen, None, now).await?;
            }
            tx = begin(&db, &headers, &method, &uri, Route::Runs).await?;
            if bound(&mut tx).await?.1 != grant {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    crate::code_library::DEVICE_DENIED,
                ));
            }
            let again = admit(&mut tx, id, &body, &proof(&item)?).await?;
            if again.2["id"] != tested["id"] {
                return Err(conflict("Auslöser inzwischen geändert. Bitte neu laden."));
            }
            (item, row, tested) = again;
            if !tested["remote_proof"].is_null() {
                // The mailbox answered while nothing was held: what the database says is asked again.
                let proof = &tested["remote_proof"];
                crate::code_workflow::event_lookup(&mut tx, &chosen, proof, principal).await?;
            }
        }
        if !remote {
            observed = observe(&mut tx, &chosen, None, now).await?;
        }
    }
    let next = if body.enabled {
        Some(
            next_time(&plan(&item)?, now)?
                .ok_or(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Bitte eine zukünftige Startzeit wählen.",
                ))?
                .to_string(),
        )
    } else {
        sqlx::query("UPDATE code_block_runs SET state='paused',value=value-'model_wait_until',revision=revision+1,updated=now() WHERE entry_id=$1 AND state IN ('running','waiting_approval') AND ($2 OR value->'event'->>'background'='true')")
            .bind(id).bind(body.pause_runs).execute(tx.connection()).await?;
        close_paused(&mut tx, id).await?;
        None
    };
    let (device, revision, desktop) = if body.enabled {
        (
            crate::task_read::device(&tx).map(|v| json!(v)),
            grant.map(|g| json!(g.1)),
            grant.is_some(),
        )
    } else {
        (
            Some(row["device_id"].clone()),
            Some(row["device_revision"].clone()),
            row["desktop_bound"] == true,
        )
    };
    let test = if body.enabled {
        &tested["id"]
    } else {
        &row["test_run_id"]
    };
    let updated:SqlJson<Value>=sqlx::query_scalar("UPDATE code_block_triggers SET enabled=$2,revision=revision+1,test_run_id=$3::text::uuid,device_id=$4::text::uuid,device_revision=$5::text::int,desktop_bound=$6,next_run=$7::text::timestamptz,observed=$8,error='',updated=now() WHERE entry_id=$1 RETURNING to_jsonb(code_block_triggers)")
        .bind(id).bind(body.enabled).bind(test.as_str()).bind(device.as_ref().and_then(|v|v.as_str())).bind(revision.as_ref().and_then(|v|v.as_i64()).map(|v|v.to_string())).bind(desktop).bind(next).bind(SqlJson(observed)).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(crate::drive::public_row(updated)))
}

/// Paused runs no longer ask for a decision; only their own notice is resolved.
pub(crate) async fn close_paused(tx: &mut RequestTransaction, entry: Uuid) -> Result<(), ApiError> {
    let rows: Vec<(Uuid, i64)> = sqlx::query_as("SELECT id,(value->>'approval_notice_id')::bigint FROM code_block_runs WHERE entry_id=$1 AND state='paused' AND value ? 'approval_notice_id' FOR UPDATE")
        .bind(entry).fetch_all(tx.connection()).await?;
    for (run, notice) in rows {
        let changed:Option<i64>=sqlx::query_scalar("UPDATE notifications SET resolved=true,attention=false,updated=clock_timestamp() WHERE id=$1 AND user_id=lumen_uid() AND origin->>'id'=$2 AND NOT resolved RETURNING id").bind(notice).bind(run.to_string()).fetch_optional(tx.connection()).await?;
        if changed.is_some() {
            let owner = crate::file_upload::Owner(tx.session.id, None);
            crate::drive_edit::event(tx, &owner, "notification.changed", json!({"id":notice}))
                .await?;
        }
        sqlx::query("UPDATE code_block_runs SET value=value-'approval_notice_id' WHERE id=$1")
            .bind(run)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// Whether someone else changed the project since the run's trigger last looked. A run no trigger started has no origin of
/// its own to tell its changes by: then every change counts as another's, which costs one run and loses nothing.
pub(crate) async fn changed_by_others(
    tx: &mut RequestTransaction,
    run: &Value,
    project: Uuid,
) -> Result<bool, ApiError> {
    let origin = &run["value"]["event"]["automation_origin"];
    let origin = origin
        .as_array()
        .filter(|v| !v.is_empty())
        .map(|_| SqlJson(origin));
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_block_triggers t JOIN events e ON e.project_id=$2 AND e.kind='project.changed' AND e.id>(t.observed->>'event_id')::bigint WHERE t.entry_id=$1 AND t.enabled AND ($3::jsonb IS NULL OR e.payload->'automation_origin' IS DISTINCT FROM $3::jsonb))")
        .bind(uuid(&run["entry_id"])?)
        .bind(project)
        .bind(origin)
        .fetch_one(tx.connection())
        .await?)
}

/// A run's own project write is the new baseline of its project trigger, never a new event.
pub(crate) async fn own_project_change(
    tx: &mut RequestTransaction,
    run: &Value,
    project: Uuid,
) -> Result<(), ApiError> {
    let chosen = source(&run["value"]["plan"])?;
    if chosen["kind"] == "project"
        && kind(&chosen) == "project"
        && chosen["project_id"] == json!(project.to_string())
    {
        let observed = observe(tx, &chosen, None, Timestamp::now()).await?;
        sqlx::query("UPDATE code_block_triggers SET observed=$3 WHERE entry_id=$1 AND entry_revision=$2 AND enabled")
            .bind(uuid(&run["entry_id"])?).bind(run["entry_revision"].as_i64().ok_or_else(invalid)? as i32).bind(SqlJson(observed)).execute(tx.connection()).await?;
    }
    Ok(())
}

/// A completed one-shot clock does not start again.
pub(crate) async fn completed(tx: &mut RequestTransaction, run: &Value) -> Result<(), ApiError> {
    if run["state"] != "completed" || run["value"]["event"]["background"] != true {
        return Ok(());
    }
    let chosen = &source(&run["value"]["plan"])?["trigger"];
    if chosen["kind"] == "clock" && chosen["clock"]["kind"] == "once" {
        sqlx::query("UPDATE code_block_triggers SET enabled=false,next_run=NULL,revision=revision+1,updated=now() WHERE entry_id=$1 AND entry_revision=$2")
            .bind(uuid(&run["entry_id"])?).bind(run["entry_revision"].as_i64().ok_or_else(invalid)? as i32).execute(tx.connection()).await?;
    }
    Ok(())
}

/// A background run continues only under its enabled trigger, device proof and triggering file.
pub(crate) async fn fence(tx: &mut RequestTransaction, run: &Value) -> Result<(), ApiError> {
    let value = &run["value"];
    if value["event"]["background"] != true {
        return Ok(());
    }
    let bound = value.get("desktop_code_revision").is_some();
    let sql = if bound {
        "SELECT to_jsonb(t) FROM code_block_triggers t WHERE entry_id=$1 FOR SHARE"
    } else {
        "SELECT to_jsonb(t) FROM code_block_triggers t WHERE entry_id=$1"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(uuid(&run["entry_id"])?)
        .fetch_optional(tx.connection())
        .await?;
    let row = row
        .map(|v| v.0)
        .filter(|r| r["enabled"] == true && r["entry_revision"] == run["entry_revision"])
        .ok_or(conflict(
            "Auslöser pausiert oder geändert. Keine weiteren Aktionen ausführen.",
        ))?;
    if bound
        && (row["desktop_bound"] != true
            || row["device_revision"].as_i64().is_none_or(|v| v < 1)
            || row["device_revision"] != value["desktop_code_revision"]
            || row["device_id"] != value["device_id"]
            || row["revision"] != value["event"]["trigger_revision"])
    {
        return Err(conflict(
            "Die ursprüngliche automatische Code-Freigabe wurde geändert.",
        ));
    }
    if value["event"]["kind"] == "folder" {
        let chosen = source(&value["plan"])?;
        let (folder, file) = crate::code_workflow::folder(tx, &chosen)
            .await?
            .ok_or_else(invalid)?;
        let observed = &value["event"]["observed"];
        if observed["folder_id"] != json!(folder.to_string())
            || file
                .as_object()
                .ok_or_else(invalid)?
                .iter()
                .any(|(k, v)| observed[k] != *v)
        {
            return Err(conflict(
                "Die ausgelöste Datei wurde geändert. Keine weiteren Aktionen ausführen.",
            ));
        }
    }
    Ok(())
}

/// Whether a referenced note is still readable, without aborting the surrounding transaction.
async fn readable(tx: &mut RequestTransaction, id: Uuid, revision: i64) -> Result<bool, ApiError> {
    sqlx::query("SAVEPOINT trigger_note")
        .execute(tx.connection())
        .await?;
    let source = crate::project_source::Source {
        id,
        kind: "note".into(),
        revision: json!(revision),
    };
    let ok = crate::project_source::check(tx, None, &source, revision)
        .await
        .is_ok();
    sqlx::query(if ok {
        "RELEASE SAVEPOINT trigger_note"
    } else {
        "ROLLBACK TO SAVEPOINT trigger_note"
    })
    .execute(tx.connection())
    .await?;
    Ok(ok)
}
async fn latest(tx: &mut RequestTransaction, sql: &'static str, id: Uuid) -> Result<i64, ApiError> {
    Ok(sqlx::query_scalar(sql)
        .bind(id)
        .fetch_one(tx.connection())
        .await?)
}

/// The selected Drive folder must still be visible in its tested revision.
async fn folder_binding(tx: &mut RequestTransaction, chosen: &Value) -> Result<i32, ApiError> {
    let revision: Option<i32> =
        sqlx::query_scalar("SELECT revision FROM file_folders WHERE id=$1 AND NOT trashed")
            .bind(uuid(&chosen["folder_id"])?)
            .fetch_optional(tx.connection())
            .await?;
    let revision = revision.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Der Drive-Ordner ist nicht mehr freigegeben.",
    ))?;
    if chosen["revision"] != revision {
        return Err(conflict(
            "Der Drive-Ordner wurde geändert. Bitte erneut auswählen und testen.",
        ));
    }
    Ok(revision)
}

/// The current local state of a trigger; with `previous`, the next unconsumed event in it.
async fn observe(
    tx: &mut RequestTransaction,
    source: &Value,
    previous: Option<&Value>,
    now: Timestamp,
) -> Result<Value, ApiError> {
    let chosen = &source["trigger"];
    match kind(source) {
        "service" => {
            let service = uuid(&chosen["service_id"])?;
            let row: Option<(i32, Option<i32>, Option<i32>)> = sqlx::query_as("SELECT s.revision,i.revision,i.service_revision FROM service_access s LEFT JOIN code_service_inputs i ON i.service_id=s.id WHERE s.id=$1 AND s.user_id=lumen_uid() AND NOT s.revoked FOR SHARE OF s")
                .bind(service).fetch_optional(tx.connection()).await?;
            let (revision, input, input_service) = row.ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Dienstzugang nicht gefunden.",
            ))?;
            if chosen["revision"] != revision {
                return Err(conflict(
                    "Die Dienstverbindung wurde geändert. Erneut auswählen und testen.",
                ));
            }
            let input = input
                .filter(|_| input_service == Some(revision))
                .ok_or(conflict(
                    "Den Ereigniseingang dieser Dienstfassung zuerst einrichten.",
                ))?;
            let high: i64 = sqlx::query_scalar("SELECT coalesce(max(sequence),0)::bigint FROM code_service_events WHERE service_id=$1 AND service_revision=$2 AND input_revision=$3")
                .bind(service).bind(revision).bind(input).fetch_one(tx.connection()).await?;
            let Some(previous) = previous else {
                return Ok(json!({"sequence":high,"input_revision":input}));
            };
            if previous["input_revision"] != input {
                return Err(conflict(
                    "Der Ereignisschlüssel wurde geändert. Erneut testen und freigeben.",
                ));
            }
            let event = chosen["event"].as_str().unwrap_or("");
            let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('sequence',sequence,'id',id,'event',event,'payload',payload,'input_revision',input_revision) FROM code_service_events WHERE service_id=$1 AND service_revision=$2 AND input_revision=$3 AND sequence>$4 AND ($5='' OR event=$5) ORDER BY sequence LIMIT 1")
                .bind(service).bind(revision).bind(input).bind(previous["sequence"].as_i64().ok_or_else(invalid)?).bind(event).fetch_optional(tx.connection()).await?;
            Ok(match row.map(|v| v.0) {
                Some(row) => {
                    let proof = signature(
                        &json!({"id":row["id"],"event":row["event"],"payload":row["payload"],"input_revision":input}),
                    );
                    json!({"sequence":row["sequence"],"key":row["id"],"sample_id":row["id"],"input_revision":input,"proof":proof})
                }
                None => json!({"sequence":high,"input_revision":input}),
            })
        }
        "note" if chosen["event"] == "created" && chosen["project_id"].is_string() => {
            let Some(previous) = previous else {
                return Ok(json!({"since":isoformat(now),"seen":[]}));
            };
            // Its first words are not the note yet: it is there once it rests (`routine_jobs::rested`).
            let rows:Vec<(Uuid,i32)>=sqlx::query_as("SELECT d.id,d.revision FROM documents d JOIN project_collection_links l ON l.kind='note' AND l.resource_id=d.id JOIN events e ON e.subject=d.id::text AND e.kind='document.changed' AND e.payload->>'kind'='note' AND e.payload->>'revision'='1' WHERE l.project_id=$1 AND d.kind='note' AND NOT d.deleted AND d.ai_allowed AND e.created>$2::text::timestamptz AND NOT EXISTS(SELECT 1 FROM events n WHERE n.subject=e.subject AND n.kind=e.kind AND n.created>clock_timestamp()-interval '1 minute') GROUP BY d.id ORDER BY min(e.id),d.id LIMIT 1001")
                .bind(uuid(&chosen["project_id"])?).bind(previous["since"].as_str().ok_or_else(invalid)?).fetch_all(tx.connection()).await?;
            if rows.len() > 1000 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Mehr als 1.000 neue Projekt-Notizen. Quelle erneut prüfen und freigeben.",
                ));
            }
            let seen = previous["seen"].as_array().ok_or_else(invalid)?;
            for (id, revision) in rows {
                if seen.contains(&json!(id.to_string()))
                    || !readable(tx, id, i64::from(revision)).await?
                {
                    continue;
                }
                let mut seen = seen.clone();
                seen.push(json!(id.to_string()));
                return Ok(
                    json!({"since":previous["since"],"seen":seen,"key":format!("{id}:created"),"ref":{"kind":"note","id":id.to_string(),"revision":revision,"mode":"reference"}}),
                );
            }
            Ok(json!({"since":previous["since"],"seen":previous["seen"]}))
        }
        "note" => {
            let Some(previous) = previous else {
                let high: i64 = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
                    .fetch_one(tx.connection())
                    .await?;
                return Ok(json!({"event_id":high}));
            };
            let mut cursor = previous["event_id"].as_i64().ok_or_else(invalid)?;
            // The first event younger than the minute a note has to rest, and all after it, are looked at later. An older
            // one can have a higher id: `created` is when its transaction began. So the cursor goes no further than the
            // last older event below the first young one: a number below the young one may not be committed yet.
            let high: i64 = sqlx::query_scalar("SELECT greatest($1,max(id)) FROM events WHERE id>$1 AND created<clock_timestamp()-interval '1 minute'
                AND id<coalesce((SELECT min(id) FROM events WHERE id>$1 AND created>=clock_timestamp()-interval '1 minute'),9223372036854775807)")
                .bind(cursor)
                .fetch_one(tx.connection())
                .await?;
            let rows:Vec<(i64,SqlJson<Value>)>=sqlx::query_as(concat!("SELECT id,payload FROM events e WHERE id>$1 AND id<=$2 AND kind='document.changed' AND payload->>'kind'='note' AND ", crate::routine_jobs::rested!("e"), " ORDER BY id LIMIT 100"))
                .bind(cursor).bind(high).fetch_all(tx.connection()).await?;
            let full = rows.len() == 100;
            let project = chosen["project_id"]
                .as_str()
                .map(str::parse::<Uuid>)
                .transpose()
                .map_err(|_| invalid())?;
            for (event, SqlJson(payload)) in rows {
                cursor = event;
                let Ok(id) = uuid(&payload["id"]) else {
                    continue;
                };
                let row: Option<i32> = sqlx::query_scalar("SELECT revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted AND ai_allowed")
                    .bind(id).fetch_optional(tx.connection()).await?;
                let Some(revision) = row else { continue };
                if chosen["event"] == "created" && (payload["revision"] != 1 || revision != 1) {
                    continue;
                }
                if let Some(project) = project {
                    let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='note' AND resource_id=$2)").bind(project).bind(id).fetch_one(tx.connection()).await?;
                    if !linked {
                        continue;
                    }
                } else if source["ref"]["id"] != json!(id.to_string()) {
                    continue;
                }
                if !readable(tx, id, i64::from(revision)).await? {
                    continue;
                }
                return Ok(
                    json!({"event_id":cursor,"key":format!("{id}:{revision}"),"ref":{"kind":"note","id":id.to_string(),"revision":revision,"mode":"reference"}}),
                );
            }
            Ok(json!({"event_id":if full {cursor} else {high}}))
        }
        "folder" => {
            let folder = uuid(&chosen["folder_id"])?;
            let revision = folder_binding(tx, chosen).await?;
            // Cursor and run insertion share Drive's event lock; effects use separate writers.
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended(data_owner::text,0)) FROM file_folders WHERE id=$1")
                .bind(folder).execute(tx.connection()).await?;
            let folders = if chosen["recursive"] == true {
                let ids:Vec<Uuid>=sqlx::query_scalar("WITH RECURSIVE source_folders AS (SELECT id,data_owner,1 AS depth FROM file_folders WHERE id=$1 AND NOT trashed UNION SELECT child.id,child.data_owner,parent.depth+1 FROM file_folders child JOIN source_folders parent ON child.parent_id=parent.id AND child.data_owner=parent.data_owner WHERE NOT child.trashed) SELECT id FROM source_folders LIMIT 1001").bind(folder).fetch_all(tx.connection()).await?;
                if ids.len() > 1000 {
                    return Err(ApiError(
                        StatusCode::PAYLOAD_TOO_LARGE,
                        "Bis zu 1.000 freigegebene Unterordner auswählen.",
                    ));
                }
                ids
            } else {
                vec![folder]
            };
            let high: i64 = sqlx::query_scalar("SELECT coalesce(max(e.id),0) FROM events e JOIN file_folders f ON f.id=$1 AND e.data_owner=f.data_owner")
                .bind(folder).fetch_one(tx.connection()).await?;
            let mut result =
                json!({"folder_id":folder.to_string(),"folder_revision":revision,"event_id":high});
            let Some(previous) = previous else {
                return Ok(result);
            };
            let page:Vec<(i64,String,SqlJson<Value>)>=sqlx::query_as("SELECT e.id,e.kind,e.payload FROM events e JOIN file_folders f ON f.id=$1 AND e.data_owner=f.data_owner WHERE e.id>$2 AND e.id<=$3 ORDER BY e.id LIMIT $4")
                .bind(folder).bind(previous["event_id"].as_i64().ok_or_else(invalid)?).bind(high).bind(FOLDER_PAGE).fetch_all(tx.connection()).await?;
            result["event_id"] = json!(page.last().map_or(high, |v| v.0));
            let candidates = page
                .into_iter()
                .filter(|(_, kind, payload)| {
                    matches!(
                        kind.as_str(),
                        "file.created" | "file.updated" | "file.restored"
                    ) && payload.0.is_object()
                })
                .filter_map(|(id, kind, payload)| {
                    uuid(&payload.0["id"])
                        .ok()
                        .map(|file| (id, file, kind, payload.0))
                })
                .collect::<Vec<_>>();
            if candidates.is_empty() {
                return Ok(result);
            }
            let ids = candidates.iter().map(|v| v.1).collect::<Vec<_>>();
            let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('event_file_id',original.id,'event_version',original.version,'id',head.id,'family',head.family,'version',head.version,'revision',head.revision,'sha256',head.sha256) FROM files original JOIN files head ON head.family=original.family AND head.current JOIN file_folders f ON f.id=$3 WHERE original.id=ANY($1) AND head.data_owner=f.data_owner AND head.folder_id=ANY($2) AND head.purpose='user' AND NOT head.trashed")
                .bind(&ids).bind(&folders).bind(folder).fetch_all(tx.connection()).await?;
            let current = rows
                .into_iter()
                .map(|r| (r.0["event_file_id"].as_str().unwrap_or("").to_owned(), r.0))
                .collect::<BTreeMap<_, _>>();
            let selected = chosen["event"].as_str().unwrap_or("any");
            for (event, file, event_kind, payload) in candidates {
                let Some(row) = current.get(&file.to_string()) else {
                    continue;
                };
                let moved = payload.get("previous_folder_id").is_some()
                    && payload["previous_folder_id"] != payload["folder_id"];
                let added = event_kind == "file.restored"
                    || event_kind == "file.created" && row["event_version"] == 1
                    || moved;
                if selected == "created" && !added || selected == "changed" && added {
                    continue;
                }
                for (key, value) in [
                    ("event_id", json!(event)),
                    ("id", row["id"].clone()),
                    ("family", row["family"].clone()),
                    ("revision", row["version"].clone()),
                    ("file_revision", row["revision"].clone()),
                    ("sha256", row["sha256"].clone()),
                ] {
                    result[key] = value;
                }
                break;
            }
            Ok(result)
        }
        "file" => {
            let missing = || {
                ApiError(
                    StatusCode::NOT_FOUND,
                    "Die Kontextdatei ist nicht mehr freigegeben.",
                )
            };
            let family: Option<Uuid> =
                sqlx::query_scalar("SELECT family FROM files WHERE id=$1 AND NOT trashed")
                    .bind(uuid(&source["ref"]["id"])?)
                    .fetch_optional(tx.connection())
                    .await?;
            let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'family',family,'revision',version,'sha256',sha256) FROM files WHERE family=$1 AND current AND NOT trashed")
                .bind(family.ok_or_else(missing)?).fetch_optional(tx.connection()).await?;
            Ok(row.ok_or_else(missing)?.0)
        }
        "project" => {
            let id = uuid(&source["project_id"])?;
            let row = crate::project_collections::current(tx, id).await?;
            if row["archived"] == true {
                return Err(conflict("Das ausgewählte Projekt ist archiviert."));
            }
            let snapshot = crate::code_workflow::project_snapshot(tx, id).await?;
            let event = latest(tx, "SELECT coalesce(max(id),0) FROM events WHERE project_id=$1 AND kind='project.changed'", id).await?;
            let mut result = json!({"revision":row["revision"],"event_id":event,"metadata_signature":snapshot["signature"]});
            if chosen["event"].as_str().unwrap_or("any") != "any" {
                let states = snapshot["rows"]
                    .as_array()
                    .ok_or_else(invalid)?
                    .iter()
                    .map(|v| {
                        (
                            v["id"].as_str().unwrap_or("").to_owned(),
                            v["state"].clone(),
                        )
                    })
                    .collect::<serde_json::Map<_, _>>();
                result["task_states"] = Value::Object(states);
                let materials:Vec<String>=sqlx::query_scalar("SELECT kind::text||':'||resource_id::text FROM project_collection_links WHERE project_id=$1 AND kind!='project_task' ORDER BY kind,resource_id").bind(id).fetch_all(tx.connection()).await?;
                result["materials"] = json!(materials);
            }
            Ok(result)
        }
        _ => Ok(json!({})),
    }
}

async fn headers(
    db: &Database,
    actor: Uuid,
    chosen: &Value,
    before: Option<u32>,
) -> Result<Value, ApiError> {
    let account = uuid(&chosen["account_id"])?;
    Ok(crate::mail_folders::fetch(
        db,
        crate::mail_folders::Principal::Actor(actor),
        account,
        crate::mail_folders::Read::Headers(crate::mail_transport::HeaderPage {
            folder: chosen["mailbox"].as_str().ok_or_else(invalid)?.to_owned(),
            before,
            search: String::new(),
            include_folders: false,
        }),
    )
    .await?
    .1)
}
/// The selected sample of a remote source as the run input and proof.
async fn sampled(
    db: &Database,
    actor: Uuid,
    source: &Value,
    sample: Value,
) -> Result<Value, ApiError> {
    let mut source = source.clone();
    source["trigger"]["sample"] = sample;
    let mut read = db.mcp_actor(actor).await?;
    let seen =
        crate::code_workflow::event_lookup(&mut read, &source, &Value::Null, Principal::default())
            .await?;
    read.commit().await?;
    seen.read(db).await
}
fn uid(row: &Value) -> Result<u64, ApiError> {
    row["uid"].as_u64().ok_or_else(invalid)
}

/// A mailbox a connection carries is not read for this: the sync says what arrived in its inbox, as events, and `high`
/// is the last one looked at.
async fn arrived(
    db: &Database,
    actor: Uuid,
    source: &Value,
    previous: Option<&Value>,
    prior: Option<&Value>,
) -> Result<Value, ApiError> {
    let chosen = &source["trigger"];
    if chosen["mailbox"] != "INBOX" {
        return Err(crate::mail_google::INBOX_ONLY);
    }
    let account = uuid(&chosen["account_id"])?;
    let mut tx = db.mcp_actor(actor).await?;
    if previous.is_none() {
        let off: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM inbox_preferences WHERE payload->>'poll_minutes'='0')",
        )
        .fetch_one(tx.connection())
        .await?;
        if off {
            return Err(crate::mail_google::NO_LOOK);
        }
        let high: i64 = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events")
            .fetch_one(tx.connection())
            .await?;
        return Ok(json!({"validity":"1","high":high}));
    }
    let mut high = prior.map_or(Ok(0), |p| p["high"].as_i64().ok_or_else(invalid))?;
    // A mail moved out of the inbox meanwhile is none for this folder, as with a mail server.
    let rows: Vec<(i64, i64, Option<String>)> = sqlx::query_as("SELECT e.id,m.uid,m.metadata->>'sender' FROM events e JOIN inbox_message_states m ON m.id=(e.payload->>'id')::uuid AND m.account_id=$1 AND m.folder='INBOX' WHERE e.id>$2 AND e.kind='mail.received' AND e.payload->>'account'=$1::text ORDER BY e.id LIMIT 300")
        .bind(account)
        .bind(high)
        .fetch_all(tx.connection())
        .await?;
    tx.commit().await?;
    let sender = caseless::default_case_fold_str(chosen["sender"].as_str().unwrap_or(""));
    // A mail Google does not give holds `high` back until a later one is read: only then is it the mail that is gone,
    // not Google that fails.
    let mut held = None;
    let mut missed = 0;
    for (event, mail, from) in rows {
        if caseless::default_case_fold_str(from.as_deref().unwrap_or("")).contains(&sender) {
            let sample = json!({"uid":mail,"validity":"1"});
            match sampled(db, actor, source, sample.clone()).await {
                Ok(snapshot) => {
                    (held, missed) = (None, 0);
                    // Reading says where it stands at Google now.
                    let mut tx = db.mcp_actor(actor).await?;
                    let here: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_message_states WHERE id=$1::text::uuid AND folder='INBOX')")
                        .bind(snapshot["proof"]["message_id"].as_str())
                        .fetch_one(tx.connection())
                        .await?;
                    tx.commit().await?;
                    if here {
                        return Ok(
                            json!({"key":mail.to_string(),"proof":snapshot["proof"]["signature"],"validity":"1","high":event,"sample":sample,"data":snapshot["data"],"snapshot":snapshot}),
                        );
                    }
                }
                Err(error) if error.0 == StatusCode::UNPROCESSABLE_ENTITY => {
                    held.get_or_insert(error);
                    missed += 1;
                    // ten in a row end the pass, so a failing Google is not asked for all 300 mails; ten
                    // deleted in a row would wait until their events are forgotten.
                    if missed == 10 {
                        break;
                    }
                }
                // Not at the next tick again: every ask counts against the quota of the day.
                Err(error)
                    if error.0.is_server_error() && !crate::mail_folders::own_limit(&error) =>
                {
                    return Err(ApiError(StatusCode::TOO_MANY_REQUESTS, error.1));
                }
                Err(error) => return Err(error),
            }
        }
        if held.is_none() {
            high = event;
        }
    }
    match held {
        // Nothing after it could be read: asked again later, like "too much".
        Some(error) => Err(ApiError(StatusCode::TOO_MANY_REQUESTS, error.1)),
        None => Ok(json!({"validity":"1","high":high})),
    }
}

/// Mail and calendar observation; only ever runs outside the clock and outside row locks.
async fn observe_remote(
    db: &Database,
    actor: Uuid,
    source: &Value,
    previous: Option<&Value>,
    now: Timestamp,
) -> Result<Value, ApiError> {
    let chosen = &source["trigger"];
    let prior = previous.filter(|v| v.as_object().is_some_and(|o| !o.is_empty()));
    if kind(source) == "message" {
        let mut tx = db.mcp_actor(actor).await?;
        let carried = crate::mail_google::carries(&mut tx, uuid(&chosen["account_id"])?).await?;
        tx.commit().await?;
        if carried {
            return arrived(db, actor, source, previous, prior).await;
        }
        let listed = headers(db, actor, chosen, None).await?;
        if prior.is_some_and(|p| p["validity"] != listed["validity"]) {
            return Err(conflict(
                "Das Postfach wurde erneuert. Erneut testen und freigeben.",
            ));
        }
        let mut rows = listed["messages"].as_array().ok_or_else(invalid)?.clone();
        let old = prior.map_or(Ok(0), |p| p["high"].as_u64().ok_or_else(invalid))?;
        let mut high = old;
        for row in &rows {
            high = high.max(uid(row)?);
        }
        let mut result = json!({"validity":listed["validity"],"high":high});
        if previous.is_none() {
            return Ok(result);
        }
        // Do not silently miss a burst beyond the transport's bounded page.
        let mut before = listed["before"].as_u64();
        while let Some(page) = before
            && rows.last().is_some_and(|r| r["uid"].as_u64() > Some(old))
        {
            if rows.len() >= 300 {
                return Err(conflict(
                    "Mehr als 300 neue Nachrichten. Postfach prüfen und erneut freigeben.",
                ));
            }
            let next = headers(
                db,
                actor,
                chosen,
                Some(u32::try_from(page).map_err(|_| invalid())?),
            )
            .await?;
            if next["validity"] != listed["validity"] {
                return Err(conflict("Das Postfach wurde erneuert."));
            }
            rows.extend(
                next["messages"]
                    .as_array()
                    .ok_or_else(invalid)?
                    .iter()
                    .cloned(),
            );
            before = next["before"].as_u64();
        }
        let mut fresh = rows
            .into_iter()
            .filter(|r| r["uid"].as_u64() > Some(old))
            .collect::<Vec<_>>();
        fresh.sort_by_key(|r| r["uid"].as_u64());
        let sender = caseless::default_case_fold_str(chosen["sender"].as_str().unwrap_or(""));
        for row in fresh {
            if !caseless::default_case_fold_str(row["sender"].as_str().unwrap_or(""))
                .contains(&sender)
            {
                continue;
            }
            let sample = json!({"uid":row["uid"],"validity":listed["validity"]});
            let snapshot = sampled(db, actor, source, sample.clone()).await?;
            result = json!({"key":row["uid"].to_string(),"proof":snapshot["proof"]["signature"],"validity":listed["validity"],"high":row["uid"],"sample":sample,"data":snapshot["data"],"snapshot":snapshot});
            return Ok(result);
        }
        return Ok(result);
    }
    let reader = crate::mail_folders::Principal::Actor(actor);
    let rows = crate::code_workflow::calendar_rows(db, reader, chosen).await?;
    calendar_match(&rows, chosen, previous, now)
}

/// The next unconsumed calendar occurrence or change; unmatched changes stay in the baseline.
fn calendar_match(
    rows: &[Value],
    chosen: &Value,
    previous: Option<&Value>,
    now: Timestamp,
) -> Result<Value, ApiError> {
    let mode = chosen["event"].as_str().unwrap_or("upcoming");
    let key = |row: &Value| -> String {
        if mode == "upcoming" {
            python_ascii(&python_compact(&json!([row["uid"], row["start"]])))
        } else {
            row["uid"]
                .as_str()
                .map_or_else(|| row["uid"].to_string(), str::to_owned)
        }
    };
    let fingerprint = |row: &Value| -> Result<String, ApiError> {
        if mode != "upcoming" && row["recurring"] == true {
            if row["etag"].as_str().is_none_or(str::is_empty) {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Für Serienänderungen muss der Kalender eine Ereignisfassung (ETag) liefern.",
                ));
            }
            return Ok(signature(
                &json!({"uid":row["uid"],"path":row["path"],"etag":row["etag"]}),
            ));
        }
        Ok(signature(row))
    };
    let mut current = serde_json::Map::new();
    for row in rows {
        current.insert(key(row), json!(fingerprint(row)?));
    }
    let Some(previous) = previous else {
        return Ok(json!({"known":current,"fired":[],"checked_at":isoformat(now)}));
    };
    let known = previous["known"].as_object().cloned().unwrap_or_default();
    let mut fired = previous["fired"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|v| v.as_str().map(str::to_owned))
        .collect::<BTreeSet<_>>();
    let checked = previous["checked_at"]
        .as_str()
        .map_or(Ok(now), |v| v.parse::<Timestamp>().map_err(|_| invalid()))?;
    let recent = |fired: BTreeSet<String>| {
        let all = fired.into_iter().collect::<Vec<_>>();
        json!(all[all.len().saturating_sub(1000)..])
    };
    let zone = jiff::tz::TimeZone::get(chosen["timezone"].as_str().unwrap_or("UTC"))
        .map_err(|_| invalid())?;
    for row in rows {
        let identity = key(row);
        let observed = current[&identity].as_str().ok_or_else(invalid)?.to_owned();
        let occurrence = format!("upcoming:{identity}");
        let matches = if mode == "upcoming" {
            let start = row["start"].as_str().ok_or_else(invalid)?;
            let when = if start.len() > 10 {
                start.parse::<Timestamp>().map_err(|_| {
                    ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Der Termin braucht eine Zeitzone.",
                    )
                })?
            } else {
                start
                    .parse::<jiff::civil::Date>()
                    .map_err(|_| invalid())?
                    .to_zoned_datetime(zone.clone())
                    .map_err(|_| invalid())?
                    .timestamp()
            };
            let due = when - SignedDuration::from_mins(chosen["minutes"].as_i64().unwrap_or(30));
            checked.max(now - SignedDuration::from_hours(24)) < due
                && due <= now
                && !fired.contains(&occurrence)
                && !fired.contains(&observed)
        } else if mode == "created" {
            !known.contains_key(&identity)
        } else {
            known
                .get(&identity)
                .is_some_and(|v| v.as_str() != Some(&observed))
        };
        if matches {
            fired.insert(if mode == "upcoming" {
                occurrence.clone()
            } else {
                observed.clone()
            });
            // Keep unconsumed changes in the previous baseline for the next tick.
            let mut accepted = known.clone();
            accepted.insert(identity, json!(observed));
            let snapshot = crate::code_workflow::calendar_event(row)?;
            return Ok(
                json!({"key":if mode=="upcoming" {signature(&json!(occurrence))} else {observed},"proof":snapshot["proof"]["signature"],"known":accepted,"fired":recent(fired),"checked_at":previous.get("checked_at").cloned().unwrap_or_else(||json!(isoformat(now))),"sample":{"uid":row["uid"],"start":row["start"]},"data":snapshot["data"],"snapshot":snapshot}),
            );
        }
    }
    Ok(json!({"known":current,"fired":recent(fired),"checked_at":isoformat(now)}))
}

/// One due trigger in its locked transaction: observe, admit and start at most one run.
async fn dispatch(
    db: &Database,
    tx: &mut RequestTransaction,
    item: &Value,
    row: &Value,
    now: Timestamp,
    remote: Option<Value>,
) -> Result<(), ApiError> {
    let mut plan = plan(item)?;
    let mut chosen = source(&plan)?;
    let kind = kind(&chosen).to_owned();
    let entry = uuid(&item["id"])?;
    let bound = row["desktop_bound"] == true;
    if bound && row["device_revision"].as_i64().is_none_or(|v| v < 1) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die gespeicherte automatische Code-Gerätefreigabe ist unvollständig.",
        ));
    }
    let device = row["device_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    let denied = || ApiError(StatusCode::FORBIDDEN, crate::code_library::DEVICE_DENIED);
    let mut grant = None;
    if let Some(device) = device {
        tx.clock_device(device, bound || !row["device_revision"].is_null())
            .await
            .map_err(|_| denied())?;
        if bound || !row["device_revision"].is_null() {
            let revision: i32 = sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,$2)")
                .bind(device)
                .bind(row["device_revision"].as_i64().map(|v| v as i32))
                .fetch_one(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::code_library::DEVICE_DENIED))?;
            grant = Some((device, revision));
        } else {
            Principal {
                device: Some(device),
                bound: false,
            }
            .area(tx, "tasks")
            .await?;
        }
    }
    if item["archived"] == true || item["revision"] != row["entry_revision"] {
        return Err(conflict(
            "Gespeicherter Ablauf geändert. Bitte erneut testen und aktivieren.",
        ));
    }
    if kind == "folder" {
        folder_binding(tx, &chosen["trigger"]).await?;
    }
    if open(tx, entry).await? {
        return Ok(());
    }
    if kind != "clock" {
        let created: Option<Timestamp> = sqlx::query_scalar::<_, String>("SELECT to_jsonb(created)#>>'{}' FROM code_block_runs WHERE entry_id=$1 AND NOT testing AND value->'event'->>'background'='true' AND created>$2::text::timestamptz ORDER BY created DESC OFFSET 5 LIMIT 1")
            .bind(entry).bind((now-SignedDuration::from_mins(5)).to_string()).fetch_optional(tx.connection()).await?
            .map(|v| v.parse()).transpose().map_err(|_| invalid())?;
        if let Some(created) = created {
            sqlx::query("UPDATE code_block_triggers SET next_run=$2::text::timestamptz,error=$3 WHERE entry_id=$1")
                .bind(entry).bind((created+SignedDuration::from_mins(5)).to_string()).bind(policy::BURST).execute(tx.connection()).await?;
            return Ok(());
        }
        if row["error"] == policy::BURST {
            sqlx::query("UPDATE code_block_triggers SET error='' WHERE entry_id=$1")
                .bind(entry)
                .execute(tx.connection())
                .await?;
        }
    }
    let previous = matches!(
        kind.as_str(),
        "folder" | "note" | "message" | "calendar" | "service"
    )
    .then_some(&row["observed"]);
    let mut observed = match remote {
        Some(observed) => observed,
        None => observe(tx, &chosen, previous, now).await?,
    };
    let snapshot = observed
        .as_object_mut()
        .and_then(|o| o.remove("snapshot"))
        .unwrap_or(Value::Null);
    let mut revisions = json!({});
    let stamp = if kind != "clock" {
        sqlx::query(
            "UPDATE code_block_triggers SET next_run=$2::text::timestamptz WHERE entry_id=$1",
        )
        .bind(entry)
        .bind((now + SignedDuration::from_secs(15)).to_string())
        .execute(tx.connection())
        .await?;
        let event_kind = matches!(kind.as_str(), "note" | "message" | "calendar" | "service");
        if event_kind && observed.get("key").is_none()
            || kind == "folder" && observed.get("id").is_none()
        {
            observe_only(tx, entry, observed).await?;
            return Ok(());
        }
        if observed == row["observed"] {
            return Ok(());
        }
        let mode = chosen["trigger"]["event"].as_str().unwrap_or("any");
        if kind == "project" && mode != "any" {
            let old = &row["observed"];
            let empty = serde_json::Map::new();
            let now_states = observed["task_states"].as_object().ok_or_else(invalid)?;
            let before = old["task_states"].as_object().unwrap_or(&empty);
            let matches = match mode {
                "task_status" => now_states
                    .iter()
                    .any(|(k, v)| before.get(k).is_some_and(|b| b != v)),
                "task_created" => now_states.keys().any(|k| !before.contains_key(k)),
                _ => observed["materials"] != *old.get("materials").unwrap_or(&json!([])),
            };
            if !matches {
                observe_only(tx, entry, observed).await?;
                return Ok(());
            }
        }
        match kind.as_str() {
            "note" => chosen["ref"] = observed["ref"].clone(),
            "message" | "calendar" => chosen["trigger"]["sample"] = observed["sample"].clone(),
            "service" => chosen["trigger"]["sample_id"] = observed["sample_id"].clone(),
            "folder" => {
                chosen["ref"] = json!({"id":observed["id"],"kind":"file","revision":observed["revision"],"mode":"reference"})
            }
            "file" => {
                if observed["family"] != row["observed"]["family"] {
                    return Err(conflict(
                        "Die ausgewählte Dateifolge wurde geändert. Bitte erneut auswählen.",
                    ));
                }
                chosen["ref"]["id"] = observed["id"].clone();
                chosen["ref"]["revision"] = observed["revision"].clone();
            }
            _ => {
                chosen["revision"] = observed["revision"].clone();
                revisions[chosen["project_id"].as_str().ok_or_else(invalid)?] =
                    observed["revision"].clone();
            }
        }
        plan["nodes"][0]["config"] = json!(python_compact(&chosen));
        // A later event for the same current head must not duplicate its run.
        python_json(&if event_kind {
            json!({"kind":kind,"key":observed["key"]})
        } else {
            let mut value = observed.clone();
            if kind == "folder" {
                value
                    .as_object_mut()
                    .ok_or_else(invalid)?
                    .remove("event_id");
            }
            value
        })
    } else {
        let next = row["next_run"]
            .as_str()
            .and_then(|v| v.replacen(' ', "T", 1).parse::<Timestamp>().ok())
            .ok_or_else(invalid)?;
        isoformat(next)
    };
    let key = format!(
        "trigger:{}:{}",
        item["revision"],
        &python_digest(&stamp)[..32]
    );
    let exists: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$1 AND idempotency_key=$2)",
    )
    .bind(entry)
    .bind(&key)
    .fetch_one(tx.connection())
    .await?;
    if !exists {
        let mut origin = match kind.as_str() {
            "folder" | "note" | "project" => observed["event_id"].as_i64().filter(|v| *v > 0),
            _ => None,
        };
        if kind == "note" && origin.is_none() || kind == "file" {
            let (prefix, id) = if kind == "note" {
                ("document.changed", &observed["ref"]["id"])
            } else {
                ("file.%", &observed["id"])
            };
            origin = sqlx::query_scalar(
                "SELECT id FROM events WHERE kind LIKE $1 AND subject=$2 ORDER BY id DESC LIMIT 1",
            )
            .bind(prefix)
            .bind(id.as_str().ok_or_else(invalid)?)
            .fetch_optional(tx.connection())
            .await?;
        }
        // Where this automation's own change came after another's, the other one is the cause: no loop of its own.
        if kind == "project" {
            let theirs: Option<i64> = sqlx::query_scalar("SELECT id FROM events WHERE project_id=$1 AND kind='project.changed' AND id>$2 AND NOT coalesce(payload->'automation_origin' ? $3,false) ORDER BY id DESC LIMIT 1")
                .bind(uuid(&chosen["project_id"])?)
                .bind(row["observed"]["event_id"].as_i64())
                .bind(policy::token(tx.session.id, entry))
                .fetch_optional(tx.connection())
                .await?;
            origin = theirs.or(origin);
        }
        let parent = match origin {
            Some(event) => policy::event_origin(tx, event).await?,
            None => vec![],
        };
        let path = policy::origin(&parent, tx.session.id, entry)
            .map_err(|reason| ApiError(StatusCode::CONFLICT, reason))?;
        let mut extra = json!({"event":{"background":true,"kind":kind,"observed":observed,"trigger_revision":row["revision"],"automation_origin":path}});
        if revisions.as_object().is_some_and(|v| !v.is_empty()) {
            extra["project_revisions"] = revisions;
        }
        let mut code = item.clone();
        code["definition"]["flow"] = json!(python_compact(&plan));
        let mut remote = None;
        if matches!(kind.as_str(), "message" | "calendar" | "service") {
            let principal = Principal {
                device: crate::task_read::device(tx),
                bound: grant.is_some(),
            };
            let mut snapshot = if kind == "service" {
                crate::code_workflow::event_snapshot(db, tx, &chosen, &Value::Null, principal)
                    .await?
            } else {
                snapshot
            };
            if snapshot["proof"]["signature"] != observed["proof"] {
                return Err(conflict(
                    "Die Ereignisquelle wurde zwischen Beobachten und Start geändert.",
                ));
            }
            snapshot["binding"] =
                crate::code_workflow::event_binding(tx, &chosen, principal).await?;
            remote = Some(snapshot);
        }
        let proof = CodeTask {
            entry,
            revision: item["revision"].as_i64().ok_or_else(invalid)? as i32,
            device: grant,
            library: true,
        };
        let run = crate::code_flow::start(
            tx,
            &code,
            &proof,
            "",
            (&key, false),
            (remote.as_ref(), Some(&extra)),
        )
        .await?;
        if kind == "project"
            && !run["value"]["project_metadata"]
                .as_object()
                .is_some_and(|m| m.values().any(|v| *v == observed["metadata_signature"]))
        {
            return Err(conflict(
                "Der Projektstatus wurde nach dem Auslösen geändert. Bitte erneut prüfen.",
            ));
        }
    }
    sqlx::query("UPDATE code_block_triggers SET next_run=$2::text::timestamptz,observed=$3 WHERE entry_id=$1")
        .bind(entry).bind(next_time(&plan, now)?.map(|v| v.to_string())).bind(SqlJson(observed)).execute(tx.connection()).await?;
    Ok(())
}

async fn observe_only(
    tx: &mut RequestTransaction,
    entry: Uuid,
    observed: Value,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE code_block_triggers SET observed=$2 WHERE entry_id=$1")
        .bind(entry)
        .bind(SqlJson(observed))
        .execute(tx.connection())
        .await?;
    Ok(())
}
async fn stop(tx: &mut RequestTransaction, row: &Value, error: &ApiError) -> Result<(), ApiError> {
    let reason = error.1.chars().take(2000).collect::<String>();
    sqlx::query("UPDATE code_block_triggers SET enabled=false,error=$5,revision=revision+1,next_run=NULL,updated=now() WHERE entry_id=$1 AND owner_id=$2 AND revision=$3 AND entry_revision=$4 AND enabled")
        .bind(uuid(&row["entry_id"])?).bind(uuid(&row["owner_id"])?).bind(row["revision"].as_i64().ok_or_else(invalid)? as i32).bind(row["entry_revision"].as_i64().ok_or_else(invalid)? as i32).bind(reason).execute(tx.connection()).await?;
    Ok(())
}
fn busy(error: &ApiError) -> bool {
    matches!(
        error.0,
        StatusCode::SERVICE_UNAVAILABLE
            | StatusCode::INTERNAL_SERVER_ERROR
            | StatusCode::TOO_MANY_REQUESTS
    )
}
async fn actor(db: &Database, owner: Uuid) -> Result<Option<RequestTransaction>, ApiError> {
    match db.mcp_actor(owner).await {
        Ok(mut tx) => {
            sqlx::query("SET LOCAL lock_timeout='250ms'")
                .execute(tx.connection())
                .await?;
            Ok(Some(tx))
        }
        Err(crate::access::Error::Login) => Ok(None),
        Err(error) => Err(error.into()),
    }
}
/// The current entry and trigger, or `None` while an editor holds the entry.
async fn due(
    tx: &mut RequestTransaction,
    seed: &Value,
    now: Timestamp,
) -> Result<Option<(Value, Value)>, ApiError> {
    let item: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(e) FROM code_library e WHERE id=$1 FOR UPDATE SKIP LOCKED",
    )
    .bind(uuid(&seed["entry_id"])?)
    .fetch_optional(tx.connection())
    .await?;
    let Some(SqlJson(item)) = item else {
        return Ok(None);
    };
    let row = trigger(tx, &item, true).await?;
    let ready = row["enabled"] == true
        && row["revision"] == seed["revision"]
        && row["entry_revision"] == seed["entry_revision"]
        && row["next_run"]
            .as_str()
            .and_then(|v| v.replacen(' ', "T", 1).parse::<Timestamp>().ok())
            .is_some_and(|v| v <= now || seed["woken"] == true);
    Ok(ready.then_some((item, row)))
}
/// Dispatch inside a savepoint; a rejected start stops this trigger visibly.
async fn settle(
    db: &Database,
    mut tx: RequestTransaction,
    item: &Value,
    row: &Value,
    now: Timestamp,
    remote: Option<Value>,
) -> Result<(), ApiError> {
    sqlx::query("SAVEPOINT block_trigger")
        .execute(tx.connection())
        .await?;
    match dispatch(db, &mut tx, item, row, now, remote).await {
        Ok(()) => {
            sqlx::query("RELEASE SAVEPOINT block_trigger")
                .execute(tx.connection())
                .await?;
        }
        Err(error) if error.0.is_client_error() => {
            sqlx::query("ROLLBACK TO SAVEPOINT block_trigger")
                .execute(tx.connection())
                .await?;
            stop(&mut tx, row, &error).await?;
        }
        Err(error) => return Err(error),
    }
    sqlx::query("UPDATE code_block_triggers SET updated=now() WHERE entry_id=$1")
        .bind(uuid(&item["id"])?)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(())
}

/// Slow sources run beside the clock: at most two accounts at once, one read per account.
static POLLS: std::sync::Mutex<BTreeSet<Uuid>> = std::sync::Mutex::new(BTreeSet::new());
fn spawn<F>(key: Uuid, work: F)
where
    F: std::future::Future<Output = Result<(), ApiError>> + Send + 'static,
{
    {
        let mut polls = POLLS.lock().unwrap_or_else(|e| e.into_inner());
        if polls.contains(&key) || polls.len() >= 2 {
            return;
        }
        polls.insert(key);
    }
    tokio::spawn(async move {
        if let Err(error) = work.await {
            eprintln!(
                "{}",
                json!({"event":"code.trigger_poll_failed","status":error.0.as_u16()})
            );
        }
        POLLS.lock().unwrap_or_else(|e| e.into_inner()).remove(&key);
    });
}

/// Slow source reads still in flight; the internal clock reports it to its operator and tests.
pub(crate) fn polling() -> usize {
    POLLS.lock().unwrap_or_else(|e| e.into_inner()).len()
}

async fn poll(db: Database, seed: Value, now: Timestamp) -> Result<(), ApiError> {
    let owner = uuid(&seed["owner_id"])?;
    let Some(mut tx) = actor(&db, owner).await? else {
        return Ok(());
    };
    let Some((item, row)) = due(&mut tx, &seed, now).await? else {
        return tx.commit().await.map_err(Into::into);
    };
    tx.commit().await?;
    let chosen = source(&plan(&item)?)?;
    let observed = observe_remote(&db, owner, &chosen, Some(&row["observed"]), now).await;
    let Some(mut tx) = actor(&db, owner).await? else {
        return Ok(());
    };
    let Some((item, current)) = due(&mut tx, &seed, now).await? else {
        return tx.commit().await.map_err(Into::into);
    };
    if current["observed"] != row["observed"] {
        return tx.commit().await.map_err(Into::into);
    }
    match observed {
        Ok(observed) => settle(&db, tx, &item, &current, now, Some(observed)).await,
        // Nobody was asked: the next tick tries again.
        Err(error) if crate::mail_folders::own_limit(&error) => {
            tx.commit().await.map_err(Into::into)
        }
        // Too much for the provider passes, and so does a resting account once she connects anew: the rule stays on and
        // asks again in an hour, not at the next tick.
        Err(error)
            if error.0 == StatusCode::TOO_MANY_REQUESTS
                || error.1 == crate::account_sign_in::MOVED.1 =>
        {
            sqlx::query("UPDATE code_block_triggers SET next_run=$2::text::timestamptz,updated=now() WHERE entry_id=$1")
                .bind(uuid(&current["entry_id"])?)
                .bind((now + SignedDuration::from_hours(1)).to_string())
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
            Ok(())
        }
        Err(error) if error.0.is_client_error() => {
            stop(&mut tx, &current, &error).await?;
            tx.commit().await?;
            Ok(())
        }
        Err(error) => Err(error),
    }
}

async fn advance(db: &Database, seed: &Value) -> Result<(), ApiError> {
    let owner = uuid(&seed["owner_id"])?;
    let (entry, id) = (uuid(&seed["entry_id"])?, uuid(&seed["id"])?);
    let Some(mut tx) = actor(db, owner).await? else {
        return Ok(());
    };
    let run: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM code_block_runs r WHERE id=$1 AND state='running'",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    tx.commit().await?;
    let Some(SqlJson(run)) = run else {
        return Ok(());
    };
    let device = run["value"]["device_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .map(|d| (d, run["value"].get("desktop_code_revision").is_some()));
    let revision = run["revision"].as_i64().ok_or_else(invalid)?;
    let caller = Caller::Clock(owner, device);
    match crate::code_block_runs::step(db, caller, entry, id, revision, "next").await {
        Ok(updated) => {
            if updated["revision"] == revision
                && let Some(mut tx) = actor(db, owner).await?
            {
                sqlx::query("UPDATE code_block_runs SET updated=now() WHERE id=$1")
                    .bind(id)
                    .execute(tx.connection())
                    .await?;
                tx.commit().await?;
            }
            Ok(())
        }
        Err(error) if busy(&error) || error.1 == crate::code_block_runs::STALE.1 => Ok(()),
        Err(error) if error.0.is_client_error() => {
            let Some(mut tx) = actor(db, owner).await? else {
                return Ok(());
            };
            sqlx::query("UPDATE code_block_runs SET state='failed',revision=revision+1,updated=now(),value=jsonb_set(jsonb_set(value,ARRAY['steps',cursor::text,'error'],to_jsonb($4::text)),ARRAY['steps',cursor::text,'state'],'\"failed\"') WHERE id=$1 AND owner_id=$2 AND revision=$3 AND state='running'")
                .bind(id).bind(owner).bind(revision as i32).bind(error.1.chars().take(2000).collect::<String>()).execute(tx.connection()).await?;
            tx.commit().await?;
            Ok(())
        }
        Err(error) => Err(error),
    }
}

/// The trigger half of the one native clock: due triggers first, then running typed runs.
/// A failed entry stays due and is reported; the tick goes on with the next one.
fn failed(seed: &Value) {
    eprintln!(
        "{}",
        json!({"event":"code.trigger.tick_failed","entry":seed["id"]})
    );
}

pub(crate) async fn tick(db: &Database, now: Timestamp) -> Result<(), ApiError> {
    if maintained().is_err() {
        return Ok(());
    }
    let Some(mut schedule) = db.block_trigger_schedule(&now.to_string()).await? else {
        return Ok(());
    };
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
    let mut remote = vec![];
    for seed in &schedule.rows {
        if std::time::Instant::now() > deadline {
            break;
        }
        // One trigger's failure must not stop the clock for every other account.
        let outcome: Result<bool, ApiError> = async {
            let owner = uuid(&seed["owner_id"])?;
            let Some(mut tx) = actor(db, owner).await? else {
                return Ok(false);
            };
            let current = match due(&mut tx, seed, now).await {
                Ok(Some(current)) => current,
                Ok(None) => {
                    // Release the skipped entry lock now, not when the pool reuses this connection.
                    tx.commit().await?;
                    return Ok(false);
                }
                Err(error) if busy(&error) => return Ok(false),
                Err(error) => {
                    if error.0.is_client_error()
                        && let Some(mut tx) = actor(db, owner).await?
                    {
                        stop(&mut tx, seed, &error).await?;
                        tx.commit().await?;
                    }
                    return Ok(false);
                }
            };
            let (item, row) = current;
            if matches!(kind(&source(&plan(&item)?)?), "message" | "calendar") {
                tx.commit().await?;
                return Ok(true);
            }
            match settle(db, tx, &item, &row, now, None).await {
                Err(error) if !busy(&error) => return Err(error),
                _ => {}
            }
            Ok(false)
        }
        .await;
        match outcome {
            Ok(true) => remote.push(seed.clone()),
            Ok(false) => {}
            Err(_) => failed(seed),
        }
    }
    // Runs started above take their first step in this same tick.
    for seed in schedule.block_runs(&now.to_string()).await? {
        if std::time::Instant::now() > deadline {
            break;
        }
        if matches!(seed["remote"].as_str(), Some("message" | "calendar")) {
            let Ok(owner) = uuid(&seed["owner_id"]) else {
                failed(&seed);
                continue;
            };
            let db = db.clone();
            spawn(owner, async move { advance(&db, &seed).await });
        } else if let Err(error) = advance(db, &seed).await
            && !busy(&error)
        {
            failed(&seed);
        }
    }
    // A running remote step of an account goes before polling that account again.
    for seed in remote {
        let db = db.clone();
        spawn(uuid(&seed["owner_id"])?, async move {
            poll(db, seed, now).await
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(uid: &str, start: &str, etag: &str) -> Value {
        json!({"uid":uid,"start":start,"end":start,"title":"Meeting","description":"Body","path":format!("/cal/{uid}.ics"),"etag":etag})
    }
    fn ok(value: Result<Value, ApiError>) -> Value {
        value.unwrap_or_else(|e| panic!("{}", e.1))
    }
    fn at(text: &str) -> Timestamp {
        text.parse().unwrap()
    }

    #[test]
    fn a_zero_minute_occurrence_fires_once_inside_its_window() {
        let chosen = json!({"kind":"calendar","event":"upcoming","minutes":0});
        let mut rows = vec![row("meeting", "2026-11-12T10:00:00+00:00", "\"one\"")];
        let base = ok(calendar_match(
            &rows,
            &chosen,
            None,
            at("2026-11-12T09:00:00Z"),
        ));
        let fired = ok(calendar_match(
            &rows,
            &chosen,
            Some(&base),
            at("2026-11-12T10:00:05Z"),
        ));
        assert!(fired["key"].is_string());
        assert_eq!(fired["data"]["subject"], "Meeting");
        let again = ok(calendar_match(
            &rows,
            &chosen,
            Some(&fired),
            at("2026-11-12T10:00:20Z"),
        ));
        assert!(again.get("key").is_none());
        rows[0]["description"] = json!("Edited after acceptance");
        rows[0]["etag"] = json!("\"later\"");
        let edited = ok(calendar_match(
            &rows,
            &chosen,
            Some(&fired),
            at("2026-11-12T10:00:25Z"),
        ));
        assert!(edited.get("key").is_none());
        // An occurrence older than a day is never replayed after downtime.
        let late = ok(calendar_match(
            &rows,
            &chosen,
            Some(&base),
            at("2026-11-14T10:00:00Z"),
        ));
        assert!(late.get("key").is_none());
    }

    #[test]
    fn moving_an_event_changes_it_but_never_creates_it() {
        let now = at("2026-11-12T09:00:00Z");
        let mut rows = vec![row("meeting", "2026-11-12T10:00:00+00:00", "\"one\"")];
        for mode in ["created", "changed"] {
            let chosen = json!({"kind":"calendar","event":mode});
            let base = ok(calendar_match(&rows, &chosen, None, now));
            let mut moved = rows.clone();
            moved[0]["start"] = json!("2026-11-12T12:00:00+00:00");
            let observed = ok(calendar_match(&moved, &chosen, Some(&base), now));
            assert_eq!(observed.get("key").is_some(), mode == "changed");
            if mode == "changed" {
                assert_eq!(observed["sample"]["start"], "2026-11-12T12:00:00+00:00");
                let again = ok(calendar_match(&moved, &chosen, Some(&observed), now));
                assert!(again.get("key").is_none());
            }
        }
        rows[0]["recurring"] = json!(true);
        rows[0]["etag"] = json!("");
        let chosen = json!({"kind":"calendar","event":"changed"});
        assert!(
            calendar_match(&rows, &chosen, None, now)
                .is_err_and(|e| e.0 == StatusCode::UNPROCESSABLE_ENTITY)
        );
    }

    #[test]
    fn a_series_changes_by_resource_revision_not_by_rolling_occurrences() {
        let now = at("2026-11-12T09:00:00Z");
        let mut first = row("series", "2026-11-12T10:00:00+00:00", "\"one\"");
        first["recurring"] = json!(true);
        let mut rows = vec![first.clone()];
        let mut second = first.clone();
        second["start"] = json!("2026-11-13T10:00:00+00:00");
        rows.push(second);
        let changed = json!({"kind":"calendar","event":"changed"});
        let created = json!({"kind":"calendar","event":"created"});
        let before_changed = ok(calendar_match(&rows, &changed, None, now));
        let before_created = ok(calendar_match(&rows, &created, None, now));
        let mut third = first.clone();
        third["start"] = json!("2026-11-14T10:00:00+00:00");
        rows.push(third);
        assert!(
            ok(calendar_match(&rows, &created, Some(&before_created), now))
                .get("key")
                .is_none()
        );
        assert!(
            ok(calendar_match(&rows, &changed, Some(&before_changed), now))
                .get("key")
                .is_none()
        );
        for row in &mut rows {
            row["title"] = json!("Series was edited");
            row["etag"] = json!("\"two\"");
        }
        let observed = ok(calendar_match(&rows, &changed, Some(&before_changed), now));
        assert_eq!(observed["data"]["subject"], "Series was edited");
        assert!(
            ok(calendar_match(&rows, &changed, Some(&observed), now))
                .get("key")
                .is_none()
        );
    }

    #[test]
    fn clock_stamps_keep_the_python_spelling() {
        assert_eq!(
            isoformat(at("2026-10-25T00:15:00Z")),
            "2026-10-25T00:15:00+00:00"
        );
        assert_eq!(
            isoformat(at("2026-10-25T00:15:00.5Z")),
            "2026-10-25T00:15:00.500000+00:00"
        );
    }
}
