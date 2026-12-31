//! Opaque invalidations for the areas a device currently holds, never event payloads.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    events::{Follow, PATIENCE},
};
use axum::{
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{
        IntoResponse, Response,
        sse::{Event, Sse},
    },
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{BTreeMap, HashMap, HashSet, VecDeque},
    convert::Infallible,
    time::{Duration, Instant},
};
use uuid::Uuid;

const AREAS: &[&str] = &[
    "notes",
    "memory",
    "memory_sync",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "tasks",
    "artifacts",
    "projects",
    "code",
    "notifications",
    "translate",
    "media",
    "services",
    "inbox",
    "household",
    "backup",
    "device_control",
    "chat",
];
const KINDS: &[&str] = &[
    "chat.changed",
    "document.changed",
    "document.deleted",
    "collection.renamed",
    "knowledge.permission_changed",
    "file.created",
    "file.changed",
    "file.removed",
    "folder.created",
    "folder.changed",
    "photos.settings",
    "photos.changed",
    "project.changed",
    "task.created",
    "task.changed",
    "task.completed",
    "task.rerun",
    "task.artifact_unavailable",
    "task.handoff",
    "notification.created",
    "notification.changed",
    "notification.settings",
    "inbox.changed",
    "inbox.settings",
    "calendar.changed",
];
const AUDIO: &[&str] = &["transcription", "speech", "radio_script", "meeting_summary"];
const PHOTO: &[&str] = &["photo_process", "photo_analyze", "photo_edit", "photo_ocr"];

fn identity(value: &Value) -> Option<Uuid> {
    value.as_str()?.parse().ok()
}
fn has(tx: &RequestTransaction, area: &str) -> bool {
    tx.session.capabilities.iter().any(|a| a == area)
}
fn file_area(row: &Value) -> &'static str {
    if row["photo"] == true || row["purpose"] == "photo_locked" {
        "photos"
    } else {
        match row["purpose"].as_str() {
            Some("note_asset") => "notes",
            Some("task_result") => "artifacts",
            Some("context") => "tasks",
            _ => "drive",
        }
    }
}

/// Who follows: the app on the phone and an app window of Lumen Desktop with their session, or the paired computer
/// itself with its device token.
#[derive(Clone, Copy)]
enum Door {
    Mobile,
    Desktop,
    Bridge,
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    door: Door,
) -> Result<(RequestTransaction, i32), ApiError> {
    let mut tx = match door {
        // The right that also reads what such an event announces (`/bridge/notifications`).
        Door::Bridge => db.begin_device(headers, "notifications").await?,
        _ => db.begin(headers, &Method::GET, Scope::Profile).await?,
    };
    let id = match (&tx.session.device, door) {
        (Device::Mobile(id), Door::Mobile)
        | (Device::Desktop { id, .. }, Door::Desktop)
        | (Device::Paired(id), Door::Bridge) => *id,
        _ => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Ereigniskanal gehört zu einer anderen App-Sitzung.",
            ));
        }
    };
    // Authentication already holds this exact device and session through the transaction.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let revision = sqlx::query_scalar("SELECT permissions_revision FROM devices WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok((tx, revision))
}

async fn file(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<Value>, ApiError> {
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('photo',lumen_photo_contains(data_owner,folder_id)) FROM files f WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?.map(|r|r.0))
}

