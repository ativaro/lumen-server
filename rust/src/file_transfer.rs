//! `lumen_files_transfer`: a file from one of the person's places to another: her Drive, the attachment of a mail,
//! Lumen's computer on the Server and her own computer. On the way it lies in a spooled copy, so that its sum is
//! known before anything is written, and nothing is ever replaced. Each end asks what reading or writing there
//! asks elsewhere: Drive and mail the grants of the device the run comes from, her computer the rules of
//! `own_computer::admit` with her one yes, and a write into Drive the rule of `lumen_drive_copy`
//! (`acts::offered`: a conversation she watches, or her own routines and wakes). A call that names her computer
//! runs in the API process, where its mailbox lives.
//!
//! `lumen_drive_update`: what Lumen changed on its own computer as the new version of the Drive file it read, instead of
//! a second file beside it. It changes something of hers, so it waits like every change (`acts::hold`); her permission
//! binds the file, its state (`revision`) and the bytes (`sha256`), and what cannot work is refused before she is asked.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    computer_files::PIECE,
    file_storage::Object,
    file_upload::{self, Owner},
    mcp_desktop::Silence,
};
use axum::http::StatusCode;
use base64::{Engine as _, engine::general_purpose::STANDARD};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{Read, Seek, Write},
    time::Duration,
};
use uuid::Uuid;

/// one pass inside one tool call; larger files need a transfer that outlives the call.
const LIMIT: u64 = 256 * 1024 * 1024;
/// Below the 180 seconds a tool call of a run may take.
const DEADLINE: Duration = Duration::from_secs(165);
/// What Lumen Desktop answers to an operation it does not know.
const NOT_UNDERSTOOD: &str = "Der Rechner versteht diese Anfrage nicht. Nichts wurde ausgeführt.";

const TOO_LARGE: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Dateien über 256 MiB überträgt Lumen noch nicht. Es wurde keine Datei angelegt.",
);
const SLOW: ApiError = ApiError(
    StatusCode::GATEWAY_TIMEOUT,
    "Die Übertragung wurde nicht rechtzeitig fertig. Ein erneuter Aufruf ist unbedenklich: Er ersetzt nie eine Datei.",
);
const ABSENT: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Dieser Rechner ist gerade nicht verfügbar: aus, nicht verbunden, oder „Lumen darf diesen Rechner benutzen“ ist dort ausgeschaltet. Es wurde keine Datei angelegt. Soll es erledigt werden, sobald er wieder da ist: lumen_wake mit on computer.back und computer.",
);
const UNCLEAR: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Antwort vom Rechner fehlt, der Ausgang ist unklar. Ein erneuter Aufruf ist unbedenklich: Er ersetzt nie eine Datei.",
);
const TOO_OLD: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Lumen Desktop auf diesem Rechner kann noch keine Dateien übertragen. Es wurde keine Datei angelegt. Die Person muss Lumen Desktop dort aktualisieren.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Datei hat sich während der Übertragung geändert. Es wurde keine Datei angelegt.",
);
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.",
);
const NOT_IN_DRIVE: ApiError = ApiError(StatusCode::NOT_FOUND, "Diese Datei liegt nicht in Drive.");
const STALE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Datei wurde seit dem Lesen geändert. Nichts wurde gespeichert.",
);
const OTHER_BYTES: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Datei auf Lumens Rechner ist nicht die, deren Summe (sha256) genannt ist. Nichts wurde gespeichert.",
);
const CHANGED_SINCE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Datei auf Lumens Rechner wurde seit dem Vorschlag geändert. Nichts wurde gespeichert.",
);
const NOT_BOTH: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Eine neue Fassung braucht path, sha256 und changes, eine frühere nur version.",
);
const NOT_EARLIER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Das ist keine frühere Fassung dieser Datei.",
);
const NOT_WRITABLE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
);
const UNREACHED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Lumens Rechner war nicht erreichbar. Nichts wurde gespeichert.",
);
const WITHIN_DRIVE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Innerhalb von Drive kopiert lumen_drive_copy und verschiebt lumen_drive_edit.",
);

