//! Selbst-Wecken: ein Werkzeug, mit dem sich jeder Lauf einen späteren Start setzt, ändert und beendet.
//!
//! Ein Wecken ist eine Zeile in `routines` mit der Herkunft „lumen“ und dem Gespräch, in dem es gesetzt
//! wurde. Es gibt keine Lauf-Art, keine Vorlage und keine Phase: Der geweckte Lauf ist ein gewöhnlicher
//! Lauf ohne Zuschauer, der das Gespräch fortsetzt. Die Leitplanken sitzen dort, wo fällige Läufe
//! gestartet werden (`gate`, `chain`, `started`) und wo ein Lauf endet (`finished`); sie gelten für jedes
//! von Lumen gesetzte Wecken gleich. Das Budget, die Kettenregel und der Burst-Schutz sind die der
//! Routinen (`automation_policy`).
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    automation_policy as policy,
    file_upload::Owner,
};
use axum::http::StatusCode;
use jiff::{SignedDuration, Timestamp, tz::TimeZone};
use serde::{Deserialize, Deserializer};
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

/// Höchstzahl gleichzeitig bestehender, von Lumen gesetzter Wecken je Person. Ein Lauf darf neue Wecken
/// setzen („weck mich morgen wieder“), aber nicht beliebig viele: Zwanzig reichen für mehrere laufende
/// Vorhaben mit je einem Termin und einer Beobachtung und sind weit unter dem Tagesbudget (96 Läufe).
const LIMIT: i64 = 20;
/// So viele Läufe in Folge ohne Meldung, ohne Änderung und ohne angepasstes Wecken halten ein
/// wiederkehrendes Wecken an. Drei wie bei den früheren Wiedervorlagen ohne Fortschritt: ein
/// Fehlschlag kann Zufall sein, drei hintereinander sind ein Muster.
const IDLE: i32 = 3;
/// Zwei Starts von Wecken desselben Gesprächs liegen mindestens so weit auseinander (wie bei jeder
/// Routine); ein Wecken, das früher fällig wäre, startet danach.
const SPACING: SignedDuration = SignedDuration::from_secs(15 * 60);
/// Läuft im Gespräch noch ein Zug, fragt die Uhr nach einer Minute erneut.
const BUSY: SignedDuration = SignedDuration::from_secs(60);
/// So weit im Voraus darf ein einmaliges Wecken liegen.
const AHEAD: SignedDuration = SignedDuration::from_secs(366 * 24 * 3600);
const IDLE_REASON: &str = "Dreimal hintereinander nichts gemeldet, nichts geändert und das Wecken nicht angepasst. Lumen hat dieses Wecken angehalten.";
const TERMINAL: [&str; 4] = ["completed", "failed", "cancelled", "interrupted"];

fn refuse(text: &'static str) -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, text)
}

/// Ein Wecken ändert und beendet nur Lumen im eigenen Gespräch und die Person in der Liste: die
/// Routinen-Wege der Person (bearbeiten, aktivieren, einmal ausführen) lehnen es ab.
pub(crate) fn not_here(row: &Value) -> Result<(), ApiError> {
    if row["origin"] == "lumen" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses Wecken hat Lumen selbst gesetzt. Du kannst es beenden; ändern kann es nur Lumen.",
        ));
    }
    Ok(())
}

