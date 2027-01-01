//! File-result readers keep the current session and the original task's domain contract.
use crate::{
    access::{Device, RequestTransaction},
    api::ApiError,
};
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::{Row, types::Json};
use uuid::Uuid;

pub(crate) fn part(row: &Value) -> bool {
    !row["delegated_by"].is_null()
}

/// Only the detail reader may replace these private fields with a current, filtered record.
pub(crate) fn hide_sources(row: &mut Value) {
    let personal = part(row);
    if let Some(fields) = row.as_object_mut() {
        fields.remove("quellen");
        if let Some(trace) = fields
            .get_mut("engine_trace")
            .and_then(Value::as_object_mut)
        {
            trace.remove("check");
            trace.remove("source_start");
            trace.remove("code_wait");
            trace.remove("delivery");
            // Copies out of `result`, for the run itself and for a flow (`taskexec_engine`).
            trace.remove("shown_at_wait");
            trace.remove("answer");
            // The words of a running transcription, kept for a restart (`taskexec_audio`).
            trace.remove("heard");
        }
        if personal {
            for key in ["attachments", "context_ids", "context_sources"] {
                fields.remove(key);
            }
        }
    }
}

/// The text of a task that Lumen wrote is no word of the person: a woken turn and a subtask (`lumen_wrote_text`, the one
/// definition, which the SQL of the outflow guard asks as well). Such a task is not repeated and, as a subtask, not
/// continued as a conversation: its text would stand as the person's, outside the family that read what it rests on.
pub const LUMENS_TEXT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ein Auftrag, den Lumen selbst geschrieben hat (ein geweckter Zug oder ein Teilauftrag), lässt sich nicht erneut ausführen oder fortsetzen: Ein Wecken startet von selbst, wenn es fällig ist, und einen Teilauftrag stellt der Lauf, der ihn braucht.",
);

/// Whether Lumen wrote the text of the task (`lumen_wrote_text`).
pub async fn lumens_text(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT lumen_wrote_text(t) FROM tasks t WHERE t.id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .unwrap_or(false),
    )
}

/// The data owners whose rows a run that writes for `$destination` may show: those the person reaches whose members
/// include everyone who reads the destination. So a run for a project or a shared area shows nothing of the person's own.
macro_rules! shown_to {
    ($destination:literal) => {
        concat!(
            "(SELECT owner FROM (SELECT lumen_data_destinations() AS owner) source WHERE NOT EXISTS (SELECT 1 FROM lumen_data_members(",
            $destination,
            "::text::lumen_data_owner) recipient WHERE NOT EXISTS (SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id)))"
        )
    };
}
pub(crate) use shown_to;

/// A run of a Code project in the trash is not readable: `lumen_code_native_contract` asks for a project that is not
/// archived. The two task lists do not fetch it at all, or the database refuses it again at every call and logs
/// „code turn contract changed“.
macro_rules! not_trashed {
    ($t:literal) => {
        concat!(
            "NOT EXISTS(SELECT 1 FROM code_native_turns n JOIN code_library e ON e.id=n.entry_id WHERE n.task_id=",
            $t,
            ".id AND e.archived)"
        )
    };
}
pub(crate) use not_trashed;

/// The one read condition of the standard lists of tasks and conversations (`$t` names the table or its
/// alias): a run is left out when Lumen began it on its own (`tasks.asked` is false: a clock, an event, a
/// wake, a routine) and it completed, or when another run handed it work (`tasks.delegated_by`: a subtask is a
/// step of that run) and it ended, and in both cases it did not reach the person (no notice of its own) and
/// nothing waits on her (no step, request or proposal still open). Whatever kind of run it is, it is listed as
/// soon as one of these is not so, and a list that can show everything (`include_dismissed`) still does. What
/// the person began herself, or a program in her name, is always listed. Not `dismissed`: that is the person's
/// own removal.
#[macro_export]
macro_rules! listed {
    ($t:literal) => {
        concat!(
            "NOT ((",
            $t,
            ".state='completed' AND NOT ",
            $t,
            ".asked OR ",
            $t,
            ".delegated_by IS NOT NULL AND ",
            $t,
            ".state IN ('completed','failed','cancelled','interrupted'))",
            " AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.task_id=",
            $t,
            ".id)",
            " AND NOT EXISTS(SELECT 1 FROM acts a WHERE a.task_id=",
            $t,
            ".id AND a.state='proposed' AND a.expires>clock_timestamp())",
            " AND NOT EXISTS(SELECT 1 FROM service_calls c WHERE c.task_id=",
            $t,
            ".id AND c.state='pending' AND c.expires>clock_timestamp())",
            " AND NOT EXISTS(SELECT 1 FROM proposals p WHERE p.task_id=",
            $t,
            ".id AND p.state='pending' AND p.expires>clock_timestamp()))"
        )
    };
}
pub use listed;