#[derive(Deserialize)]
#[serde(tag = "place", rename_all = "lowercase")]
enum Source {
    Drive {
        id: Uuid,
    },
    Mail {
        id: Uuid,
        part: usize,
    },
    Computer {
        #[serde(default)]
        computer: String,
        path: String,
    },
}

#[derive(Deserialize)]
#[serde(tag = "place", rename_all = "lowercase")]
enum Target {
    Drive {
        #[serde(default)]
        folder_id: Option<Uuid>,
        #[serde(default)]
        name: Option<String>,
    },
    Computer {
        #[serde(default)]
        computer: String,
        #[serde(default)]
        path: String,
    },
}

#[derive(Deserialize)]
struct Transfer {
    from: Source,
    to: Target,
}

/// The file between its two ends.
pub(crate) struct Held {
    pub(crate) file: File,
    pub(crate) name: String,
    mime: String,
    size: u64,
    sha256: String,
}

/// One computer end.
pub(crate) enum Computer {
    Server {
        owner: Uuid,
        conversation: Uuid,
        /// The project folder, in a Code conversation (`code_tools::folder`).
        project: Option<Value>,
    },
    Hers {
        user: Uuid,
        device: Uuid,
        conversation: Uuid,
    },
}

impl Computer {
    /// One `take` or `put`. `job` names the transfer there: the receipt of the call.
    async fn ask(&self, job: Uuid, mut request: Value) -> Result<Value, ApiError> {
        request["job"] = json!(job.simple().to_string());
        match self {
            Self::Server {
                owner,
                conversation,
                project,
            } => {
                request["owner"] = json!(owner);
                request["conversation"] = json!(conversation);
                request["project"] = json!(project);
                let operation = request["op"].as_str().unwrap_or_default().to_owned();
                crate::own_computer::ask(&operation, &request, 60).await
            }
            &Self::Hers {
                user,
                device,
                conversation,
            } => {
                request["conversation"] = json!(conversation);
                let wait = Duration::from_secs(40);
                match crate::mcp_desktop::ask_computer(user, device, request, wait).await {
                    Err(Silence::Absent) => Err(ABSENT),
                    Err(Silence::Unclear) => Err(UNCLEAR),
                    Ok(answer) => match answer["error"].as_str() {
                        Some(NOT_UNDERSTOOD) => Err(TOO_OLD),
                        Some(error) => Err(crate::api::carried(
                            StatusCode::CONFLICT,
                            error,
                            "Der Rechner hat die Übertragung abgelehnt.",
                        )),
                        None => Ok(answer),
                    },
                }
            }
        }
    }
}

/// Whether one of the two ends is the person's own computer.
pub(crate) fn paired(arguments: &Value) -> bool {
    ["from", "to"].iter().any(|end| {
        arguments[end]["place"] == "computer"
            && crate::own_computer::elsewhere(&arguments[end]).is_some()
    })
}

/// What her request for the one yes shows: both ends.
pub(crate) fn described(arguments: &Value, english: bool) -> Value {
    let say = |german: &str| crate::english::say(english, german);
    let shown = |end: &Value| {
        let text = |name: &str| end[name].as_str().unwrap_or_default().to_owned();
        match (text("place").as_str(), text("computer").as_str()) {
            ("drive", _) => say("Drive"),
            ("mail", _) => say("Mail-Anhang"),
            (_, "") => say(&format!("Lumens Rechner: {}", text("path"))),
            _ if text("path").is_empty() => say("Rechner: Home-Ordner"),
            _ => format!("{}: {}", say("Rechner"), text("path")),
        }
    };
    json!(format!(
        "{} {}\n{} {}",
        say("Von"),
        shown(&arguments["from"]),
        say("Nach"),
        shown(&arguments["to"])
    ))
}

