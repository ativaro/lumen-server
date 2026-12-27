//! Durable task admission. The user intent and its retry key are stored in one transaction.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::{Owner, python_digest, python_json},
    task_api, task_read,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::Row;
use uuid::Uuid;

const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auftrags-ID wurde bereits anders verwendet.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Gespräch nicht gefunden.");
/// What a request with an order or a question to Lumen may weigh. Its text has no length of its own: how much a model
/// takes in is the model's, and a run says so (`taskexec_engine::TOO_LONG`).
pub(crate) const PROMPT_BODY: usize = 8 * 1024 * 1024;
pub(crate) const TOO_HEAVY: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Das ist zu groß für eine Anfrage an den Server (höchstens 8 MB). Teile den Text oder hänge ihn als Datei an.",
);
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Intent {
    #[serde(skip_deserializing, default, skip_serializing_if = "Option::is_none")]
    quellen: Option<Value>,
    prompt: String,
    #[serde(default = "assistant")]
    kind: String,
    idempotency_key: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    parent_id: Option<Uuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    persona_choice: Option<String>,
    #[serde(default)]
    context_ids: Vec<Uuid>,
    #[serde(default)]
    attachments: Vec<crate::task_sources::Source>,
    #[serde(default = "server")]
    target: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    model: Option<String>,
    #[serde(default)]
    service_ids: Vec<Uuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    media_file: Option<Uuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    photo_import_id: Option<Uuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    photo_recipe: Option<Value>,
    #[serde(default = "automatic")]
    speech_language: String,
    /// What the maker of the task knows about its text (`outflow::stated`): set by a server producer, never by a request.
    #[serde(skip)]
    said: Option<Value>,
    /// A fixed title supplied by a server producer, never by a request or an idempotent replay.
    #[serde(skip)]
    label: Option<&'static str>,
}
fn assistant() -> String {
    "assistant".into()
}
fn server() -> String {
    "server".into()
}
fn automatic() -> String {
    "auto".into()
}

impl Intent {
    fn audio(&self) -> bool {
        matches!(self.kind.as_str(), "transcription" | "speech")
    }
    /// What the Audio Studio asks for: its two media kinds, and a script.
    fn studio(&self) -> bool {
        self.audio() || self.said.is_some()
    }
    fn photo(&self) -> bool {
        matches!(
            self.kind.as_str(),
            "photo_process" | "photo_analyze" | "photo_edit" | "photo_ocr"
        )
    }
    fn validate(&mut self) -> Result<(), ApiError> {
        if self.prompt.is_empty()
            || !(1..=128).contains(&self.idempotency_key.chars().count())
            || !matches!(
                self.kind.as_str(),
                "assistant"
                    | "text_transform"
                    | "photo_process"
                    | "photo_analyze"
                    | "photo_edit"
                    | "photo_ocr"
                    | "photo_import"
                    | "transcription"
                    | "speech"
            )
            || self.persona_choice.as_deref().is_some_and(|s| {
                !matches!(
                    s,
                    "" | "guide" | "professional" | "companion" | "challenger" | "maker" | "kate"
                )
            })
            || self.context_ids.len() > 20
            || self.attachments.len() > 20
            || self.service_ids.len() > 5
            || self.target.chars().count() > 80
            || (self.speech_language != "auto"
                && (!(2..=3).contains(&self.speech_language.len())
                    || !self.speech_language.bytes().all(|b| b.is_ascii_lowercase())))
            || self.model.as_deref().is_some_and(|model| {
                model.chars().count() > 200
                    || !model.split_once('/').is_some_and(|(p, m)| {
                        !p.is_empty()
                            && p.len() <= 80
                            && p.bytes()
                                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
                            && !m.is_empty()
                            && m.chars().count() <= 160
                            && !m.chars().any(lumen_memory::unicode::whitespace)
                    })
            })
        {
            return Err(invalid());
        }
        if self.photo()
            && (self.media_file.is_none()
                || self.target != "server"
                || !self.context_ids.is_empty()
                || !self.attachments.is_empty()
                || !self.service_ids.is_empty()
                || self.parent_id.is_some()
                || self.model.is_some())
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Fotovorschauen benötigen genau eine ausgewählte Drive-Datei.",
            ));
        }
        if self.media_file.is_some() && !self.photo() && self.kind != "transcription" {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Audioquelle nur bei Spracherkennung verwenden.",
            ));
        }
        if self.audio() && self.target != "server" {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Medienaufträge werden auf dem Server verarbeitet.",
            ));
        }
        if self.kind == "transcription"
            && (self.media_file.is_none()
                || !self.context_ids.is_empty()
                || !self.attachments.is_empty()
                || !self.service_ids.is_empty())
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Spracherkennung benötigt genau eine ausgewählte Server-Aufnahme.",
            ));
        }
        if self.kind == "speech"
            && (!self.context_ids.is_empty()
                || !self.attachments.is_empty()
                || self.media_file.is_some()
                || !self.service_ids.is_empty()
                || self.parent_id.is_some()
                || !crate::media_catalog::language(&self.speech_language)
                || self.prompt.trim().is_empty()
                || self.prompt.chars().count() > 18000)
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Vertonung benötigt einen ausgewählten Text und eine unterstützte Sprache.",
            ));
        }
        if self.kind == "photo_import"
            && (self.photo_import_id.is_none()
                || self.target != "server"
                || !self.context_ids.is_empty()
                || !self.attachments.is_empty()
                || !self.service_ids.is_empty()
                || self.media_file.is_some()
                || self.parent_id.is_some()
                || self.model.is_some())
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Fotoimport benötigt genau eine bestätigte Importvorschau.",
            ));
        }
        if self.photo_import_id.is_some() && self.kind != "photo_import" {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Importquelle nur für Fotoimporte verwenden.",
            ));
        }
        if self.photo_recipe.is_some() != (self.kind == "photo_edit") {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Bildbearbeitung benötigt ein gültiges Bearbeitungsrezept.",
            ));
        }
        if let Some(recipe) = &self.photo_recipe {
            self.photo_recipe = Some(crate::photo_recipe::stored(recipe)?);
        }
        if !self.service_ids.is_empty() && (self.kind != "assistant" || self.target != "server") {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Dienstaufträge benötigen einen Gesprächsauftrag auf dem Server.",
            ));
        }
        if self.model.is_some() && (self.kind != "assistant" || self.target != "server") {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Dieses Servermodell ist nicht verfügbar.",
            ));
        }
        for reference in &mut self.attachments {
            reference.normalize()?;
        }
        Ok(())
    }
    fn fingerprint(&self, owner: &Owner) -> Result<String, ApiError> {
        let mut value = serde_json::to_value(self).map_err(|_| invalid())?;
        if !matches!(self.kind.as_str(), "transcription" | "speech") {
            value
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("speech_language");
        }
        if self.service_ids.is_empty() {
            value
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("service_ids");
        }
        if self.attachments.is_empty() {
            value
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("attachments");
        }
        value["data_owner"] = json!([owner.0, owner.1]);
        Ok(python_digest(&python_json(&value)))
    }
}