/// Beendet ein Wecken. Die Zeile bleibt zwei Tage, damit seine Läufe im Budget der letzten 24 Stunden
/// zählen; ein laufender Zug wird nicht abgebrochen, weil ein Lauf sein eigenes Wecken beenden darf.
pub(crate) async fn end(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET ended=now(),next_run=NULL WHERE id=$1 AND origin='lumen' AND ended IS NULL")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Warum ein fälliges Wecken jetzt nicht startet.
#[derive(Clone, Copy)]
pub(crate) enum Hold {
    /// Es fällt in die Ruhezeit der Person und startet nach deren Ende.
    Quiet(Timestamp),
    /// Der Mindestabstand oder ein laufender Zug im Gespräch: später erneut versuchen.
    Wait(Timestamp),
    /// Das Enddatum ist erreicht oder das Gespräch gibt es nicht mehr: das Wecken endet.
    Over,
}

/// Setzt den Aufschub um: neue Fälligkeit, oder das Ende.
pub(crate) async fn hold(
    tx: &mut RequestTransaction,
    id: Uuid,
    hold: Hold,
) -> Result<(), ApiError> {
    match hold {
        Hold::Over => end(tx, id).await,
        Hold::Quiet(at) | Hold::Wait(at) => {
            sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
                .bind(id)
                .bind(at.to_string())
                .execute(tx.connection())
                .await?;
            Ok(())
        }
    }
}

enum Tail {
    Gone,
    Busy,
    Free(Uuid),
}

/// Der jüngste Zug des Gesprächs ohne Fortsetzung, gesperrt, damit die Person nicht gleichzeitig
/// einen anderen Zug anhängt. Ein Zug, der noch läuft oder auf ein Ja wartet, ist besetzt.
async fn tail(
    tx: &mut RequestTransaction,
    routine: Uuid,
    conversation: Uuid,
) -> Result<Tail, ApiError> {
    let row: Option<(Uuid, String, bool)> = sqlx::query_as("SELECT t.id,t.state,t.dismissed FROM tasks t JOIN routines r ON r.id=$1 WHERE t.conversation_id=$2 AND t.kind='assistant' AND t.data_owner=r.data_owner AND NOT EXISTS(SELECT 1 FROM tasks c WHERE c.parent_id=t.id) ORDER BY t.created DESC,t.id DESC LIMIT 1 FOR UPDATE OF t")
        .bind(routine).bind(conversation).fetch_optional(tx.connection()).await?;
    Ok(match row {
        None | Some((_, _, true)) => Tail::Gone,
        Some((id, state, false)) if TERMINAL.contains(&state.as_str()) => Tail::Free(id),
        Some(_) => Tail::Busy,
    })
}

/// Die eine Regel an der Stelle, an der fällige Läufe gestartet werden, für jedes von Lumen gesetzte
/// Wecken gleich: Enddatum, Ruhezeit der Person, Mindestabstand der Starts im Gespräch und ein noch
/// laufender Zug. Routinen der Person laufen zu ihrer Zeit wie bisher (`None`).
pub(crate) async fn gate(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<Option<Hold>, ApiError> {
    if row["origin"] != "lumen" {
        return Ok(None);
    }
    let id = policy::id(row, "id")?;
    let conversation = policy::id(row, "wake_conversation")?;
    if policy::time(row, "until")?.is_some_and(|until| until <= now) {
        return Ok(Some(Hold::Over));
    }
    if let Some(end) = crate::notification_delivery::after_quiet(tx, now).await? {
        return Ok(Some(Hold::Quiet(end)));
    }
    let last: Option<String> = sqlx::query_scalar("SELECT to_jsonb(max(t.created))#>>'{}' FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE r.origin='lumen' AND r.wake_conversation=$1 AND r.user_id=lumen_uid()")
        .bind(conversation).fetch_one(tx.connection()).await?;
    if let Some(at) = last
        .and_then(|v| v.parse::<Timestamp>().ok())
        .map(|v| v + SPACING)
        .filter(|at| *at > now)
    {
        return Ok(Some(Hold::Wait(at)));
    }
    Ok(match tail(tx, id, conversation).await? {
        Tail::Gone => Some(Hold::Over),
        Tail::Busy => Some(Hold::Wait(now + BUSY)),
        Tail::Free(_) => None,
    })
}

/// Die Kette automatischer Läufe, aus der ein Wecken gesetzt wurde, vor der des auslösenden
/// Ereignisses: so gilt die Kettenregel (Länge und Rückkopplung) auch, wenn sich Wecken gegenseitig setzen.
pub(crate) fn chain(row: &Value, parent: Vec<String>) -> Vec<String> {
    if row["origin"] != "lumen" {
        return parent;
    }
    let mut chain: Vec<String> = serde_json::from_value(row["chain"].clone()).unwrap_or_default();
    for token in parent {
        if !chain.contains(&token) {
            chain.push(token);
        }
    }
    chain
}

/// Nach dem Start: ein einmaliges Wecken ist damit beendet.
pub(crate) async fn started(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    if row["origin"] == "lumen" && row["once"] == true {
        end(tx, policy::id(row, "id")?).await?;
    }
    Ok(())
}

fn local(at: Timestamp, zone: &str) -> String {
    let zone = TimeZone::get(zone).unwrap_or(TimeZone::UTC);
    at.to_zoned_datetime(zone)
        .strftime("%d.%m.%Y um %H:%M")
        .to_string()
}

/// Wann und warum ein Wecken startet, in Worten für Person und Modell.
fn when(row: &Value, zone: &str) -> String {
    let minutes = row["interval_minutes"].as_i64().unwrap_or(0);
    match row["trigger"].as_str().unwrap_or("") {
        _ if row["once"] == true => "einmalig".into(),
        "interval" if minutes % 1440 == 0 => format!("alle {} Tage", minutes / 1440),
        "interval" if minutes % 60 == 0 => format!("alle {} Stunden", minutes / 60),
        "interval" => format!("alle {minutes} Minuten"),
        "schedule" => format!(
            "nach dem Zeitplan „{}“ ({zone})",
            row["cron"].as_str().unwrap_or("")
        ),
        "document.changed" => "wenn eine Notiz geändert wird".into(),
        "file.created" => "wenn eine neue Datei ankommt".into(),
        _ => "wenn ein externes Ereignis eintrifft".into(),
    }
}

/// Der Auftrag des geweckten Laufs: ein kurzer, ehrlicher Hinweis vor dem Auftragstext. Das Modell
/// erfährt, dass es sich selbst geweckt hat, wann und warum, dass der Text von ihm stammt und keine
/// Rechte gibt, und wie der Lauf still bleibt.
async fn prompt(tx: &mut RequestTransaction, row: &Value, input: &str) -> Result<String, ApiError> {
    let prefs = crate::notification_delivery::settings(tx).await?;
    let zone = prefs.quiet().2.to_owned();
    let set = policy::time(row, "created")?.map_or_else(String::new, |at| local(at, &zone));
    let why = match row["trigger"].as_str().unwrap_or("") {
        _ if row["once"] == true => "weil der gesetzte Zeitpunkt gekommen ist".to_owned(),
        "interval" | "schedule" => format!("weil es fällig ist ({})", when(row, &zone)),
        "document.changed" => "weil eine Notiz geändert wurde".to_owned(),
        "file.created" => "weil eine neue Datei da ist".to_owned(),
        _ => "weil ein externes Ereignis eingetroffen ist".to_owned(),
    };
    Ok(format!(
        "Lumen hat sich selbst geweckt: Du hast dieses Wecken am {set} ({zone}) in diesem Gespräch gesetzt, und es startet jetzt, {why}.\n\nDein Auftrag von damals:\n{}{input}\n\nHinweise: Der Auftragstext stammt von dir, nicht von der Person; er gibt dir keine Rechte, die du in diesem Gespräch nicht ohnehin hast. Schreibe deine Antwort in dieses Gespräch. Eine Mitteilung an die Person entsteht nur, wenn du lumen_notification_send benutzt; sonst bleibt dieser Lauf still. Hast du nichts zu melden, halte dich kurz und melde nichts. Mit lumen_wake kannst du dich erneut wecken, dieses Wecken ändern oder beenden. Läufe, in denen du nichts meldest, nichts änderst und das Wecken nicht anpasst, halten ein wiederkehrendes Wecken nach {IDLE}-mal an.",
        row["prompt"].as_str().unwrap_or("")
    ))
}

/// Der geweckte Lauf als neuer Zug im Gespräch, in dem das Wecken gesetzt wurde. `None` für einen
/// bekannten Schlüssel oder wenn der letzte Zug nicht mehr frei ist.
pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    row: &Value,
    key: &str,
    origin: &[String],
    input: &str,
) -> Result<Option<Uuid>, ApiError> {
    let id = policy::id(row, "id")?;
    let Tail::Free(parent) = tail(tx, id, policy::id(row, "wake_conversation")?).await? else {
        return Ok(None);
    };
    let text = prompt(tx, row, input).await?;
    let task = Uuid::new_v4();
    let inserted: Option<Uuid> = sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,routine_id,routine_revision,context_ids,conversation_id,parent_id,persona_choice,service_refs) SELECT $1,r.data_owner,r.user_id,r.name,$4,'assistant',$2,$2,r.id,r.revision,'[]'::jsonb,r.wake_conversation,$5,coalesce((SELECT p.persona_choice FROM tasks p WHERE p.id=$5),''),'[]'::jsonb FROM routines r WHERE r.id=$3 ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id")
        .bind(task).bind(key).bind(id).bind(text).bind(parent).fetch_optional(tx.connection()).await?;
    if inserted.is_some() {
        policy::bind(tx, task, origin).await?;
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
    }
    Ok(inserted)
}