/// Whether a run waits for work, not for the person's Yes (`$t` names the table or its alias): it has the state
/// `waiting_approval` and, in its generation, a subtask was handed work or work was named to wait for
/// (`engine_trace.awaits`), whatever state that is in already, and no request of a service waits for her answer. That is the condition on which the clock continues the run by itself
/// (`subtask::tick`, which asks the same): until it has, the run waits for its resumption, not for the person. Its next
/// generation is no longer that of the subtask, so a Yes it asks for later shows as one. The one definition of every row
/// of a task: the list, the conversations, the history and the full row.
#[macro_export]
macro_rules! waits_for_part {
    ($t:literal) => {
        concat!(
            "(",
            $t,
            ".state='waiting_approval' AND (EXISTS(SELECT 1 FROM tasks x WHERE x.delegated_by=",
            $t,
            ".id AND x.delegated_generation=",
            $t,
            ".generation) OR ",
            $t,
            ".engine_trace#>'{awaits,generation}' IS NOT DISTINCT FROM to_jsonb(",
            $t,
            ".generation)) AND NOT EXISTS(SELECT 1 FROM service_calls c WHERE c.task_id=",
            $t,
            ".id AND c.state IN ('pending','executing')))"
        )
    };
}
pub use waits_for_part;

/// Why a run waits for its model provider or was refused by it, at the place its own row has that
/// (`engine_trace.provider`): for the rows that only name a run. For its owner, as on the full row.
#[macro_export]
macro_rules! provider_note {
    ($t:literal) => {
        concat!(
            "CASE WHEN ",
            $t,
            ".actor_id=lumen_uid() AND jsonb_exists(",
            $t,
            ".engine_trace,'provider') THEN jsonb_build_object('engine_trace',jsonb_build_object('provider',",
            $t,
            ".engine_trace->'provider')) ELSE '{}'::jsonb END"
        )
    };
}
pub use provider_note;

// One projection for task details and the authenticated conversation history.
// Archived notices stay with their turn. Receipt IDs are never part of the display.
macro_rules! outcomes {
    () => {
        "(SELECT coalesce(jsonb_agg(jsonb_build_object('id',n.id,'title',n.title,'body',n.body,'final',n.origin->'final') ORDER BY n.id),'[]'::jsonb)
                     FROM notifications n WHERE n.user_id=lumen_uid() AND n.task_id=t.id AND t.actor_id=lumen_uid() AND jsonb_exists(n.origin,'evidence'))"
    };
}
pub(crate) use outcomes;

pub const DENIED: &str = "Die App-Sitzung oder Auftragsfreigabe wurde entzogen.";
pub(crate) const BUSY: &str = "Die Lesefreigabe ist gerade beschäftigt. Bitte erneut versuchen.";
pub fn policy(error: sqlx::Error, detail: &'static str) -> ApiError {
    match error.as_database_error().and_then(|e| e.code()).as_deref() {
        Some("42501") => ApiError(StatusCode::FORBIDDEN, detail),
        Some("55P03") => ApiError(StatusCode::SERVICE_UNAVAILABLE, BUSY),
        _ => error.into(),
    }
}
fn denied(detail: &'static str) -> ApiError {
    ApiError(StatusCode::FORBIDDEN, detail)
}
pub fn device(request: &RequestTransaction) -> Option<Uuid> {
    match request.session.device {
        Device::Browser | Device::Worker => None,
        Device::Mobile(id) | Device::Paired(id) | Device::Desktop { id, .. } => Some(id),
    }
}
pub(crate) fn reader(
    request: &RequestTransaction,
) -> Result<(&'static str, Option<Uuid>, Option<String>), ApiError> {
    Ok(match &request.session.device {
        Device::Browser => ("browser", None, Some(request.session.csrf.clone())),
        Device::Worker => ("legacy", None, None),
        Device::Mobile(id) => ("mobile", Some(*id), Some(request.session.csrf.clone())),
        Device::Paired(id) => ("native", Some(*id), None),
        // The chat window holds what its device holds and reads as the device itself.
        Device::Desktop { id, app } if app == "chat" => ("native", Some(*id), None),
        Device::Desktop { id, app } if app == "photos" => {
            ("photos", Some(*id), Some(request.session.csrf.clone()))
        }
        Device::Desktop { id, app } if app == "compose" => {
            ("compose", Some(*id), Some(request.session.csrf.clone()))
        }
        _ => return Err(denied(DENIED)),
    })
}
pub(crate) async fn public_row(
    tx: &mut RequestTransaction,
    id: Uuid,
    bound: bool,
) -> Result<Value, ApiError> {
    selected_row(tx, id, bound, Columns::Full).await
}