/// The account or project of a recording its caller already holds.
async fn recording_owner(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<Owner, ApiError> {
    let binding = crate::file_read::binding(tx, id).await?;
    let (row, _) = crate::file_read::file(tx, id, binding, origin).await?;
    if row["trashed"] == true {
        return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."));
    }
    let owner = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM files WHERE id=$1")
        .bind(id).fetch_one(tx.connection()).await?;
    Owner::row(&owner)
}

async fn owner(
    tx: &mut RequestTransaction,
    intent: &Intent,
    origin: &str,
) -> Result<Owner, ApiError> {
    if intent.kind == "photo_import" {
        return crate::photo_submit::import_source(tx, intent.photo_import_id.ok_or_else(invalid)?)
            .await;
    }
    if intent.photo() {
        return crate::photo_submit::task_source(
            tx,
            &intent.kind,
            intent.media_file.ok_or_else(invalid)?,
            intent.photo_recipe.as_ref(),
        )
        .await;
    }
    if intent.kind == "transcription" {
        let id = intent.media_file.ok_or_else(invalid)?;
        // audio: an Audio Studio recording is held by its device file-area grant (`audio_sources`). A run's worker
        // session is no app session: `recording_owner` rereads the recording as its actor, as `task_sources` does.
        if audio_app(tx).is_none() && !matches!(tx.session.device, Device::Worker) {
            crate::file_read::authorize(tx, id, false).await?;
        }
        return recording_owner(tx, id, origin).await;
    }
    let Some(id) = intent.parent_id else {
        return Ok(Owner(tx.session.id, None));
    };
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM tasks WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
    Owner::row(&row)
}

async fn replay(
    tx: &mut RequestTransaction,
    intent: &Intent,
    owner: &Owner,
) -> Result<Option<Uuid>, ApiError> {
    let row =
        sqlx::query("SELECT id,request_hash FROM tasks WHERE actor_id=$1 AND idempotency_key=$2")
            .bind(tx.session.id)
            .bind(&intent.idempotency_key)
            .fetch_optional(tx.connection())
            .await?;
    let Some(row) = row else {
        return Ok(None);
    };
    let hash: String = row.try_get("request_hash")?;
    if hash != intent.fingerprint(owner)? {
        return Err(CONFLICT);
    }
    Ok(Some(row.try_get("id")?))
}

async fn submit(
    tx: &mut RequestTransaction,
    intent: &Intent,
    origin: &str,
    attachments: &Value,
) -> Result<Uuid, ApiError> {
    let owner = owner(tx, intent, origin).await?;
    submit_to(
        tx,
        intent,
        origin,
        attachments,
        owner,
        false,
        Admission::Conversation,
        Start::Person,
    )
    .await
}

/// Who begins a task: the person herself (or a program in her name: a message, a repeat, a follow-up, MCP,
/// the command line), or Lumen on its own: a clock, an event, a wake, a routine, a schedule. Only the first
/// can be watched; both answers are written once, here (`mark`: `tasks.asked`, `tasks.watched`), and read
/// from the task everywhere else.
#[derive(Clone, Copy)]
pub(crate) enum Start {
    Person,
    /// A repeat, by the person, of something she asked for and nobody watched (a program began it in her name):
    /// it is hers and stays listed, and it stays unwatched, whoever presses „Wiederholen“ and where.
    Unwatched,
    Clock,
}

/// What `mark` writes for a task: whether the person watches it and who started it, or nothing.
/// `seated`: the session is one the person sits at (a browser, the phone, or a session of her desktop
/// application issued with her own key of that desktop), not a paired device's token, which a program holds
/// as well, nor a session issued with it. `member`: the
/// member who starts a run in someone's shared Bestand, while the transaction works as its owner. A member
/// is always written down, so that no task under the owner's session passes for the owner's own.
fn classify(
    start: Start,
    seated: bool,
    member: Option<Uuid>,
    session: Uuid,
) -> Option<(bool, Uuid)> {
    let watched = matches!(start, Start::Person) && seated;
    match (member, watched) {
        (Some(member), watched) => Some((watched, member)),
        (None, true) => Some((true, session)),
        (None, false) => None,
    }
}

/// Her desktops that count as her right now: her own key of it and a confirmation that still runs. What she asked
/// while the confirmation of one of them was over (`tasks.device_confirmation_expired`) counts as hers again as long as
/// this holds: her click reaches back to it (decision of 09.12.2026). A program's turn shows no key, so it never
/// carries that column and never counts again.
pub(crate) async fn confirmed_desktops(tx: &mut RequestTransaction) -> Result<Vec<Uuid>, ApiError> {
    let user = tx.session.id;
    // Device rows are server-owned.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let desktops = sqlx::query_scalar("SELECT id FROM devices WHERE user_id=$1 AND NOT revoked AND seat_hash IS NOT NULL AND confirmed_until>clock_timestamp()")
        .bind(user)
        .fetch_all(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(desktops)
}

/// Whether the task `id` is such a question, so that „Wiederholen“ takes it as one she typed.
pub(crate) async fn confirmed_since(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<bool, ApiError> {
    let desktops = confirmed_desktops(tx).await?;
    Ok(sqlx::query_scalar("SELECT coalesce(device_confirmation_expired AND tool_device_id=ANY($2),false) FROM tasks WHERE id=$1")
        .bind(id)
        .bind(desktops)
        .fetch_one(tx.connection())
        .await?)
}

/// Writes who began the task (`asked`: the person, or Lumen on its own), who started it and whether she watches
/// it (`classify`), once, where it is created. The one writer of these columns: a place that creates a task
/// and begins it for Lumen, not for the person, calls it with the clock start.
pub(crate) async fn mark(
    tx: &mut RequestTransaction,
    id: Uuid,
    start: Start,
) -> Result<(), ApiError> {
    let (member, key): (Option<String>, Option<String>) = sqlx::query_as(
        "SELECT nullif(current_setting('lumen.infrastructure_member',true),''),nullif(current_setting('lumen.seat',true),'')",
    )
    .fetch_one(tx.connection())
    .await?;
    let key = key.as_deref();
    // A browser or the phone is the person's own sign-in. A session bound to a paired desktop is hers only when
    // it was issued with her own key of that desktop (`Database::begin_seat`, `auth_desktop::ticket`), which
    // `lumen.seat` says: the device token alone, which every program on the computer may hold, never is.
    let seated = matches!(tx.session.device, Device::Browser | Device::Mobile(_))
        || (matches!(
            tx.session.device,
            Device::Paired(_) | Device::Desktop { .. }
        ) && key == Some("on"));
    let member = member.and_then(|member| member.parse::<Uuid>().ok());
    // Her key was shown, but the 30 days since her last confirmation of that desktop are over.
    let lapsed = key == Some("lapsed") && classify(start, true, None, tx.session.id).is_some();
    // The person typed it in her desktop application, which could have shown her key and did not: a route that
    // offers the key and was shown the device token only by a desktop that has no key yet (`lumen.seat` is `off`),
    // or an app session of the desktop issued without it. Not a program on that desktop (MCP, a repeat, a project
    // question over the bridge, the command line `task` of a desktop that has a key): nothing was left out there. The one reason a refusal can name and send her to the way out.
    // (Only a start by a person can be watched at all: `classify` says so for a seated session.)
    let keyless = !seated
        && !lapsed
        && (key == Some("off") || matches!(tx.session.device, Device::Desktop { .. }))
        && classify(start, true, None, tx.session.id).is_some();
    // Nobody watches and no member started it: no initiator (the defaults of the columns).
    let (watched, initiator) = classify(start, seated, member, tx.session.id)
        .map_or((false, None), |(w, who)| (w, Some(who)));
    // A question she types in a browser with Mitteilungen switched on is answered there
    // (`notification_delivery::asked_in_browser`): said now, of the session she asks in (`lumen.session`), not later of
    // whatever browser of hers has them by then. Only her own start is ever watched.
    let in_browser =
        tx.session.device == Device::Browser && watched && initiator == Some(tx.session.id);
    sqlx::query(
        "UPDATE tasks SET watched=$2,initiator_id=$3,device_key_missing=$4,asked=$5,device_confirmation_expired=$6,engine_trace=CASE WHEN $7 AND routine_id IS NULL AND EXISTS(SELECT 1 FROM web_push_subscriptions WHERE session_hash=current_setting('lumen.session',true)) THEN coalesce(engine_trace,'{}')||'{\"asked_browser\":true}' ELSE engine_trace END WHERE id=$1",
    )
    .bind(id)
    .bind(watched)
    .bind(initiator)
    .bind(keyless)
    .bind(matches!(start, Start::Person | Start::Unwatched))
    .bind(lapsed)
    .bind(in_browser)
    .execute(tx.connection())
    .await?;
    Ok(())
}

enum Admission {
    Conversation,
    Inbox(Uuid),
    /// The caller's owner already admitted the principal and its sources (routine owner, Code owner
    /// for its route and device, Inbox chat for its reader and source); no project conversation applies.
    Admitted,
    /// A Code turn of the caller's own project: admitted by the Code owner, outside the task budget.
    Turn,
}

#[allow(clippy::too_many_arguments)]
async fn submit_to(
    tx: &mut RequestTransaction,
    intent: &Intent,
    origin: &str,
    attachments: &Value,
    owner: Owner,
    retained: bool,
    admission: Admission,
    start: Start,
) -> Result<Uuid, ApiError> {
    let actor = tx.session.id;
    let budgeted = !matches!(admission, Admission::Turn);
    let project = match admission {
        Admission::Inbox(source) => {
            crate::inbox_messages::reference(tx, source, false).await?;
            None
        }
        Admission::Admitted | Admission::Turn => None,
        Admission::Conversation => project_inputs(tx, intent, origin).await?,
    };
    if intent.target != "server" {
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        let target:Option<Uuid>=sqlx::query_scalar("SELECT d.id FROM devices d WHERE d.id::text=$1 AND d.user_id=$2 AND NOT d.revoked AND 'desktop'=ANY(d.capabilities) FOR SHARE OF d")
            .bind(&intent.target).bind(actor).fetch_optional(tx.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        if target.is_none() || owner != Owner(actor, None) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Zielgerät oder Auftrag gehört nicht zu deinem persönlichen Konto.",
            ));
        }
    }
    lock_submission(tx, &owner).await?;
    if let Some(parent) = intent.parent_id {
        // Serialize writers before acquiring a parent read lock that will be upgraded below.
        task_read::result_area(tx, parent, origin, "tasks").await?;
    }
    if let Some(id) = replay(tx, intent, &owner).await? {
        task_read::result_area(tx, id, origin, "tasks").await?;
        return Ok(id);
    }
    if let Some(import) = intent.photo_import_id {
        let active:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE photo_import_id=$1 AND state IN ('queued','running'))").bind(import).fetch_one(tx.connection()).await?;
        if active {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Import läuft bereits.",
            ));
        }
    }
    if budgeted {
        crate::translate::limits(tx, &owner).await?;
    }
    let sources = intent
        .attachments
        .iter()
        .filter(|source| !retained || source.mode != "copy")
        .cloned()
        .collect::<Vec<_>>();
    if project.is_none() {
        crate::task_sources::validate(tx, &sources, &intent.context_ids, &owner, origin).await?;
    }
    if intent.kind == "transcription" {
        let row: sqlx::types::Json<Value> =
            sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 FOR SHARE")
                .bind(intent.media_file)
                .fetch_one(tx.connection())
                .await?;
        if row.0["data_owner"] != json!({"user_id":owner.0,"project_id":owner.1})
            || row.0["trashed"] == true
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Aufnahme wurde inzwischen geändert oder entzogen.",
            ));
        }
        if !row.0["mime"]
            .as_str()
            .is_some_and(|mime| crate::audio_media::AUDIO_MIMES.contains(&mime))
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Bitte eine Aufnahme wählen.",
            ));
        }
        if !crate::media_catalog::speech_ready() {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die lokale Spracherkennung ist noch nicht eingerichtet.",
            ));
        }
    }
    if intent.kind == "speech" && !crate::media_catalog::voice_ready() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokale Sprachausgabe ist noch nicht bereit.",
        ));
    }
    let services = services(tx, &intent.service_ids, &owner).await?;
    let id = Uuid::new_v4();
    let mut conversation = id;
    let mut persona = intent.persona_choice.clone().unwrap_or_default();
    if let Some(parent) = intent.parent_id {
        let previous=sqlx::query("SELECT actor_id,conversation_id,persona_choice,kind,state,lumen_awaited(tasks) AS awaited FROM tasks WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR UPDATE")
            .bind(parent).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
        // The conversation of a subtask is the work of the run that waits for it: what she writes there would stand
        // outside the family that read what its order rests on (`lumen_family`). Continue in the conversation of the run.
        if previous.try_get::<bool, _>("awaited")? {
            return Err(task_read::LUMENS_TEXT);
        }
        if intent.target != "server"
            || intent.kind != "assistant"
            || previous.try_get::<&str, _>("kind")? != "assistant"
            || !matches!(
                previous.try_get::<&str, _>("state")?,
                "completed" | "failed" | "cancelled" | "interrupted"
            )
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Gespräch kann noch nicht fortgesetzt werden.",
            ));
        }
        let continued: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE parent_id=$1)")
                .bind(parent)
                .fetch_one(tx.connection())
                .await?;
        if continued {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Das Gespräch wurde bereits fortgesetzt. Bitte den letzten Beitrag öffnen.",
            ));
        }
        conversation = previous.try_get("conversation_id")?;
        if intent.persona_choice.is_none() && previous.try_get::<Uuid, _>("actor_id")? == actor {
            persona = previous.try_get("persona_choice")?;
        }
    }
    let hash = intent.fingerprint(&owner)?;
    // Only buttons with a server-owned title use the dictionary. Personal task text stays verbatim.
    let label = if intent.kind == "transcription" {
        Some("Aufnahme zu Text machen")
    } else {
        intent
            .said
            .as_ref()
            .filter(|s| s.get("audio").is_some())
            .map(|said| {
                if said["audio"] == "meeting" {
                    "Aufnahme zusammenfassen"
                } else {
                    "Hörskript erstellen"
                }
            })
    };
    let title = match intent.label.or(label) {
        Some(label) => crate::english::say(crate::english::chosen(tx).await?, label),
        None => intent.prompt.chars().take(100).collect::<String>(),
    };
    sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,parent_id,conversation_id,attachments,service_refs,speech_language,persona_choice,tools_enabled,tool_device_id,photo_background,dismissed,model,media_file,photo_recipe,photo_import_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$16,$14,$7,$8,$9,$10,$15,$17,$18,$11,$12,$13,false,false,$19,$20,$21,$22)")
        .bind(id).bind(owner.sql()).bind(actor).bind(title).bind(&intent.prompt).bind(&intent.kind)
        .bind(&intent.idempotency_key).bind(hash).bind(intent.parent_id).bind(conversation).bind(persona).bind(intent.kind=="assistant" && intent.target=="server").bind(task_read::device(tx))
        .bind(sqlx::types::Json(&intent.context_ids)).bind(sqlx::types::Json(attachments))
        .bind(&intent.target).bind(sqlx::types::Json(services)).bind(&intent.speech_language).bind(&intent.model)
        .bind(intent.media_file).bind(intent.photo_recipe.as_ref().map(sqlx::types::Json))
        .bind(intent.photo_import_id)
        .execute(tx.connection()).await?;
    if let Some(said) = &intent.said {
        crate::outflow::stated(tx, id, said.clone()).await?;
    }
    if let Some(project) = &project {
        crate::project_chat::inherit(tx, id, project, &intent.attachments, origin, false).await?;
    }
    task_read::audio_sources(tx, id).await?;
    // A closed run takes nothing of the conversation along, a Code turn names its materials only.
    if intent.parent_id.is_some() && intent.quellen.is_none() && budgeted {
        crate::conversation_context::weigh(tx, id).await?;
    }
    if intent.target == "server" {
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(id)
            .execute(tx.connection())
            .await?;
    } else {
        sqlx::query("UPDATE tasks SET state='waiting_device' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    mark(tx, id, start).await?;
    crate::drive_edit::event(tx, &owner, "task.created", json!({"id":id})).await?;
    Ok(id)
}

/// A subtask: an ordinary task of the same person that the run `main` (in its `generation`) hands a bounded piece of
/// work to. It has a conversation of its own, so it knows of its run's only `prompt` and the sources of that
/// conversation, and the one limit rule of every run. It inherits what its run has and nothing more: the owner, those
/// sources, the device the run was started on and the chain of automatic runs (the loop guard of what an automation
/// may set up) are copied; what bounds the rights of a run and hangs on its row (the consent of a routine, the binding
/// to the Infrastructure app) is read from the root of the subtask, the run that handed it work (`lumen_root`).
/// It is Lumen's own start, so nobody asked for it and nobody watches it, whether the person watches its run or not:
/// a subtask reads and thinks, its run acts
/// (`tool_contract::parent_only`, `acts::offered`). The person's lists do not show it unless it needs her.
pub(crate) async fn part(
    tx: &mut RequestTransaction,
    main: (Uuid, i32),
    key: &str,
    title: &str,
    prompt: &str,
    origin: &str,
    wanted: Option<Vec<crate::task_sources::selection::Key>>,
) -> Result<Uuid, ApiError> {
    let (parent, generation) = main;
    let (row,bound):(sqlx::types::Json<Value>,bool)=sqlx::query_as(
        "SELECT to_jsonb(t),EXISTS(SELECT 1 FROM code_native_turns WHERE task_id=t.id) FROM tasks t WHERE t.id=$1")
        .bind(parent).fetch_one(tx.connection()).await?;
    // A delegated answer can enter the sealed history. Only material bound to
    // this turn is checked on every later import. Never inherit an open scope.
    let wanted = if bound {
        Some(crate::task_sources::selection::bound(&row.0, wanted)?)
    } else {
        wanted
    };
    let mut value = json!({"prompt":prompt,"kind":"assistant","idempotency_key":key});
    if let Some(model) = row.0["model"].as_str()
        && row.0["engine_trace"]["code_left"]["follows"] != true
    {
        value["model"] = json!(model);
    }
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    // The sources the person gave this conversation, as its turns work with them (a confirmed copy keeps its text).
    // Set after the bounds of one message: a conversation may have gathered more over its turns. An app's own
    // snapshot (the opened Inbox view) has no source behind it and stays with its conversation.
    let given = crate::conversation_context::load(tx, &row.0).await?;
    let mut attachments: Vec<Value> = given
        .attachments
        .into_iter()
        .filter(|source| {
            matches!(
                source["kind"].as_str(),
                Some("note" | "file" | "conversation")
            )
        })
        .collect();
    let mut ids = given.ids;
    intent.quellen =
        crate::task_sources::selection::resolve(&row.0, wanted, &mut attachments, &mut ids)?;
    intent.attachments = attachments
        .iter()
        .map(|source| serde_json::from_value(source.clone()))
        .collect::<Result<_, _>>()
        .map_err(|_| invalid())?;
    intent.context_ids = ids;
    let owner = Owner(tx.session.id, None);
    if intent.quellen.is_some() {
        let documents = crate::taskexec_context::sources(tx, &intent.context_ids, &owner).await?;
        let material = json!({"kind":"assistant","quellen":intent.quellen,"attachments":attachments,"context_ids":intent.context_ids});
        crate::task_sources::selection::verify(&material, &documents)?;
        crate::task_sources::selection::live(tx, &row.0).await?;
        crate::task_sources::selection::device(tx, parent, &material).await?;
    }
    if let Some(id) = replay(tx, &intent, &owner).await? {
        let same:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN tasks m ON m.id=t.delegated_by WHERE t.id=$1 AND m.id=$2 AND t.delegated_generation=m.generation AND t.tool_device_id IS NOT DISTINCT FROM m.tool_device_id AND t.quellen IS NOT DISTINCT FROM $3 AND t.attachments=$4 AND t.context_ids=$5)")
        .bind(id).bind(parent).bind(intent.quellen.as_ref().map(sqlx::types::Json)).bind(sqlx::types::Json(&attachments)).bind(sqlx::types::Json(&intent.context_ids)).fetch_one(tx.connection()).await?;
        if !same {
            return Err(CONFLICT);
        }
        task_read::result_area(tx, id, origin, "tasks").await?;
        return Ok(id);
    }
    let id = submit_to(
        tx,
        &intent,
        origin,
        &json!(attachments),
        owner,
        true,
        Admission::Admitted,
        Start::Clock,
    )
    .await?;
    sqlx::query("UPDATE tasks t SET quellen=$5,title=$2,delegated_by=$3,delegated_generation=$4,tool_device_id=m.tool_device_id,engine_trace=CASE WHEN m.engine_trace ? 'automation_origin' THEN coalesce(t.engine_trace,'{}'::jsonb)||jsonb_build_object('automation_origin',m.engine_trace->'automation_origin') ELSE t.engine_trace END FROM tasks m WHERE t.id=$1 AND m.id=$3 AND m.generation=$4 AND m.state='running' AND m.delegated_by IS NULL AND t.delegated_by IS NULL")
        .bind(id)
        .bind(title.chars().take(100).collect::<String>())
        .bind(parent)
        .bind(generation)
        .bind(intent.quellen.as_ref().map(sqlx::types::Json))
        .execute(tx.connection())
        .await?
        .rows_affected()
        .eq(&1)
        .then_some(())
        // A subtask hands on no work: its root would be a subtask, with fewer bounds than the run it came from.
        .ok_or_else(invalid)?;
    Ok(id)
}

