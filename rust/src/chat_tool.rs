//! `lumen_chat_read` and `lumen_chat_write`: the person's chats as tools of her runs, wherever they start.
//! Membership is the only right (row security of the chat). What a message lets be read (`chat_links::lent`) is named
//! with it and read by its number and item; a thing closed to Lumen only by a run of that very chat.
//! Where her question stands in a chat and the others read
//! along (`project_chat::Readers`), both reach that chat alone, and reading only what every member of it can see.
//! Writing only asks: the message goes out, the guest is let in, the messages are marked, a new group is made, a meeting
//! is set or one that is set is answered, with her yes. Her yes is this tool made once more with the plan she was shown (`carry`, `tool_approval::reply`). A new group
//! reaches nothing that exists, so a run prepares it from any chat.

use crate::{
    access::{Database, Error, RequestTransaction, ToolCall, Yes},
    api::{ApiError, invalid},
    chat::{self, asked_here},
    chat_links, chat_marks, chat_meetings,
    project_chat::{self, Readers},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, hash_map::Entry};
use uuid::Uuid;

/// What a card quotes of a message `m`: its words, written or spoken (`lumen_chat_words`), else the name of its file.
macro_rules! quoted {
    () => {
        "coalesce(nullif(left(lumen_chat_words(m),200),''),m.file->>'name','')"
    };
}
const ELSEWHERE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Hier lesen andere mit: Erreichbar ist nur der Chat, in dem die Frage steht.",
);
/// What the model is told when one call asks for two things (a guest and a mark): the generic "check your input" let a run
/// say that something was declined, which nobody had done.
const ONE_THING: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ein Aufruf trägt genau eines: text, mark, guest, group oder meeting; answers_number, file und in_thread gehören nur zu text. Nichts wurde vorgelegt und niemand hat etwas abgelehnt. Ruf es getrennt auf.",
);
const NO_CHAT: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "chat fehlt: text, mark, guest und meeting brauchen den Chat. Nichts wurde vorgelegt.",
);
const NO_TIME: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Die Zeit braucht Datum, Uhrzeit und Zeitzone, zum Beispiel 2026-12-02T07:00:00+01:00.",
);
const NEW_GROUP: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Für eine neue Gruppe lass chat weg. Nichts wurde vorgelegt.",
);
const NOBODY: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Eine neue Gruppe braucht mindestens eine weitere Person. Nichts wurde vorgelegt.",
);
const PERSON_GONE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Nicht angelegt: Jemand auf der Karte hat kein aktives Konto mehr. Auf der Karte steht, wer.",
);
const UNCLEAR_PEOPLE: &str = "Nichts vorgelegt: Nicht jede Person ist eindeutig genannt. Rate nicht: Nimm den genauen Namen, wo klar ist, wen sie meint, sonst frag sie.";
const NO_THREAD: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Kein Faden: Fäden gibt es nur in Gruppen und nur an einer Nachricht. Nenne mit answers_number die Nachricht, in deren Faden der Text soll, oder lass in_thread weg. Nichts wurde vorgelegt.",
);
const STAYS_IN_THREAD: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Diese Nachricht steht in einem Faden, und eine Antwort auf sie bleibt dort. Für den Chat lass answers_number weg oder nenne eine Nachricht des Chats. Nichts wurde vorgelegt.",
);
const READERS_CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Seit dieser Frage hat sich geändert, wer ohne Konto mitliest. Nichts wurde gesendet. Sieh dir die Karte neu an und erlaube sie dann.",
);
const COMPANY_CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Seit dieser Frage hat sich geändert, wer ohne Konto dabei ist. Nichts wurde angesetzt. Sieh dir die Karte neu an und erlaube sie dann.",
);
const ALREADY_ON: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Inzwischen läuft schon eine Besprechung in diesem Chat. Diese wurde nicht begonnen.",
);
const NOT_LENT: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Hier ist nichts zu lesen. Was sich lesen lässt, steht an der Nachricht unter readable.",
);
const MARKING: &str = "Not marked yet: the person is asked to allow exactly these messages under this name. They are marked when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";
const CREATING: &str = "Not created yet: the person is asked to allow exactly this group, with these people and the first message. It is created when she allows it. The run waits and you learn the outcome and the id of the group when it goes on. Do not make this call again.";
const MEETING: &str = "Not set yet: the person is asked to allow exactly this meeting, in this chat and at this time. It is set when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";
const HALF_ANSWER: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Zum Antworten gehören genau id und coming, zum Absagen genau id und cancel, zum Ansetzen title und starts, nie zwei davon. Nichts wurde vorgelegt.",
);
const ANSWERING: &str = "Not answered yet: the person is asked to allow exactly this answer to this meeting. It counts when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";
const CANCELLING: &str = "Not called off yet: the person is asked to allow exactly this, in this chat and for these times. It counts when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";
const STILL_ON: &str = "A meeting is already on in this chat, so nobody was asked and nobody is rung again. She joins it in the chat.";
const ASKED: &str = "Not sent yet: the person is asked to allow exactly this text, with the message it answers and the file. It is sent when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    chat: Option<Uuid>,
    query: Option<String>,
    before: Option<i64>,
    /// With `item`: one thing the message of this number lets be read. Without it: the thread of that message.
    number: Option<i64>,
    item: Option<i64>,
    /// Where the next portion of a long file begins.
    offset: Option<u64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Writing {
    /// Every kind but a new group.
    chat: Option<Uuid>,
    text: Option<String>,
    mark: Option<chat_marks::Marking>,
    answers_number: Option<i64>,
    /// The text goes into the thread of the message it answers (true) or into the chat (false). Left out: where the
    /// question of the run stands.
    in_thread: Option<bool>,
    file: Option<Uuid>,
    /// Instead of a text: somebody without an account to let into this group.
    guest: Option<Invitee>,
    /// Instead of a chat and a text: a new group.
    group: Option<NewGroup>,
    /// Instead of a text: a meeting in this chat.
    meeting: Option<Meeting>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Meeting {
    title: Option<String>,
    /// With date, time and zone; left out, it begins at once and rings.
    starts: Option<String>,
    /// Instead of the two, an answer to a meeting that is set in this chat: which one, and whether she comes.
    id: Option<Uuid>,
    coming: Option<bool>,
    /// With `starts`: the meeting repeats, as a Termin of the calendar says it, in her zone.
    repeat: Option<String>,
    recurrence: Option<Value>,
    /// With `id` alone: a repeating meeting is called off, "all" still to come or the one on a date (YYYY-MM-DD).
    cancel: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NewGroup {
    name: String,
    /// Accounts of this server besides hers, each by exactly its name or by its id.
    people: Vec<String>,
    /// A first message there.
    text: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Invitee {
    name: String,
}

/// The chat the run is bound to and who reads along.
async fn reach(
    tx: &mut RequestTransaction,
    task: Option<Uuid>,
) -> Result<(Option<Uuid>, Readers), ApiError> {
    let readers = match task {
        Some(task) => project_chat::readers(tx, task).await?,
        None => Readers::Nobody,
    };
    let bound = match readers {
        Readers::Chat(chat) | Readers::Guests(chat) => Some(chat),
        Readers::Nobody | Readers::Project => None,
    };
    Ok((bound, readers))
}

/// `lumen_chat_read`. It ends its call's transaction itself: the words of some things are kept outside the database
/// (`chat_links::words`). No lock is held while they are fetched, and after it the whole reading is asked again, so
/// what was ended in between stays unread.
pub(crate) async fn read_call(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let (mut found, elsewhere) = reading(database, &mut call).await?;
    if let Some((sender, key)) = elsewhere {
        let offset = call.arguments["offset"].as_u64().unwrap_or(0);
        let words;
        (call, words) = crate::tool::unlocked(database, call, proof, async {
            chat_links::words(database, sender, &key, offset)
                .await
                .map_err(|error| chat_links::unread(error, NOT_LENT))
        })
        .await?;
        (found, _) = reading(database, &mut call).await?;
        chat_links::fill(&mut found, words);
    }
    call.finish().await?;
    Ok(found)
}

/// One reading in the call's transaction, and whose words of which thing still have to be fetched.
async fn reading(
    database: &Database,
    call: &mut ToolCall,
) -> Result<(Value, Option<(Uuid, chat_links::Key)>), ApiError> {
    call.workflow(database).await?;
    let (arguments, task) = (call.arguments.clone(), call.task_id());
    let (bound, readers) = reach(&mut call.request, task).await?;
    let mut elsewhere = None;
    let found = read(
        &mut call.request,
        arguments,
        task,
        bound,
        matches!(readers, Readers::Guests(_)),
        &mut elsewhere,
    )
    .await?;
    Ok((found, elsewhere))
}

/// `lumen_chat_write`.
pub(crate) async fn execute(
    database: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    // Her yes to what she was shown (`tool::carry`): it is done now, not asked again.
    if call.yes().is_some() {
        return carry(call).await;
    }
    call.workflow(database).await?;
    let task = call.task_id();
    let (bound, _) = reach(&mut call.request, task).await?;
    let receipt = operation.ok_or_else(invalid)?;
    if call.run().is_none() {
        return Err(Error::Scope.into());
    }
    let Writing {
        chat,
        text,
        mark,
        answers_number,
        in_thread,
        file,
        guest,
        group,
        meeting,
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if let Some(group) = group {
        if chat.is_some() {
            return Err(NEW_GROUP);
        }
        if text.is_some()
            || mark.is_some()
            || guest.is_some()
            || answers_number.is_some()
            || in_thread.is_some()
            || file.is_some()
            || meeting.is_some()
        {
            return Err(ONE_THING);
        }
        return new_group(call, receipt, group, bound.is_some()).await;
    }
    let chat = chat.ok_or(NO_CHAT)?;
    if bound.is_some_and(|bound| bound != chat) {
        return Err(ELSEWHERE);
    }
    // Whoever is not in the chat gets no further.
    let (group, _) = chat::room(&mut call.request, chat).await?;
    let known = chat::names(&mut call.request).await?;
    let english = crate::english::chosen(&mut call.request).await?;
    if let Some(meeting) = meeting {
        if text.is_some()
            || mark.is_some()
            || guest.is_some()
            || answers_number.is_some()
            || in_thread.is_some()
            || file.is_some()
        {
            return Err(ONE_THING);
        }
        let name = chat::called(&mut call.request, chat, &known).await?;
        let new = meeting.title.is_some()
            || meeting.starts.is_some()
            || meeting.repeat.is_some()
            || meeting.recurrence.is_some();
        return match (meeting.id, meeting.coming, meeting.cancel.as_deref()) {
            (None, None, None) => new_meeting(call, receipt, (chat, &name), meeting, english).await,
            (Some(id), Some(coming), None) if !new => {
                new_answer(call, receipt, (chat, &name), (id, coming), english).await
            }
            (Some(id), None, Some(cancel)) if !new => {
                let day = off_day(cancel)?;
                new_cancel(call, receipt, (chat, &name), (id, day), english).await
            }
            // Never on to a meeting of its own: without starts that would begin one and ring everybody.
            _ => Err(HALF_ANSWER),
        };
    }
    // One yes is for one thing: words to send, messages to mark, a guest to let in or a meeting.
    let (text, guest) = match (text, mark, guest) {
        (Some(text), None, None) => (chat::written(&text)?, None),
        (None, Some(mark), None)
            if answers_number.is_none() && in_thread.is_none() && file.is_none() =>
        {
            let seen = floor(&mut call.request, bound).await?;
            let mut plan =
                chat_marks::plan(&mut call.request, chat, &seen, mark, &known, english).await?;
            plan["window"] = json!(true);
            crate::tool_approval::ask(call, receipt, &plan).await?;
            return Ok(json!({"marked": false, "status": MARKING}));
        }
        (None, None, Some(guest))
            if answers_number.is_none() && in_thread.is_none() && file.is_none() =>
        {
            (String::new(), Some(guest.name))
        }
        _ => return Err(ONE_THING),
    };
    let name = chat::called(&mut call.request, chat, &known).await?;
    if let Some(guest) = guest {
        // Only who manages the group invites.
        chat::managed(&mut call.request, chat).await?;
        let seen = crate::chat_guests::preview(&mut call.request, chat, &guest).await?;
        let plan = invitation(chat, &name, &seen, english);
        crate::tool_approval::ask(call, receipt, &plan).await?;
        return Ok(json!({"invited": false, "status": INVITING}));
    }
    // The words she is asked about, for her own list of Mitteilungen; the phone's hint only says that there is a question
    // (`push_background`). A „{“ of them is not taken for a gap the server fills in (`taskexec.rs`).
    let words = crate::push_background::shortened(&text, 200).replace('{', "{\u{2060}");
    let mut plan = json!({"body": text, "chat": chat, "name": name, "together": true,
        "note": crate::english::say(english, "Mit deiner Erlaubnis steht genau dieser Text in deinem Namen im Chat, als von Lumen geschrieben."),
        "notice": {"title": "Eine Nachricht wartet auf deine Erlaubnis", "body": format!("Lumen möchte eine Nachricht in „{name}“ senden{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts gesendet. Sieh dir den Text im Chat oder im Auftrag an: „{words}“", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and the message has been sent as it was. Do not send it again",
            "declined": "she declined; nothing was sent. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nothing was sent"}});
    // The question of this run as it stands in this chat, and the thread it was asked in. With „Nur ich“ it stands
    // nowhere: what it is about may still belong to a thread, which only her card says.
    // `later`: the run follows up on that question (`wake::publish`), and what it sends answers it there.
    let (question, here, about_thread, later): (Option<i64>, Option<i64>, bool, bool) = sqlx::query_as("SELECT m.seq,m.thread,EXISTS(SELECT 1 FROM chat_messages a WHERE a.chat_id=r.chat_id AND (a.seq=r.about AND a.thread IS NOT NULL OR a.thread=r.about)),coalesce((SELECT jsonb_exists(t.engine_trace,'woken') FROM tasks t WHERE t.id=r.task_id),false) FROM chat_runs r LEFT JOIN chat_messages m ON m.id=r.message_id AND m.withdrawn IS NULL WHERE r.task_id=lumen_root($1) AND r.chat_id=$2 AND r.user_id=lumen_uid()")
        .bind(task)
        .bind(chat)
        .fetch_optional(call.request.connection())
        .await?
        .unwrap_or_default();
    // As where a person types: asked in a thread, it is answered there unless the run says otherwise.
    let answers_number =
        answers_number.or(question.filter(|_| in_thread.unwrap_or(later || here.is_some())));
    let say = |german: &str| crate::english::say(english, german);
    let from = |sender: Uuid| {
        known
            .get(&sender)
            .map_or_else(|| say("ein früheres Konto"), Clone::clone)
    };
    let mut thread = None;
    if let Some(number) = answers_number {
        // A message, or the note of an ended meeting (its minutes go there).
        let (message, sender, words, its_thread): (Uuid, Uuid, Option<String>, Option<i64>) = sqlx::query_as(concat!("SELECT id,sender_id,CASE WHEN note IS NULL THEN ", quoted!(), " END,thread FROM chat_messages m WHERE chat_id=$1 AND seq=$2 AND (note IS NULL OR note='meeting') AND withdrawn IS NULL"))
            .bind(chat)
            .bind(number)
            .fetch_optional(call.request.connection())
            .await?
            .ok_or(chat::NO_MESSAGE)?;
        // Where the answer will stand, by the rule of the database (445): in the thread of what it answers, or with the
        // wish in a new one there. A question asked in the thread this message begins means that thread. The note of a
        // meeting has none.
        if group && words.is_some() {
            let asked_there = here == Some(number) || later && question == Some(number);
            thread = its_thread.or(in_thread.unwrap_or(asked_there).then_some(number));
        }
        plan["reply"] = json!(message);
        plan["quote"] = json!(match words {
            Some(words) => format!("{}: {words}", from(sender)),
            None => say("Besprechung beendet"),
        });
    }
    match in_thread {
        Some(true) if thread.is_none() => return Err(NO_THREAD),
        Some(false) if thread.is_some() => return Err(STAYS_IN_THREAD),
        _ => {}
    }
    // Her yes is also for the place: the card says it wherever it is not simply the chat.
    if let Some(number) = thread {
        let first: Option<(Uuid, Option<String>)> = sqlx::query_as(concat!(
            "SELECT sender_id,CASE WHEN withdrawn IS NULL THEN ",
            quoted!(),
            " END FROM chat_messages m WHERE chat_id=$1 AND seq=$2"
        ))
        .bind(chat)
        .bind(number)
        .fetch_optional(call.request.connection())
        .await?;
        let text = match first {
            Some((sender, Some(words))) => format!("{}: {words}", from(sender)),
            Some(_) => say("Nachricht zurückgenommen"),
            None => say("Nachricht von vor deinem Beitritt"),
        };
        plan["in_thread"] = json!(true);
        plan["place"] = json!({"label": say("Im Faden zu"), "text": text});
    } else if here.is_some() || about_thread {
        plan["place"] = json!({"label": say("Wohin"), "text": say("In den Chat")});
    }
    if let Some(file) = file {
        let (mut file, revision) = chat::own_file(&mut call.request, file, true).await?;
        file["revision"] = json!(revision);
        plan["file"] = file;
    }
    name_guests(&mut call.request, chat, &mut plan, english).await?;
    plan["window"] = json!(true);
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"sent": false, "status": ASKED}))
}

/// A meeting, prepared: nothing of it exists before her yes, which sets or begins it as by hand.
async fn new_meeting(
    call: &mut ToolCall,
    receipt: Uuid,
    (chat, name): (Uuid, &str),
    meeting: Meeting,
    english: bool,
) -> Result<Value, ApiError> {
    let tx = &mut call.request;
    crate::livekit::load().ok_or(chat_meetings::OFF)?;
    let title = chat_meetings::line(
        meeting.title.as_deref().unwrap_or_default(),
        chat_meetings::TITLE,
    )?;
    let starts = match &meeting.starts {
        Some(starts) => {
            let at: jiff::Timestamp = starts.parse().map_err(|_| NO_TIME)?;
            if at <= jiff::Timestamp::now() {
                return Err(chat_meetings::PAST);
            }
            Some(at)
        }
        None if chat_meetings::running(tx, chat).await?.is_some() => {
            return Ok(json!({"asked": false, "status": STILL_ON}));
        }
        None => None,
    };
    // A repeating one begins with the first time of its rule from what was asked for; her card names that day.
    let (starts, rule) = match (&meeting.repeat, starts) {
        (None, starts) if meeting.recurrence.is_none() => (starts, None),
        (Some(repeat), Some(at)) => {
            let zone = crate::notification_delivery::settings(tx).await?;
            let (rule, first) =
                chat_meetings::rule(at, repeat, meeting.recurrence.clone(), zone.zone())?;
            (Some(first), Some(rule))
        }
        _ => return Err(NO_TIME),
    };
    let plan = meeting_card(tx, (chat, name), &title, (starts, rule.as_ref()), english).await?;
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"set": false, "status": MEETING}))
}