/// The folder of her own Drive the file would go to, as a copy there asks.
async fn folder_ready(call: &mut ToolCall, folder: Option<Uuid>) -> Result<(), ApiError> {
    let owner = Owner(call.request.session.id, None);
    if let Some(folder) = folder
        && !call
            .request
            .upload_folder_exists(&owner, folder, false)
            .await?
    {
        // A folder that only waits for her yes is no missing one. The file is not held with it: it goes in afterwards, in
        // the run her yes wakes.
        let waits: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM acts WHERE id=$1 AND user_id=lumen_uid() AND kind='tool' AND step->>'tool'='lumen_drive_create_folder' AND (state='executing' OR state='proposed' AND expires>clock_timestamp()))")
            .bind(folder)
            .fetch_one(call.request.connection())
            .await?;
        return Err(if waits {
            ApiError(
                StatusCode::CONFLICT,
                "Der Ordner wartet noch auf die Erlaubnis der Person, die Datei kann darum noch nicht hinein. Sag ihr das: Nach ihrer Erlaubnis geht das Gespräch weiter, dann legst du sie hinein.",
            )
        } else {
            ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden.")
        });
    }
    crate::drive_edit::mobile(&mut call.request, &owner, folder).await
}

/// The computer an end names: without a name Lumen's own, with the folder of this conversation (in a Code
/// conversation the project folder). The inner error is her missing yes (`own_computer::admit`).
pub(crate) async fn computer(
    call: &mut ToolCall,
    receipt: Uuid,
    task: Uuid,
    named: &str,
) -> Result<Result<Computer, ApiError>, ApiError> {
    let user = call.request.session.id;
    if named.is_empty() {
        let conversation =
            sqlx::query_scalar("SELECT conversation_id FROM tasks WHERE id=lumen_root($1)")
                .bind(task)
                .fetch_one(call.request.connection())
                .await?;
        return Ok(Ok(Computer::Server {
            owner: user,
            conversation,
            project: crate::code_tools::folder(call, task).await?,
        }));
    }
    let device = Uuid::parse_str(named).map_err(|_| crate::own_computer::UNKNOWN_COMPUTER)?;
    Ok(crate::own_computer::admit(call, receipt, device, true)
        .await?
        .map(|conversation| Computer::Hers {
            user,
            device,
            conversation,
        }))
}

/// The MIME type of a file that comes from a computer, by its name.
fn mime(name: &str) -> &'static str {
    if let Some(media) = file_upload::photo_mime(name, "") {
        return media;
    }
    let suffix = name.rsplit_once('.').map_or("", |(_, suffix)| suffix);
    match suffix.to_ascii_lowercase().as_str() {
        "pdf" => "application/pdf",
        "txt" | "log" => "text/plain",
        "md" => "text/markdown",
        "csv" => "text/csv",
        "json" => "application/json",
        "docx" => "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx" => "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx" => "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "odt" => "application/vnd.oasis.opendocument.text",
        "ods" => "application/vnd.oasis.opendocument.spreadsheet",
        "odp" => "application/vnd.oasis.opendocument.presentation",
        _ => "application/octet-stream",
    }
}

async fn from_drive(
    database: &Database,
    mut call: ToolCall,
    id: Uuid,
    output: File,
) -> Result<Held, ApiError> {
    let (row, _) = call.file(id, database.origin()).await?;
    crate::tool::user_file(&row)?;
    if row["current"] != true || row["trashed"] != false {
        return Err(NOT_IN_DRIVE);
    }
    let size = row["size"].as_u64().ok_or_else(invalid)?;
    if size > LIMIT {
        return Err(TOO_LARGE);
    }
    let (owner, _) = crate::drive_edit::row(&mut call.request, id, false, false).await?;
    let folder = crate::drive_edit::id(&row, "folder_id")?;
    crate::drive_edit::mobile(&mut call.request, &owner, folder).await?;
    let stored = Object::open(call.request.file_storage(id).await?).await?;
    let file = crate::file_copy::verified(stored, &row, Some(output), true)
        .await?
        .ok_or(STORAGE)?
        .into_std()
        .await;
    call.pause().await?;
    let text = |key: &str| row[key].as_str().map(str::to_owned).ok_or_else(invalid);
    Ok(Held {
        file,
        name: text("name")?,
        mime: text("mime")?,
        size,
        sha256: text("sha256")?,
    })
}