/// A repeat is the same kind of start as its original: a run Lumen began on its own is repeated as its
/// own (`start`, from the original's `asked`), whoever presses „Wiederholen“.
pub(crate) async fn repeat(
    tx: &mut RequestTransaction,
    saved: &Value,
    snapshots: &Value,
    key: &str,
    origin: &str,
    start: Start,
) -> Result<Uuid, ApiError> {
    let mut value = serde_json::Map::new();
    for key in [
        "prompt",
        "kind",
        "persona_choice",
        "context_ids",
        "target",
        "model",
        "media_file",
        "photo_import_id",
        "photo_recipe",
        "speech_language",
    ] {
        if let Some(item) = saved.get(key).filter(|v| !v.is_null()) {
            value.insert(key.into(), item.clone());
        }
    }
    // The Inbox copy is the server's own (`inbox_chat`), no source of hers to check anew: it goes along as stored.
    let sources: Vec<&Value> = snapshots
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter(|source| source["kind"] != "inbox")
        .collect();
    value.insert("attachments".into(), json!(sources));
    value.insert(
        "service_ids".into(),
        json!(
            saved["service_refs"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .map(|r| r["id"].clone())
                .collect::<Vec<_>>()
        ),
    );
    value.insert("idempotency_key".into(), json!(key));
    let mut intent: Intent = serde_json::from_value(value.into()).map_err(|_| invalid())?;
    // An order of the Audio Studio stays one (`outflow::repeated` keeps the rest of what its maker said of the text).
    intent.said = saved["engine_trace"]
        .get("audio")
        .map(|audio| json!({"audio": audio}));
    intent.validate()?;
    let owner = Owner(
        saved["data_owner"]["user_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        saved["data_owner"]["project_id"]
            .as_str()
            .map(str::parse)
            .transpose()
            .map_err(|_| invalid())?,
    );
    if (intent.photo() || intent.kind == "photo_import" || intent.kind == "transcription")
        && self::owner(tx, &intent, origin).await? != owner
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Medienquelle wurde inzwischen neu zugeordnet.",
        ));
    }
    if services(tx, &intent.service_ids, &owner).await? != saved["service_refs"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dienstfreigabe geändert. Bitte die Quellen erneut prüfen.",
        ));
    }
    // A repeat can copy the prompt without the history. It starts with a verified origin
    // only if the original Infrastructure family has no gap, even across worker versions.
    if saved["engine_trace"]["infrastructure_context"].is_number() {
        let original: Uuid = serde_json::from_value(saved["id"].clone()).map_err(|_| invalid())?;
        if !sqlx::query_scalar::<_, bool>(
            "SELECT lumen_infrastructure_unknown(ARRAY(SELECT lumen_family($1)))",
        )
        .bind(original)
        .fetch_one(tx.connection())
        .await?
        {
            intent.said = Some(json!({"infrastructure_origin":true}));
        }
    }
    submit_to(
        tx,
        &intent,
        origin,
        snapshots,
        owner,
        true,
        Admission::Conversation,
        start,
    )
    .await
}