/// The entries of a stored list, each with the beginning of its words only; `$row` names the entry in the query.
macro_rules! begun {
    ($list:literal, $row:literal, $key:literal) => {
        concat!(
            "(CASE WHEN jsonb_typeof(",
            $list,
            ")='array' THEN (SELECT coalesce(jsonb_agg(CASE WHEN jsonb_typeof(",
            $row,
            ".e->'",
            $key,
            "')='string' THEN jsonb_set(",
            $row,
            ".e,'{",
            $key,
            "}',to_jsonb(left(",
            $row,
            ".e->>'",
            $key,
            "',2000))) ELSE ",
            $row,
            ".e END ORDER BY ",
            $row,
            ".n),'[]'::jsonb) FROM jsonb_array_elements(",
            $list,
            ") WITH ORDINALITY AS ",
            $row,
            "(e,n)) ELSE ",
            $list,
            " END)"
        )
    };
}

/// What the reader of a task gets of its row. The provider's own words on a refused run, and whether her
/// replacement model stood in, are for the run's owner only.
macro_rules! own_row {
    () => {
        "CASE WHEN t.actor_id=lumen_uid() THEN to_jsonb(t)-'quellen' ELSE (to_jsonb(t)-'quellen')#-'{engine_trace,provider}'#-'{engine_trace,fallback}'#-'{engine_trace,stood_in}' END"
    };
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Columns {
    Id,
    Progress,
    Full,
    /// The full row for a list: of what a person wrote or gave to read the beginning only, the task has it whole.
    /// Cut here, so that the long rows never reach the server's memory.
    Listed,
    List,
    Conversation,
}

pub(crate) async fn selected_row(
    tx: &mut RequestTransaction,
    id: Uuid,
    bound: bool,
    columns: Columns,
) -> Result<Value, ApiError> {
    selected_rows(tx, &[id], &[bound], columns)
        .await?
        .pop()
        .map(|(_, row)| row)
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))
}