async fn from_mail(
    database: &Database,
    call: ToolCall,
    proof: &[u8],
    message: Uuid,
    part: usize,
    output: File,
) -> Result<Held, ApiError> {
    let copy = output.try_clone().map_err(|_| STORAGE)?;
    let limit = LIMIT.min(file_upload::quota()?);
    let (value, _) =
        crate::inbox_tools::fetch(database, call, proof, message, part, copy, limit).await?;
    let text = |key: &str| value[key].as_str().map(str::to_owned).ok_or_else(invalid);
    Ok(Held {
        file: output,
        name: file_upload::filename(&text("name")?)?,
        mime: text("mime")?,
        size: value["size"].as_u64().ok_or_else(invalid)?,
        sha256: text("sha256")?,
    })
}

pub(crate) async fn from_computer(
    computer: Computer,
    receipt: Uuid,
    path: &str,
    mut file: File,
    limit: u64,
) -> Result<Held, ApiError> {
    let (mut offset, mut size, mut digest) = (0, None, Sha256::new());
    loop {
        let answer = computer
            .ask(receipt, json!({"op":"take","path":path,"offset":offset}))
            .await?;
        let total = answer["size"].as_u64().ok_or(CHANGED)?;
        if total > limit {
            return Err(TOO_LARGE);
        }
        if size.is_none() {
            crate::file_copy::reserve(&file, total)?;
        }
        if *size.get_or_insert(total) != total {
            return Err(CHANGED);
        }
        let data = answer["data"]
            .as_str()
            .and_then(|data| STANDARD.decode(data).ok())
            .ok_or(CHANGED)?;
        offset += data.len() as u64;
        if offset > total || data.is_empty() && offset < total {
            return Err(CHANGED);
        }
        digest.update(&data);
        file.write_all(&data).map_err(|_| STORAGE)?;
        if offset == total {
            let name = file_upload::filename(answer["name"].as_str().ok_or(CHANGED)?)?;
            let sha256 = digest
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect();
            return Ok(Held {
                file,
                mime: mime(&name).to_owned(),
                name,
                size: total,
                sha256,
            });
        }
    }
}

async fn into_drive(
    database: &Database,
    proof: &[u8],
    receipt: Uuid,
    folder: Option<Uuid>,
    name: Option<String>,
    mut held: Held,
) -> Result<Value, ApiError> {
    let _slot = database.upload_slot().await?;
    // Proven again: the run is still running and still holds what writing here takes.
    let (mut call, _) = crate::tool::authorize(database, proof).await?;
    call.document_area("drive").await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(call.request.connection())
        .await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(Owner(call.request.session.id, None).key())
        .execute(call.request.connection())
        .await?;
    folder_ready(&mut call, folder).await?;
    let name = file_upload::filename(name.as_deref().unwrap_or(&held.name))?;
    held.file.rewind().map_err(|_| STORAGE)?;
    // The file's id is the receipt of the call: asked twice it is saved once, and the receipt says where it was
    // brought from (`outflow::own_read`).
    let saved = crate::file_copy::publish_copy(
        database,
        &mut call.request,
        receipt,
        &name,
        folder,
        &json!({"id":null,"mime":held.mime,"size":held.size,"sha256":held.sha256}),
        tokio::fs::File::from_std(held.file),
    )
    .await?;
    let mut answer = json!({"place":"drive","file_id":saved["id"],"folder_id":folder,"name":name,
        "size":held.size,"sha256":held.sha256});
    crate::drive::pictures(call.request.connection(), &mut answer).await?;
    call.finish().await?;
    Ok(answer)
}