pub(crate) async fn inbox_discussion(
    tx: &mut RequestTransaction,
    source: Uuid,
    operation: Uuid,
    prompt: String,
    title: &str,
    origin: &str,
) -> Result<Uuid, ApiError> {
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|v| !v.iter().any(|v| v == "tasks"))
    {
        return Err(crate::access::Error::Scope.into());
    }
    let mut intent:Intent=serde_json::from_value(json!({"prompt":prompt,"kind":"assistant","idempotency_key":format!("inbox-handoff:{operation}")})).map_err(|_|invalid())?;
    intent.validate()?;
    let owner = Owner(tx.session.id, None);
    let id = submit_to(
        tx,
        &intent,
        origin,
        &json!([]),
        owner,
        false,
        Admission::Inbox(source),
        Start::Person,
    )
    .await?;
    sqlx::query("UPDATE tasks SET tools_enabled=false,title=$2 WHERE id=$1")
        .bind(id)
        .bind(title.chars().take(100).collect::<String>())
        .execute(tx.connection())
        .await?;
    Ok(id)
}

/// inbox-calendar: an ordinary tool-enabled personal conversation turn with one Inbox snapshot.
pub(crate) async fn inbox_chat(
    tx: &mut RequestTransaction,
    prompt: String,
    parent: Option<Uuid>,
    key: String,
    snapshot: &Value,
    origin: &str,
) -> Result<Uuid, ApiError> {
    personal_turn(
        tx,
        prompt,
        parent,
        key,
        (&[], &json!([snapshot])),
        origin,
        Start::Person,
    )
    .await
}