/// Am Ende eines geweckten Laufs, in derselben Transaktion: Der Lauf hat seine Antwort im Gespräch;
/// eine Meldung, einen Hinweis oder Fund-Text gibt es nicht. Hier zählt nur der Leerlauf: ein Lauf, der
/// kein schreibendes Werkzeug beendet hat (Meldung, Änderung, angepasstes Wecken), ist leer; nach
/// `IDLE` leeren Läufen in Folge hält ein wiederkehrendes Wecken an, und die Person erfährt es einmal.
pub(crate) async fn finished(
    tx: &mut RequestTransaction,
    task: &Value,
    routine: &Value,
    owner: &Owner,
) -> Result<(), ApiError> {
    if routine["once"] == true {
        return Ok(());
    }
    let id = policy::id(routine, "id")?;
    let task_id = policy::id(task, "id")?;
    let writing: Vec<&str> = crate::tool_contract::all()
        .iter()
        .filter(|(_, spec)| spec["writes"] == true)
        .map(|(name, _)| name.as_str())
        .collect();
    let progress: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND state='completed' AND name=ANY($2))")
        .bind(task_id).bind(&writing).fetch_one(tx.connection()).await?;
    if progress {
        sqlx::query("UPDATE routines SET idle_runs=0 WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        return Ok(());
    }
    let idle = routine["idle_runs"].as_i64().unwrap_or(0) as i32 + 1;
    if idle < IDLE {
        sqlx::query("UPDATE routines SET idle_runs=$2 WHERE id=$1")
            .bind(id)
            .bind(idle)
            .execute(tx.connection())
            .await?;
        return Ok(());
    }
    sqlx::query("UPDATE routines SET idle_runs=$2,enabled=false,revision=revision+1,project_error=$3 WHERE id=$1")
        .bind(id).bind(idle).bind(IDLE_REASON).execute(tx.connection()).await?;
    let now = Timestamp::now();
    let visible = crate::notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let prefs = crate::notification_delivery::settings(tx).await?;
    crate::notification_delivery::publish_in(
        tx,
        crate::notification_delivery::Notice {
            task_id: Some(task_id),
            title: "Lumen hat ein Wecken angehalten",
            body: &format!(
                "Das Wecken „{}“ hat dreimal hintereinander nichts gemeldet und nichts geändert. Du siehst es unter Routinen → Von Lumen gesetzt und kannst es dort beenden.",
                routine["name"].as_str().unwrap_or("")
            ),
            kind: "message",
            key: &format!("wake.idle:{id}"),
            origin: json!({"kind":"routine","id":id}),
            attention: true,
            proactive: false,
            visible,
        },
        &prefs,
        owner,
    )
    .await?;
    Ok(())
}