/// The card of a meeting as it stands now: the chat, the title, the day and time in her zone (or that it begins at once
/// and rings) and who comes without an account. Said again at her yes: with another guest by then it is another question.
async fn meeting_card(
    tx: &mut RequestTransaction,
    (chat, name): (Uuid, &str),
    title: &str,
    (starts, rule): (Option<jiff::Timestamp>, Option<&Value>),
    english: bool,
) -> Result<Value, ApiError> {
    let say = |german: &str| crate::english::say(english, german);
    let mut lines = vec![json!({"label": say("Chat"), "text": name})];
    if !title.is_empty() {
        lines.push(json!({"label": say("Titel"), "text": title}));
    }
    let when = match starts {
        Some(at) => day_and_time(tx, at, english).await?,
        None => {
            let group: bool = sqlx::query_scalar("SELECT kind='group' FROM chats WHERE id=$1")
                .bind(chat)
                .fetch_one(tx.connection())
                .await?;
            say(if group {
                "Sofort, und es klingelt bei allen im Chat."
            } else {
                "Sofort, und es klingelt."
            })
        }
    };
    lines.push(json!({"label": say("Beginn"), "text": when}));
    if let Some(rule) = rule {
        lines.push(json!({"label": say("Wiederholung"), "text": repeated(rule, english)}));
    }
    let guests = crate::chat_guests::listed(tx, chat).await?;
    let each = |field: &str| {
        guests
            .iter()
            .filter_map(|guest| guest[field].as_str())
            .collect::<Vec<_>>()
    };
    let (ids, names) = (each("id").join(","), each("name").join(", "));
    if !names.is_empty() {
        lines.push(json!({"label": say("Auch ohne Konto dabei"), "text": names}));
    }
    let (question, body) = match starts {
        Some(_) => (
            format!("Besprechung in „{name}“ ansetzen?"),
            "Die anderen bekommen eine Mitteilung, sofern sie den Chat nicht stumm geschaltet haben. Lumen versucht, den Termin für alle mit Konto einzutragen.",
        ),
        None => (
            format!("Besprechung in „{name}“ jetzt beginnen?"),
            "Ausgenommen ist, wer den Chat stumm geschaltet oder gerade Ruhezeit hat.",
        ),
    };
    Ok(
        json!({"title": say(&question), "body": say(body), "lines": lines, "guests": ids,
        "note": say("Mit deiner Erlaubnis steht die Besprechung in deinem Namen im Chat."),
        "chat": chat, "name": name, "together": true, "window": true,
        "meeting": {"title": title, "starts": starts.map(|at| at.to_string()), "repeat": rule.map(|rule| &rule["repeat"]),
            "recurrence": rule.map(|rule| &rule["recurrence"]), "zone": rule.map(|rule| &rule["timezone"])},
        "notice": {"title": "Eine Besprechung wartet auf deine Erlaubnis", "body": format!("Lumen möchte eine Besprechung in „{name}“ ansetzen{more}. Offen bis {until}; ohne deine Erlaubnis entsteht sie nicht.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and the meeting stands in the chat. Do not set it again",
            "declined": "she declined; no meeting. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; no meeting was set"}}),
    )
}

/// How often a repeating meeting is, the zone its hour is kept in and where it ends, as her card says it.
fn repeated(rule: &Value, english: bool) -> String {
    let say = |german: &str| crate::english::say(english, german);
    let (one, many) = match rule["repeat"].as_str() {
        Some("daily") => ("täglich", "alle {0} Tage"),
        Some("weekly") => ("wöchentlich", "alle {0} Wochen"),
        Some("monthly") => ("monatlich", "alle {0} Monate"),
        _ => ("jährlich", "alle {0} Jahre"),
    };
    let recurrence = &rule["recurrence"];
    let every = recurrence["interval"].as_i64().unwrap_or(1);
    let mut text = if every == 1 {
        say(one)
    } else {
        say(many).replace("{0}", &every.to_string())
    };
    let days: Vec<String> = recurrence["weekdays"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|day| {
            ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"].get(usize::try_from(day.as_i64()?).ok()?)
        })
        .map(|day| say(day))
        .collect();
    if !days.is_empty() {
        text = format!("{text}: {}", days.join(", "));
    }
    if let Some(count) = recurrence["count"].as_i64() {
        text = format!(
            "{text}, {}",
            say("{0} Mal").replace("{0}", &count.to_string())
        );
    }
    if let Some(until) = recurrence["until"]
        .as_str()
        .and_then(|until| until.parse::<jiff::civil::Date>().ok())
    {
        let until = until.strftime("%d.%m.%Y").to_string();
        text = format!("{text}, {}", say("bis {0}").replace("{0}", &until));
    }
    format!("{text} ({})", rule["timezone"].as_str().unwrap_or("UTC"))
}

/// What `cancel` names: `None` for every time still to come, else the day of one.
fn off_day(cancel: &str) -> Result<Option<jiff::civil::Date>, ApiError> {
    match cancel {
        "all" => Ok(None),
        day => day.parse().map(Some).map_err(|_| NO_TIME),
    }
}

/// Calling times of a repeating meeting off, prepared: nothing is called off before her yes.
async fn new_cancel(
    call: &mut ToolCall,
    receipt: Uuid,
    (chat, name): (Uuid, &str),
    (meeting, day): (Uuid, Option<jiff::civil::Date>),
    english: bool,
) -> Result<Value, ApiError> {
    let tx = &mut call.request;
    crate::livekit::load().ok_or(chat_meetings::OFF)?;
    let off = chat_meetings::callable(tx, meeting, day).await?;
    if off.chat != chat {
        return Err(chat_meetings::GONE);
    }
    let say = |german: &str| crate::english::say(english, german);
    let mut lines = vec![json!({"label": say("Chat"), "text": name})];
    if !off.title.is_empty() {
        lines.push(json!({"label": say("Titel"), "text": off.title}));
    }
    let when = match day {
        None if !off.once => say("Alle künftigen"),
        _ => day_and_time(tx, off.at, english).await?,
    };
    lines.push(json!({"label": say("Fällt aus"), "text": when}));
    let question = match day {
        None if !off.once => format!("Alle künftigen Besprechungen in „{name}“ absagen?"),
        _ => format!("Besprechung in „{name}“ an diesem Tag absagen?"),
    };
    let body = if off.once {
        "Die Besprechung verschwindet aus den Kalendern aller im Chat."
    } else {
        "Die anderen bekommen eine Mitteilung, sofern sie den Chat nicht stumm geschaltet haben, und was ausfällt, verschwindet aus den Kalendern."
    };
    let plan = json!({"title": say(&question),
        "body": say(body),
        "lines": lines,
        "note": say("Mit deiner Erlaubnis sagst du in deinem Namen ab."),
        "chat": chat, "name": name, "together": true, "window": true,
        "meeting": {"id": off.series, "cancel": day.map_or_else(|| "all".to_owned(), |day| day.to_string())},
        "notice": {"title": "Eine Absage wartet auf deine Erlaubnis", "body": format!("Lumen möchte in „{name}“ eine Besprechung absagen{more}. Offen bis {until}; ohne deine Erlaubnis findet sie statt.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and these times are called off. Do not call them off again",
            "declined": "she declined; nothing was called off. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nothing was called off"}});
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"cancelled": false, "status": CANCELLING}))
}