/// The request of an Infrastructure run: an ordinary tool-enabled personal task that begins its
/// conversation. Its owner (`infrastructure`) admitted the caller, marks the task and says who began it (`start`): her
/// click on a button is her own request, watched where she sits like a typed question; a member's click and what the
/// app begins by itself are not hers.
pub(crate) async fn infrastructure(
    tx: &mut RequestTransaction,
    prompt: String,
    key: String,
    origin: &str,
    mut said: Value,
    start: Start,
) -> Result<Uuid, ApiError> {
    // submit_to writes this only for a fresh insert, never on an idempotent replay.
    said["infrastructure_origin"] = json!(true);
    turn(
        tx,
        (prompt, Some(said)),
        None,
        key,
        (&[], &json!([])),
        origin,
        start,
    )
    .await
}

pub(crate) async fn personal_turn(
    tx: &mut RequestTransaction,
    prompt: String,
    parent: Option<Uuid>,
    key: String,
    attached: (&[crate::task_sources::Source], &Value),
    origin: &str,
    start: Start,
) -> Result<Uuid, ApiError> {
    turn(tx, (prompt, None), parent, key, attached, origin, start).await
}

async fn turn(
    tx: &mut RequestTransaction,
    (prompt, said): (String, Option<Value>),
    parent: Option<Uuid>,
    key: String,
    // What she attached: the references, checked again where the task is written, and what was read of them.
    (references, attachments): (&[crate::task_sources::Source], &Value),
    origin: &str,
    start: Start,
) -> Result<Uuid, ApiError> {
    let mut intent: Intent =
        serde_json::from_value(json!({"prompt":prompt,"parent_id":parent,"idempotency_key":key}))
            .map_err(|_| invalid())?;
    intent.said = said;
    intent.attachments = references.to_vec();
    intent.validate()?;
    let owner = Owner(tx.session.id, None);
    submit_to(
        tx,
        &intent,
        origin,
        attachments,
        owner,
        false,
        Admission::Admitted,
        start,
    )
    .await
}

pub(crate) async fn routine(
    tx: &mut RequestTransaction,
    row: &Value,
    key: &str,
    origin: &str,
) -> Result<Uuid, ApiError> {
    if row["kind"] != "assistant" {
        return Err(invalid());
    }
    // Every handed service is checked here as for any task, except one whose saved data cannot be used: it stays
    // handed, as in a scheduled run, and the run reads that of it.
    let mut services = Vec::new();
    for item in row["service_refs"].as_array().ok_or_else(invalid)? {
        let id = item["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        match crate::service_access::owned(tx, id).await {
            Err(error) if crate::service_config::broken(&error) => {}
            found => {
                found?;
                services.push(id);
            }
        }
    }
    let prompt = if row["prompt"].as_str().is_some_and(|v| !v.is_empty()) {
        &row["prompt"]
    } else {
        &row["name"]
    };
    let mut intent:Intent=serde_json::from_value(json!({"prompt":prompt,"kind":row["kind"],"context_ids":row["source_ids"],"service_ids":services,"idempotency_key":key})).map_err(|_|invalid())?;
    intent.validate()?;
    let owner = Owner(tx.session.id, None);
    let id = submit_to(
        tx,
        &intent,
        origin,
        &json!([]),
        owner,
        false,
        Admission::Admitted,
        Start::Clock,
    )
    .await?;
    sqlx::query("UPDATE tasks SET routine_id=$2,routine_revision=$3,manual_run=true,tools_enabled=false,service_refs=$4 WHERE id=$1")
        .bind(id).bind(row["id"].as_str().and_then(|v|v.parse::<Uuid>().ok()).ok_or_else(invalid)?)
        .bind(row["revision"].as_i64().and_then(|v|i32::try_from(v).ok()).ok_or_else(invalid)?)
        .bind(sqlx::types::Json(&row["service_refs"]))
        .execute(tx.connection()).await?;
    crate::chat::job(tx, id).await?;
    Ok(id)
}

/// A Code library producer admits an ordinary server task under the current principal.
pub(crate) async fn code(
    tx: &mut RequestTransaction,
    value: Value,
    attachments: &Value,
    origin: &str,
    label: Option<&'static str>,
) -> Result<Uuid, ApiError> {
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.label = label;
    intent.validate()?;
    if intent.parent_id.is_some() {
        return Err(invalid());
    }
    let owner = owner(tx, &intent, origin).await?;
    submit_to(
        tx,
        &intent,
        origin,
        attachments,
        owner,
        false,
        Admission::Admitted,
        Start::Person,
    )
    .await
}

/// One turn of a Code project's conversation, in the caller's personal account. `attachments` are the snapshots its
/// owner prepared.
pub(crate) async fn code_turn(
    tx: &mut RequestTransaction,
    value: Value,
    attachments: &Value,
    origin: &str,
) -> Result<Uuid, ApiError> {
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    for reference in &mut intent.attachments {
        reference.normalize()?;
    }
    let owner = Owner(tx.session.id, None);
    submit_to(
        tx,
        &intent,
        origin,
        attachments,
        owner,
        false,
        Admission::Turn,
        Start::Person,
    )
    .await
}

/// Source snapshots for a Code turn or a question from a chat are read before the writer order is entered again.
pub(crate) async fn read_attachments(
    db: &Database,
    mut tx: RequestTransaction,
    headers: &axum::http::HeaderMap,
    value: Value,
) -> Result<Result<Value, Response>, ApiError> {
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    if intent.attachments.is_empty() {
        tx.commit().await?;
        return Ok(Ok(json!([])));
    }
    let destination = owner(&mut tx, &intent, db.origin()).await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(destination.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben."))?;
    crate::translate::limits(&mut tx, &destination).await?;
    match tokio::time::timeout(
        std::time::Duration::from_secs(14),
        crate::task_sources::prepare(
            db,
            tx,
            crate::task_sources::Reopen::Session(headers),
            &intent.attachments,
            &destination,
        ),
    )
    .await
    {
        Ok(Ok((prepared, attachments))) => {
            prepared.commit().await?;
            Ok(Ok(attachments))
        }
        Ok(Err(error)) => crate::project_source::decoder(error).map(Err),
        Err(_) => Err(ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger auswählen oder als Verknüpfung hinzufügen.",
        )),
    }
}

