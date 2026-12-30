//! Fixed internal worker operations; never registered on the HTTP router.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

/// One tool call, also one that carries an order (a routine): what a request with an order may weigh.
const INPUT_LIMIT: usize = crate::task_create::PROMPT_BODY;

fn output_limit(name: &str) -> usize {
    // A proposal for a long note carries its whole text twice, before and after.
    if crate::document_tool::reads(name) || name.starts_with("lumen_notes_propose_") {
        // A portion with its blocks, or a picture.
        8 * 1024 * 1024
    } else if name == "lumen_reader_marks" {
        52 * 1024 * 1024
    } else if name.starts_with("lumen_household_") {
        // 500 entries with 8,000-character notes and 20 linked files, JSON-escaped.
        48 * 1024 * 1024
    } else if name == "lumen_inbox_contacts" {
        16 * 1024 * 1024 + 4096
    } else if name.starts_with("lumen_calendar") || name.starts_with("lumen_inbox_calendar") {
        8 * 1024 * 1024 + 4096
    } else {
        2 * 1024 * 1024
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Task {
    task: Uuid,
    call: Uuid,
    generation: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reader {
    device: Uuid,
    name: String,
    arguments: Value,
    operation_id: Option<Uuid>,
}

/// The held step she allowed (`acts_tool`): the call stands in the step, whose id is the receipt of the call.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Allowed {
    act: Uuid,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Invocation {
    Task(Task),
    Reader(Reader),
    Routine {
        routine: Uuid,
        look: Uuid,
        name: String,
        arguments: Value,
    },
    Step(Allowed),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Folder {
    name: String,
    #[serde(default)]
    parent_id: Option<Uuid>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct File {
    id: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReaderFile {
    file_id: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Organize {
    message_id: Uuid,
    changes: Value,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Action {
    Rename,
    Move,
}

#[derive(Default, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Target {
    #[default]
    File,
    Folder,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    #[serde(default)]
    kind: Target,
    id: Uuid,
    revision: i64,
    action: Action,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    folder_id: Option<Uuid>,
}

/// A rename or move of a file or folder, as far as its arguments alone say whether it can be made.
fn drive_change(arguments: &Value) -> Result<Edit, ApiError> {
    let args: Edit = serde_json::from_value(arguments.clone()).map_err(|_| {
        ApiError(
            axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            "Dateien und Ordner ändern braucht id und revision und als action rename oder move. create, add, remove und files gibt es nur mit kind album.",
        )
    })?;
    if args.revision < 1 {
        return Err(invalid());
    }
    if matches!(args.action, Action::Rename) && args.name.is_none() {
        return Err(ApiError(
            axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            "Der neue Name fehlt.",
        ));
    }
    Ok(args)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Copy {
    id: Uuid,
    revision: i64,
    name: String,
    #[serde(default)]
    folder_id: Option<Uuid>,
}

pub(crate) fn user_file(row: &Value) -> Result<(), ApiError> {
    if row["purpose"] != "user" {
        return Err(ApiError(
            axum::http::StatusCode::CONFLICT,
            "Diese Datei gehört zu einer Lumen-App. Für Änderungen zuerst in Drive speichern.",
        ));
    }
    Ok(())
}

fn empty(value: &Value) -> Result<(), ApiError> {
    if value.as_object().is_some_and(|o| o.is_empty()) {
        Ok(())
    } else {
        Err(invalid())
    }
}

pub(crate) async fn authorize(
    database: &Database,
    input: &[u8],
) -> Result<(crate::access::ToolCall, Option<Uuid>), ApiError> {
    if input.len() > INPUT_LIMIT {
        return Err(invalid());
    }
    let invocation: Invocation = serde_json::from_slice(input).map_err(|_| invalid())?;
    Ok(match invocation {
        Invocation::Task(proof) => (
            database
                .tool_call(proof.task, proof.call, proof.generation, false)
                .await?,
            Some(proof.call),
        ),
        Invocation::Step(proof) => (database.step_call(proof.act).await?, Some(proof.act)),
        Invocation::Routine {
            routine,
            look,
            name,
            arguments,
        } => (
            database
                .routine_reader(routine, look, name, arguments)
                .await?,
            None,
        ),
        Invocation::Reader(proof) => {
            let writing = proof.operation_id.is_some() || proof.name == "lumen_inbox_organize";
            (
                database
                    .reader_tool(proof.device, proof.name, proof.arguments, writing)
                    .await?,
                proof.operation_id,
            )
        }
    })
}

/// A wait on something outside the database holds no task or source lock: the call's transaction
/// ends before it, and the call is proven again before anything more is read or written.
pub(crate) async fn unlocked<T>(
    database: &Database,
    call: crate::access::ToolCall,
    proof: &[u8],
    wait: impl Future<Output = Result<T, ApiError>>,
) -> Result<(crate::access::ToolCall, T), ApiError> {
    call.release().await?;
    proven(database, proof, wait).await
}

/// `unlocked` for a wait that sends and stores nothing: the receipt keeps that nothing has happened yet.
pub(crate) async fn unlocked_reading<T>(
    database: &Database,
    call: crate::access::ToolCall,
    proof: &[u8],
    wait: impl Future<Output = Result<T, ApiError>>,
) -> Result<(crate::access::ToolCall, T), ApiError> {
    call.pause().await?;
    proven(database, proof, wait).await
}

async fn proven<T>(
    database: &Database,
    proof: &[u8],
    wait: impl Future<Output = Result<T, ApiError>>,
) -> Result<(crate::access::ToolCall, T), ApiError> {
    let value = wait.await?;
    // Only the proof is asked again where the database is short a moment, never what was waited for.
    let (call, _) = crate::acts::again(|| authorize(database, proof)).await?;
    Ok((call, value))
}

async fn execute(input: &[u8]) -> Result<(Value, usize), crate::document_source::Error> {
    if input.len() > INPUT_LIMIT {
        return Err(invalid().into());
    }
    let database = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let result = execute_with(&database, input, false).await;
    database.close().await;
    result
}

pub async fn execute_with(
    database: &Database,
    input: &[u8],
    proposals_only: bool,
) -> Result<(Value, usize), crate::document_source::Error> {
    let work = async {
        let (call, operation) = authorize(database, input).await?;
        // The file readers answer a refusal with the decoder's own code beside it.
        if !proposals_only && crate::document_tool::reads(&call.name) {
            let limit = output_limit(&call.name);
            let value = crate::document_tool::execute(database, call, input).await?;
            return Ok((value, limit));
        }
        Ok(run_one(database, call, operation, input, proposals_only).await?)
    };
    crate::mail_folders::IN_TOOL_RUN.scope(10, work).await
}

async fn run_one(
    database: &Database,
    mut call: crate::access::ToolCall,
    operation: Option<Uuid>,
    input: &[u8],
    proposals_only: bool,
) -> Result<(Value, usize), ApiError> {
    let limit = output_limit(&call.name);
    if proposals_only
        && !matches!(
            call.name.as_str(),
            "lumen_house_read" | "lumen_house_call" | "lumen_devices_list"
        )
        && !(call.name.starts_with("lumen_computer_")
            && crate::own_computer::elsewhere(&call.arguments).is_some())
        && !(call.name == "lumen_files_transfer" && crate::file_transfer::paired(&call.arguments))
    {
        return Err(ApiError(
            axum::http::StatusCode::FORBIDDEN,
            "Dieser Aufruf ist hier nicht zulässig.",
        ));
    }
    // Here only what the list cannot say outside this process (`tool_dispatch::Tools::run`).
    if proposals_only && call.name == "lumen_devices_list" {
        let reach = crate::mcp_desktop::reach(&mut call.request).await?;
        call.finish().await?;
        return Ok((reach, limit));
    }
    if call.name == "lumen_inbox_draft" || call.name == crate::inbox_draft_tool::EDIT {
        return crate::inbox_draft_tool::create(
            database,
            call,
            operation.ok_or_else(invalid)?,
            input,
        )
        .await
        .map(|value| (value, limit));
    }
    if call.name == "lumen_inbox_task_create" {
        return crate::inbox_task_tool::create(
            database,
            call,
            operation.ok_or_else(invalid)?,
            input,
        )
        .await
        .map(|value| (value, limit));
    }
    if call.name == "lumen_calendar_propose" {
        return crate::calendar_proposals::tool(database, call, operation, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_inbox_change" {
        return crate::inbox_change::tool(database, call, operation, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_house_call" {
        return crate::acts_house::call(database, call, operation, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_project_task_action" {
        return crate::project_tool::linked(database, call, operation, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_code_control" && !call.arguments["step"].is_null() {
        return crate::acts::undo_by_run(database, call, operation)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_code_control" && !call.arguments["task"].is_null() {
        return crate::task_control::stop_by_run(database, call, operation)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_code_start" | "lumen_code_control" | "lumen_code_activation"
    ) {
        return crate::code_tools::change(database, call, operation)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_drive_update" {
        return crate::file_transfer::update(database, call, operation.ok_or_else(invalid)?, input)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_media_list"
            | "lumen_media_library"
            | "lumen_media_result"
            | "lumen_media_transcribe"
            | "lumen_media_speak"
            | "lumen_paired_media_transcribe"
            | "lumen_speak"
    ) {
        return crate::media_tools::execute(database, call, operation)
            .await
            .map(|value| (value, limit));
    }
    // After foreign content a watched run changes only with her yes, where the change can wait as a step.
    let mut call = match crate::acts::hold(database, call, operation).await? {
        crate::acts::Hold::Goes(call) => call,
        crate::acts::Hold::Taken(held) => return Ok((held, limit)),
    };
    // The export runs in its own process when the run asks (`tool_dispatch::mode`); on her yes it runs here.
    if call.name == "lumen_drive_pdf_export" && call.allowed() {
        return crate::document_export::tool(database, call, operation, input.to_vec())
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_web_search" | "lumen_web_read" | "lumen_weather_places" | "lumen_weather_forecast"
    ) {
        if call.name == "lumen_web_read" {
            crate::project_links::permit_read(&mut call).await?;
        }
        if call.name == "lumen_web_search" {
            crate::project_links::permit_search(&mut call).await?;
        }
        // Public requests carry no user data and hold no task or source lock while they wait.
        let (name, arguments) = (call.name.clone(), call.arguments.clone());
        call.finish().await?;
        let result = match name.as_str() {
            "lumen_web_search" => crate::web_tools::search(arguments).await,
            "lumen_web_read" => crate::web_tools::read(arguments).await,
            "lumen_weather_places" => crate::web_tools::places(arguments).await,
            _ => crate::web_tools::forecast(arguments).await,
        };
        return result.map(|value| (value, limit));
    }
    if call.name == "lumen_infrastructure_run" {
        // The guard decides and ends the transaction before the system is contacted.
        call.workflow(database).await?;
        return crate::infrastructure_guides::run(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_inbox_accounts"
            | "lumen_inbox_folders"
            | "lumen_inbox_labels"
            | "lumen_inbox_organized"
            | "lumen_inbox_search"
            | "lumen_inbox_thread"
            | "lumen_inbox_attachment_read"
    ) || call.name == "lumen_inbox_read" && call.arguments["area"] != "tasks"
    {
        return crate::inbox_tools::execute(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_code_list" | "lumen_code_read" | "lumen_code_prepare" | "lumen_code_preview"
    ) {
        return crate::code_tools::execute(database, call, operation)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_code_ports" | "lumen_code_git" | "lumen_code_result"
    ) {
        return crate::code_tools::project(database, call, operation, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_files_transfer" {
        return crate::file_transfer::tool(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name.starts_with("lumen_computer_") {
        return crate::own_computer::tool(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if call.name == "lumen_inbox_read" {
        return crate::inbox_task_tool::source(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_notes_search" | "lumen_memory_list"
    ) {
        return crate::memory_retrieval::tool(database, call, input)
            .await
            .map(|value| (value, limit));
    }
    if matches!(
        call.name.as_str(),
        "lumen_inbox_calendars"
            | "lumen_calendar_accounts"
            | "lumen_calendars_list"
            | "lumen_calendar_events"
            | "lumen_inbox_calendar_events"
            | "lumen_inbox_calendar_search"
            | "lumen_inbox_calendar_availability"
    ) {
        return tokio::time::timeout(
            std::time::Duration::from_secs(40),
            crate::calendar_tool::execute(database, call, input),
        )
        .await
        .map_err(|_| {
            ApiError(
                axum::http::StatusCode::GATEWAY_TIMEOUT,
                "Die Kalenderanfrage hat zu lange gedauert.",
            )
        })?
        .map(|value| (value, limit));
    }
    // These wait on a calendar, the house, a mailbox, a system or a bookmark's address: each ends its own
    // transaction.
    match call.name.as_str() {
        "lumen_bookmarks_read" => {
            return crate::bookmarks::read_tool(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_news_since" => {
            return crate::news::execute(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_house_read" => {
            return crate::acts_house::read(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_service_read" => {
            return crate::service_tool::read(
                database,
                call,
                operation.ok_or_else(invalid)?,
                input,
            )
            .await
            .map(|value| (value, limit));
        }
        "lumen_service_propose" => {
            return crate::service_tool::propose(
                database,
                call,
                operation.ok_or_else(invalid)?,
                input,
            )
            .await
            .map(|value| (value, limit));
        }
        "lumen_chat_read" => {
            return crate::chat_tool::read_call(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_inbox_recipients" => {
            return crate::inbox_contact_tool::recipients(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_inbox_rule_sources" => {
            return crate::code_events::tool(database, call, input)
                .await
                .map(|value| (value, limit));
        }
        "lumen_project_task_result" => {
            return crate::project_tool::linked(database, call, operation, input)
                .await
                .map(|value| (value, limit));
        }
        _ => {}
    }
    // A Wunsch from a mail stands with what the sender check says of it: made here once, as reading the mail makes it.
    // It asks the mail and name servers, so not inside the call's transaction; the Wunsch never fails for it.
    if call.name == "lumen_infrastructure_wish"
        && let Some(mail) = call.arguments["mail"]
            .as_str()
            .and_then(|id| id.parse().ok())
    {
        let check = async {
            let principal = crate::mail_folders::Principal::Call(input);
            let _ = crate::mail_sender::of(database, principal, mail).await;
            Ok(())
        };
        call = unlocked_reading(database, call, input, check).await?.0;
    }
    // A copy waits for its place before the call's transaction, not inside it.
    let mut place = None;
    if call.name == "lumen_drive_copy" {
        let free = async { Ok(database.copying_place(crate::waiting::RUN_WAIT).await?) };
        let (fresh, slot) = unlocked_reading(database, call, input, free).await?;
        call = fresh;
        place = Some(slot.ok_or(crate::file_copy::BUSY));
    }
    let mut embedding = None;
    if call.name == "lumen_files_search"
        && let Some(text) = crate::drive::search_text(&call)
    {
        let wait = async {
            Ok(crate::photo_vector::embed(&text, std::time::Duration::from_secs(8)).await)
        };
        let (fresh, answer) = unlocked_reading(database, call, input, wait).await?;
        call = fresh;
        embedding = Some(answer);
    }
    let result = in_transaction(database, &mut call, operation, place, embedding)
        .await
        .and_then(|value| value.ok_or_else(invalid));
    if result.is_ok() {
        call.finish().await?;
    } else if call.was_asked_again() {
        // A tool that asked her refuses its call (`asked_again`): the question stays, and the call changed nothing.
        call.pause().await?;
    }
    Ok((result?, limit))
}

/// Her yes to a call that waited for it (`tool_approval::reply`, the contract's `runs_on_yes`): the tool itself, made once
/// more with the plan she was shown, in the transaction of her answer. The tool finds her yes on the call (`ToolCall::yes`)
/// and does what the plan says instead of asking again; what it refuses, her yes does not allow. Nothing is held again.
pub(crate) async fn carry(database: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    let receipt = call.yes().map(|yes| yes.receipt);
    in_transaction(database, call, receipt, None, None)
        .await?
        .ok_or_else(invalid)
}

/// Only what the tool can do in this transaction. No place is acquired, no call
/// leaves the transaction and no outcome of the change goes on its receipt.
/// Return a tool refusal only after a successful rollback. A failed savepoint
/// or cleanup always aborts the call, even when another step is pending.
pub(crate) async fn rehearse<T>(
    call: &mut ToolCall,
    prepare: impl AsyncFnOnce(&mut ToolCall) -> Result<T, ApiError>,
) -> Result<Option<ApiError>, ApiError> {
    sqlx::query("SAVEPOINT rehearsal")
        .execute(call.request.connection())
        .await?;
    let tried = call.with_step_rights(prepare).await;
    // Also after a statement error: recover the outer transaction before returning the error.
    sqlx::query("ROLLBACK TO SAVEPOINT rehearsal")
        .execute(call.request.connection())
        .await?;
    sqlx::query("RELEASE SAVEPOINT rehearsal")
        .execute(call.request.connection())
        .await?;
    Ok(tried.err())
}

/// None means this call needs more than its transaction. Only the owning caller
/// can supply a copying place (including a failed wait) or take another route.
pub(crate) async fn in_transaction(
    database: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
    place: Option<Result<crate::access::DocumentPlace, ApiError>>,
    embedding: Option<crate::photo_vector::Reply>,
) -> Result<Option<Value>, ApiError> {
    let value = match call.name.as_str() {
        "lumen_routine_preview"
        | "lumen_routine_prepare"
        | "lumen_server_routine_preview"
        | "lumen_server_routine_create"
        | "lumen_server_routine_edit"
        | "lumen_server_routine_enable"
        | "lumen_routine_edit" => crate::routines::control_tool(database, call, operation).await?,
        "lumen_wake" => crate::wake::tool(database, call, operation).await?,
        "lumen_subtask" => crate::subtask::tool(database, call, operation).await?,
        "lumen_routines_list"
        | "lumen_routine_history"
        | "lumen_server_routines"
        | "lumen_server_routine_history" => crate::routines::tool(database, call).await?,
        "lumen_notification_send"
        | "lumen_notifications_list"
        | "lumen_notification_state"
        | "lumen_notification_remind" => {
            crate::notification_tool::execute(database, call, operation).await?
        }
        "lumen_about" => crate::about::execute(call).await?,
        "lumen_chat_write" => crate::chat_tool::execute(database, call, operation).await?,
        "lumen_system_status"
        | "lumen_app_diagnose"
        | "lumen_devices_list"
        | "lumen_backups_status"
        | "lumen_desktop_wake" => crate::ops_tools::execute(database, call, operation).await?,
        "lumen_inbox_tasks" => crate::inbox_task_tool::list(database, call).await?,
        "lumen_inbox_calendar_propose" | "lumen_inbox_calendar_edit" => {
            call.workflow(database).await?;
            crate::calendar_tool::write(call, operation).await?
        }
        "lumen_tool_read" => {
            call.workflow(database).await?;
            crate::code_library::tool_read(call).await?
        }
        "lumen_household_list" | "lumen_household_entries" | "lumen_household_save" => {
            call.workflow(database).await?;
            crate::mcp_household::tool(call, operation).await?
        }
        "lumen_infrastructure_read"
        | "lumen_infrastructure_record"
        | "lumen_infrastructure_inventory"
        | "lumen_infrastructure_measure"
        | "lumen_infrastructure_incident"
        | "lumen_infrastructure_desired"
        | "lumen_infrastructure_propose" => {
            crate::infrastructure::tool(database, call, operation).await?
        }
        // A Wunsch is recorded where it is recognised: in a conversation.
        "lumen_infrastructure_wish" => crate::infrastructure_wishes::tool(call, operation).await?,
        // vault2: Vault labels, proposals and request status
        "lumen_vault_entries"
        | "lumen_vault_request"
        | "lumen_vault_http_request"
        | "lumen_vault_request_status"
        | "lumen_vault_mcp_propose"
        | "lumen_vault_status" => {
            call.workflow(database).await?;
            crate::vault_use::tool(call, operation).await?
        }
        "lumen_inbox_contacts" | "lumen_inbox_contact_save" | "lumen_inbox_contact_archive" => {
            call.workflow(database).await?;
            crate::inbox_contact_tool::execute(call, operation).await?
        }
        "lumen_inbox_rule_prepare" => {
            let foreign = crate::routines::writes_foreign(call).await?;
            crate::inbox_rules::prepare(
                &mut call.request,
                operation.ok_or_else(invalid)?,
                call.arguments.clone(),
                foreign,
            )
            .await?
        }
        "lumen_inbox_rule_templates" => {
            crate::inbox_templates::tool(&mut call.request, call.arguments.clone()).await?
        }
        "lumen_inbox_organize" => {
            let args: Organize =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let (id, mut changes) = (args.message_id, args.changes);
            // On her yes: the mail as the steps before it on the card left it, and what stood before is what the way back
            // puts back.
            let mut was = None;
            if call.allowed()
                && let Some(named) = changes["revision"].as_i64()
            {
                let (now, base) = crate::acts::chain(call, id, named).await?;
                let old = crate::inbox_messages::reference(&mut call.request, id, true).await?;
                if let (Some(Value::Object(base)), Some(set)) = (base, changes.as_object_mut()) {
                    set.remove("revision");
                    // Where the card began: a field that no step before has set stands so still.
                    let mut stood = crate::inbox_messages::organized_before(&old, set.keys());
                    stood.extend(base);
                    // A time says the same however it is written: the run read it with decimals the row leaves out.
                    let time =
                        |v: &Value| v.as_str().and_then(|v| v.parse::<jiff::Timestamp>().ok());
                    crate::acts::meant(set, |key, value| {
                        stood.get(key).is_some_and(|was| {
                            was == value || time(was).is_some_and(|was| time(value) == Some(was))
                        })
                    });
                }
                changes["revision"] = json!(now);
                let keys = changes.as_object().into_iter().flat_map(|c| c.keys());
                was = Some((now, crate::inbox_messages::organized_before(&old, keys)));
            }
            let mut sorted =
                crate::inbox_messages::organize_in(&mut call.request, id, changes).await?;
            if let Some((from, before)) = was {
                crate::acts::way_back(true, &mut sorted, |mail| {
                    json!({"op":"mail_sort","message":id,"revision":mail["reference_revision"],"before":before,
                        "target":id,"from":from,"to":mail["reference_revision"]})
                });
            }
            sorted
        }
        "lumen_tasks_list" => {
            empty(&call.arguments)?;
            let destination = call.destination.clone();
            crate::task_context::recent(&mut call.request, &destination).await?
        }
        "lumen_project_task_update"
        | "lumen_project_task_remind"
        | "lumen_project_task_archive"
        | "lumen_project_task_actions"
        | "lumen_project_read"
        | "lumen_project_link"
        | "lumen_project_unlink"
        | "lumen_project_resources"
        | "lumen_projects_list"
        | "lumen_project_create"
        | "lumen_project_update"
        | "lumen_project_tasks"
        | "lumen_project_task_read"
        | "lumen_project_task_create" => {
            crate::project_tool::execute(call, operation, database.origin()).await?
        }
        "lumen_bookmarks_save" => crate::bookmarks::save_tool(database, call).await?,
        // The original note call still belongs to its own process. Both its
        // rehearsal and the approved step run the same writer here.
        "lumen_notes_create" if call.allowed() => {
            let mut made = crate::note_create::create(call, operation.ok_or_else(invalid)?).await?;
            crate::acts::way_back(
                true,
                &mut made,
                |note| json!({"op":"note","note":note["id"],"revision":note["revision"],"made":{"kind":"note","id":note["id"]}}),
            );
            made
        }
        "lumen_notes_read" => crate::note_tool::read(call).await?,
        "lumen_memory_read" => crate::memory_retrieval::read(call).await?,
        "lumen_memory_propose" => crate::memory_tool::propose(database, call).await?,
        "lumen_memory_forget" => crate::memory_tool::forget(database, call).await?,
        "lumen_notes_propose_edit" | "lumen_notes_propose_connections" => {
            crate::note_tool::propose(call).await?
        }
        "lumen_reader_marks" => {
            let args: ReaderFile =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            call.file(args.file_id, database.origin()).await?;
            crate::reader_marks::document(
                &mut call.request,
                args.file_id,
                database.origin(),
                false,
            )
            .await?;
            crate::reader_marks::rows(&mut call.request, args.file_id).await?
        }
        "lumen_files_search" => crate::drive::find(call, embedding).await?,
        "lumen_drive_folders" if call.arguments["albums"] == true => {
            crate::photo_albums::listing(call).await?
        }
        "lumen_drive_folders" => {
            empty(&call.arguments)?;
            let owners = call.file_owners().await?;
            crate::drive_listing::folder_rows(&mut call.request, owners).await?
        }
        "lumen_storage_usage" => {
            empty(&call.arguments)?;
            crate::drive_listing::usage(&mut call.request).await?
        }
        "lumen_drive_create_folder" => {
            let args: Folder =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            // Where nobody watches only her own Drive grows, no project's and nobody else's (a copy, an export
            // and a transfer write nowhere else anyway).
            let own = crate::file_upload::Owner(call.request.session.id, None);
            if !call.watched()
                && let Some(parent) = args.parent_id
                && !call
                    .request
                    .upload_folder_exists(&own, parent, false)
                    .await?
            {
                return Err(ApiError(
                    axum::http::StatusCode::FORBIDDEN,
                    "Ohne Zuschauer legt Lumen nur im eigenen Drive der Person etwas an. Dieser Ordner liegt nicht dort. Nichts wurde angelegt.",
                ));
            }
            let mut folder = crate::drive_edit::edit_folder(
                &mut call.request,
                None,
                &json!({"id":operation.ok_or_else(invalid)?,"name":args.name,"parent_id":args.parent_id}),
                false,
            )
            .await?;
            // Back into the bin, which takes it only as it was made and empty (`trash_tool::put`).
            crate::acts::way_back(
                call.allowed(),
                &mut folder,
                |folder| json!({"op":"bin","trashed":false,"items":[{"kind":"folder","id":folder["id"],"revision":folder["revision"]}]}),
            );
            folder
        }
        "lumen_files_versions" | "lumen_drive_info" => {
            let args: File =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let (row, bound) = call.file(args.id, database.origin()).await?;
            if call.name == "lumen_files_versions" {
                crate::file_read::versions(&mut call.request, row, bound).await?
            } else {
                user_file(&row)?;
                let (owner, _) =
                    crate::drive_edit::row(&mut call.request, args.id, false, false).await?;
                crate::drive_edit::mobile(
                    &mut call.request,
                    &owner,
                    crate::drive_edit::id(&row, "folder_id")?,
                )
                .await?;
                let mut value = crate::file_read::public(row);
                value["open_url"] = json!(format!("/?app=reader&file={}", args.id));
                crate::drive::pictures(call.request.connection(), &mut value).await?;
                value
            }
        }
        "lumen_drive_edit" if call.arguments["kind"] == "album" => {
            crate::photo_albums::change(call).await?
        }
        "lumen_drive_edit" => {
            let args = drive_change(&call.arguments)?;
            // On her yes: the thing as the steps before it on the card left it, a file under the id of a new version too.
            // Beside what the action is about, a field that still says what stood when the card began stays as it is now,
            // unless the call says nothing else: then it takes an earlier step of the card back (`acts::meant`).
            let (id, at, base) = crate::acts::chain_file(call, args.id, args.revision).await?;
            let (parent, row) = match args.kind {
                Target::File => ("folder_id", call.file(id, database.origin()).await?.0),
                Target::Folder => ("parent_id", call.folder(id).await?),
            };
            // What the call names. An empty folder beside a rename is no move: to the root goes „move“.
            let (about, value) = match args.action {
                Action::Rename => ("name", json!(args.name)),
                Action::Move => (parent, json!(args.folder_id)),
            };
            let mut set = serde_json::Map::new();
            if let Some(name) = args.name {
                set.insert("name".to_owned(), json!(name));
            }
            if let Some(folder) = args.folder_id {
                set.insert(parent.to_owned(), json!(folder));
            }
            set.insert(about.to_owned(), value.clone());
            if let Some(base) = &base {
                crate::acts::meant(&mut set, |key, value| base[key] == *value);
                set.insert(about.to_owned(), value);
            }
            // A new name, a new place or both.
            let name = set.remove("name").unwrap_or_else(|| row["name"].clone());
            let folder = set.remove(parent).unwrap_or_else(|| row[parent].clone());
            let change = json!({"revision":at,"name":name,parent:folder,"trashed":row["trashed"]});
            let mut answer = match args.kind {
                Target::File => {
                    crate::drive_edit::edit_file(
                        &mut call.request,
                        id,
                        &change,
                        false,
                        false,
                        database.origin(),
                    )
                    .await?
                }
                Target::Folder => {
                    let mut answer =
                        crate::drive_edit::edit_folder(&mut call.request, Some(id), &change, false)
                            .await?;
                    // The owner tuple is for the app's own request only.
                    if let Some(answer) = answer.as_object_mut() {
                        answer.remove("data_owner");
                    }
                    answer
                }
            };
            // No way back, only where the thing stands now, for the steps after it (`acts::chain`).
            crate::acts::way_back(
                call.allowed(),
                &mut answer,
                |answer| json!({"target":id,"from":at,"to":answer["revision"],"before":{"name":row["name"],parent:row[parent]}}),
            );
            answer
        }
        "lumen_trash" => crate::trash_tool::change(call, database.origin()).await?,
        "lumen_trash_list" => crate::trash_tool::list(call).await?,
        "lumen_drive_copy" => {
            let args: Copy =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let (row, _) = call.file(args.id, database.origin()).await?;
            user_file(&row)?;
            let plan = crate::file_copy::prepare(&mut call.request, args.id, &json!({"operation_id":operation.ok_or_else(invalid)?,"revision":args.revision,"name":args.name,"folder_id":args.folder_id}), database.origin()).await?;
            let Some(place) = place else {
                return Ok(None);
            };
            let _slot = database.upload_slot_now()?;
            let mut copy =
                crate::file_copy::copy_file(database, &mut call.request, plan, place?).await?;
            // The way back puts the copy into the bin again, while nobody changed it since.
            crate::acts::way_back(
                call.allowed(),
                &mut copy,
                |copy| json!({"op":"file","file":copy["id"],"revision":copy["revision"],"made":{"kind":"file","id":copy["id"]}}),
            );
            crate::drive::pictures(call.request.connection(), &mut copy).await?;
            copy
        }
        _ => return Ok(None),
    };
    Ok(Some(value))
}

/// The call of a run that the worker makes here (also a command for her other computer): it goes with its caller, so a
/// run that has ended takes the command it put on her computer's desk back and does not have it fetched
/// (`telemetry::with_the_page`).
pub async fn proposal(
    axum::extract::State(database): axum::extract::State<Database>,
    headers: axum::http::HeaderMap,
) -> Result<axum::Json<Value>, ApiError> {
    crate::telemetry::with_the_page(proposal_run(database, headers)).await
}

async fn proposal_run(
    database: Database,
    headers: axum::http::HeaderMap,
) -> Result<axum::Json<Value>, ApiError> {
    let denied = || {
        ApiError(
            axum::http::StatusCode::FORBIDDEN,
            "Ungültiger interner Auftrag.",
        )
    };
    let mut all = headers.get_all("authorization").iter();
    let token = all
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if all.next().is_some() {
        return Err(denied());
    }
    let mut value = crate::service_config::ticket(token, 60)?;
    if value["purpose"] != "source-proposal" {
        return Err(denied());
    }
    let fields = value.as_object_mut().ok_or_else(denied)?;
    fields.remove("purpose");
    // How long the worker waits for this call, in the ticket it sealed itself.
    let seconds = fields
        .remove("seconds")
        .and_then(|seconds| seconds.as_u64())
        .ok_or_else(denied)?;
    // This sealed worker request only refreshes the desktop switches. It must never
    // enter execute_with, even for a malformed or expired receipt.
    if let Some(confirm) = value.get("confirm") {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Confirmation {
            actor: Uuid,
            devices: Vec<Uuid>,
        }
        let request: Confirmation =
            serde_json::from_value(confirm.clone()).map_err(|_| denied())?;
        if value.as_object().is_none_or(|o| o.len() != 1) {
            return Err(denied());
        }
        let current = crate::mcp_desktop::confirm(request.actor, &request.devices).await;
        return Ok(axum::Json(json!({"current":current})));
    }
    let input = serde_json::to_vec(&value).map_err(|_| denied())?;
    tokio::time::timeout(
        std::time::Duration::from_secs(seconds),
        execute_with(&database, &input, true),
    )
    .await
    .map_err(|_| {
        ApiError(
            axum::http::StatusCode::GATEWAY_TIMEOUT,
            "Die Antwort kam nicht rechtzeitig. Ob schon etwas ausgeführt wurde, ist unklar: nichts blind wiederholen.",
        )
    })?
    .map(|(value, _)| axum::Json(value))
    .map_err(|error| error.told().0)
}

pub async fn run() -> std::io::Result<()> {
    let mut input = Vec::new();
    std::io::stdin()
        .take(INPUT_LIMIT as u64 + 1)
        .read_to_end(&mut input)?;
    let (reply, limit) =
        match tokio::time::timeout(std::time::Duration::from_secs(250), execute(&input)).await {
            Ok(Ok((result, limit))) => (json!({"result":result}), limit),
            Ok(Err(error)) => {
                let (error, code) = error.told();
                let mut reply = json!({"status":error.0.as_u16(),"detail":error.1});
                if let Some(code) = code {
                    reply["document_error"] = json!(code);
                }
                (reply, 4096)
            }
            Err(_) => (
                json!({"status":503,"detail":"Das Dateiwerkzeug hat zu lange gedauert."}),
                4096,
            ),
        };
    let output = serde_json::to_vec(&reply)?;
    if output.len() > limit {
        return Err(std::io::Error::other("Tool response limit exceeded"));
    }
    std::io::stdout().write_all(&output)
}