/// Her yes to calling times off (`carry`): only while she still may, and the day is still one that can be.
async fn say_off(call: &mut ToolCall, plan: &Value, receipt: Uuid) -> Result<Value, ApiError> {
    let live = crate::livekit::load().ok_or(chat_meetings::OFF)?;
    let shown = &plan["meeting"];
    let id = shown["id"].as_str().and_then(|id| id.parse::<Uuid>().ok());
    let id = id.ok_or_else(invalid)?;
    let day = off_day(shown["cancel"].as_str().ok_or_else(invalid)?)?;
    let tx = &mut call.request;
    let off = chat_meetings::callable(tx, id, day).await?;
    let room = chat_meetings::call_off(tx, &off, day).await?;
    if let Some(room) = room {
        // Who is in the room of a time that is off early is put out; a room that cannot be closed stays until it empties.
        let _ = live.call("DeleteRoom", room, json!({})).await;
    }
    let subject = match off.title.as_str() {
        "" => plan["name"].as_str().unwrap_or_default(),
        title => title,
    };
    let effect = json!({"line": {"what": "Besprechung absagen", "subject": beginning(subject)}});
    crate::tool_approval::effect(tx, receipt, effect).await?;
    Ok(json!({"done": true}))
}

/// A meeting's day and time as her cards say it, in her zone.
async fn day_and_time(
    tx: &mut RequestTransaction,
    at: jiff::Timestamp,
    english: bool,
) -> Result<String, ApiError> {
    let prefs = crate::notification_delivery::settings(tx).await?;
    let zone = jiff::tz::TimeZone::get(prefs.zone()).unwrap_or(jiff::tz::TimeZone::UTC);
    let form = if english {
        "%-d %b %Y, %H:%M %Z"
    } else {
        "%d.%m.%Y, %H:%M %Z"
    };
    Ok(at.to_zoned_datetime(zone).strftime(form).to_string())
}

/// „Ich komme“ or „Ich komme nicht“ to a set meeting of this chat, prepared: nothing is answered before her yes.
async fn new_answer(
    call: &mut ToolCall,
    receipt: Uuid,
    (chat, name): (Uuid, &str),
    (meeting, coming): (Uuid, bool),
    english: bool,
) -> Result<Value, ApiError> {
    let tx = &mut call.request;
    crate::livekit::load().ok_or(chat_meetings::OFF)?;
    let set = chat_meetings::ahead(tx, meeting).await?;
    if set.chat != chat {
        return Err(chat_meetings::GONE);
    }
    let plan = answer_card(tx, name, (meeting, coming), &set, english).await?;
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"answered": false, "status": ANSWERING}))
}