pub(crate) async fn lock_submission(
    tx: &mut RequestTransaction,
    owner: &Owner,
) -> Result<(), ApiError> {
    for key in [
        format!("task-user:{}", tx.session.id),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben."))?;
    Ok(())
}

pub(crate) async fn notification_reply(
    tx: &mut RequestTransaction,
    parent: Option<Uuid>,
    prompt: String,
    key: String,
    origin: &str,
) -> Result<Uuid, ApiError> {
    let mut value = json!({"prompt":prompt,"idempotency_key":key});
    if let Some(parent) = parent {
        value["parent_id"] = json!(parent);
    }
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    submit(tx, &intent, origin, &json!([])).await
}

// drive-photos: like `jobs._request`, a Mobile job outside the reviewed kinds first resolves its
// target (`resolve_task`: parent, import manifest or personal) and write access, then is refused.
async fn refuse_mobile(tx: &mut RequestTransaction, intent: &Intent, origin: &str) -> ApiError {
    let resolved = async {
        let owner = if let Some(parent) = intent.parent_id {
            let row = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM tasks WHERE id=$1")
                .bind(parent).fetch_optional(tx.connection()).await?
                .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
            task_read::result_area(tx, parent, origin, "tasks").await?;
            Owner::row(&row)?
        } else if let Some(import) = intent.photo_import_id {
            crate::photo_submit::manifest(tx, import).await?
        } else {
            Owner(tx.session.id, None)
        };
        let writable: bool = sqlx::query_scalar(
            "SELECT coalesce(lumen_data_role($1::text::lumen_data_owner)<>'reader',false)",
        )
        .bind(owner.sql())
        .fetch_one(tx.connection())
        .await?;
        if !writable {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
        Ok::<_, ApiError>(())
    };
    resolved.await.err().unwrap_or(ApiError(
        StatusCode::FORBIDDEN,
        "Dieser Auftrag ist für mobile Geräte nicht freigegeben.",
    ))
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let paired = request.uri().path().starts_with("/bridge/");
    let seat = paired;
    let (headers, value, slot) = if seat {
        // The device token or the person's key of the desktop application's conversation.
        crate::notes::seat_input(&db, request, PROMPT_BODY, "tasks").await?
    } else {
        crate::notes::input(
            &db,
            request,
            PROMPT_BODY,
            (!paired).then_some(Scope::Profile),
            "tasks",
        )
        .await?
    };
    drop(slot);
    let source = if seat {
        Submitter::Desktop
    } else {
        Submitter::Session
    };
    admit_value(&db, &headers, value, source).await
}

/// An MCP caller is already authenticated and never supplies a personal seat.
pub(crate) async fn create_by_program(
    db: &Database,
    caller: crate::access::McpIdentity,
    value: Value,
) -> Result<Response, ApiError> {
    admit_value(
        db,
        &axum::http::HeaderMap::new(),
        value,
        Submitter::Mcp(caller),
    )
    .await
}

#[derive(Clone, Copy)]
enum Submitter {
    Session,
    Desktop,
    Media,
    Mcp(crate::access::McpIdentity),
}

async fn admit_value(
    db: &Database,
    headers: &axum::http::HeaderMap,
    value: Value,
    source: Submitter,
) -> Result<Response, ApiError> {
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    if matches!(source, Submitter::Desktop | Submitter::Mcp(_))
        && (intent.target != "server" || intent.attachments.iter().any(|r| r.mode == "copy"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Geräte senden ausschließlich Serveraufträge mit Quellenverweisen.",
        ));
    }
    admit(db, headers, intent, source).await
}

// audio: R21 Audio Studio media intents use the same admission; only `audio` app sessions are added.
pub(crate) async fn media(
    db: &Database,
    headers: &axum::http::HeaderMap,
    mut value: Value,
) -> Result<Response, ApiError> {
    let said = value.as_object_mut().and_then(|value| value.remove("said"));
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.said = said;
    intent.validate()?;
    if !intent.studio() {
        return Err(invalid());
    }
    admit(db, headers, intent, Submitter::Media).await
}

/// The Audio Studio app session's device. Its media producers read selected sources as the
/// account once the device's concrete source areas are held (`audio_sources`), like the
/// former `audio_app_access.request` actor.
pub(crate) fn audio_app(tx: &RequestTransaction) -> Option<Uuid> {
    match &tx.session.device {
        Device::Desktop { id, app } if app == "audio" => Some(*id),
        _ => None,
    }
}

/// `begin` for source snapshots; an Audio Studio session keeps its own app admission.
pub(crate) async fn source_admission(
    db: &Database,
    headers: &axum::http::HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, &Method::POST, Scope::Profile).await?;
    match tx.session.device {
        Device::Desktop { id, ref app } if app == "audio" => {
            crate::task_access::app_reader(&mut tx, id, "audio", db.origin()).await?;
            Ok(tx)
        }
        Device::Desktop { .. } => Err(crate::access::Error::Scope.into()),
        _ => {
            tx.commit().await?;
            begin(db, headers).await
        }
    }
}

pub(crate) async fn audio_admission(
    db: &Database,
    headers: &axum::http::HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = source_admission(db, headers).await?;
    match tx.session.device {
        Device::Mobile(id) => {
            if !tx.session.capabilities.iter().any(|v| v == "media") {
                return Err(crate::access::Error::Scope.into());
            }
            sqlx::query("SELECT lumen_lock_mobile($1,'media')")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, "Die Gerätefreigabe wurde entzogen."))?;
            Ok(tx)
        }
        _ => Ok(tx),
    }
}

/// The Audio Studio device's live grant revision; `None` for every other caller.
async fn audio_device(tx: &mut RequestTransaction) -> Result<Option<(Uuid, i32)>, ApiError> {
    let Some(id) = audio_app(tx) else {
        return Ok(None);
    };
    let revision: i32 = sqlx::query_scalar("SELECT lumen_audio_device($1,NULL)")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Gerätefreigabe wurde geändert oder entzogen.",
            )
        })?;
    Ok(Some((id, revision)))
}

/// Concrete source capabilities of the original Audio device, held before snapshots and binding.
async fn audio_sources(
    tx: &mut RequestTransaction,
    device: Uuid,
    intent: &Intent,
) -> Result<(), ApiError> {
    let kinds: Vec<String> =
        sqlx::query_scalar("SELECT DISTINCT kind FROM documents WHERE id=ANY($1)")
            .bind(&intent.context_ids)
            .fetch_all(tx.connection())
            .await?;
    let mut areas = std::collections::BTreeSet::new();
    for kind in &kinds {
        areas.insert(match kind.as_str() {
            "note" => "memory",
            "memory" => "memory_sync",
            "project" => "projects",
            _ => return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED)),
        });
    }
    let mut files = Vec::new();
    for source in &intent.attachments {
        areas.insert(match source.kind.as_str() {
            "note" => "memory",
            "file" => "artifacts",
            "conversation" => "tasks",
            _ => return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED)),
        });
        if source.kind == "file" {
            files.push(source.id);
        }
    }
    let file_areas: Vec<String> = sqlx::query_scalar(AUDIO_FILE_AREA)
        .bind(&files)
        .fetch_all(tx.connection())
        .await?;
    let file_areas = file_areas
        .into_iter()
        .collect::<std::collections::BTreeSet<_>>();
    for area in areas
        .iter()
        .copied()
        .chain(file_areas.iter().map(String::as_str))
    {
        audio_area(tx, device, area).await?;
    }
    if let Some(media) = intent.media_file {
        let area: String = sqlx::query_scalar(AUDIO_MEDIA_AREA)
            .bind(media)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Die Aufnahme ist nicht mehr verfügbar.",
            ))?;
        sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
            .bind(device)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(
                    e,
                    "Eine gewählte Audio-Quelle ist für dieses Gerät nicht freigegeben.",
                )
            })?;
    }
    Ok(())
}

pub(crate) async fn audio_area(
    tx: &mut RequestTransaction,
    device: Uuid,
    area: &str,
) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_code_area($1,$2)")
        .bind(device)
        .bind(area)
        .execute(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Eine gewählte Quelle ist für dieses Code-Gerät nicht freigegeben.",
            )
        })?;
    Ok(())
}

/// A selected file source of the Audio Studio device: `artifacts` plus the file's own area.
pub(crate) async fn audio_file(
    tx: &mut RequestTransaction,
    device: Uuid,
    file: Uuid,
) -> Result<(), ApiError> {
    audio_area(tx, device, "artifacts").await?;
    let areas: Vec<String> = sqlx::query_scalar(AUDIO_FILE_AREA)
        .bind(vec![file])
        .fetch_all(tx.connection())
        .await?;
    for area in areas {
        audio_area(tx, device, &area).await?;
    }
    Ok(())
}