/// The public rows of several tasks in one statement; `bound[i]` belongs to `ids[i]`.
pub(crate) async fn selected_rows(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    bound: &[bool],
    columns: Columns,
) -> Result<Vec<(Uuid, Value)>, ApiError> {
    let fields = match columns {
        // Search consumes only the reader's decision for each ID.
        Columns::Id => {
            let found: Vec<Uuid> = sqlx::query_scalar(
                "SELECT id FROM tasks WHERE id=ANY($1) AND NOT conversation_deleted",
            )
            .bind(ids)
            .fetch_all(tx.connection())
            .await?;
            return Ok(found
                .into_iter()
                .map(|id| (id, serde_json::json!({"id":id})))
                .collect());
        }
        Columns::Progress => "jsonb_build_object('id',t.id,'state',t.state,'result',t.result)",
        Columns::Full => own_row!(),
        Columns::Listed => concat!(
            own_row!(),
            "||jsonb_build_object('prompt',left(t.prompt,2000),'checkpoint',left(t.checkpoint,2000),'attachments',",
            begun!("t.attachments", "a", "text"),
            ",'said',",
            begun!("t.said", "s", "text"),
            ",'history_snapshot',(CASE WHEN jsonb_typeof(t.history_snapshot)='array' THEN (SELECT coalesce(jsonb_agg(h.e||CASE WHEN jsonb_typeof(h.e->'prompt')='string' THEN jsonb_build_object('prompt',left(h.e->>'prompt',2000)) ELSE '{}'::jsonb END||CASE WHEN jsonb_typeof(h.e->'said')='array' THEN jsonb_build_object('said',",
            begun!("h.e->'said'", "w", "text"),
            ") ELSE '{}'::jsonb END ORDER BY h.n),'[]'::jsonb) FROM jsonb_array_elements(t.history_snapshot) WITH ORDINALITY AS h(e,n)) ELSE t.history_snapshot END))"
        ),
        Columns::List => {
            "jsonb_build_object('id',t.id,'title',t.title,'state',t.state,'kind',t.kind,'revision',t.revision,'conversation_id',t.conversation_id,'created',t.created)"
        }
        Columns::Conversation => {
            "jsonb_build_object('id',t.id,'kind',t.kind,'state',t.state,'created',t.created,'conversation_id',t.conversation_id)"
        }
    };
    // The subtasks a run handed work to (title, state, id), on its full row: the person sees them as steps of the run.
    let parts = if matches!(columns, Columns::Full | Columns::Listed) {
        concat!(
            ",'parts',(SELECT coalesce(jsonb_agg(jsonb_build_object('id',x.id,'title',x.title,'state',x.state)||",
            provider_note!("x"),
            " ORDER BY x.created,x.id),'[]'::jsonb) FROM tasks x WHERE x.delegated_by=t.id),
         'outcomes',",
            outcomes!(),
            ",
         'infrastructure_plans',(SELECT coalesce(jsonb_agg(p.id ORDER BY p.created,p.id),'[]'::jsonb)
                                 FROM infrastructure_proposals p WHERE t.state='waiting_approval' AND p.task_id=t.id AND p.user_id=lumen_uid()
                                 AND p.state='pending' AND p.expires>clock_timestamp() AND p.task_generation=t.generation),
         'waiting',(SELECT count(*) FROM acts a WHERE a.task_id=t.id AND a.state='proposed' AND a.expires>clock_timestamp()),
         'read_by_chat',EXISTS(SELECT 1 FROM tasks q JOIN chat_runs c ON c.task_id=q.id AND c.message_id IS NOT NULL
                               WHERE q.conversation_id=t.conversation_id)"
        )
    } else {
        ""
    };
    // The list of conversations says the same word as the conversation for a run that waits for the model provider.
    let provider = if columns == Columns::Conversation {
        "CASE WHEN t.actor_id=lumen_uid() AND t.state='queued' AND t.engine_trace#>>'{provider,state}'='waiting' THEN jsonb_build_object('engine_trace',jsonb_build_object('provider',jsonb_build_object('state','waiting'))) ELSE '{}'::jsonb END"
    } else {
        "'{}'::jsonb"
    };
    let waits = waits_for_part!("t");
    let query = format!(
        "SELECT t.id,{fields}||{provider}||CASE WHEN t.actor_id=lumen_uid() AND t.engine_trace ? 'check' THEN jsonb_build_object('check',t.engine_trace->'check') ELSE '{{}}'::jsonb END||jsonb_build_object('routine_name',r.name,'routine_enabled',r.enabled AND r.ended IS NULL,'routine_ended',r.ended IS NOT NULL,'current_routine_revision',r.revision,'lumens_text',lumen_wrote_text(t),'waits_for_part',{waits},'waits_for_service',t.state='waiting_approval' AND EXISTS(SELECT 1 FROM service_calls sc JOIN service_access sa ON sa.id=sc.service_id AND NOT sa.revoked WHERE sc.task_id=t.id AND sc.state='pending' AND sc.expires>clock_timestamp() AND sc.user_id=lumen_uid()),'can_delete',t.kind='assistant' AND NOT lumen_awaited(t) AND t.actor_id=lumen_uid() AND (t.data_owner).user_id=lumen_uid() AND (t.data_owner).project_id IS NULL AND NOT EXISTS(SELECT 1 FROM tasks other WHERE other.conversation_id=t.conversation_id AND (other.actor_id<>lumen_uid() OR other.data_owner<>t.data_owner)),'can_write',lumen_data_role(t.data_owner) IN ('manager','editor'),'can_control',NOT s.bound AND lumen_data_role(t.data_owner) IN ('manager','editor') AND NOT (t.kind IN ('radio_script','meeting_summary') AND t.state IN ('paused','completed','failed','cancelled','interrupted')),'conversation_title',root.title,'project_context',CASE WHEN pc.task_id IS NULL THEN NULL ELSE jsonb_build_object('id',pc.project_id,'revision',pc.project_revision,'title',pc.metadata->>'title','purpose',coalesce(pc.metadata->>'purpose','conversation')) || CASE WHEN pc.metadata->>'format' IS NULL THEN '{{}}'::jsonb ELSE jsonb_build_object('format',pc.metadata->'format','length',pc.metadata->'length') END END{parts}) FROM unnest($1::uuid[],$2::boolean[]) AS s(id,bound) JOIN tasks t ON t.id=s.id LEFT JOIN tasks root ON root.id=t.conversation_id AND root.data_owner=t.data_owner LEFT JOIN routines r ON r.id=t.routine_id LEFT JOIN project_chat_contexts pc ON pc.task_id=t.id WHERE NOT t.conversation_deleted"
    );
    let mut rows = sqlx::query_as::<_, (Uuid, Json<Value>)>(sqlx::AssertSqlSafe(query))
        .bind(ids)
        .bind(bound)
        .fetch_all(tx.connection())
        .await?;
    if matches!(columns, Columns::Full | Columns::Listed) {
        let mut turns = Vec::new();
        for (_, Json(row)) in &mut rows {
            if !row["parent_id"].is_null() {
                turns.push(&mut *row);
            }
        }
        crate::code_runtime::history::present_turns(tx, turns).await?;
        let snapshots = rows
            .iter_mut()
            .filter_map(|(_, Json(row))| row.get_mut("history_snapshot")?.as_array_mut())
            .flatten()
            .collect();
        crate::code_runtime::history::present_turns(tx, snapshots).await?;
    }
    let (en, zone) = if rows.iter().any(|(_, row)| row.0["check"].is_object()) {
        crate::look::reader(tx).await?
    } else {
        (false, jiff::tz::TimeZone::UTC)
    };
    Ok(rows
        .into_iter()
        .map(|(id, row)| {
            let mut value = crate::file_read::public(row.0);
            if value["check"].is_object() {
                crate::look::show(tx, &mut value, en, &zone);
            }
            if let Some(fields) = value.as_object_mut() {
                fields.remove("photo_background");
            }
            (id, value)
        })
        .collect())
}