/// The card of an answer: the chat, the meeting's title, day and time, and what her yes does.
async fn answer_card(
    tx: &mut RequestTransaction,
    name: &str,
    (meeting, coming): (Uuid, bool),
    set: &chat_meetings::Ahead,
    english: bool,
) -> Result<Value, ApiError> {
    let say = |german: &str| crate::english::say(english, german);
    let mut lines = vec![json!({"label": say("Chat"), "text": name})];
    if !set.title.is_empty() {
        lines.push(json!({"label": say("Titel"), "text": set.title}));
    }
    let when = day_and_time(tx, set.starts, english).await?;
    lines.push(json!({"label": say("Beginn"), "text": when}));
    let (question, body) = match coming {
        true => (
            "„Ich komme“ antworten?",
            "Alle im Chat sehen deine Antwort. Lumen versucht, den Termin in deinem Kalender einzutragen.",
        ),
        false => (
            "„Ich komme nicht“ antworten?",
            "Alle im Chat sehen deine Antwort. Wer angesetzt hat, bekommt eine Mitteilung, sofern der Chat dort nicht stumm ist. Lumen versucht, den Termin in deinem Kalender in den Papierkorb zu legen.",
        ),
    };
    Ok(
        json!({"title": say(question), "body": say(body), "lines": lines,
        "note": say("Mit deiner Erlaubnis gilt die Antwort in deinem Namen."),
        "chat": set.chat, "name": name, "together": true, "window": true,
        "meeting": {"id": meeting, "coming": coming, "starts": set.starts.to_string()},
        "notice": {"title": "Eine Antwort wartet auf deine Erlaubnis", "body": format!("Lumen möchte in „{name}“ auf eine Besprechung antworten{more}. Offen bis {until}; ohne deine Erlaubnis gilt keine Antwort.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and her answer counts. Do not answer again",
            "declined": "she declined; nothing was answered. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nothing was answered"}}),
    )
}

/// Her yes to an answer (`carry`): to the meeting as she saw it. Moved since, she is asked again.
async fn say_coming(
    call: &mut ToolCall,
    plan: &Value,
    receipt: Uuid,
    renewed: Option<&str>,
) -> Result<Value, ApiError> {
    crate::livekit::load().ok_or(chat_meetings::OFF)?;
    let shown = &plan["meeting"];
    let id = shown["id"].as_str().and_then(|id| id.parse::<Uuid>().ok());
    let id = id.ok_or_else(invalid)?;
    let coming = shown["coming"].as_bool().ok_or_else(invalid)?;
    let starts = shown["starts"]
        .as_str()
        .and_then(|at| at.parse::<jiff::Timestamp>().ok())
        .ok_or_else(invalid)?;
    let tx = &mut call.request;
    let set = chat_meetings::ahead(tx, id).await?;
    let english = crate::english::chosen(tx).await?;
    let name = plan["name"].as_str().unwrap_or_default();
    if set.starts != starts || renewed != plan["renewed"].as_str() {
        let mut now = answer_card(tx, name, (id, coming), &set, english).await?;
        now["renewed"] = now["meeting"]["starts"].clone();
        crate::tool_approval::ask_again(call, &now).await?;
        return Err(chat_meetings::MOVED);
    }
    let held = chat_meetings::answer(tx, id, coming, starts).await?;
    let what = if coming {
        "Ich komme"
    } else {
        "Ich komme nicht"
    };
    let subject = match set.title.as_str() {
        "" => name,
        title => title,
    };
    let mut effect = json!({"line": {"what": what, "subject": beginning(subject)}});
    let mut result = json!({"done": true});
    if !held {
        let notice = crate::english::say(
            english,
            "Deine Antwort gilt. Der Kalendereintrag hat nicht geklappt.",
        );
        effect["notice"] = json!(notice);
        result["notice"] = json!(notice);
    }
    crate::tool_approval::effect(tx, receipt, effect).await?;
    Ok(result)
}

/// A new group, prepared: who is meant is settled here and never guessed, and the card binds their ids. Nothing of it
/// exists before her yes (`make_group`), which makes it as by hand under the id of this receipt, so that the run can be
/// told that id with her yes.
async fn new_group(
    call: &mut ToolCall,
    receipt: Uuid,
    group: NewGroup,
    bound: bool,
) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or_else(invalid)?;
    let tx = &mut call.request;
    let name = chat::title(&group.name)?;
    let text = group.text.as_deref().map(chat::written).transpose()?;
    let known = chat::accounts(tx).await?;
    let me = tx.session.id;
    let (mut people, mut open) = (Vec::new(), Vec::new());
    for wanted in &group.people {
        match meant(wanted.trim(), &known, me) {
            Ok(Some(person)) if !people.contains(&person) => people.push(person),
            Ok(_) => {}
            Err(could) => open.push((wanted.trim(), could)),
        }
    }
    if !open.is_empty() {
        // For the model, which others may read along: her other chats only where nobody does.
        let readers = project_chat::readers(tx, task).await?;
        let told = told_apart(tx, &known, me, false).await?;
        return Err(not_meant(&open, &known, &told, me, readers));
    }
    if people.is_empty() {
        return Err(NOBODY);
    }
    let english = crate::english::chosen(tx).await?;
    let say = |german: &str| crate::english::say(english, german);
    let told = told_apart(tx, &known, me, english).await?;
    // One line each, whatever an account calls itself: a name must not look like more people or a message.
    let listed: Vec<String> = people
        .iter()
        .map(|person| {
            let name = known[person].split_whitespace().collect::<Vec<_>>();
            match told.get(person) {
                Some(apart) => format!("{} ({apart})", name.join(" ")),
                None => name.join(" "),
            }
        })
        .collect();
    let mut body = format!("{}\n{}", say("Mit dir in der Gruppe:"), listed.join("\n"));
    if let Some(text) = &text {
        body += &format!("\n\n{}\n{text}", say("Erste Nachricht:"));
    }
    let note = match text {
        Some(_) => {
            "Mit deiner Erlaubnis entsteht die Gruppe mit genau diesen Personen, und du verwaltest sie. Die erste Nachricht steht dort in deinem Namen, als von Lumen geschrieben."
        }
        None => {
            "Mit deiner Erlaubnis entsteht die Gruppe mit genau diesen Personen, und du verwaltest sie."
        }
    };
    let people: Vec<Value> = people
        .iter()
        .map(|person| json!({"id": person, "name": known[person]}))
        .collect();
    let more = match bound {
        true => "This question stands in a chat, so this run reaches only that chat: more in the new group she asks for from her own conversation, or in the chat as a question only for herself".to_owned(),
        false => "What more should happen there goes with lumen_chat_write and that id, and she is asked for each".to_owned(),
    };
    let plan = json!({"title": say(&format!("Gruppe „{name}“ anlegen?")), "body": body, "note": say(note),
        "window": true, "group": {"name": name, "people": people, "text": text},
        "notice": {"title": "Eine Gruppe wartet auf deine Erlaubnis", "body": format!("Lumen möchte die Gruppe „{name}“ anlegen{more}. Offen bis {until}; ohne deine Erlaubnis entsteht sie nicht. Sieh dir die Personen im Chat oder im Auftrag an.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": format!("she allowed it and the group has been created with these people; its chat id is {receipt}. {more}. Do not create it again"),
            "declined": "she declined; no group was created. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; no group was created"}});
    crate::tool_approval::ask(call, receipt, &plan).await?;
    Ok(json!({"created": false, "status": CREATING}))
}

/// A name as it is compared: its words, whatever their case and the spaces between them.
fn words(name: &str) -> Vec<String> {
    name.to_lowercase()
        .split_whitespace()
        .map(str::to_owned)
        .collect()
}

/// The account `wanted` names, by its id or by exactly its name; `None`: her own, she is in the group anyway. Her name
/// counts like any other: beside a namesake nothing is taken, and it is not left out where somebody else's name holds it
/// too ("Anna" beside "Anna Weber"). Nothing else is guessed. `Err`: the accounts it could be, else those that share a
/// word with it, else all others.
fn meant(wanted: &str, known: &HashMap<Uuid, String>, me: Uuid) -> Result<Option<Uuid>, Vec<Uuid>> {
    if let Some(person) = wanted.parse().ok().filter(|id| known.contains_key(id)) {
        return Ok((person != me).then_some(person));
    }
    let wanted = words(wanted);
    let named: Vec<Uuid> = known
        .iter()
        .filter(|(_, name)| words(name) == wanted)
        .map(|(id, _)| *id)
        .collect();
    match named[..] {
        [person] if person != me => Ok(Some(person)),
        // Her own: nothing on a card would show that somebody else was meant.
        [_] => {
            let holding: Vec<Uuid> = known
                .iter()
                .filter(|(_, name)| {
                    let name = words(name);
                    wanted.iter().all(|word| name.contains(word))
                })
                .map(|(id, _)| *id)
                .collect();
            match holding.len() {
                1 => Ok(None),
                _ => Err(holding),
            }
        }
        [] => {
            let others = || known.iter().filter(|(id, _)| **id != me);
            let near: Vec<Uuid> = others()
                .filter(|(_, name)| words(name).iter().any(|word| wanted.contains(word)))
                .map(|(id, _)| *id)
                .collect();
            Err(match near.is_empty() {
                true => others().map(|(id, _)| *id).collect(),
                false => near,
            })
        }
        _ => Err(named),
    }
}

/// What tells an account apart where its name can be read as another's, hers included: the same name, or one that holds
/// all its words ("Dora" beside "Dora Weber"). The chats she shares with it, as she sees them, and where that is the same
/// for two of one name, the end of the account's id. No mail address: the chat shows none.
async fn told_apart(
    tx: &mut RequestTransaction,
    known: &HashMap<Uuid, String>,
    me: Uuid,
    english: bool,
) -> Result<HashMap<Uuid, String>, ApiError> {
    let named: HashMap<Uuid, Vec<String>> =
        known.iter().map(|(id, name)| (*id, words(name))).collect();
    let ids: Vec<Uuid> = named
        .iter()
        .filter(|(id, name)| {
            **id != me
                && named.iter().any(|(other, longer)| {
                    other != *id && name.iter().all(|word| longer.contains(word))
                })
        })
        .map(|(id, _)| *id)
        .collect();
    let rows: Vec<(Uuid, Option<String>)> = sqlx::query_as("SELECT o.user_id,CASE WHEN c.kind='group' THEN c.name END FROM chat_members me JOIN chat_members o ON o.chat_id=me.chat_id JOIN chats c ON c.id=me.chat_id WHERE me.user_id=lumen_uid() AND o.user_id=ANY($1) ORDER BY lower(c.name),c.id")
        .bind(&ids)
        .fetch_all(tx.connection())
        .await?;
    let say = |german: &str| crate::english::say(english, german);
    let mut chats: HashMap<Uuid, Vec<String>> = HashMap::new();
    for (id, group) in rows {
        let chat = group.unwrap_or_else(|| say("Chat zu zweit"));
        chats.entry(id).or_default().push(chat);
    }
    let shared = |id: &Uuid| match chats.get(id) {
        Some(chats) => chats.join(", "),
        None => say("kein gemeinsamer Chat"),
    };
    Ok(ids
        .iter()
        .map(|id| {
            let mine = shared(id);
            let twice = ids
                .iter()
                .any(|other| other != id && named[other] == named[id] && shared(other) == mine);
            let end = id.simple().to_string().split_off(28);
            let apart = match twice {
                true => format!("{mine} · …{end}"),
                false => mine,
            };
            (*id, apart)
        })
        .collect())
}

/// Why nothing was asked, with who each unclear name could be; an account that another name can be read as with its id.
/// Where others read along it names none of her chats, and where somebody without an account does, no account at all.
fn not_meant(
    open: &[(&str, Vec<Uuid>)],
    known: &HashMap<Uuid, String>,
    told: &HashMap<Uuid, String>,
    me: Uuid,
    readers: Readers,
) -> ApiError {
    let guests = matches!(readers, Readers::Guests(_));
    let mut names = String::new();
    for (number, (wanted, could)) in open.iter().enumerate() {
        // as far as one message to the model holds (`api::carried`); every part counts, in bytes.
        if names.len() > 1500 {
            names += &format!(" +{}", open.len() - number);
            break;
        }
        names += &format!(" „{}“", beginning(wanted));
        if guests {
            continue;
        }
        let mut could = could.clone();
        could.sort_by_key(|id| (known[id].to_lowercase(), *id));
        let mut separator = " → ";
        for (index, id) in could.iter().enumerate() {
            let entry = match told.get(id) {
                _ if *id == me => format!("{} [sie selbst, ist schon dabei]", known[id]),
                Some(apart) if readers == Readers::Nobody => {
                    format!("{} [id {id}; {apart}]", known[id])
                }
                Some(_) => format!("{} [id {id}]", known[id]),
                None => known[id].clone(),
            };
            if names.len() + entry.len() > 1500 {
                names += &format!("{separator}+{}", could.len() - index);
                break;
            }
            names += separator;
            names += &entry;
            separator = ", ";
        }
        names += ";";
    }
    let said = match guests {
        true => format!(
            "Nichts vorgelegt. Rate nicht: Hier liest jemand ohne Konto mit, darum stehen hier keine Namen. Sag ihr, sie soll die Person mit genauem Namen nennen oder es mit „Nur ich“ sagen. Nicht genau eine Person dieses Servers:{names}"
        ),
        false => format!(
            "Nichts vorgelegt. Rate nicht: Nimm den genauen Namen, wo klar ist, wen sie meint, sonst frag sie. Rufe es dann noch einmal auf, bei zweien gleichen Namens mit der id. Nicht genau eine Person dieses Servers:{names}"
        ),
    };
    crate::api::carried(StatusCode::UNPROCESSABLE_ENTITY, &said, UNCLEAR_PEOPLE)
}

/// Her yes to a new group: made as by hand (`chat::group`) under the receipt's id with exactly the people on the card,
/// and the first message like any she allows. Where one of them has no active account any more, nothing is made and
/// the card says who.
async fn make_group(call: &mut ToolCall, plan: &Value, receipt: Uuid) -> Result<(), ApiError> {
    let group = &plan["group"];
    let name = group["name"].as_str().ok_or_else(invalid)?;
    let known = chat::accounts(&mut call.request).await?;
    let (mut people, mut gone) = (Vec::new(), Vec::new());
    for person in group["people"].as_array().ok_or_else(invalid)? {
        let id: Uuid = person["id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or_else(invalid)?;
        match known.contains_key(&id) {
            true => people.push(id),
            false => gone.push(person["name"].as_str().unwrap_or_default()),
        }
    }
    if !gone.is_empty() {
        let english = crate::english::chosen(&mut call.request).await?;
        let say = |german: &str| crate::english::say(english, german);
        let mut now = plan.clone();
        let gone = gone.join(", ");
        now["lines"] = json!([{"label": say("Nicht angelegt"), "text": format!("{gone}: {}", say("kein aktives Konto mehr"))}]);
        // "Not now" may be all that is left to her: the run then hears why.
        now["outcome"]["declined"] = json!(format!(
            "she declined; no group was created: when she had allowed it, there was no active account any more for {gone}. You may offer her the group without them; prepare it only if she wants it"
        ));
        crate::tool_approval::ask_again(call, &now).await?;
        return Err(PERSON_GONE);
    }
    let tx = &mut call.request;
    chat::group(tx, receipt, name, "house", people).await?;
    if let Some(text) = group["text"].as_str() {
        // A key of its own: a message under the receipt's is what her yes did (`chat::taken_back`), and withdrawing
        // it would read as if the group were taken back.
        let key = Uuid::new_v5(&receipt, b"first message");
        chat::deliver(tx, receipt, &json!({"body": text}), key).await?;
    }
    crate::tool_approval::effect(
        tx,
        receipt,
        json!({"line": {"what": "Gruppe anlegen", "subject": name}}),
    )
    .await
}

/// Completes the card of a message Lumen wants to send in her name: its question, and what it adds (the message it
/// answers, the file, who reads along without an account), as lines. Done again at her yes: with somebody else reading
/// by then it is another question.
pub(crate) async fn name_guests(
    tx: &mut RequestTransaction,
    chat: Uuid,
    plan: &mut Value,
    english: bool,
) -> Result<(), ApiError> {
    // No guest sees minutes, the answer to the note of a meeting (`lumen_guest_view`).
    let minutes: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM chat_messages WHERE id=$1::text::uuid AND note='meeting')",
    )
    .bind(plan["reply"].as_str())
    .fetch_one(tx.connection())
    .await?;
    let guests = match minutes {
        true => Vec::new(),
        false => crate::chat_guests::listed(tx, chat).await?,
    };
    let each = |field: &str| {
        guests
            .iter()
            .filter_map(|guest| guest[field].as_str())
            .collect::<Vec<_>>()
    };
    let (ids, names) = (each("id"), each("name"));
    let say = |german: &str| crate::english::say(english, german);
    let name = plan["name"].as_str().unwrap_or_default();
    plan["title"] = json!(say(&format!("Nachricht in „{name}“ senden?")));
    plan["guests"] = json!(ids.join(","));
    let mut lines = Vec::new();
    if plan["place"].is_object() {
        lines.push(plan["place"].clone());
    }
    if let Some(quote) = plan["quote"].as_str() {
        lines.push(json!({"label": say("Antwort auf"), "text": quote}));
    }
    if let Some(file) = plan["file"]["name"].as_str() {
        lines.push(json!({"label": say("Datei"), "text": file}));
    }
    if !names.is_empty() {
        lines.push(json!({"label": say("Ohne Konto liest mit"), "text": names.join(", ")}));
    }
    plan["lines"] = json!(lines);
    Ok(())
}