async fn into_computer(
    database: &Database,
    proof: &[u8],
    computer: Computer,
    receipt: Uuid,
    path: &str,
    mut held: Held,
) -> Result<Value, ApiError> {
    // The run is still running before anything is written, and again before the file gets its name.
    let prove = async || {
        crate::tool::authorize(database, proof)
            .await?
            .0
            .finish()
            .await
    };
    prove().await?;
    held.file.rewind().map_err(|_| STORAGE)?;
    let mut offset = 0;
    loop {
        let mut data = Vec::with_capacity(PIECE);
        (&mut held.file)
            .take(PIECE as u64)
            .read_to_end(&mut data)
            .map_err(|_| STORAGE)?;
        let end = offset + data.len() as u64;
        let last = end >= held.size;
        if last && offset > 0 {
            prove().await?;
        }
        let answer = computer
            .ask(
                receipt,
                json!({"op":"put","path":path,"name":held.name,"offset":offset,
                    "data":STANDARD.encode(&data),"size":held.size,"sha256":held.sha256}),
            )
            .await?;
        // Done early: the very same file already lies there.
        if answer["done"] == true {
            return Ok(json!({"place":"computer","path":answer["path"],
                "size":held.size,"sha256":held.sha256}));
        }
        if last || answer["written"] != end {
            return Err(CHANGED);
        }
        offset = end;
    }
}

async fn transfer(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(database).await?;
    let task = call.task_id().ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Dateien überträgt Lumen nur innerhalb eines Auftrags.",
    ))?;
    let Transfer { from, to } =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let drive = matches!(from, Source::Drive { .. });
    if drive && matches!(to, Target::Drive { .. }) {
        return Err(WITHIN_DRIVE);
    }
    if matches!(from, Source::Mail { .. }) {
        call.document_area("inbox").await?;
    }
    if drive || matches!(to, Target::Drive { .. }) {
        call.document_area("drive").await?;
    }
    // What would keep the file from arriving shows before anything is fetched.
    if let Target::Drive { folder_id, .. } = &to {
        let watched = call.watched();
        crate::acts::offered(&mut call.request, "lumen_drive_copy", watched, Some(task)).await?;
        // Her own routines and wakes add new files as they are; another run without a watcher does not
        // (`acts::hold`).
        if !watched
            && !crate::own_computer::her_run(&mut call.request, task)
                .await?
                .1
        {
            return Err(ApiError(StatusCode::FORBIDDEN, crate::acts::NOT_HERS));
        }
        folder_ready(&mut call, *folder_id).await?;
    }
    let receipt = crate::own_computer::receipt(proof)?;
    let named = [
        match &from {
            Source::Computer { computer, .. } => Some(computer),
            _ => None,
        },
        match &to {
            Target::Computer { computer, .. } => Some(computer),
            _ => None,
        },
    ];
    let mut ends = [None, None];
    for (end, named) in ends.iter_mut().zip(named) {
        if let Some(named) = named {
            match computer(&mut call, receipt, task, named).await? {
                Ok(found) => *end = Some(found),
                Err(refusal) => {
                    call.finish().await?;
                    return Err(refusal);
                }
            }
        }
    }
    let [source, target] = ends;
    let output = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| STORAGE)??;
    let held = match from {
        Source::Drive { id } => from_drive(database, call, id, output).await?,
        Source::Mail { id, part } => from_mail(database, call, proof, id, part, output).await?,
        Source::Computer { path, .. } => {
            // No task or source lock is held while a computer is asked.
            call.pause().await?;
            from_computer(source.ok_or_else(invalid)?, receipt, &path, output, LIMIT).await?
        }
    };
    match to {
        Target::Drive { folder_id, name } => {
            into_drive(database, proof, receipt, folder_id, name, held).await
        }
        Target::Computer { path, .. } => {
            let target = target.ok_or_else(invalid)?;
            into_computer(database, proof, target, receipt, &path, held).await
        }
    }
}