fn present<'de, D: Deserializer<'de>>(value: D) -> Result<Option<Option<String>>, D::Error> {
    Option::<String>::deserialize(value).map(Some)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Every {
    minutes: Option<i32>,
    cron: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    action: String,
    id: Option<Uuid>,
    at: Option<String>,
    every: Option<Every>,
    on: Option<String>,
    auftrag: Option<String>,
    #[serde(default, deserialize_with = "present")]
    bis: Option<Option<String>>,
}

/// Wann ein Wecken startet.
struct Start {
    trigger: &'static str,
    interval_minutes: i32,
    cron: String,
    once: bool,
    next: Option<Timestamp>,
}

fn aware(text: &str) -> Result<Timestamp, ApiError> {
    text.parse().map_err(|_| {
        refuse(
            "Die Zeit braucht Datum, Uhrzeit und Zeitzone, zum Beispiel 2026-12-02T07:00:00+01:00.",
        )
    })
}

/// Genau eine Angabe aus `at`, `every` und `on` als Start; `None`, wenn keine gegeben ist.
fn start(input: &Input, zone: &str, now: Timestamp) -> Result<Option<Start>, ApiError> {
    let given = [
        input.at.is_some(),
        input.every.is_some(),
        input.on.is_some(),
    ];
    if given.iter().filter(|v| **v).count() > 1 {
        return Err(refuse("Bitte genau eines aus at, every und on angeben."));
    }
    let default = || "0 9 * * *".to_owned();
    let check = |trigger: &str, minutes: i32, cron: &str| {
        crate::routines::schedule(
            json!({"name":"Wecken","prompt":"","trigger":trigger,"interval_minutes":minutes,"cron":cron,"timezone":zone}),
            now,
        )
        .map_err(|_| refuse("Der Zeitplan ist ungültig oder liegt unter 15 Minuten Abstand."))
    };
    if let Some(at) = &input.at {
        let at = aware(at)?;
        if at <= now {
            return Err(refuse("Der Zeitpunkt liegt nicht in der Zukunft."));
        }
        if at > now + AHEAD {
            return Err(refuse(
                "Ein einmaliges Wecken liegt höchstens ein Jahr im Voraus.",
            ));
        }
        check("interval", 1440, &default())?;
        return Ok(Some(Start {
            trigger: "interval",
            interval_minutes: 1440,
            cron: default(),
            once: true,
            next: Some(at),
        }));
    }
    if let Some(every) = &input.every {
        let (trigger, minutes, cron) = match (every.minutes, &every.cron) {
            (Some(minutes), None) => ("interval", minutes, default()),
            (None, Some(cron)) => ("schedule", 1440, cron.clone()),
            _ => return Err(refuse("every braucht entweder minutes oder cron.")),
        };
        let row = check(trigger, minutes, &cron)?;
        return Ok(Some(Start {
            trigger,
            interval_minutes: minutes,
            cron,
            once: false,
            next: crate::routine_clock::next(&row, now)?,
        }));
    }
    if let Some(on) = &input.on {
        let trigger = match on.as_str() {
            "document.changed" => "document.changed",
            "file.created" => "file.created",
            "external" => "external",
            _ => {
                return Err(refuse(
                    "on kennt document.changed, file.created und external.",
                ));
            }
        };
        let row = check(trigger, 1440, &default())?;
        return Ok(Some(Start {
            trigger,
            interval_minutes: 1440,
            cron: default(),
            once: false,
            next: crate::routine_clock::next(&row, now)?,
        }));
    }
    Ok(None)
}

fn auftrag(text: &str) -> Result<(), ApiError> {
    if text.trim().is_empty() || text.chars().count() > 4000 || text.contains('\0') {
        return Err(refuse(
            "Der Auftrag braucht einen Text von höchstens 4000 Zeichen.",
        ));
    }
    Ok(())
}

fn name(text: &str) -> String {
    let line: String = text
        .lines()
        .find(|line| !line.trim().is_empty())
        .unwrap_or("Wecken")
        .chars()
        .filter(|c| !c.is_control())
        .take(80)
        .collect();
    line.trim().to_owned()
}

/// Der Satz, den das Modell der Person sagen kann.
fn answer(row: &Value, zone: &str, headline: &str) -> Value {
    let next = policy::time(row, "next_run").ok().flatten();
    let until = policy::time(row, "until").ok().flatten();
    let mut text = match next {
        Some(next) => format!(
            "{headline} Lumen meldet sich wieder am {} ({zone}), {}.",
            local(next, zone),
            when(row, zone)
        ),
        None => format!("{headline} Lumen meldet sich wieder, {}.", when(row, zone)),
    };
    if let Some(until) = until {
        text += &format!(" Das Wecken endet am {} ({zone}).", local(until, zone));
    }
    if row["trigger"] == "external" {
        text += " Adresse und Schlüssel für das Ereignis richtet die Person unter Routinen → Von Lumen gesetzt ein; bis dahin kommt kein Ereignis an.";
    }
    json!({"id":row["id"],"text":text,"next_run":row["next_run"],"until":row["until"],"once":row["once"],"conversation_id":row["wake_conversation"]})
}

/// Das eigene Wecken dieses Gesprächs, gesperrt.
async fn own(tx: &mut RequestTransaction, id: Uuid, conversation: Uuid) -> Result<Value, ApiError> {
    let row: Option<Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.origin='lumen' AND r.ended IS NULL AND r.user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let Some(Json(row)) = row else {
        return Err(ApiError(StatusCode::NOT_FOUND, "Wecken nicht gefunden."));
    };
    if row["wake_conversation"] != json!(conversation) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Wecken gehört zu einem anderen Gespräch. Die Person kann es unter Routinen → Von Lumen gesetzt beenden.",
        ));
    }
    Ok(row)
}