/// Her yes to what she was shown (`tool::carry`, in the transaction of her answer): the message is sent, the guest let in,
/// the messages marked or the group made, whichever this call is (`text`, `guest`, `mark`, `group`) and exactly as the plan says it. A card that is
/// asked again (who reads along changed since she looked) is not carried out: the tool asks her once more
/// (`tool_approval::ask_again`) and the answer is refused.
async fn carry(call: &mut ToolCall) -> Result<Value, ApiError> {
    let Yes {
        plan,
        receipt,
        renewed,
    } = call.yes().cloned().ok_or_else(invalid)?;
    let Writing {
        text,
        mark,
        guest,
        group,
        meeting,
        ..
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let tx = &mut call.request;
    match (
        text.is_some(),
        mark.is_some(),
        guest.is_some(),
        group.is_some(),
        meeting.is_some(),
    ) {
        (true, false, false, false, false) => {
            let chat = plan["chat"].as_str().ok_or_else(invalid)?;
            let chat = chat.parse().map_err(|_| invalid())?;
            // Only to the readers she saw: who reads along is asked again, and a yes to an older card sends nothing.
            let mut now = plan.clone();
            let english = crate::english::chosen(tx).await?;
            name_guests(tx, chat, &mut now, english).await?;
            if now["guests"].as_str() != Some(plan["guests"].as_str().unwrap_or_default())
                || renewed.as_deref() != plan["renewed"].as_str()
            {
                now["renewed"] = now["guests"].clone();
                crate::tool_approval::ask_again(call, &now).await?;
                return Err(READERS_CHANGED);
            }
            chat::deliver(tx, chat, &plan, receipt).await?;
            let line = json!({"what": "Nachricht senden", "subject": beginning(plan["body"].as_str().unwrap_or_default())});
            crate::tool_approval::effect(tx, receipt, json!({"line": line})).await?;
        }
        (false, false, true, false, false) => {
            // Who she saw a preview for, let in with her yes; only in the browser, as on the chat page.
            if tx.session.device != crate::access::Device::Browser {
                return Err(Error::Scope.into());
            }
            let chat = plan["guest_chat"].as_str().ok_or_else(invalid)?;
            let chat = chat.parse().map_err(|_| invalid())?;
            let guest = plan["guest"].as_str().ok_or_else(invalid)?;
            let since = plan["since"].as_i64().ok_or_else(invalid)?;
            crate::chat_guests::add(tx, chat, guest, since).await?;
            crate::tool_approval::effect(
                tx,
                receipt,
                json!({"line": {"what": "Gast einladen", "subject": guest}}),
            )
            .await?;
        }
        (false, true, false, false, false) => chat_marks::set(tx, &plan, receipt).await?,
        (false, false, false, true, false) => make_group(call, &plan, receipt).await?,
        (false, false, false, false, true) if plan["meeting"]["cancel"].is_string() => {
            return say_off(call, &plan, receipt).await;
        }
        (false, false, false, false, true) if plan["meeting"]["id"].is_string() => {
            return say_coming(call, &plan, receipt, renewed.as_deref()).await;
        }
        (false, false, false, false, true) => {
            crate::livekit::load().ok_or(chat_meetings::OFF)?;
            let chat = plan["chat"].as_str().and_then(|id| id.parse().ok());
            let chat = chat.ok_or_else(invalid)?;
            let title = plan["meeting"]["title"].as_str().ok_or_else(invalid)?;
            let starts = plan["meeting"]["starts"].as_str();
            let starts = starts
                .map(|at| at.parse().map_err(|_| invalid()))
                .transpose()?;
            // The rule as her card said it, from the first time it named.
            let repeat = plan["meeting"]["repeat"].as_str();
            let rule = match (repeat, starts) {
                (Some(repeat), Some(at)) => {
                    let zone = plan["meeting"]["zone"].as_str().ok_or_else(invalid)?;
                    let recurrence = Some(plan["meeting"]["recurrence"].clone());
                    Some(chat_meetings::rule(at, repeat, recurrence, zone)?.0)
                }
                _ => None,
            };
            // Only with the company she saw, as a message goes only to the readers she saw.
            let english = crate::english::chosen(tx).await?;
            let name = plan["name"].as_str().unwrap_or_default();
            let set = (starts, rule.as_ref());
            let mut now = meeting_card(tx, (chat, name), title, set, english).await?;
            if now["guests"] != plan["guests"] || renewed.as_deref() != plan["renewed"].as_str() {
                now["renewed"] = now["guests"].clone();
                crate::tool_approval::ask_again(call, &now).await?;
                return Err(COMPANY_CHANGED);
            }
            // One that somebody began meanwhile is not hers: nothing is written, and her card stays.
            let (_, already, failed) =
                chat_meetings::open(tx, chat, title, set, Some(receipt)).await?;
            if already {
                return Err(ALREADY_ON);
            }
            let what = match starts {
                Some(_) => "Besprechung ansetzen",
                None => "Besprechung beginnen",
            };
            let subject = match title {
                "" => plan["name"].as_str().unwrap_or_default(),
                title => title,
            };
            let mut effect = json!({"line": {"what": what, "subject": beginning(subject)}});
            let mut result = json!({"done": true});
            // Only her own receipt and the answer to her Yes carry the names.
            if !failed.is_empty() {
                let notice = crate::english::say(english, "Die Einladung ist im Chat angekommen. Bei {0} hat der Kalendereintrag nicht geklappt.")
                    .replace("{0}", &failed.join(", "));
                effect["notice"] = json!(notice);
                result["notice"] = json!(notice);
            }
            crate::tool_approval::effect(tx, receipt, effect).await?;
            return Ok(result);
        }
        _ => return Err(invalid()),
    }
    Ok(json!({"done": true}))
}

/// The beginning of a text, for one line: of the words that were sent, or of a name that was asked for.
fn beginning(text: &str) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    match flat.char_indices().nth(40) {
        Some((end, _)) => format!("{}…", &flat[..end]),
        None => flat,
    }
}