pub(crate) async fn task_sources(
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<bool, ApiError> {
    let Some(refs) = task["attachments"].as_array() else {
        return Ok(false);
    };
    let Some(context) = task["context_ids"].as_array() else {
        return Ok(false);
    };
    let mut documents: HashSet<Uuid> = context.iter().filter_map(identity).collect();
    let mut files = HashSet::new();
    let mut required = HashSet::new();
    let kind = task["kind"].as_str().unwrap_or("");
    if AUDIO.contains(&kind) {
        required.insert("media");
    }
    if kind == "text_transform" {
        required.insert("translate");
    }
    if PHOTO.contains(&kind) {
        required.insert("photos");
        let Some(id) = identity(&task["media_file"]) else {
            return Ok(false);
        };
        let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed AND mime=ANY($2) AND lumen_photo_contains(data_owner,folder_id))")
            .bind(id).bind(crate::photo_catalog::mimes()).fetch_one(tx.connection()).await?;
        if !valid {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.",
            ));
        }
    }
    for reference in refs {
        match reference["kind"].as_str() {
            Some("note") => {
                required.insert("notes");
                let Some(id) = identity(&reference["id"]) else {
                    return Ok(false);
                };
                documents.insert(id);
            }
            Some("file") => {
                let Some(id) = identity(&reference["id"]) else {
                    return Ok(false);
                };
                files.insert(id);
            }
            Some("conversation") => {
                required.insert("tasks");
                if reference["mode"] == "reference" {
                    let Some(id) = identity(&reference["id"]) else {
                        return Ok(false);
                    };
                    let version:Option<i32>=sqlx::query_scalar("SELECT context_revision FROM tasks WHERE id=$1 AND kind='assistant' AND NOT dismissed AND state='completed'")
                        .bind(id).fetch_optional(tx.connection()).await?;
                    if version.is_none() {
                        return Err(ApiError(
                            StatusCode::NOT_FOUND,
                            "Der ausgewählte Gesprächsbeitrag ist nicht mehr freigegeben.",
                        ));
                    }
                    if version.map(i64::from) != reference["revision"].as_i64() {
                        return Err(ApiError(
                            StatusCode::CONFLICT,
                            "Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen.",
                        ));
                    }
                }
            }
            Some("inbox") => {
                required.insert("inbox");
            }
            _ => return Ok(false),
        }
    }
    let docs: Vec<(Uuid, String)> =
        sqlx::query_as("SELECT id,kind FROM documents WHERE id=ANY($1) AND NOT deleted")
            .bind(documents.iter().copied().collect::<Vec<_>>())
            .fetch_all(tx.connection())
            .await?;
    if docs.len() != documents.len() {
        return Ok(false);
    }
    for (id, kind) in docs {
        if context.iter().any(|v| identity(v) == Some(id)) {
            required.insert(match kind.as_str() {
                "note" => "notes",
                "memory" => "memory",
                "project" => "projects",
                _ => return Ok(false),
            });
        }
    }
    if let Some(id) = identity(&task["media_file"]) {
        files.insert(id);
    }
    for id in files {
        let Some(row) = file(tx, id).await? else {
            return Ok(false);
        };
        if row["trashed"] == true {
            return Ok(false);
        }
        if refs.iter().any(|r| {
            r["kind"] == "file" && identity(&r["id"]) == Some(id) && r["revision"] != row["version"]
        }) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die gewählte Kontextdatei wurde geändert. Bitte erneut auswählen.",
            ));
        }
        required.insert(file_area(&row));
    }
    Ok(required.iter().all(|area| has(tx, area)))
}

async fn resource(tx: &mut RequestTransaction, row: &Value) -> Result<Option<Value>, ApiError> {
    let kind = row["kind"].as_str().unwrap_or("");
    if !KINDS.contains(&kind) || !row["payload"].is_object() {
        return Ok(None);
    }
    let id = identity(&row["project_id"]).or_else(|| identity(&row["payload"]["id"]));
    let area = match (kind, id) {
        ("notification.created" | "notification.changed", _) => {
            let visible: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM notifications WHERE id=$1 AND user_id=lumen_uid())",
            )
            .bind(
                row["payload"]["id"]
                    .as_str()
                    .and_then(|id| id.parse::<i64>().ok()),
            )
            .fetch_one(tx.connection())
            .await?;
            visible.then_some("notifications")
        }
        ("notification.settings", _) => Some("notifications"),
        // Row security answers only members: who left or was removed hears nothing of the chat any more.
        ("chat.changed", Some(id)) => {
            let member: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chats WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
            member.then_some("chat")
        }
        ("inbox.changed", Some(id)) => {
            let visible: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked)")
                .bind(id).fetch_one(tx.connection()).await?;
            visible.then_some("inbox")
        }
        ("inbox.settings", _) => Some("inbox"),
        ("calendar.changed", Some(id)) => {
            let visible: bool =
                sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_calendars WHERE id=$1)")
                    .bind(id)
                    .fetch_one(tx.connection())
                    .await?;
            visible.then_some("inbox")
        }
        ("project.changed", Some(id)) if !row["project_id"].is_null() => {
            let exists: bool =
                sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1)")
                    .bind(id)
                    .fetch_one(tx.connection())
                    .await?;
            exists.then_some("projects")
        }
        (s, Some(id)) if s.starts_with("document.") => {
            let kind: Option<String> = sqlx::query_scalar("SELECT kind FROM documents WHERE id=$1")
                .bind(id)
                .fetch_optional(tx.connection())
                .await?;
            kind.and_then(|v| match v.as_str() {
                "note" => Some("notes"),
                "memory" => Some("memory_sync"),
                "project" => Some("projects"),
                _ => None,
            })
        }
        (s, Some(id)) if s.starts_with("file.") => file(tx, id).await?.as_ref().map(file_area),
        ("photos.changed", Some(id)) if has(tx, "photos") => {
            let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed AND lumen_photo_contains(data_owner,folder_id))")
                .bind(id).fetch_one(tx.connection()).await?;
            valid.then_some("photos")
        }
        (s, Some(id)) if s.starts_with("folder.") => {
            let photo: Option<bool> = sqlx::query_scalar(
                "SELECT lumen_photo_contains(data_owner,id) FROM file_folders WHERE id=$1",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
            photo.map(|p| if p { "photos" } else { "drive" })
        }
        (s, Some(id)) if s.starts_with("task.") && has(tx, "tasks") => {
            let task:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind',kind,'context_ids',context_ids,'attachments',attachments,'media_file',media_file) FROM tasks WHERE id=$1")
                .bind(id).fetch_optional(tx.connection()).await?;
            if let Some(task) = task {
                let visible = match task_sources(tx, &task.0).await {
                    Ok(value) => value,
                    Err(error) if error.0.is_client_error() => false,
                    Err(error) => return Err(error),
                };
                visible.then_some(if AUDIO.contains(&task.0["kind"].as_str().unwrap_or("")) {
                    "media"
                } else {
                    "tasks"
                })
            } else {
                None
            }
        }
        ("collection.renamed" | "knowledge.permission_changed", _) => Some("notes"),
        // Without a picture: what a person a folder is shared with is told (`lumen_photo_refresh`).
        ("photos.changed", None) | ("photos.settings", _) => Some("photos"),
        _ => None,
    };
    let Some(area) = area.filter(|a| has(tx, a)) else {
        return Ok(None);
    };
    let mut value = json!({"id":row["id"],"kind":kind,"area":area});
    if let Some(id) = id {
        value["resource_id"] = json!(id);
    }
    Ok(Some(value))
}