/// The same file area classification as the Mobile/Desktop grant model (`mobile_devices.file_area`).
pub(crate) const AUDIO_FILE_AREA: &str = "SELECT CASE WHEN lumen_photo_contains(data_owner,folder_id) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END FROM files WHERE id=ANY($1)";
pub(crate) const AUDIO_MEDIA_AREA: &str = "SELECT CASE WHEN lumen_photo_contains(data_owner,folder_id) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END FROM files WHERE id=$1 AND NOT trashed";

/// Bind a new transcription or speech task to its original device grant and recheck it as its producer.
/// A script is an ordinary task and is bound like one.
async fn audio_bind(
    tx: &mut RequestTransaction,
    id: Uuid,
    audio: Option<(Uuid, i32)>,
    intent: &Intent,
) -> Result<(), ApiError> {
    let Some((device, revision)) = audio.filter(|_| intent.audio()) else {
        return Ok(());
    };
    let bound: Option<i32> = sqlx::query_scalar("SELECT lumen_audio_task($1)")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Auftragsfreigabe ist nicht mehr gültig.",
            )
        })?;
    if bound.is_none() {
        sqlx::query("SELECT lumen_bind_audio_task($1,$2,$3)")
            .bind(id)
            .bind(device)
            .bind(revision)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(
                    e,
                    "Dieser Audio-Auftrag gehört nicht zu dieser Gerätefreigabe.",
                )
            })?;
    }
    let producer: Option<Uuid> = sqlx::query_scalar("SELECT tool_device_id FROM tasks WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if producer != Some(device) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Audio-Auftrag stammt von einem anderen Gerät.",
        ));
    }
    sqlx::query("SELECT lumen_audio_task($1,true)")
        .bind(id)
        .execute(tx.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Auftragsfreigabe ist nicht mehr gültig.",
            )
        })?;
    audio_sources(tx, device, intent).await?;
    task_read::audio_sources(tx, id).await
}

/// r24: media producers of the assistant's tools. The tool call already proved its task or
/// paired device; `device` is a task's desktop tool device, the new task's original Audio
/// device. A bearer caller submits under its device capabilities alone, as before.
pub(crate) async fn media_tool(
    db: &Database,
    mut tx: RequestTransaction,
    proof: &[u8],
    value: Value,
    device: Option<Uuid>,
    receipt: Option<Uuid>,
) -> Result<Value, ApiError> {
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    if !intent.audio() {
        return Err(invalid());
    }
    let origin = db.origin();
    let revision = async |tx: &mut RequestTransaction, device: Uuid, held: Option<i32>| {
        sqlx::query_scalar::<_, i32>("SELECT lumen_audio_device($1,$2)")
            .bind(device)
            .bind(held)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(
                    e,
                    "Die ursprüngliche Audio-Gerätefreigabe wurde geändert oder entzogen.",
                )
            })
    };
    let mut audio = None;
    if let Some(device) = device {
        audio = Some((device, revision(&mut tx, device, None).await?));
        audio_sources(&mut tx, device, &intent).await?;
    }
    let attachments = if intent.attachments.is_empty() {
        json!([])
    } else {
        let destination = owner(&mut tx, &intent, origin).await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(destination.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.")
            })?;
        crate::translate::limits(&mut tx, &destination).await?;
        let prepared = tokio::time::timeout(
            std::time::Duration::from_secs(14),
            crate::task_sources::prepare(
                db,
                tx,
                crate::task_sources::Reopen::Tool(proof),
                &intent.attachments,
                &destination,
            ),
        )
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger auswählen oder als Verknüpfung hinzufügen.",
            )
        })?;
        let (prepared, attachments) = match prepared {
            Ok(value) => value,
            Err(crate::document_source::Error::Access(error)) => return Err(error),
            Err(crate::document_source::Error::Decoder(code)) => {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    crate::document_read::detail(code),
                ));
            }
        };
        // Snapshotting is read-only; release its locks before entering the common writer order.
        prepared.commit().await?;
        tx = crate::mail_folders::Principal::Tool(proof)
            .begin(db)
            .await?;
        if let Some((device, _)) = audio {
            audio_sources(&mut tx, device, &intent).await?;
        }
        attachments
    };
    let owner = match (&tx.session.device, intent.media_file) {
        // A task's Audio device holds its recording's area (`audio_sources`); a bearer caller
        // proved its artifacts grant before the call.
        (Device::Paired(_), Some(recording)) => recording_owner(&mut tx, recording, origin).await?,
        _ => owner(&mut tx, &intent, origin).await?,
    };
    let id = submit_to(
        &mut tx,
        &intent,
        origin,
        &attachments,
        owner,
        false,
        Admission::Admitted,
        Start::Clock,
    )
    .await?;
    audio_bind(&mut tx, id, audio, &intent).await?;
    if let Some((device, held)) = audio {
        revision(&mut tx, device, Some(held)).await?;
    }
    let row: sqlx::types::Json<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    // As `ToolCall::finish`: the job stands, and a receipt that is closed already takes it back.
    if let Some(receipt) = receipt
        && !crate::access::mark(&mut tx, receipt, serde_json::json!({"stands":true})).await?
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
        ));
    }
    tx.commit().await?;
    Ok(row.0)
}
// audio: end.

async fn admit(
    db: &Database,
    headers: &axum::http::HeaderMap,
    intent: Intent,
    source: Submitter,
) -> Result<Response, ApiError> {
    let paired = matches!(source, Submitter::Desktop | Submitter::Mcp(_));
    let mut tx = request_admission(db, headers, source).await?;
    if matches!(tx.session.device, Device::Mobile(_))
        && ((intent.kind != "assistant"
            && intent.kind != "text_transform"
            && !intent.photo()
            && !intent.audio())
            || intent.target != "server"
            || !intent.service_ids.is_empty())
    {
        return Err(refuse_mobile(&mut tx, &intent, db.origin()).await); // drive-photos
    }
    if let Device::Mobile(device) = tx.session.device
        && intent.kind == "text_transform"
    {
        // The generic route never replaces the Translate module grant of a phone.
        if !tx
            .session
            .capabilities
            .iter()
            .any(|area| area == "translate")
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        sqlx::query("SELECT lumen_lock_mobile($1,'translate')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    }
    project_inputs(&mut tx, &intent, db.origin()).await?;
    if let Some(model) = &intent.model {
        tx.commit().await?;
        let available = match source {
            Submitter::Mcp(caller) => {
                crate::provider_models::available_to_program(db, caller, model).await?
            }
            _ => {
                crate::provider_models::available(
                    db,
                    headers,
                    model,
                    matches!(source, Submitter::Media),
                    matches!(source, Submitter::Desktop),
                )
                .await?
            }
        };
        if !available {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Dieses Servermodell ist nicht verfügbar.",
            ));
        }
        tx = request_admission(db, headers, source).await?;
    }
    let project = project_inputs(&mut tx, &intent, db.origin()).await?;
    let attachments = if project.is_some() {
        crate::project_chat::prepared(&mut tx, &intent.attachments).await?
    } else if intent.attachments.is_empty() {
        json!([])
    } else {
        if let Some((device, _)) = audio_device(&mut tx).await? {
            audio_sources(&mut tx, device, &intent).await?;
        }
        let destination = owner(&mut tx, &intent, db.origin()).await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(destination.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.")
            })?;
        if let Some(id) = replay(&mut tx, &intent, &destination).await? {
            let audio = audio_device(&mut tx).await?;
            audio_bind(&mut tx, id, audio, &intent).await?;
            let value = if paired {
                task_api::receipt_result(&mut tx, id, db.origin()).await?
            } else {
                task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?
            };
            tx.commit().await?;
            return Ok(Json(value).into_response());
        }
        crate::translate::limits(&mut tx, &destination).await?;
        let (prepared_tx, attachments) = match tokio::time::timeout(
            std::time::Duration::from_secs(14),
            crate::task_sources::prepare(
                db,
                tx,
                match source {
                    Submitter::Mcp(caller) => crate::task_sources::Reopen::Mcp(caller),
                    _ => crate::task_sources::Reopen::Session(headers),
                },
                &intent.attachments,
                &destination,
            ),
        )
        .await
        {
            Ok(Ok(value)) => value,
            Ok(Err(error)) => return crate::project_source::decoder(error),
            Err(_) => {
                return Err(ApiError(
                    StatusCode::GATEWAY_TIMEOUT,
                    "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger auswählen oder als Verknüpfung hinzufügen.",
                ));
            }
        };
        // Snapshotting is read-only; release its locks before entering the common writer order.
        prepared_tx.commit().await?;
        tx = request_admission(db, headers, source).await?;
        attachments
    };
    let audio = audio_device(&mut tx).await?;
    if let Some((device, _)) = audio {
        audio_sources(&mut tx, device, &intent).await?;
    }
    let id = submit(&mut tx, &intent, db.origin(), &attachments).await?;
    audio_bind(&mut tx, id, audio, &intent).await?;
    let result = if paired {
        task_api::receipt_result(&mut tx, id, db.origin()).await?
    } else {
        task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?
    };
    tx.commit().await?;
    Ok(Json(result).into_response())
}