/// The generic result fences of several tasks in one statement, each row in the order of `result_area`:
/// Code turn, Audio task, PDF task, then the plain reader. An absent result goes to the row reader.
pub(crate) async fn plain_fences(
    request: &mut RequestTransaction,
    ids: &[Uuid],
    origin: &str,
    area: &str,
    simple_apps: bool,
) -> Result<Vec<(Uuid, Option<bool>)>, ApiError> {
    let (kind, device, csrf) = reader(request)?;
    // A private Code entry without a project has no project grant to check, and an
    // Audio task with no context or attachments has no additional source rows to lock.
    // Their normal contract functions still lock and validate the original task and app.
    let rows = sqlx::query_as(
        "SELECT c.id, CASE
           WHEN k.code AND $7 AND EXISTS (SELECT 1 FROM code_native_turns n JOIN code_library e ON e.id=n.entry_id
               WHERE n.task_id=c.id AND e.kind='code' AND NOT e.archived AND e.project_id IS NULL FOR SHARE OF e) THEN true
           WHEN a.audio IS NOT NULL AND $7 THEN (SELECT job.kind<>'speech' FROM tasks job
               WHERE job.id=c.id AND NOT job.conversation_deleted AND job.context_ids='[]'::jsonb
                 AND job.attachments='[]'::jsonb FOR SHARE)
           ELSE g.bound END
         FROM unnest($1::uuid[]) AS c(id) JOIN tasks t ON t.id=c.id AND NOT t.conversation_deleted
         CROSS JOIN LATERAL (SELECT lumen_lock_code_native_turn(c.id,false) AS code OFFSET 0) k
         CROSS JOIN LATERAL (SELECT CASE WHEN NOT k.code THEN lumen_audio_task(c.id,false) END AS audio OFFSET 0) a
         CROSS JOIN LATERAL (SELECT CASE WHEN NOT k.code AND a.audio IS NULL THEN lumen_read_compose_pdf_task(c.id,$2,$3,$4,$5,$6) END AS pdf OFFSET 0) p
         CROSS JOIN LATERAL (SELECT CASE WHEN NOT k.code AND a.audio IS NULL AND p.pdf IS NULL THEN lumen_lock_desktop_task_result(c.id,$2,$3,$4,$5,$6) END AS bound OFFSET 0) g"
    )
        .bind(ids).bind(origin).bind(kind).bind(device).bind(csrf).bind(area).bind(simple_apps)
        .fetch_all(request.connection()).await.map_err(|e| policy(e, DENIED))?;
    if simple_apps && !ids.is_empty() {
        check_reader_area(request, origin, area).await?;
    }
    Ok(rows)
}