struct Batch {
    revision: i32,
    scope: Vec<String>,
    areas: Vec<String>,
    frames: VecDeque<(String, Value)>,
    /// The events the frames stand for.
    read: Vec<i64>,
}
async fn batch(
    db: &Database,
    headers: &HeaderMap,
    after: i64,
    (from, known): (i64, Vec<i64>),
    revision: Option<i32>,
    previous: Option<&Vec<String>>,
    door: Door,
) -> Result<Batch, ApiError> {
    let (mut tx, current) = begin(db, headers, door).await?;
    if revision.is_some_and(|r| r != current) {
        return Ok(Batch {
            revision: current,
            scope: vec![],
            areas: vec![],
            frames: VecDeque::from([("permissions".into(), json!({"reason":"changed"}))]),
            read: vec![],
        });
    }
    let areas = AREAS
        .iter()
        .filter(|a| has(&tx, a))
        .map(|v| v.to_string())
        .collect::<Vec<_>>();
    let keys = crate::events::barrier(&mut tx).await?;
    // The newest id this person can see is found by going back from the end past everybody else's events: only
    // where it is needed, to check the place a stream starts at and for a reset.
    const NEWEST: &str = "SELECT coalesce(max(id),0) FROM events";
    let reason = if revision.is_none() && after == 0 {
        Some("initial")
    } else if revision.is_none()
        && after
            > sqlx::query_scalar::<_, i64>(NEWEST)
                .fetch_one(tx.connection())
                .await?
    {
        Some("future")
    } else if previous.is_some_and(|v| *v != keys) {
        Some("scope")
    } else {
        None
    };
    let rows: Vec<SqlJson<Value>> = if reason.is_none() {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind',left(kind,64),'payload',jsonb_build_object('id',left(payload->>'id',37)),'project_id',project_id) FROM events WHERE id>$1 AND NOT id=ANY($2) ORDER BY id LIMIT 201").bind(from).bind(known).fetch_all(tx.connection()).await?
    } else {
        vec![]
    };
    let reason = if rows.len() > 200 {
        Some("gap")
    } else {
        reason
    };
    let read = if reason.is_some() {
        vec![]
    } else {
        rows.iter().filter_map(|row| row.0["id"].as_i64()).collect()
    };
    let mut frames = VecDeque::new();
    if let Some(reason) = reason {
        let latest: i64 = sqlx::query_scalar(NEWEST)
            .fetch_one(tx.connection())
            .await?;
        frames.push_back((
            "reset".into(),
            json!({"id":latest,"reason":reason,"areas":areas}),
        ));
    } else {
        let mut candidates = HashMap::new();
        for row in &rows {
            candidates.insert(
                (
                    row.0["kind"]
                        .as_str()
                        .unwrap_or("")
                        .split('.')
                        .next()
                        .unwrap_or("")
                        .to_owned(),
                    row.0["project_id"]
                        .as_str()
                        .or_else(|| row.0["payload"]["id"].as_str())
                        .unwrap_or("")
                        .to_owned(),
                ),
                &row.0,
            );
        }
        let mut updates = HashMap::new();
        for row in candidates.values() {
            if let Some(item) = resource(&mut tx, row).await? {
                let key = (
                    item["area"].as_str().unwrap_or("").to_owned(),
                    item["resource_id"].as_str().unwrap_or("").to_owned(),
                );
                if updates
                    .get(&key)
                    .is_none_or(|old: &Value| old["id"].as_i64() < item["id"].as_i64())
                {
                    updates.insert(key, item);
                }
            }
        }
        let ordered: BTreeMap<i64, Value> = updates
            .into_values()
            .map(|v| (v["id"].as_i64().expect("event id"), v))
            .collect();
        for item in ordered.into_values() {
            frames.push_back(("invalidate".into(), item));
        }
        if let Some(last) = rows.last() {
            let cursor = &last.0["id"];
            if frames.back().is_none_or(|(_, v)| v["id"] != *cursor) {
                frames.push_back(("cursor".into(), json!({"id":cursor})));
            }
        }
    }
    tx.commit().await?;
    Ok(Batch {
        revision: current,
        scope: keys,
        areas,
        frames,
        read,
    })
}