const INVITING: &str = "Not invited yet: the person is asked to allow exactly this, with what the guest will see. The run waits and you learn the outcome when it goes on. Do not make this call again. The link is shown to her in the info of the chat; you never get it.";

/// What she is shown before her yes: who is let in, everything they will see, and what they will not. Every sentence of the
/// program is said in her language; the words of the messages are as they were written.
fn invitation(chat: Uuid, name: &str, seen: &Value, english: bool) -> Value {
    let say = |german: &str| crate::english::say(english, german);
    let (guest, today) = (
        seen["name"].as_str().unwrap_or_default(),
        seen["today"].as_str().unwrap_or_default(),
    );
    let messages = seen["view"]["messages"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let mut body = format!(
        "{}\n\n{}\n",
        say(&format!(
            "{guest} liest ab heute ({today}) mit und kann schreiben, ohne Konto."
        )),
        match messages.len() {
            0 => say("Von heute steht noch nichts da."),
            1 => say("1 Nachricht von heute:"),
            many => say(&format!("{many} Nachrichten von heute:")),
        }
    );
    // Every message whole: what the guest will read is what she allows.
    for message in &messages {
        // A voice message is read as what was said in it.
        let text = message["said"].as_str().or(message["text"].as_str());
        let text = text.unwrap_or_default();
        let file = message["file"]["name"]
            .as_str()
            .map(|file| format!(" [{}: {file}]", say("Datei")))
            .unwrap_or_default();
        let from = message["from"].as_str().unwrap_or_default();
        body += &format!("{from}: {}{file}\n", text.replace('\n', " "));
    }
    body += &format!(
        "\n{}",
        say("Nicht zu sehen: Früheres, andere Chats, Aufgaben, Kalender, Drive.")
    );
    json!({"title": say(&format!("{guest} als Gast in „{name}“ einladen?")), "body": body,
        "note": say("Der Link gilt ohne Konto. Er steht danach im Chat unter Info."),
        "notice": {"title": "Eine Einladung wartet auf deine Erlaubnis", "body": format!("Lumen möchte einen Gast in „{name}“ einladen{more}. Offen bis {until}; ohne deine Erlaubnis kommt niemand dazu. Sieh dir im Auftrag in Lumen im Browser an, was der Gast sehen würde.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and the guest is invited. The link is shown to her in the info of the chat; you do not have it",
            "declined": "she declined; nobody was invited. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nobody was invited"},
        "name": name, "guest_chat": chat, "guest": guest, "since": seen["since"]})
}

/// Where others read along, only what every one of them can read, guests too (`lumen_chat_common`, migration 473):
/// the numbers as a set, and the number they begin after, for the index.
// a gap inside the set is walked row by row (about 1 s for 150 000 rows); bound the reads span by span, as
// `chat::by_spans` does, once long absences make that matter.
async fn floor(
    tx: &mut RequestTransaction,
    bound: Option<Uuid>,
) -> Result<(i64, String), ApiError> {
    let Some(chat) = bound else {
        return Ok((0, "{(,)}".into()));
    };
    Ok(sqlx::query_as(
        "SELECT coalesce(lower(seen)-1,0),seen::text FROM lumen_chat_common($1) AS seen",
    )
    .bind(chat)
    .fetch_one(tx.connection())
    .await?)
}

/// Puts names where the rows of the database have accounts.
fn named(row: &mut Value, known: &HashMap<Uuid, String>, me: Uuid) {
    let Some(row) = row.as_object_mut() else {
        return;
    };
    for (stored, shown) in [
        ("sender", "from"),
        ("about", "concerns"),
        ("forwarded_from", "forwarded_from"),
    ] {
        let Some(id) = row
            .remove(stored)
            .and_then(|id| id.as_str()?.parse::<Uuid>().ok())
        else {
            continue;
        };
        let name = known.get(&id).map_or("a former account", String::as_str);
        row.insert(shown.into(), json!(name));
        if stored == "sender" && id == me {
            row.insert("own".into(), json!(true));
        }
    }
}

/// How an answer to her shows where a statement comes from: a tap on the link opens that message (`answer.tsx`).
fn sources(chat: &str) -> String {
    format!(
        "In your answer to her, say where a statement comes from: put the link [n](/?app=chat&chat={chat}&message=n) behind it, with n the number of that message. A line with spoken:true was said in a meeting and is no message: name who said it and when (its `at` as [mm:ss], minutes and seconds from the first line of its meeting) and put the same link behind it with its number: it opens the transcript at that line. Not in a message you send. What the messages do not say (who did it, when, how much) you do not write as if they did: put the word for \"unsure\" before it, in her language, and name who can clear it up. If she then says who it was, write the sentence again with it, and if it holds beyond this answer, remember it (skill lumen-memory)."
    )
}

/// Whether this run was asked from this chat, alone or with the others reading along. Only such a run reads there
/// what its sender closed to Lumen.
async fn asked_in(
    tx: &mut RequestTransaction,
    task: Option<Uuid>,
    chat: Uuid,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(concat!(
        "SELECT EXISTS(SELECT 1 FROM chat_runs WHERE task_id=lumen_root($1) AND chat_id=$2) AND ",
        asked_here!("lumen_root($1)", "$2")
    ))
    .bind(task)
    .bind(chat)
    .fetch_one(tx.connection())
    .await?)
}

/// The one judgement of a run reading what a message lets be read, for the reading itself and for every later look
/// at its receipt (`still_lent`): her membership, the message still letting it be read, nobody reading the run along
/// who does not see it, and what is closed to Lumen only in a run asked from that chat. With it whose word it is.
pub(crate) async fn lent_item(
    tx: &mut RequestTransaction,
    task: Option<Uuid>,
    chat: Uuid,
    number: i64,
    item: i64,
) -> Result<(Uuid, chat_links::Key, Value), ApiError> {
    let (bound, readers) = reach(tx, task).await?;
    if bound.is_some_and(|bound| bound != chat) {
        return Err(ELSEWHERE);
    }
    chat::room(tx, chat).await?;
    if !readers.may_read_lent() {
        return Err(NOT_LENT);
    }
    let (_, seen) = floor(tx, bound).await?;
    // The file a message carries stands after its references; every other item is one of them.
    let of = if item == chat_links::ATTACHED {
        "SELECT id,'attachment',(file->>'id')::uuid FROM chat_messages WHERE chat_id=$1 AND seq=$2 AND file IS NOT NULL AND $3::bigint IS NOT NULL AND seq<@$4::int8multirange AND lumen_chat_all_saw($5,seq,(file->>'opened')::timestamptz)"
    } else {
        "SELECT m.id,l.kind,l.resource_id FROM chat_links l JOIN chat_messages m ON m.id=l.message_id WHERE m.chat_id=$1 AND m.seq=$2 AND l.how='shared' AND l.position=$3::bigint-1 AND m.seq<@$4::int8multirange AND lumen_chat_all_saw($5,m.seq,l.opened)"
    };
    let (message, kind, id): (Uuid, String, Uuid) = sqlx::query_as(of)
        .bind(chat)
        .bind(number)
        .bind(item)
        .bind(&seen)
        .bind(bound)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NOT_LENT)?;
    let key = (kind, id);
    let (sender, thing) = chat_links::lent(tx, chat, message, &key)
        .await?
        .ok_or(NOT_LENT)?;
    if thing["locked"] == true && !asked_in(tx, task, chat).await? {
        return Err(NOT_LENT);
    }
    Ok((sender, key, thing))
}

