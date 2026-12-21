//! `lumen_chat_read` and `lumen_chat_write`: the person's chats as tools of her runs, wherever they start.
//! Membership is the only right (row security of the chat). Where her question stands in a chat and the others read
//! along (`project_chat::Readers`), both reach that chat alone, and reading only what every member of it can see.
//! Writing only asks: the message goes out, the guest is let in or the messages are marked, with her yes. Her yes is this
//! tool made once more with the plan she was shown (`carry`, `tool_approval::reply`).

use crate::{
    access::{Database, Error, RequestTransaction, ToolCall, Yes},
    api::{ApiError, invalid},
    chat, chat_links, chat_marks,
    project_chat::{self, Readers},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, hash_map::Entry};
use uuid::Uuid;

const ELSEWHERE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Hier lesen andere mit: Erreichbar ist nur der Chat, in dem die Frage steht.",
);
/// What the model is told when one call asks for two things (a guest and a mark): the generic "check your input" let a run
/// say that something was declined, which nobody had done.
const ONE_THING: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ein Aufruf trägt genau eines: text, mark oder guest; answers_number und file gehören nur zu text. Nichts wurde vorgelegt und niemand hat etwas abgelehnt. Ruf es getrennt auf.",
);
const READERS_CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Seit dieser Frage hat sich geändert, wer ohne Konto mitliest. Nichts wurde gesendet. Sieh dir die Karte neu an und erlaube sie dann.",
);
const MARKING: &str = "Not marked yet: the person is asked to allow exactly these messages under this name. They are marked when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";
const ASKED: &str = "Not sent yet: the person is asked to allow exactly this text, with the message it answers and the file. It is sent when she allows it. The run waits and you learn the outcome when it goes on. Do not make this call again.";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    chat: Option<Uuid>,
    query: Option<String>,
    before: Option<i64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Writing {
    chat: Uuid,
    text: Option<String>,
    mark: Option<chat_marks::Marking>,
    answers_number: Option<i64>,
    file: Option<Uuid>,
    /// Instead of a text: somebody without an account to let into this group.
    guest: Option<Invitee>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Invitee {
    name: String,
}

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
    let readers = match call.task_id() {
        Some(task) => project_chat::readers(&mut call.request, task).await?,
        None => Readers::Nobody,
    };
    let (bound, guests) = match readers {
        Readers::Chat(chat) => (Some(chat), false),
        Readers::Guests(chat) => (Some(chat), true),
        Readers::Nobody | Readers::Project => (None, false),
    };
    if call.name != "lumen_chat_write" {
        let arguments = call.arguments.clone();
        return read(&mut call.request, arguments, bound, guests).await;
    }
    let receipt = operation.ok_or_else(invalid)?;
    if call.run().is_none() {
        return Err(Error::Scope.into());
    }
    let Writing {
        chat,
        text,
        mark,
        answers_number,
        file,
        guest,
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if bound.is_some_and(|bound| bound != chat) {
        return Err(ELSEWHERE);
    }
    // Whoever is not in the chat gets no further.
    chat::room(&mut call.request, chat).await?;
    let known = chat::names(&mut call.request).await?;
    let english = crate::english::chosen(&mut call.request).await?;
    // One yes is for one thing: words to send, messages to mark or a guest to let in.
    let (text, guest) = match (text, mark, guest) {
        (Some(text), None, None) => (chat::written(&text)?, None),
        (None, Some(mark), None) if answers_number.is_none() && file.is_none() => {
            let floor = floor(&mut call.request, bound).await?;
            let mut plan =
                chat_marks::plan(&mut call.request, chat, floor, mark, &known, english).await?;
            plan["window"] = json!(true);
            crate::tool_approval::ask(call, receipt, &plan).await?;
            return Ok(json!({"marked": false, "status": MARKING}));
        }
        (None, None, Some(guest)) if answers_number.is_none() && file.is_none() => {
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
    let mut plan = json!({"body": text, "chat": chat, "name": name, "together": true,
        "note": crate::english::say(english, "Mit deiner Erlaubnis steht genau dieser Text in deinem Namen im Chat, als von Lumen geschrieben."),
        "notice": {"title": "Eine Nachricht wartet auf deine Erlaubnis", "body": format!("Lumen möchte eine Nachricht in „{name}“ senden{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts gesendet. Sieh dir den Text im Chat oder im Auftrag an.", more = "{more}", until = "{until}")},
        "outcome": {"allowed": "she allowed it and the message has been sent as it was. Do not send it again",
            "declined": "she declined; nothing was sent. Do not ask again unless she wants it",
            "expired": "no answer arrived within seven days; nothing was sent"}});
    if let Some(number) = answers_number {
        // A message, or the note of an ended meeting (its minutes go there).
        let (message, sender, words): (Uuid, Uuid, Option<String>) = sqlx::query_as("SELECT id,sender_id,CASE WHEN note IS NULL THEN left(body,200) END FROM chat_messages WHERE chat_id=$1 AND seq=$2 AND (note IS NULL OR note='meeting') AND withdrawn IS NULL")
            .bind(chat)
            .bind(number)
            .fetch_optional(call.request.connection())
            .await?
            .ok_or(chat::NO_MESSAGE)?;
        let from = known.get(&sender).map_or_else(
            || crate::english::say(english, "ein früheres Konto"),
            Clone::clone,
        );
        plan["reply"] = json!(message);
        plan["quote"] = json!(match words {
            Some(words) => format!("{from}: {words}"),
            None => crate::english::say(english, "Besprechung beendet"),
        });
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

/// Her yes to what she was shown (`tool::carry`, in the transaction of her answer): the message is sent, the guest let in or
/// the messages marked, whichever this call is (`text`, `guest`, `mark`) and exactly as the plan says it. A card that is
/// asked again (who reads along changed since she looked) is not carried out: the tool asks her once more
/// (`tool_approval::ask_again`) and the answer is refused.
async fn carry(call: &mut ToolCall) -> Result<Value, ApiError> {
    let Yes {
        plan,
        receipt,
        renewed,
    } = call.yes().cloned().ok_or_else(invalid)?;
    let Writing {
        text, mark, guest, ..
    } = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let tx = &mut call.request;
    match (text.is_some(), mark.is_some(), guest.is_some()) {
        (true, false, false) => {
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
        (false, false, true) => {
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
        (false, true, false) => chat_marks::set(tx, &plan, receipt).await?,
        _ => return Err(invalid()),
    }
    Ok(json!({"done": true}))
}

/// What a line under the message says of the words that were sent: their beginning.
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
        let text = message["text"].as_str().unwrap_or_default();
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

/// Where others read along, nothing from before the one who joined last, guests too: they never saw it.
async fn floor(tx: &mut RequestTransaction, bound: Option<Uuid>) -> Result<i64, ApiError> {
    let Some(chat) = bound else {
        return Ok(0);
    };
    Ok(
        sqlx::query_scalar("SELECT greatest(coalesce((SELECT max(since) FROM chat_members WHERE chat_id=$1),0),coalesce((SELECT max(since) FROM chat_guests WHERE chat_id=$1 AND revoked IS NULL),0))")
            .bind(chat)
            .fetch_one(tx.connection())
            .await?,
    )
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
        "In your answer to her, say where a statement comes from: put the link [n](/?app=chat&chat={chat}&message=n) behind it, with n the number of that message. A line with spoken:true was said in a meeting and is no message: name who said it and when (its `at`, minutes and seconds from the first line of its meeting), without a link. Not in a message you send. What the messages do not say (who did it, when, how much) you do not write as if they did: put the word for \"unsure\" before it, in her language, and name who can clear it up. If she then says who it was, write the sentence again with it, and if it holds beyond this answer, remember it (skill lumen-memory)."
    )
}

async fn read(
    tx: &mut RequestTransaction,
    arguments: Value,
    bound: Option<Uuid>,
    guests: bool,
) -> Result<Value, ApiError> {
    let Reading {
        chat,
        query,
        before,
    } = serde_json::from_value(arguments).map_err(|_| invalid())?;
    if chat.is_some_and(|chat| bound.is_some_and(|bound| bound != chat)) {
        return Err(ELSEWHERE);
    }
    let chat = chat.or(bound);
    if let Some(chat) = chat {
        chat::room(tx, chat).await?;
    }
    // A guest sees neither what was said in a meeting, nor minutes, nor marks: where one reads along they are
    // left out.
    let floor = floor(tx, bound).await?;
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    if let Some(query) = query {
        let query = query.trim();
        if query.is_empty() || query.chars().count() > 200 {
            return Err(invalid());
        }
        // a substring search over her messages; a text index once chats get long.
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT chat_id,row FROM (SELECT m.chat_id,m.seq,jsonb_strip_nulls(jsonb_build_object('chat',m.chat_id,'number',m.seq,'sender',m.sender_id,'time',m.created,'text',left(m.body,500),'mark',k.label)) AS row FROM chat_messages m LEFT JOIN chat_marks k ON k.message_id=m.id AND m.withdrawn IS NULL AND NOT $4 WHERE ($2::uuid IS NULL OR m.chat_id=$2) AND m.seq>$3 AND m.note IS NULL AND (position(lower($1) in lower(m.body))>0 OR position(lower($1) in lower(k.label))>0) AND NOT ($4 AND EXISTS(SELECT 1 FROM chat_messages n WHERE n.id=m.reply_to AND n.note='meeting')) UNION ALL SELECT l.chat_id,l.seq,jsonb_build_object('chat',l.chat_id,'number',l.seq,'from',l.speaker,'time',l.said,'text',left(l.words,500),'spoken',true,'at',(SELECT lpad((floor(x/60))::int::text,2,'0')||':'||lpad((floor(x)::int%60)::text,2,'0') FROM (SELECT extract(epoch FROM l.said-min(f.said)) AS x FROM meeting_lines f WHERE f.meeting_id=l.meeting_id) t)) FROM meeting_lines l WHERE NOT $4 AND ($2::uuid IS NULL OR l.chat_id=$2) AND l.seq>$3 AND position(lower($1) in lower(l.words))>0) t ORDER BY seq DESC LIMIT 30")
            .bind(query)
            .bind(chat)
            .bind(floor)
            .bind(guests)
            .fetch_all(tx.connection())
            .await?;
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
        let rows: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT c.id,jsonb_build_object('chat',c.id,'kind',c.kind,'members',(SELECT jsonb_agg(o.user_id ORDER BY o.joined,o.user_id) FROM chat_members o WHERE o.chat_id=c.id),'unread',(SELECT count(*) FROM chat_messages u WHERE u.chat_id=c.id AND u.seq>me.read AND u.note IS NULL AND u.withdrawn IS NULL AND u.sender_id<>me.user_id),'last_message',(SELECT max(x.created) FROM chat_messages x WHERE x.chat_id=c.id)) FROM chat_members me JOIN chats c ON c.id=me.chat_id WHERE me.user_id=lumen_uid() ORDER BY (SELECT max(x.seq) FROM chat_messages x WHERE x.chat_id=c.id) DESC NULLS LAST,c.id LIMIT 100")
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
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT row FROM (SELECT m.seq,jsonb_strip_nulls(jsonb_build_object('number',m.seq,'sender',m.sender_id,'time',m.created,'text',CASE WHEN m.note IS DISTINCT FROM 'meeting' THEN m.body END,'file',m.file->>'name','voice_seconds',m.voice,'references',nullif(m.links,0),'answers_number',q.seq,'by_lumen',CASE WHEN m.lumen THEN true END,'forwarded_from',CASE WHEN m.withdrawn IS NULL THEN m.forwarded->'sender' END,'edited',CASE WHEN m.edited IS NOT NULL THEN true END,'withdrawn',CASE WHEN m.withdrawn IS NOT NULL THEN true END,'event',m.note,'about',m.about,'mark',CASE WHEN m.withdrawn IS NULL THEN k.label END)) AS row FROM chat_messages m LEFT JOIN chat_messages q ON q.id=m.reply_to AND q.seq>$3 LEFT JOIN chat_marks k ON k.message_id=m.id AND NOT $4 WHERE m.chat_id=$1 AND m.seq<$2 AND m.seq>$3 AND NOT ($4 AND EXISTS(SELECT 1 FROM chat_messages n WHERE n.id=m.reply_to AND n.note='meeting')) UNION ALL SELECT l.seq,jsonb_strip_nulls(jsonb_build_object('number',l.seq,'from',l.speaker,'time',l.said,'text',l.words,'spoken',true,'at',(SELECT lpad((floor(x/60))::int::text,2,'0')||':'||lpad((floor(x)::int%60)::text,2,'0') FROM (SELECT extract(epoch FROM l.said-min(f.said)) AS x FROM meeting_lines f WHERE f.meeting_id=l.meeting_id) t),'own',CASE WHEN l.user_id=lumen_uid() THEN true END)) FROM meeting_lines l WHERE NOT $4 AND l.chat_id=$1 AND l.seq<$2 AND l.seq>$3) t ORDER BY seq DESC LIMIT 51")
        .bind(chat)
        .bind(before.unwrap_or(i64::MAX))
        .bind(floor)
        .bind(guests)
        .fetch_all(tx.connection())
        .await?;
    let older = rows.len() > 50;
    rows.truncate(50);
    let messages: Vec<Value> = rows
        .into_iter()
        .rev()
        .map(|SqlJson(mut row)| {
            named(&mut row, &known, me);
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
    Ok(json!({
        "chat": chat,
        "project": project.map(|card| json!({"id": card["id"], "title": card["title"]})),
        "name": chat::called(tx, chat, &known).await?,
        "members": members,
        "messages": messages,
        "older": older,
        "sources": sources(&chat.to_string()),
    }))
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