pub(crate) async fn text(
    request: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<bool, ApiError> {
    let (kind, device, csrf) = reader(request)?;
    sqlx::query_scalar("SELECT lumen_lock_desktop_task_result($1,$2,$3,$4,$5,$6)")
        .bind(id)
        .bind(origin)
        .bind(kind)
        .bind(device)
        .bind(csrf)
        .bind("tasks")
        .fetch_one(request.connection())
        .await
        .map_err(|e| policy(e, DENIED))
}

pub(crate) async fn check_reader(
    request: &mut RequestTransaction,
    origin: &str,
) -> Result<(), ApiError> {
    check_reader_area(request, origin, "artifacts").await
}

pub async fn check_reader_area(
    request: &mut RequestTransaction,
    origin: &str,
    area: &str,
) -> Result<(), ApiError> {
    let (kind, device, csrf) = reader(request)?;
    sqlx::query("SELECT lumen_lock_task_result_reader($1,$2,$3,$4,$5)")
        .bind(origin)
        .bind(kind)
        .bind(device)
        .bind(csrf)
        .bind(area)
        .execute(request.connection())
        .await
        .map_err(|e| policy(e, DENIED))?;
    Ok(())
}
pub(crate) async fn pdf(
    request: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<Option<Value>, ApiError> {
    pdf_area(request, id, origin, "artifacts").await
}

async fn pdf_area(
    request: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    area: &str,
) -> Result<Option<Value>, ApiError> {
    let (kind, device, csrf) = reader(request)?;
    Ok(sqlx::query_scalar::<_, Option<Json<Value>>>(
        "SELECT lumen_read_compose_pdf_task($1,$2,$3,$4,$5,$6)",
    )
    .bind(id)
    .bind(origin)
    .bind(kind)
    .bind(device)
    .bind(csrf)
    .bind(area)
    .fetch_one(request.connection())
    .await
    .map_err(|e| policy(e, DENIED))?
    .map(|v| v.0))
}

pub(crate) fn inbox_context(refs: &Value) -> Result<bool, ApiError> {
    let invalid = || denied("Der gespeicherte Gesprächskontext ist ungültig.");
    let refs = refs.as_array().ok_or_else(invalid)?;
    if refs
        .iter()
        .any(|r| !r.is_object() || !r["kind"].is_string())
    {
        return Err(invalid());
    }
    let mut matches = refs.iter().filter(|r| r["kind"] == "inbox");
    let Some(value) = matches.next() else {
        return Ok(false);
    };
    if matches.next().is_some() {
        return Err(denied(
            "Der gespeicherte Gesprächskontext ist nicht eindeutig.",
        ));
    }
    let scope = &value["scope"];
    let valid = scope.as_object().is_some_and(|v| {
        v.keys()
            .all(|k| ["area", "resource", "calendar", "occurrence"].contains(&k.as_str()))
    }) && scope["area"].as_str().is_some_and(|v| {
        [
            "mail",
            "drafts",
            "calendar",
            "tasks",
            "contacts",
            "rules",
            "accounts",
            "preferences",
        ]
        .contains(&v)
    }) && ["resource", "calendar"].iter().all(|k| {
        scope[k].is_null()
            || scope[k]
                .as_str()
                .is_some_and(|v| Uuid::parse_str(v).is_ok())
    }) && (scope["occurrence"].is_null()
        || scope["occurrence"]
            .as_str()
            .is_some_and(|v| v.chars().count() <= 100));
    if !valid {
        return Err(denied("Der gespeicherte Inbox-Kontext ist ungültig."));
    }
    Ok(true)
}

pub(crate) async fn result(
    request: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<bool, ApiError> {
    result_area(request, id, origin, "artifacts").await
}

pub async fn result_area(
    request: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    area: &str,
) -> Result<bool, ApiError> {
    // A task a member of a shared Bestand started herself, with a button: the request works as the owner
    // (`infrastructure_shares::act_as`), whose reader her session is not. Her session was proven and is held since
    // the request began; any other task of the owner takes the ordinary check below.
    let (hers, deleted): (bool, bool) = sqlx::query_as("SELECT coalesce(initiator_id::text=current_setting('lumen.infrastructure_member',true),false),conversation_deleted FROM tasks WHERE id=$1")
        .bind(id)
        .fetch_optional(request.connection())
        .await?
        .unwrap_or((false, false));
    // Saved result files keep their artifact reader. Only the conversation itself is gone.
    if area == "tasks" && deleted {
        return Err(ApiError(StatusCode::NOT_FOUND, "Gespräch nicht gefunden."));
    }
    if hers {
        return Ok(false);
    }
    // audio: Audio Studio reads its own result files under the extra `artifacts` device grant.
    if area == "artifacts"
        && let Device::Desktop { id: device, app } = &request.session.device
        && app == "audio"
    {
        let device = *device;
        crate::audio_media::grant(request, device, "artifacts").await?;
        return crate::task_access::bound(request, id, origin).await;
    }
    if area == "tasks"
        && request
            .session
            .device
            .app_window()
            .is_some_and(|(_, app)| app != "compose")
    {
        return crate::task_access::bound(request, id, origin).await;
    }
    let task = sqlx::query(
        "SELECT kind,target,tools_enabled,attachments,conversation_id FROM tasks WHERE id=$1",
    )
    .bind(id)
    .fetch_optional(request.connection())
    .await?;
    if let Some(task) = task {
        let mut inbox = inbox_context(&task.try_get::<Json<Value>, _>("attachments")?.0)?;
        let conversation: Uuid = task.try_get("conversation_id")?;
        if !inbox && conversation != id {
            let refs =
                sqlx::query_scalar::<_, Json<Value>>("SELECT attachments FROM tasks WHERE id=$1")
                    .bind(conversation)
                    .fetch_optional(request.connection())
                    .await?;
            if let Some(refs) = refs {
                inbox = inbox_context(&refs.0)?;
            }
        }
        if inbox {
            if request.session.device.app_window().is_some() {
                return Err(denied(DENIED));
            }
            if device(request).is_some()
                && !["inbox", "tasks"]
                    .iter()
                    .all(|area| request.session.capabilities.iter().any(|v| v == area))
            {
                return Err(denied("Diese Gerätefähigkeit ist nicht freigegeben."));
            }
            let device = device(request);
            sqlx::query("SELECT lumen_lock_inbox_task($1)")
                .bind(device)
                .execute(request.connection())
                .await
                .map_err(|e| policy(e, "Die Inbox-Freigabe wurde entzogen."))?;
            if task.try_get::<&str, _>("kind")? != "assistant"
                || task.try_get::<&str, _>("target")? != "server"
                || !task.try_get::<bool, _>("tools_enabled")?
            {
                return Err(denied("Ungültiges Inbox-Gespräch."));
            }
            check_reader_area(request, origin, area).await?;
            return Ok(false);
        }
    }
    // No desktop app except Inbox can enter the generic file routes. Inbox cannot read task artifacts.
    if request.session.device.app_window().is_some() && area != "tasks" {
        return Err(denied(DENIED));
    }
    let code: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,false)")
        .bind(id)
        .fetch_one(request.connection())
        .await
        .map_err(|e| policy(e, "Die Code-Auftragsfreigabe wurde geändert oder entzogen."))?;
    // Only Compose reaches this generic reader as an app session; another app's task stays closed to its cookie.
    let foreign_app = request.session.device.app_window().is_some();
    if code {
        if foreign_app {
            return Err(denied(DENIED));
        }
        let row = sqlx::query("SELECT c.kind,c.archived,c.project_id FROM code_library c JOIN code_native_turns n ON n.entry_id=c.id WHERE n.task_id=$1")
            .bind(id).fetch_optional(request.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
        if row.try_get::<&str, _>("kind")? != "code" || row.try_get::<bool, _>("archived")? {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.",
            ));
        }
        if let Some(project) = row.try_get::<Option<Uuid>, _>("project_id")? {
            let available: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1 AND lumen_collection_role(id) IS NOT NULL)")
                .bind(project).fetch_one(request.connection()).await?;
            if !available {
                return Err(ApiError(
                    StatusCode::NOT_FOUND,
                    "Projekt nicht gefunden oder nicht mehr freigegeben.",
                ));
            }
            if !request.lock_project(project).await? {
                return Err(ApiError(
                    StatusCode::NOT_FOUND,
                    "Projekt nicht mehr freigegeben.",
                ));
            }
        }
        check_reader_area(request, origin, area).await?;
        return Ok(area != "artifacts");
    }
    let audio: Option<i32> = sqlx::query_scalar("SELECT lumen_audio_task($1,false)")
        .bind(id)
        .fetch_one(request.connection())
        .await
        .map_err(|e| {
            policy(
                e,
                "Die ursprüngliche Audio-Auftragsfreigabe ist nicht mehr gültig.",
            )
        })?;
    if audio.is_some() {
        if foreign_app {
            return Err(denied(DENIED));
        }
        audio_sources(request, id).await?;
        check_reader_area(request, origin, area).await?;
        let kind: String = sqlx::query_scalar("SELECT kind FROM tasks WHERE id=$1")
            .bind(id)
            .fetch_one(request.connection())
            .await?;
        return Ok(kind != "speech");
    }
    if pdf_area(request, id, origin, area).await?.is_some() {
        check_reader_area(request, origin, area).await?;
        return Ok(true);
    }
    let (kind, device, csrf) = reader(request)?;
    sqlx::query_scalar("SELECT lumen_lock_desktop_task_result($1,$2,$3,$4,$5,$6)")
        .bind(id)
        .bind(origin)
        .bind(kind)
        .bind(device)
        .bind(csrf)
        .bind(area)
        .fetch_one(request.connection())
        .await
        .map_err(|e| policy(e, DENIED))
}