struct Stream {
    db: Database,
    headers: HeaderMap,
    cursor: i64,
    revision: Option<i32>,
    scope: Option<Vec<String>>,
    pending: VecDeque<(String, Value)>,
    checked: Instant,
    wait: bool,
    done: bool,
    spoke: Instant,
    follow: Follow,
    unsent: Vec<i64>,
    door: Door,
}
pub async fn stream(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let door = match uri.path() {
        "/api/desktop/events/stream" => Door::Desktop,
        "/bridge/events/stream" => Door::Bridge,
        _ => Door::Mobile,
    };
    let tx = begin(&db, &headers, door).await?.0;
    let account = tx.session.id;
    tx.commit().await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = crate::project_collections::integer(
        params.get("after").map(String::as_str).unwrap_or("0"),
    )?;
    if after < 0 {
        return Err(invalid());
    }
    let raw = headers
        .get("Last-Event-ID")
        .map(|v| v.to_str())
        .transpose()
        .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültiger Ereigniscursor."))?
        .unwrap_or("0");
    let last = crate::project_collections::integer(raw)
        .ok()
        .filter(|v| *v >= 0 && raw.len() <= 19 && !raw.contains('.'))
        .ok_or(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültiger Ereigniscursor.",
        ))?;
    let mut follow = Follow::new(db.live());
    follow.of(account);
    follow.begin(after.max(last));
    let state = Stream {
        db,
        headers,
        cursor: after.max(last),
        revision: None,
        scope: None,
        pending: VecDeque::new(),
        checked: Instant::now(),
        wait: false,
        done: false,
        spoke: Instant::now(),
        follow,
        unsent: Vec::new(),
        door,
    };
    let stream = futures_util::stream::unfold(state, |mut s| async move {
        if s.done {
            return None;
        }
        loop {
            if s.checked.elapsed() >= Duration::from_millis(500) {
                s.pending.clear();
                s.unsent.clear();
            }
            if let Some((kind, value)) = s.pending.pop_front() {
                let id = value["id"].as_i64();
                if let Some(id) = id {
                    if kind == "reset" {
                        s.cursor = id;
                        s.follow.begin(id);
                    } else {
                        // A late commit's lower id never moves the client's place back.
                        s.cursor = s.cursor.max(id);
                    }
                }
                if s.pending.is_empty() {
                    for id in s.unsent.drain(..) {
                        s.follow.sent(id);
                    }
                }
                if kind == "permissions" {
                    s.done = true;
                }
                let mut frame = Event::default().event(kind).data(value.to_string());
                if id.is_some() {
                    frame = frame.id(s.cursor.to_string());
                }
                s.spoke = Instant::now();
                return Some((Ok::<_, Infallible>(frame), s));
            }
            if s.wait {
                s.follow
                    .wait(PATIENCE.saturating_sub(s.spoke.elapsed()))
                    .await;
            }
            let look = s.follow.look(s.cursor);
            let result = match batch(
                &s.db,
                &s.headers,
                s.cursor,
                look,
                s.revision,
                s.scope.as_ref(),
                s.door,
            )
            .await
            {
                Ok(result) => result,
                Err(error) => {
                    s.done = true;
                    return error
                        .0
                        .is_client_error()
                        .then(|| (Ok(Event::default().event("revoked").data("{}")), s));
                }
            };
            s.checked = Instant::now();
            s.wait = true;
            if s.revision.is_none() {
                s.pending.push_back((
                    "ready".into(),
                    json!({"cursor":s.cursor,"areas":result.areas}),
                ));
            }
            s.revision = Some(result.revision);
            s.scope = Some(result.scope);
            let quiet = result.frames.is_empty();
            if quiet {
                s.follow.settled();
            }
            s.unsent = result.read;
            s.pending.extend(result.frames);
            if quiet && s.spoke.elapsed() >= PATIENCE {
                s.spoke = Instant::now();
                return Some((Ok(Event::default().comment("keepalive")), s));
            }
        }
    });
    Ok((
        [("X-Accel-Buffering", "no"), ("Cache-Control", "no-store")],
        Sse::new(stream),
    )
        .into_response())
}