/// What a receipt of `lumen_chat_read` keeps as its source when it read one thing a message lets be read: the place,
/// not the thing, which she may have no right to (`proposal_sources`).
pub(crate) const LENT_SOURCE: &str = "lent:";

pub(crate) fn lent_source(result: &Value) -> Option<String> {
    let (chat, number, item) = (
        result["chat"].as_str()?,
        result["number"].as_i64()?,
        result["item"].as_i64()?,
    );
    Some(format!("{LENT_SOURCE}{chat}:{number}:{item}"))
}

/// Whether `task` could read that place now. A later change of the thing is meant to be read, so no revision stands
/// with it; ended, taken back or closed to this run it is a source gone.
pub(crate) async fn still_lent(
    tx: &mut RequestTransaction,
    task: Uuid,
    place: &str,
) -> Result<(), ApiError> {
    let mut parts = place.split(':');
    let (Some(chat), Some(number), Some(item)) = (
        parts.next().and_then(|part| part.parse().ok()),
        parts.next().and_then(|part| part.parse().ok()),
        parts.next().and_then(|part| part.parse().ok()),
    ) else {
        return Err(invalid());
    };
    lent_item(tx, Some(task), chat, number, item).await?;
    Ok(())
}

async fn read(
    tx: &mut RequestTransaction,
    arguments: Value,
    task: Option<Uuid>,
    bound: Option<Uuid>,
    guests: bool,
    elsewhere: &mut Option<(Uuid, chat_links::Key)>,
) -> Result<Value, ApiError> {
    let Reading {
        chat,
        query,
        before,
        number,
        item,
        offset,
    } = serde_json::from_value(arguments).map_err(|_| invalid())?;
    if chat.is_some_and(|chat| bound.is_some_and(|bound| bound != chat)) {
        return Err(ELSEWHERE);
    }
    let chat = chat.or(bound);
    if item.is_some() || offset.is_some() {
        let (Some(chat), Some(number), Some(item), None, None) =
            (chat, number, item, &query, before)
        else {
            return Err(invalid());
        };
        let (sender, key, thing) = lent_item(tx, task, chat, number, item).await?;
        // Only a file comes in portions; anything else would be answered whole again.
        if offset.is_some_and(|offset| offset > 0) && chat_links::told(&key.0) != "file" {
            return Err(invalid());
        }
        if thing["text"].is_null() {
            *elsewhere = Some((sender, key.clone()));
        }
        let mut found = json!({"chat": chat, "number": number, "item": item, "kind": chat_links::told(&key.0), "title": thing["title"],
            "fields": thing["fields"], "text": thing["text"], "updated": thing["updated"], "things": [key.1]});
        // A note this run may change there is named, for `lumen_notes_read` and `lumen_notes_propose_edit`.
        if key.0 == "note"
            && let Some(task) = task
            && crate::chat_note::writable_in_run(tx, task, key.1).await?
        {
            found["id"] = json!(key.1);
            found["writable"] =
                json!("lumen_notes_read, then lumen_notes_propose_edit with this id");
        }
        return Ok(found);
    }
    if let Some(chat) = chat {
        chat::room(tx, chat).await?;
    }
    let thread: Option<i64> = match number {
        None => None,
        Some(number) => {
            let (Some(chat), None) = (chat, &query) else {
                return Err(invalid());
            };
            Some(
                sqlx::query_scalar(
                    "SELECT coalesce(thread,seq) FROM chat_messages WHERE chat_id=$1 AND seq=$2",
                )
                .bind(chat)
                .bind(number)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(chat::NO_MESSAGE)?,
            )
        }
    };
    // A guest sees neither what was said in a meeting, nor minutes, nor marks: where one reads along they are
    // left out.
    let (floor, seen) = floor(tx, bound).await?;
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    if let Some(query) = query {
        let query = query.trim();
        if query.is_empty() || query.chars().count() > 200 {
            return Err(invalid());
        }
        // a substring search over her messages; a text index once chats get long.
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT chat_id,row FROM (SELECT m.chat_id,m.seq,jsonb_strip_nulls(jsonb_build_object('chat',m.chat_id,'number',m.seq,'sender',m.sender_id,'time',m.created,'text',left(lumen_chat_words(m),500),'voice_seconds',m.voice,'thread',m.thread,'mark',k.label)) AS row FROM chat_messages m LEFT JOIN chat_marks k ON k.message_id=m.id AND m.withdrawn IS NULL AND NOT $4 AND lumen_chat_all_saw($6,m.seq,k.created) WHERE ($2::uuid IS NULL OR m.chat_id=$2) AND m.seq>$3 AND m.seq<@$5::int8multirange AND m.note IS NULL AND (position(lower($1) in lower(lumen_chat_words(m)))>0 OR position(lower($1) in lower(k.label))>0) AND NOT ($4 AND EXISTS(SELECT 1 FROM chat_messages n WHERE n.id=m.reply_to AND n.note='meeting')) UNION ALL SELECT l.chat_id,l.seq,jsonb_build_object('chat',l.chat_id,'number',l.seq,'from',l.speaker,'time',l.said,'text',left(l.words,500),'spoken',true,'at',(SELECT lpad((floor(x/60))::int::text,2,'0')||':'||lpad((floor(x)::int%60)::text,2,'0') FROM (SELECT extract(epoch FROM l.said-min(f.said)) AS x FROM meeting_lines f WHERE f.meeting_id=l.meeting_id) t)) FROM meeting_lines l WHERE NOT $4 AND ($2::uuid IS NULL OR l.chat_id=$2) AND l.seq>$3 AND l.seq<@$5::int8multirange AND position(lower($1) in lower(l.words))>0) t ORDER BY seq DESC LIMIT 30")
            .bind(query)
            .bind(chat)
            .bind(floor)
            .bind(guests)
            .bind(&seen)
            .bind(bound)
            .fetch_all(tx.connection())
            .await?;
        // The same search in the files and things the messages let be read (`chat_links::found`); nothing where
        // somebody without an account reads along.
        let inside = if guests {
            Vec::new()
        } else {
            let from: Option<Uuid> = sqlx::query_scalar(concat!(
                "SELECT chat_id FROM chat_runs r WHERE r.task_id=lumen_root($1) AND ",
                asked_here!("r.task_id", "r.chat_id")
            ))
            .bind(task)
            .fetch_optional(tx.connection())
            .await?;
            let look = chat_links::Inside {
                words: query,
                chat,
                person: None,
                from: None,
                to: None,
                after: floor,
                only: Some(&seen),
                along: bound,
                below: None,
                lumen: Some(from),
            };
            chat_links::found(tx, &look, 30).await?
        };
        let mut rows = rows;
        for hit in inside {
            let at = match rows.iter().position(|row| row.1.0["number"] == hit.seq) {
                Some(at) => at,
                None => {
                    rows.push((hit.chat, SqlJson(json!({"chat": hit.chat, "number": hit.seq, "sender": hit.sender, "time": hit.created}))));
                    rows.len() - 1
                }
            };
            for field in ["item", "kind", "title", "things"] {
                rows[at].1.0[field] = hit.found[field].clone();
            }
        }
        rows.sort_by_key(|row| std::cmp::Reverse(row.1.0["number"].as_i64()));
        rows.truncate(30);
        let mut names = HashMap::new();
        let mut hits = Vec::new();
        for (chat, SqlJson(mut row)) in rows {
            if let Entry::Vacant(slot) = names.entry(chat) {
                slot.insert(chat::called(tx, chat, &known).await?);
            }
            row["chat_name"] = json!(names[&chat]);
            named(&mut row, &known, me);
            hits.push(row);
        }
        let mut result = json!({"hits": hits});
        if !result["hits"].as_array().is_some_and(Vec::is_empty) {
            result["sources"] = json!(sources("<chat>"));
        }
        return Ok(result);
    }
    let Some(chat) = chat else {
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as(concat!("SELECT c.id,jsonb_build_object('chat',c.id,'kind',c.kind,'members',(SELECT jsonb_agg(o.user_id ORDER BY o.joined,o.user_id) FROM chat_members o WHERE o.chat_id=c.id),'unread',",chat::unread_sql!(),",'last_message',(SELECT max(x.created) FROM chat_messages x WHERE x.chat_id=c.id)) FROM chat_members me JOIN chats c ON c.id=me.chat_id WHERE me.user_id=lumen_uid() ORDER BY (SELECT max(x.seq) FROM chat_messages x WHERE x.chat_id=c.id) DESC NULLS LAST,c.id LIMIT 100"))
            .fetch_all(tx.connection())
            .await?;
        let mut chats = Vec::new();
        for (chat, SqlJson(mut row)) in rows {
            row["name"] = json!(chat::called(tx, chat, &known).await?);
            let members = chat::only(row["members"].as_array().into_iter().flatten(), &known);
            row["members"] = members.values().cloned().collect();
            chats.push(row);
        }
        return Ok(json!({"chats": chats}));
    };
    // What was said in the meetings of the chat stands among its messages, in one order of numbers.
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT row FROM (SELECT m.seq,jsonb_strip_nulls(jsonb_build_object('number',m.seq,'sender',m.sender_id,'time',m.created,'text',CASE WHEN m.note IS DISTINCT FROM 'meeting' THEN lumen_chat_words(m) END,'file',m.file->>'name','voice_seconds',m.voice,'transcript',CASE WHEN m.voice IS NOT NULL THEN nullif(lumen_chat_said(m)-'text','{}'::jsonb) END,'references',nullif(m.links,0),'answers_number',q.seq,'thread',m.thread,'by_lumen',CASE WHEN m.lumen THEN true END,'forwarded_from',CASE WHEN m.withdrawn IS NULL THEN m.forwarded->'sender' END,'edited',CASE WHEN m.edited IS NOT NULL THEN true END,'withdrawn',CASE WHEN m.withdrawn IS NOT NULL THEN true END,'event',m.note,'about',m.about,'mark',CASE WHEN m.withdrawn IS NULL THEN k.label END)) AS row FROM chat_messages m LEFT JOIN chat_messages q ON q.id=m.reply_to AND q.seq>$3 AND q.seq<@$6::int8multirange LEFT JOIN chat_marks k ON k.message_id=m.id AND NOT $4 AND lumen_chat_all_saw($7,m.seq,k.created) WHERE m.chat_id=$1 AND m.seq<$2 AND m.seq>$3 AND m.seq<@$6::int8multirange AND ($5::bigint IS NULL OR m.thread=$5 OR m.seq=$5) AND NOT ($4 AND EXISTS(SELECT 1 FROM chat_messages n WHERE n.id=m.reply_to AND n.note='meeting')) UNION ALL SELECT l.seq,jsonb_strip_nulls(jsonb_build_object('number',l.seq,'from',l.speaker,'time',l.said,'text',l.words,'spoken',true,'at',(SELECT lpad((floor(x/60))::int::text,2,'0')||':'||lpad((floor(x)::int%60)::text,2,'0') FROM (SELECT extract(epoch FROM l.said-min(f.said)) AS x FROM meeting_lines f WHERE f.meeting_id=l.meeting_id) t),'own',CASE WHEN l.user_id=lumen_uid() THEN true END)) FROM meeting_lines l WHERE NOT $4 AND $5::bigint IS NULL AND l.chat_id=$1 AND l.seq<$2 AND l.seq>$3 AND l.seq<@$6::int8multirange) t ORDER BY seq DESC LIMIT 51")
        .bind(chat)
        .bind(before.unwrap_or(i64::MAX))
        .bind(floor)
        .bind(guests)
        .bind(thread)
        .bind(&seen)
        .bind(bound)
        .fetch_all(tx.connection())
        .await?;
    let older = rows.len() > 50;
    rows.truncate(50);
    rows.reverse();
    // Between two messages the spoken lines stand as they were said: one that waited long has a later number.
    for run in rows.chunk_by_mut(|a, b| a.0["spoken"] == true && b.0["spoken"] == true) {
        run.sort_by(|a, b| a.0["time"].as_str().cmp(&b.0["time"].as_str()));
    }
    // What may be read of what these messages carry; nothing where somebody without an account reads along.
    let mut readable = match guests {
        true => HashMap::new(),
        false => {
            let numbers: Vec<i64> = rows
                .iter()
                .filter_map(|row| row.0["number"].as_i64())
                .collect();
            chat_links::lent_in(tx, chat, &numbers, bound).await?
        }
    };
    let here = asked_in(tx, task, chat).await?;
    let messages: Vec<Value> = rows
        .into_iter()
        .map(|SqlJson(mut row)| {
            named(&mut row, &known, me);
            let references: Vec<Value> = row["number"]
                .as_i64()
                .and_then(|number| readable.remove(&number))
                .into_iter()
                .flatten()
                .filter(|thing| here || thing["locked"] != true)
                .map(|mut thing| {
                    thing.as_object_mut().map(|fields| fields.remove("locked"));
                    thing
                })
                .collect();
            if !references.is_empty() {
                row["readable"] = json!(references);
            }
            row
        })
        .collect();
    let members: Vec<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM chat_members WHERE chat_id=$1 ORDER BY joined,user_id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    let members: Vec<&String> = members.iter().filter_map(|id| known.get(id)).collect();
    // Where others read along, her project is none of theirs.
    let project = match bound {
        None => chat_links::project(tx, chat)
            .await?
            .filter(|card| card["locked"] != true),
        Some(_) => None,
    };
    let mut result = json!({
        "chat": chat,
        "project": project.map(|card| json!({"id": card["id"], "title": card["title"]})),
        "name": chat::called(tx, chat, &known).await?,
        "members": members,
        "messages": messages,
        "older": older,
        "sources": sources(&chat.to_string()),
    });
    // Who is coming to the meetings set here; where somebody without an account reads along, none of it.
    if !guests {
        let meetings = chat_meetings::set_in(tx, chat).await?;
        if !meetings.is_empty() {
            result["meetings"] = json!(meetings);
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seen(messages: Value) -> Value {
        json!({"name": "Frau Keller", "since": 3, "today": "19.12.2026", "view": {"messages": messages}})
    }

    /// What the card of an invitation shows (`title`, `body`, `note`) is written whole in her language when it is asked;
    /// only the words of the messages themselves stay as they were written. Its `notice` stays German: it is told in her
    /// language where it is read (`english.rs`, `notifications.tsx`).
    #[test]
    fn the_card_of_an_invitation_is_in_her_language_whole() {
        let chat = Uuid::nil();
        let messages = json!([
            {"from": "Ben", "text": "Termin ist Freitag\nbis acht"},
            {"from": "Anna", "text": "Hier der Plan", "file": {"name": "plan.pdf"}},
        ]);
        let card =
            |messages: Value, english| invitation(chat, "Gartenhaus", &seen(messages), english);
        let (german, english) = (card(messages.clone(), false), card(messages, true));
        assert_eq!(
            german["title"],
            "Frau Keller als Gast in „Gartenhaus“ einladen?"
        );
        assert_eq!(
            german["body"],
            "Frau Keller liest ab heute (19.12.2026) mit und kann schreiben, ohne Konto.\n\n2 Nachrichten von heute:\nBen: Termin ist Freitag bis acht\nAnna: Hier der Plan [Datei: plan.pdf]\n\nNicht zu sehen: Früheres, andere Chats, Aufgaben, Kalender, Drive."
        );
        assert_eq!(
            english["title"],
            "Invite Frau Keller as a guest to “Gartenhaus”?"
        );
        assert_eq!(
            english["body"],
            "Frau Keller reads along from today (19 Dec 2026) and can write, without an account.\n\n2 messages from today:\nBen: Termin ist Freitag bis acht\nAnna: Hier der Plan [File: plan.pdf]\n\nNot visible: anything earlier, other chats, tasks, calendar, Drive."
        );
        assert_eq!(german["notice"], english["notice"]);
        assert_eq!(
            german["notice"]["title"],
            "Eine Einladung wartet auf deine Erlaubnis"
        );
        // One message, none.
        assert_eq!(
            card(json!([{"from": "Ben", "text": "Hallo"}]), true)["body"],
            "Frau Keller reads along from today (19 Dec 2026) and can write, without an account.\n\n1 message from today:\nBen: Hallo\n\nNot visible: anything earlier, other chats, tasks, calendar, Drive."
        );
        assert_eq!(
            card(json!([]), true)["body"],
            "Frau Keller reads along from today (19 Dec 2026) and can write, without an account.\n\nNothing from today yet.\n\nNot visible: anything earlier, other chats, tasks, calendar, Drive."
        );
        assert_eq!(
            card(json!([]), false)["body"],
            "Frau Keller liest ab heute (19.12.2026) mit und kann schreiben, ohne Konto.\n\nVon heute steht noch nichts da.\n\nNicht zu sehen: Früheres, andere Chats, Aufgaben, Kalender, Drive."
        );
    }
}