pub(crate) async fn audience(
    request: &mut RequestTransaction,
    source: &str,
    destination: &str,
) -> Result<(), ApiError> {
    let allowed: bool = sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner) IS NOT NULL AND lumen_data_role($2::text::lumen_data_owner) IS NOT NULL AND NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) allowed WHERE allowed.user_id=recipient.user_id))")
        .bind(source).bind(destination).fetch_one(request.connection()).await?;
    if !allowed {
        return Err(denied(
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    Ok(())
}

pub async fn audio_sources(request: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let task = sqlx::query(
        "SELECT context_ids,attachments,data_owner::text AS owner FROM tasks WHERE id=$1",
    )
    .bind(id)
    .fetch_one(request.connection())
    .await?;
    let owner: String = task.try_get("owner")?;
    let ids: Json<Vec<Uuid>> = task.try_get("context_ids")?;
    let refs: Json<Vec<Value>> = task.try_get("attachments")?;
    // Hold actual source rows and account/project grants through the result decision. The rows are
    // addressed by their keys: a locking scan would run the row policies over every file and note.
    let mut notes = ids.0.clone();
    let (mut files, mut tasks) = (Vec::new(), Vec::new());
    for reference in refs.0.iter().filter(|r| r["mode"] == "reference") {
        let list = match reference["kind"].as_str() {
            Some("note") => &mut notes,
            Some("file") => &mut files,
            Some("conversation") => &mut tasks,
            _ => continue,
        };
        list.push(
            reference["id"]
                .as_str()
                .and_then(|id| id.parse::<Uuid>().ok())
                .ok_or_else(|| denied("Der gespeicherte Gesprächskontext ist ungültig."))?,
        );
    }
    let owners = if notes.is_empty() && files.is_empty() && tasks.is_empty() {
        Vec::new()
    } else {
        sqlx::query_scalar::<_,String>("WITH d AS (SELECT data_owner FROM documents WHERE id=ANY($1) FOR SHARE), f AS (SELECT data_owner FROM files WHERE id=ANY($2) FOR SHARE), t AS (SELECT data_owner FROM tasks WHERE id=ANY($3) FOR SHARE) SELECT DISTINCT data_owner::text FROM (SELECT * FROM d UNION ALL SELECT * FROM f UNION ALL SELECT * FROM t) owners ORDER BY 1")
            .bind(&notes).bind(&files).bind(&tasks).fetch_all(request.connection()).await?
    };
    for owner in owners {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
            .bind(owner)
            .execute(request.connection())
            .await
            .map_err(|e| policy(e, "Eine Audio-Quellfreigabe wurde entzogen."))?;
    }
    if !ids.0.is_empty() {
        let docs = sqlx::query("SELECT data_owner::text AS owner FROM documents WHERE id=ANY($1) AND NOT deleted AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR (confirmed AND coalesce((SELECT enabled FROM memory_preferences WHERE user_id=lumen_uid()),EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND confirmed AND NOT deleted)) AND (coalesce((SELECT solutions FROM memory_preferences WHERE user_id=lumen_uid()),true) OR memory_meta->>'kind' IS DISTINCT FROM 'solution')))")
            .bind(&ids.0).fetch_all(request.connection()).await?;
        let unique: std::collections::HashSet<_> = ids.0.iter().collect();
        if docs.len() != unique.len() {
            return Err(denied(
                "Ein gewählter Kontext ist nicht mehr für Lumen freigegeben.",
            ));
        }
        for doc in docs {
            audience(request, doc.try_get("owner")?, &owner).await?;
        }
    }
    for reference in refs.0.iter().filter(|r| r["mode"] == "reference") {
        let id = reference["id"]
            .as_str()
            .and_then(|v| Uuid::parse_str(v).ok())
            .ok_or_else(|| denied("Der gespeicherte Gesprächskontext ist ungültig."))?;
        let (row, missing, changed) = match reference["kind"].as_str() {
            Some("note") => (sqlx::query("SELECT data_owner::text AS owner,revision,ai_allowed,false AS personal FROM documents WHERE id=$1 AND kind='note' AND NOT deleted").bind(id).fetch_optional(request.connection()).await?, "Die Kontextnotiz ist nicht mehr freigegeben.", "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen."),
            Some("conversation") => (sqlx::query("SELECT data_owner::text AS owner,context_revision AS revision,true AS ai_allowed,false AS personal FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'").bind(id).fetch_optional(request.connection()).await?, "Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben.", "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen."),
            _ => (sqlx::query("SELECT data_owner::text AS owner,version AS revision,true AS ai_allowed,purpose='user' AND ($2::text::lumen_data_owner).project_id IS NULL AND ($2::text::lumen_data_owner).user_id=lumen_uid() AND lumen_data_role($2::text::lumen_data_owner) IS NOT NULL AS personal FROM files WHERE id=$1 AND NOT trashed").bind(id).bind(&owner).fetch_optional(request.connection()).await?, "Die Kontextdatei ist nicht mehr freigegeben.", "Die Dateiversion stimmt nicht überein."),
        };
        let row = row.ok_or(ApiError(StatusCode::NOT_FOUND, missing))?;
        if !row.try_get::<bool, _>("ai_allowed")? {
            return Err(denied(
                "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben.",
            ));
        }
        if !row.try_get::<bool, _>("personal")? {
            audience(request, row.try_get("owner")?, &owner).await?;
        }
        // A note counts as it stands (`task_sources::Source::named`).
        if reference["kind"] != "note"
            && Some(i64::from(row.try_get::<i32, _>("revision")?)) != reference["revision"].as_i64()
        {
            return Err(ApiError(StatusCode::CONFLICT, changed));
        }
    }
    Ok(())
}