async fn services(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    destination: &Owner,
) -> Result<Value, ApiError> {
    let mut seen = std::collections::HashSet::new();
    let mut result = Vec::new();
    for id in ids.iter().filter(|id| seen.insert(**id)) {
        let row:Option<(sqlx::types::Json<Value>,String)>=sqlx::query_as("SELECT jsonb_build_object('id',id,'user_id',user_id,'data_owner',lumen_data_key(data_owner),'revision',revision,'origin',origin,'config_cipher',config_cipher),data_owner::text FROM service_access WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE")
            .bind(id).fetch_optional(tx.connection()).await?;
        let (row, owner) = row.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Dienstzugang nicht gefunden.",
        ))?;
        let cfg = crate::service_config::config(&row.0)?;
        if crate::service_config::mcp(&cfg) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Verbindung verwendet Remote-MCP-Werkzeuge.",
            ));
        }
        task_read::audience(tx, &owner, &destination.sql()).await?;
        if cfg["always_on"] != true {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Serveraufträge benötigen ausdrücklich dauerhaft freigegebene Dienste.",
            ));
        }
        result.push(json!({"id":id,"revision":row.0["revision"]}));
    }
    Ok(json!(result))
}

pub(crate) async fn begin(
    db: &Database,
    headers: &axum::http::HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db
        .begin(headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    if matches!(tx.session.device, Device::Desktop { .. }) {
        return Err(crate::access::Error::Scope.into());
    }
    task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    Ok(tx)
}

async fn project_inputs(
    tx: &mut RequestTransaction,
    intent: &Intent,
    origin: &str,
) -> Result<Option<Value>, ApiError> {
    let scope = if let Some(parent) = intent.parent_id {
        crate::project_chat::inputs(tx, parent, origin, &intent.attachments).await?
    } else {
        None
    };
    if matches!(&tx.session.device, Device::Desktop { app, .. } if app != "audio" || !intent.studio())
        && scope.is_none()
    {
        return Err(crate::access::Error::Scope.into());
    }
    if scope.is_some()
        && (intent.kind != "assistant"
            || intent.target != "server"
            || !intent.context_ids.is_empty()
            || !intent.service_ids.is_empty()
            || intent.media_file.is_some()
            || intent.photo_import_id.is_some())
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Projektgespräche erlauben nur projektgebundene Quellenverweise.",
        ));
    }
    Ok(scope)
}

pub(crate) async fn admission(
    db: &Database,
    headers: &axum::http::HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, &Method::POST, Scope::Profile).await?;
    if let Device::Desktop { id, ref app } = tx.session.device {
        if app != "projects" {
            return Err(crate::access::Error::Scope.into());
        }
        crate::task_access::app_reader(&mut tx, id, "projects", db.origin()).await?;
        Ok(tx)
    } else {
        tx.commit().await?;
        begin(db, headers).await
    }
}

async fn request_admission(
    db: &Database,
    headers: &axum::http::HeaderMap,
    source: Submitter,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = match source {
        Submitter::Media => return audio_admission(db, headers).await,
        Submitter::Session => return admission(db, headers).await,
        Submitter::Desktop => db.begin_seat(headers, "tasks").await?,
        Submitter::Mcp(caller) => caller.begin(db, Some("tasks")).await?,
    };
    task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    Ok(tx)
}

/// One personal queued task for a project question, a saved tool or a flow step; its key replays it.
#[allow(clippy::too_many_arguments)]
pub(crate) async fn queue(
    tx: &mut RequestTransaction,
    prompt: &str,
    title: Option<&str>,
    sources: &[crate::project_item_edit::Material],
    attachments: &Value,
    key: &str,
    origin: &str,
    code: Option<&crate::project_code::CodeTask>,
    start: Start,
) -> Result<Uuid, ApiError> {
    let owner = Owner(tx.session.id, None);
    for key in [
        format!("task-user:{}", owner.0),
        format!("task-space:{}", owner.key()),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let mut request = json!({"prompt":prompt,"kind":"assistant","target":"server","context_ids":[],"idempotency_key":key,"data_owner":[owner.0,null]});
    if !sources.is_empty() {
        request["attachments"] = json!(
            sources
                .iter()
                .map(crate::project_item_edit::Material::normalized)
                .collect::<Result<Vec<_>, _>>()?
        );
    }
    let hash = python_digest(&python_json(&request));
    let existing: Option<sqlx::types::Json<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE actor_id=$1 AND idempotency_key=$2",
    )
    .bind(owner.0)
    .bind(key)
    .fetch_optional(tx.connection())
    .await?;
    let task = if let Some(value) = existing {
        if value.0["request_hash"] != hash {
            return Err(CONFLICT);
        }
        let task = value.0["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        if let Some(code) = code {
            code.check(tx, task).await?;
        } else if let Device::Desktop { .. } = tx.session.device {
            let bound: bool = sqlx::query_scalar("SELECT lumen_lock_project_chat_task($1,$2)")
                .bind(task)
                .bind(origin)
                .fetch_one(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
            if !bound {
                return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED));
            }
        } else {
            task_read::result(tx, task, origin).await?;
        }
        task
    } else {
        crate::translate::limits(tx, &owner).await?;
        let task = Uuid::new_v4();
        let device = task_read::device(tx);
        sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,conversation_id,attachments,service_refs,speech_language,persona_choice,tools_enabled,tool_device_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,'assistant','server','[]',$6,$7,$1,$8,'[]','auto','',true,$9)").bind(task).bind(owner.sql()).bind(owner.0).bind(title.unwrap_or(prompt).chars().take(100).collect::<String>()).bind(prompt).bind(key).bind(&hash).bind(sqlx::types::Json(attachments)).bind(device).execute(tx.connection()).await?;
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(tx, &owner, "task.created", json!({"id":task})).await?;
        mark(tx, task, start).await?;
        task
    };
    if let Some(code) = code {
        code.bind(tx, task).await?;
    }
    Ok(task)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_member_is_always_written_down_and_only_a_person_at_her_session_watches() {
        let (owner, member) = (Uuid::from_u128(1), Uuid::from_u128(2));
        // Nobody started it and no member is set: nothing to write (unwatched, no initiator).
        assert_eq!(classify(Start::Clock, true, None, owner), None);
        // A person at her own session watches, and she is the initiator.
        assert_eq!(
            classify(Start::Person, true, None, owner),
            Some((true, owner))
        );
        // A paired device's token is no person at the screen.
        assert_eq!(classify(Start::Person, false, None, owner), None);
        // A member starts a run while the transaction works as the owner: always her, watched only if she is seated.
        assert_eq!(
            classify(Start::Person, true, Some(member), owner),
            Some((true, member))
        );
        assert_eq!(
            classify(Start::Person, false, Some(member), owner),
            Some((false, member))
        );
        // A button or a clock under the owner's session while a member is set: still her, never watched.
        assert_eq!(
            classify(Start::Clock, true, Some(member), owner),
            Some((false, member))
        );
    }
}