pub(crate) async fn tool(
    database: &Database,
    call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    tokio::time::timeout(DEADLINE, transfer(database, call, proof))
        .await
        .map_err(|_| SLOW)?
}

#[derive(Deserialize)]
struct Update {
    id: Uuid,
    revision: i64,
    path: String,
    sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Earlier {
    id: Uuid,
    revision: i64,
    version: Uuid,
}

/// `lumen_drive_update` with `version`: an earlier version of the file is the file again, as „Als neue Fassung“ does in
/// the app. What stands now stays a version, and the way back brings it up again.
async fn restore(
    database: &Database,
    mut call: ToolCall,
    operation: Uuid,
) -> Result<Value, ApiError> {
    let Earlier {
        id,
        revision,
        version,
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let (id, revision, _) = crate::acts::chain_file(&mut call, id, revision).await?;
    replaceable(database, &mut call, id, revision).await?;
    let sha256: String = sqlx::query_scalar("SELECT o.sha256 FROM files o JOIN files c ON c.id=$2 AND c.data_owner=o.data_owner AND c.family=o.family WHERE o.id=$1 AND o.id<>c.id")
        .bind(version)
        .bind(id)
        .fetch_optional(call.request.connection())
        .await?
        .ok_or(NOT_EARLIER)?;
    let mut call = match crate::acts::hold(database, call, Some(operation)).await? {
        crate::acts::Hold::Goes(call) => call,
        crate::acts::Hold::Taken(waits) => return Ok(waits),
    };
    let _slot = database
        .upload_slot_now()
        .map_err(|error| ApiError(StatusCode::CONFLICT, error.1))?;
    let mut saved = crate::file_copy::restore_in(database, &mut call.request, version, id).await?;
    let new = saved["id"].clone();
    saved["open_url"] = json!(format!(
        "/?app=reader&file={}",
        new.as_str().unwrap_or_default()
    ));
    crate::drive::pictures(call.request.connection(), &mut saved).await?;
    crate::acts::way_back(
        call.allowed(),
        &mut saved,
        |saved| json!({"op":"version","file":new,"previous":id,"at":revision,"now":saved["revision"],"sha256":sha256}),
    );
    call.finish().await?;
    Ok(saved)
}

/// The device and the conversation must both have access, also when undoing a version.
pub(crate) async fn version_source(
    call: &mut ToolCall,
    id: Uuid,
    origin: &str,
) -> Result<Value, ApiError> {
    call.document_area("drive").await?;
    let (row, _) = call.file(id, origin).await?;
    crate::tool::user_file(&row)?;
    Ok(row)
}

/// The Drive file `id` as it can take a new version now: hers to change, still the file, as it was at `revision`.
async fn replaceable(
    database: &Database,
    call: &mut ToolCall,
    id: Uuid,
    revision: i64,
) -> Result<Value, ApiError> {
    let row = version_source(call, id, database.origin()).await?;
    if row["current"] != true || row["trashed"] != false || row["revision"] != revision {
        return Err(STALE);
    }
    let writable: bool = sqlx::query_scalar(
        "SELECT lumen_drive_file_write(data_owner,family) FROM files WHERE id=$1",
    )
    .bind(id)
    .fetch_one(call.request.connection())
    .await?;
    if !writable {
        return Err(NOT_WRITABLE);
    }
    Ok(row)
}

/// `lumen_drive_update`. It holds itself: what it reads decides whether there is anything to ask her.
pub(crate) async fn update(
    database: &Database,
    mut call: ToolCall,
    operation: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(database).await?;
    let task = call.task_id().ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Dateien überträgt Lumen nur innerhalb eines Auftrags.",
    ))?;
    if !call.arguments["version"].is_null() {
        return restore(database, call, operation).await;
    }
    // She reads `changes` before she allows; the contract cannot require it beside `version`.
    if ["path", "sha256", "changes"]
        .iter()
        .any(|field| call.arguments[*field].is_null())
    {
        return Err(NOT_BOTH);
    }
    let Update {
        id,
        revision,
        path,
        sha256,
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    // On her permission: the file as the steps before it on the card left it (renamed, moved, a new version).
    let (id, revision, _) = crate::acts::chain_file(&mut call, id, revision).await?;
    replaceable(database, &mut call, id, revision).await?;
    let computer = computer(&mut call, operation, task, "").await??;
    let output = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| STORAGE)??;
    // No task or source lock is held while the computer is asked. Nothing is saved yet: whatever goes wrong there is a
    // refusal, never an unclear outcome of her step.
    let (mut call, mut held) = crate::tool::unlocked(database, call, proof, async {
        // Her card shows what this says, so it names no tool: the computer's own word about the file, else one sentence.
        tokio::time::timeout(
            DEADLINE,
            from_computer(computer, operation, &path, output, LIMIT),
        )
        .await
        .map_err(|_| UNREACHED)?
        .map_err(|error| match error.0.is_client_error() {
            true => ApiError(StatusCode::CONFLICT, error.1),
            false => UNREACHED,
        })
    })
    .await?;
    if held.sha256 != sha256 {
        // On her permission the sum was right when she was asked: the file there was changed since.
        return Err(if call.allowed() {
            CHANGED_SINCE
        } else {
            OTHER_BYTES
        });
    }
    let current = replaceable(database, &mut call, id, revision).await?;
    let mut call = match crate::acts::hold(database, call, Some(operation)).await? {
        crate::acts::Hold::Goes(call) => call,
        crate::acts::Hold::Taken(waits) => return Ok(waits),
    };
    let _slot = database
        .upload_slot_now()
        .map_err(|error| ApiError(StatusCode::CONFLICT, error.1))?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(call.request.connection())
        .await?;
    held.file.rewind().map_err(|_| STORAGE)?;
    // The new version's id is the receipt of the call: it says where the bytes came from (`outflow::her_file`).
    let mut saved = file_upload::next_version(
        database,
        &mut call.request,
        tokio::fs::File::from_std(held.file),
        &json!({"mime":current["mime"],"size":held.size,"sha256":held.sha256}),
        &current,
        Some(operation),
    )
    .await?;
    saved["open_url"] = json!(format!("/?app=reader&file={operation}"));
    crate::drive::pictures(call.request.connection(), &mut saved).await?;
    crate::acts::way_back(
        call.allowed(),
        &mut saved,
        |saved| json!({"op":"version","file":operation,"previous":id,"at":revision,"now":saved["revision"],"sha256":sha256}),
    );
    call.finish().await?;
    Ok(saved)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The body of the card that asks for a transfer on her computer says where from and where to, in her language.
    #[test]
    fn the_card_of_a_transfer_names_both_ends_in_her_language() {
        let drive = json!({"place": "drive"});
        let mail = json!({"place": "mail"});
        let home = json!({"place": "computer", "computer": "7", "path": ""});
        let there = json!({"place": "computer", "computer": "7", "path": "Berichte/Mai"});
        let lumens = json!({"place": "computer", "computer": "", "path": "arbeit/neu.txt"});
        for (from, to, german, english) in [
            (
                &drive,
                &home,
                "Von Drive\nNach Rechner: Home-Ordner",
                "From Drive\nTo Computer: home folder",
            ),
            (
                &mail,
                &there,
                "Von Mail-Anhang\nNach Rechner: Berichte/Mai",
                "From Mail attachment\nTo Computer: Berichte/Mai",
            ),
            (
                &lumens,
                &drive,
                "Von Lumens Rechner: arbeit/neu.txt\nNach Drive",
                "From Lumen's computer: arbeit/neu.txt\nTo Drive",
            ),
        ] {
            let arguments = json!({"from": from, "to": to});
            assert_eq!(described(&arguments, false), json!(german));
            assert_eq!(described(&arguments, true), json!(english));
        }
    }
}