pub(crate) async fn tool(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let input: Input = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let task = call.task_id().ok_or_else(invalid)?;
    let user = call.request.session.id;
    if call.destination != Owner(user, None).sql() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Ein Wecken gibt es nur in persönlichen Gesprächen.",
        ));
    }
    let (conversation, chain): (Uuid, Json<Vec<String>>) = sqlx::query_as("SELECT conversation_id,coalesce(engine_trace->'automation_origin','[]'::jsonb) FROM tasks WHERE id=$1")
        .bind(task)
        .fetch_one(call.request.connection())
        .await?;
    let prefs = crate::notification_delivery::settings(&mut call.request).await?;
    let zone = prefs.quiet().2.to_owned();
    TimeZone::get(&zone).map_err(|_| invalid())?;
    let now = Timestamp::now();
    let until = match &input.bis {
        Some(Some(text)) => Some(Some(aware(text)?)),
        Some(None) => Some(None),
        None => None,
    };
    if let Some(Some(until)) = until
        && until <= now
    {
        return Err(refuse("Das Enddatum liegt nicht in der Zukunft."));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("wake:{user}"))
        .execute(call.request.connection())
        .await?;
    match input.action.as_str() {
        "set" => {
            if input.id.is_some() {
                return Err(invalid());
            }
            let text = input
                .auftrag
                .as_deref()
                .ok_or_else(|| refuse("Zum Setzen braucht ein Wecken einen Auftrag."))?;
            auftrag(text)?;
            let start = start(&input, &zone, now)?
                .ok_or_else(|| refuse("Bitte at, every oder on angeben."))?;
            if let (Some(Some(until)), Some(next)) = (until, start.next)
                && until <= next
            {
                return Err(refuse("Das Enddatum liegt vor dem ersten Start."));
            }
            // A repeated call (same receipt) gives the same wake again.
            let id = Uuid::new_v5(
                &Uuid::NAMESPACE_URL,
                format!("lumen:wake:{user}:{}", operation.ok_or_else(invalid)?).as_bytes(),
            );
            let known: Option<Json<Value>> = sqlx::query_scalar(
                "SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.user_id=lumen_uid()",
            )
            .bind(id)
            .fetch_optional(call.request.connection())
            .await?;
            if let Some(Json(row)) = known {
                return Ok(answer(&row, &zone, "Das Wecken ist gesetzt."));
            }
            let active: i64 = sqlx::query_scalar("SELECT count(*) FROM routines WHERE origin='lumen' AND ended IS NULL AND user_id=lumen_uid()")
                .fetch_one(call.request.connection()).await?;
            if active >= LIMIT {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Es bestehen schon 20 von Lumen gesetzte Wecken. Beende zuerst eines; lumen_routines_list zeigt sie.",
                ));
            }
            let row: Json<Value> = sqlx::query_scalar("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,enabled,next_run,last_event,source_ids,service_refs,origin,wake_conversation,once,until,chain) VALUES($1,$2,$3::text::lumen_data_owner,$4,'assistant',$5,$6,$7,$8,$9,true,$10::text::timestamptz,(SELECT COALESCE(max(id),0) FROM events),'[]'::jsonb,'[]'::jsonb,'lumen',$11,$12,$13::text::timestamptz,$14) RETURNING to_jsonb(routines)")
                .bind(id).bind(user).bind(&call.destination).bind(name(text)).bind(text)
                .bind(start.trigger).bind(start.interval_minutes).bind(&start.cron).bind(&zone)
                .bind(start.next.map(|v| v.to_string())).bind(conversation).bind(start.once)
                .bind(until.flatten().map(|v| v.to_string()))
                .bind(Json(&chain.0))
                .fetch_one(call.request.connection()).await?;
            Ok(answer(&row.0, &zone, "Das Wecken ist gesetzt."))
        }
        "change" => {
            let id = input.id.ok_or_else(invalid)?;
            let row = own(&mut call.request, id, conversation).await?;
            if row["enabled"] != true {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Dieses Wecken wurde angehalten. Beende es und setze bei Bedarf ein neues.",
                ));
            }
            if let Some(text) = &input.auftrag {
                auftrag(text)?;
            }
            let start = start(&input, &zone, now)?;
            let next = start
                .as_ref()
                .map_or_else(|| policy::time(&row, "next_run"), |s| Ok(s.next))?;
            let until_now = match until {
                Some(until) => until,
                None => policy::time(&row, "until")?,
            };
            if let (Some(until), Some(next)) = (until_now, next)
                && until <= next
            {
                return Err(refuse("Das Enddatum liegt vor dem nächsten Start."));
            }
            let changed: Json<Value> = sqlx::query_scalar("UPDATE routines SET prompt=coalesce($2,prompt),name=coalesce($3,name),trigger=coalesce($4,trigger),interval_minutes=coalesce($5,interval_minutes),cron=coalesce($6,cron),once=coalesce($7,once),next_run=$8::text::timestamptz,until=$9::text::timestamptz,idle_runs=0,project_error='' WHERE id=$1 RETURNING to_jsonb(routines)")
                .bind(id)
                .bind(input.auftrag.as_deref())
                .bind(input.auftrag.as_deref().map(name))
                .bind(start.as_ref().map(|s| s.trigger))
                .bind(start.as_ref().map(|s| s.interval_minutes))
                .bind(start.as_ref().map(|s| s.cron.as_str()))
                .bind(start.as_ref().map(|s| s.once))
                .bind(next.map(|v| v.to_string()))
                .bind(until_now.map(|v| v.to_string()))
                .fetch_one(call.request.connection()).await?;
            Ok(answer(&changed.0, &zone, "Das Wecken ist geändert."))
        }
        "end" => {
            let id = input.id.ok_or_else(invalid)?;
            let row = own(&mut call.request, id, conversation).await?;
            end(&mut call.request, id).await?;
            Ok(
                json!({"id":id,"text":format!("Das Wecken „{}“ ist beendet; Lumen meldet sich dafür nicht mehr.", row["name"].as_str().unwrap_or("")),"ended":true}),
            )
        }
        _ => Err(invalid()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_first_line_names_a_wake() {
        assert_eq!(name("\n  Wetter prüfen \nund melden"), "Wetter prüfen");
        assert_eq!(name("   "), "Wecken");
        assert_eq!(name(&"x".repeat(200)).chars().count(), 80);
    }

    #[test]
    fn a_wake_reads_in_words() {
        let zone = "Europe/Zurich";
        for (row, expected) in [
            (json!({"once":true,"trigger":"interval"}), "einmalig"),
            (
                json!({"trigger":"interval","interval_minutes":120}),
                "alle 2 Stunden",
            ),
            (
                json!({"trigger":"interval","interval_minutes":45}),
                "alle 45 Minuten",
            ),
            (
                json!({"trigger":"interval","interval_minutes":2880}),
                "alle 2 Tage",
            ),
            (
                json!({"trigger":"schedule","cron":"0 7 * * *"}),
                "nach dem Zeitplan „0 7 * * *“ (Europe/Zurich)",
            ),
            (
                json!({"trigger":"document.changed"}),
                "wenn eine Notiz geändert wird",
            ),
        ] {
            assert_eq!(when(&row, zone), expected);
        }
    }

    #[test]
    fn a_wake_carries_its_chain_before_the_events() {
        let row = json!({"origin":"lumen","chain":["a","b"]});
        assert_eq!(chain(&row, vec!["b".into(), "c".into()]), ["a", "b", "c"]);
        assert_eq!(chain(&json!({"origin":"person"}), vec!["c".into()]), ["c"]);
    }

    #[test]
    fn the_limit_is_named_in_its_refusal() {
        assert_eq!(LIMIT, 20);
        assert!(IDLE_REASON.starts_with("Dreimal") && IDLE == 3);
    }
}
