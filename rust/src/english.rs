//! English outside the web interface: the person's language, and what the iPhone app shows as the server sends it.
//! The dictionary is the one of the web interface (`web/src/en.json`, the German text is the key), read the way
//! `web/src/i18n.tsx` reads it.
use crate::access::RequestTransaction;
use axum::{
    body::Body,
    extract::Request,
    http::{HeaderMap, header},
    middleware::Next,
    response::Response,
};
use serde_json::Value;
use std::{collections::HashMap, sync::LazyLock};

/// An explicit choice wins over the first browser report. Unvisited accounts keep German.
pub async fn chosen(tx: &mut RequestTransaction) -> Result<bool, sqlx::Error> {
    sqlx::query_scalar(
        "SELECT coalesce((SELECT profile->>'language' FROM sync_preferences WHERE user_id=lumen_uid()),
                         (SELECT language FROM notification_preferences WHERE user_id=lumen_uid()), 'de') = 'en'",
    )
    .fetch_one(tx.connection())
    .await
}

/// A text of the program in the person's language.
pub fn say(english: bool, german: &str) -> String {
    if english {
        tr(german)
    } else {
        german.to_owned()
    }
}

/// Only a meeting notice identifies the short pattern as our words. Keep names and personal text intact.
pub(crate) fn meeting_title(title: &str) -> String {
    let translated = tr(title);
    if translated == title
        && let Some(name) = title.strip_suffix(" ruft an")
    {
        return tr("{0} ruft an").replace("{0}", name);
    }
    translated
}

/// A text with changing parts: „Ordner „{0}“ fehlt.“ matches any name.
struct Pattern {
    fixed: Vec<&'static str>,
    numbers: Vec<&'static str>,
    english: &'static str,
    weak: bool,
}

static TEXTS: LazyLock<(HashMap<String, String>, Vec<Pattern>)> = LazyLock::new(|| {
    let exact: HashMap<String, String> =
        serde_json::from_str(include_str!("../../web/src/en.json")).expect("embedded dictionary");
    let mut patterns: Vec<Pattern> = exact
        .iter()
        .filter_map(|(german, english)| {
            // The dictionary lives as long as the program; its patterns borrow from a copy of that length.
            let mut rest: &'static str = german.clone().leak();
            let (mut fixed, mut numbers) = (Vec::new(), Vec::new());
            let mut from = 0;
            while let Some(open) = rest[from..].find('{').map(|at| at + from) {
                let close = rest[open..].find('}').map(|at| at + open);
                match close.map(|close| (&rest[open + 1..close], close)) {
                    Some((number, close))
                        if !number.is_empty() && number.bytes().all(|b| b.is_ascii_digit()) =>
                    {
                        fixed.push(&rest[..open]);
                        numbers.push(number);
                        rest = &rest[close + 1..];
                        from = 0;
                    }
                    _ => from = open + 1,
                }
            }
            fixed.push(rest);
            let letters = fixed
                .iter()
                .flat_map(|part| part.chars())
                .filter(|c| c.is_alphabetic())
                .count();
            (!numbers.is_empty()).then(|| Pattern {
                fixed,
                numbers,
                english: english.clone().leak(),
                weak: letters < 8,
            })
        })
        .collect();
    patterns.sort_by_key(|p| {
        (
            std::cmp::Reverse(p.fixed.iter().map(|part| part.len()).sum::<usize>()),
            p.fixed.clone(),
        )
    });
    (exact, patterns)
});

/// The English of a text of the program; any other text stays as it is.
pub(crate) fn tr(text: &str) -> String {
    let key = text.trim();
    match TEXTS.0.get(key).cloned().or_else(|| filled(key)) {
        Some(found) if !key.is_empty() => text.replacen(key, &found, 1),
        _ => text.to_owned(),
    }
}

/// What stands in the gaps, if the key has the pattern's fixed parts in their order.
fn gaps<'a>(fixed: &[&str], key: &'a str) -> Option<Vec<&'a str>> {
    let mut rest = key.strip_prefix(fixed[0])?;
    let (last, middle) = fixed[1..].split_last()?;
    let mut found = Vec::new();
    for part in middle {
        let at = rest.find(part)?;
        found.push(&rest[..at]);
        rest = &rest[at + part.len()..];
    }
    found.push(rest.strip_suffix(last)?);
    Some(found)
}

fn filled(key: &str) -> Option<String> {
    for pattern in &TEXTS.1 {
        let Some(found) = gaps(&pattern.fixed, key) else {
            continue;
        };
        let part = |number: &str| {
            pattern
                .numbers
                .iter()
                .position(|n| *n == number)
                .map(|at| found[at])
        };
        // With hardly any fixed words, a person's own text could look the same. Then a gap takes only a number, or,
        // where the English text asks for {t…}, a text the program is known to write.
        if pattern.weak {
            let program: Vec<&str> = pattern
                .english
                .split("{t")
                .skip(1)
                .filter_map(|rest| rest.split_once('}').map(|(number, _)| number))
                .collect();
            let fits = pattern.numbers.iter().zip(&found).all(|(number, found)| {
                found.starts_with(|c: char| c.is_ascii_digit())
                    && found
                        .chars()
                        .all(|c| c.is_ascii_digit() || ".,’' ".contains(c))
                    || !program.is_empty() && (!program.contains(number) || tr(found) != *found)
            });
            if !fits {
                continue;
            }
        }
        // {0} is what stood there, {t0} the same translated, {l0} a list of such texts, {o0} the person's own words
        // joined by „oder“, {u0} names the program joined with „und“, {d0} a date as the program writes it, in the way
        // of English.
        let mut out = String::new();
        let mut rest = pattern.english;
        while let Some(open) = rest.find('{') {
            out.push_str(&rest[..open]);
            rest = &rest[open..];
            let filled = rest.find('}').and_then(|close| {
                let inside = &rest[1..close];
                let number = inside.trim_start_matches(['t', 'l', 'o', 'u', 'd']);
                let found = part(number)?;
                let text = match &inside[..inside.len() - number.len()] {
                    "t" => tr(found),
                    "l" => found.split(", ").map(tr).collect::<Vec<_>>().join(", "),
                    "o" => found.replace(" oder ", " or "),
                    "u" => and_joined(found),
                    "d" => dated(found),
                    _ => found.to_owned(),
                };
                Some((text, close))
            });
            match filled {
                Some((text, close)) => {
                    out.push_str(&text);
                    rest = &rest[close + 1..];
                }
                None => {
                    out.push('{');
                    rest = &rest[1..];
                }
            }
        }
        out.push_str(rest);
        return Some(out);
    }
    None
}

/// Names the program joined with „und“, also cut short („a, b und 22 weitere“), as English joins them.
fn and_joined(list: &str) -> String {
    let Some((head, last)) = list.rsplit_once(" und ") else {
        return list.to_owned();
    };
    match last.strip_suffix(" weitere") {
        Some(more) if more.bytes().all(|b| b.is_ascii_digit()) => format!("{head} and {more} more"),
        _ => format!("{head} and {last}"),
    }
}

/// A date the program wrote as TT.MM.JJJJ, optionally followed by „um HH:MM“ or, as the time a request lapses is written
/// (`taskexec.rs`), „, HH:MM“, as English writes it (the web interface does the same, `dated` in `web/src/i18n.tsx`);
/// anything else as it is.
pub(crate) fn dated(text: &str) -> String {
    let (day, time) = match text.split_once(" um ").or_else(|| text.split_once(", ")) {
        Some((day, time)) => (day, Some(time)),
        None => (text, None),
    };
    let clock = |time: &str| {
        time.len() == 5
            && time
                .bytes()
                .enumerate()
                .all(|(at, b)| (at == 2) == (b == b':') && (at == 2 || b.is_ascii_digit()))
    };
    // The medium date of British English, as the browser writes it: "5 Sept 2026".
    let medium = |date: jiff::civil::Date| {
        date.strftime("%-d %b %Y")
            .to_string()
            .replace(" Sep ", " Sept ")
    };
    match (jiff::civil::Date::strptime("%d.%m.%Y", day), time) {
        (Ok(date), None) if day.len() == 10 => medium(date),
        (Ok(date), Some(time)) if day.len() == 10 && clock(time) => {
            format!("{} at {time}", medium(date))
        }
        _ => text.to_owned(),
    }
}

/// The iPhone app, on a device that is not German (the app's own rule). The web interface translates itself.
fn app_in_english(headers: &HeaderMap) -> bool {
    let text = |name| {
        headers
            .get(name)
            .and_then(|value| value.to_str().ok())
            .unwrap_or("")
    };
    let language = text(header::ACCEPT_LANGUAGE);
    text(header::USER_AGENT).contains("CFNetwork")
        && !language.is_empty()
        && !language.starts_with("de")
}

/// The fields of an answer that hold texts of the program: of the notices as listed or opened (`/api/notifications`,
/// `…/feed`, `…/{id}`), what each step of a run is called (`/api/tasks/{id}/tools`), and why a task stopped or what it
/// does just now.
fn shown(path: &str) -> &'static [&'static str] {
    if let Some(rest) = path.strip_prefix("/api/notifications") {
        let listed = match rest.strip_prefix('/') {
            Some(rest) => rest == "feed" || rest.bytes().all(|b| b.is_ascii_digit()),
            None => rest.is_empty(),
        };
        if listed { &["title", "body"] } else { &[] }
    } else if path.starts_with("/api/tasks/") && path.ends_with("/tools") {
        &["error", "progress", "label"]
    } else if path.starts_with("/api/tasks") || path.starts_with("/api/conversations") {
        &["error", "progress"]
    } else {
        &[]
    }
}

/// The steps of `/api/acts`: the title, the name of the tool, the error and the reasons of each, as the program stored
/// them. The words inside a step are the person's or the model's and stay.
fn translate_steps(value: &mut Value) {
    for step in value.as_array_mut().into_iter().flatten() {
        // A step done in part names each thing on a line of its own (`acts::not_done`).
        if let Some(text) = step["error"].as_str() {
            step["error"] = Value::String(text.split('\n').map(tr).collect::<Vec<_>>().join("\n"));
        }
        for field in ["title", "label"] {
            if let Some(text) = step[field].as_str() {
                step[field] = Value::String(tr(text));
            }
        }
        for reason in step["why"].as_array_mut().into_iter().flatten() {
            if let Some(text) = reason.as_str() {
                *reason = Value::String(tr(text));
            }
        }
    }
}

fn translate(value: &mut Value, keys: &[&str]) {
    match value {
        Value::Array(items) => items.iter_mut().for_each(|item| translate(item, keys)),
        Value::Object(fields) => {
            // The body of the notice that a meeting has begun, or that somebody is not coming to it, is its title, the
            // person's own words (`chat_meetings.rs`).
            let meeting = fields
                .get("origin")
                .is_some_and(|origin| origin["meeting"].is_string());
            let own = fields
                .get("origin")
                .is_some_and(|origin| origin["begun"] == true || origin["declined"].is_string());
            for (name, value) in fields {
                match value {
                    Value::String(text)
                        if keys.contains(&name.as_str()) && !(own && name == "body") =>
                    {
                        *text = if meeting && name == "title" {
                            meeting_title(text)
                        } else {
                            tr(text)
                        }
                    }
                    _ => translate(value, keys),
                }
            }
        }
        _ => {}
    }
}

/// Error messages, notices and the state of tasks reach the iPhone app in the language of the device.
pub async fn for_the_app(request: Request, next: Next) -> Response {
    if !app_in_english(request.headers()) {
        return next.run(request).await;
    }
    let listed = shown(request.uri().path());
    let steps = request.uri().path() == "/api/acts";
    let response = next.run(request).await;
    let failed = response.status().is_client_error() || response.status().is_server_error();
    let json = response
        .headers()
        .get(header::CONTENT_TYPE)
        .is_some_and(|kind| kind == "application/json");
    if !json || !failed && listed.is_empty() && !steps {
        return response;
    }
    let (mut parts, body) = response.into_parts();
    // The server wrote this body itself, a moment ago, into memory.
    let Ok(bytes) = axum::body::to_bytes(body, usize::MAX).await else {
        parts.status = axum::http::StatusCode::INTERNAL_SERVER_ERROR;
        parts.headers.remove(header::CONTENT_LENGTH);
        return Response::from_parts(parts, Body::empty());
    };
    let Ok(mut value) = serde_json::from_slice::<Value>(&bytes) else {
        return Response::from_parts(parts, Body::from(bytes));
    };
    if steps && !failed {
        translate_steps(&mut value);
    } else {
        translate(&mut value, if failed { &["detail"] } else { listed });
    }
    parts.headers.remove(header::CONTENT_LENGTH);
    Response::from_parts(parts, Body::from(value.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn new_server_completion_and_transform_labels_follow_the_language() {
        for (german, english) in [
            ("PDF fertig.", "PDF ready."),
            ("Text korrigieren", "Correct text"),
            ("Text überarbeiten", "Rewrite text"),
        ] {
            assert_eq!(say(true, german), english);
            assert_eq!(say(false, german), german);
        }
    }

    #[test]
    fn a_due_date_in_a_notice_is_written_as_english_writes_it() {
        assert_eq!(tr("Fällig am 05.09.2026"), "Due on 5 Sept 2026");
        assert_eq!(
            tr("Angebot · Im Verlauf ist inzwischen neue Post."),
            "Angebot · New mail has arrived in this conversation since."
        );
    }

    #[test]
    fn texts_and_composed_sentences_come_out_in_english() {
        assert_eq!(
            tr("Lumen: Neue Mitteilungen warten auf dich."),
            "Lumen: New notifications are waiting for you."
        );
        // The description of a wake, and the days of a standing approval.
        assert_eq!(
            tr("wenn eine neue Mail von anna@x.ch oder Rechnung ankommt"),
            "when a new mail from anna@x.ch or Rechnung arrives"
        );
        assert_eq!(
            tr("wenn in einem Chat geschrieben wird, nur von Ben oder Anna, nur mit Termin"),
            "when someone writes in a chat, only from Ben or Anna, only with Termin"
        );
        assert_eq!(
            tr("montags, dienstags von 2 bis 4 Uhr"),
            "on Mondays, on Tuesdays 2:00 to 4:00"
        );
        // What the server newly writes into the person's things.
        assert_eq!(tr("Einladung: "), "Invitation: ");
        assert_eq!(tr("Absage: "), "Cancelled: ");
        assert_eq!(
            tr("# 2026-12-10\n\n## Heute wichtig\n\n- [ ] \n\n## Notizen\n\n"),
            "# 2026-12-10\n\n## Important today\n\n- [ ] \n\n## Notes\n\n"
        );
        assert_eq!(
            tr("Aus der Aufnahme [„Plan“](?app=audio) vom 30.11.2026\n\nJa\n"),
            "From the recording [“Plan”](?app=audio) of 30 Nov 2026\n\nJa\n"
        );
        let photo = tr(
            "Brot\n\n---\n\nQuelle: [Foto in Lumen Fotos öffnen](?app=photos&photo=7) · Dateiversion 1\n\nLokal erkannt am: heute · Tesseract. Text vor Übernahme bearbeitbar.\n",
        );
        assert!(
            photo.starts_with(
                "Brot\n\n---\n\nSource: [Open photo in Lumen Photos](?app=photos&photo=7)"
            ),
            "{photo}"
        );
        assert_eq!(tr("Treffen – Zusammenfassung"), "Treffen – Summary");
        // The title of a quiet time (`wake::ask_quiet`) is stored as the program writes it and said in the person's language
        // where it is shown: its date and hour are no number alone, so the key has the word between them.
        assert_eq!(
            tr("Ruhe bis 20.12.2026 um 08:00"),
            "Quiet until 20 Dec 2026 at 08:00"
        );
        assert_eq!(
            tr("Zurückgenommen: Ruhe bis 05.01.2027 um 22:30"),
            "Taken back: Quiet until 5 Jan 2027 at 22:30"
        );
        assert_eq!(
            tr("Ruhe bis 05.09.2027 um 07:00"),
            "Quiet until 5 Sept 2027 at 07:00"
        );
        // What is no date stays as it stands.
        assert_eq!(
            tr("Ruhe bis 31.02.2026 um 08:00"),
            "Quiet until 31.02.2026 at 08:00"
        );
        // A text of the person stays.
        assert_eq!(tr("Brot kaufen"), "Brot kaufen");
        assert_eq!(tr(""), "");
    }

    /// The Mitteilung of a run that waits for her yes is stored in German with `{more}` and `{until}` filled in as the
    /// server writes them (`taskexec.rs`: " und 2 weitere", "TT.MM.JJJJ, HH:MM"), and read in her language.
    #[test]
    fn the_notice_of_a_waiting_request_says_the_others_and_the_time_in_english() {
        for (german, english) in [
            (
                "Lumen möchte eine Nachricht in „Garten“ senden{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts gesendet. Sieh dir den Text im Chat oder im Auftrag an.",
                "Lumen wants to send a message in “Garten”{more}. Open until {until}; nothing is sent without your permission. Look at the text in the chat or in the task.",
            ),
            (
                "Lumen möchte eine Nachricht in „Garten“ senden{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts gesendet. Sieh dir den Text im Chat oder im Auftrag an: „Um acht geht es los.“",
                "Lumen wants to send a message in “Garten”{more}. Open until {until}; nothing is sent without your permission. Look at the text in the chat or in the task: “Um acht geht es los.”",
            ),
            (
                "Lumen möchte Nachrichten in „Garten“ markieren{more}. Offen bis {until}; ohne deine Erlaubnis wird nichts markiert. Sieh sie dir im Chat oder im Auftrag an.",
                "Lumen wants to mark messages in “Garten”{more}. Open until {until}; nothing is marked without your permission. Look at them in the chat or in the task.",
            ),
            (
                "Lumen möchte einen Gast in „Garten“ einladen{more}. Offen bis {until}; ohne deine Erlaubnis kommt niemand dazu. Sieh dir im Auftrag in Lumen im Browser an, was der Gast sehen würde.",
                "Lumen wants to invite a guest to “Garten”{more}. Open until {until}; without your permission nobody is added. In the task in Lumen in the browser you see what the guest would see.",
            ),
            (
                "Lumen möchte in diesem Auftrag Befehle auf „Büro“ ausführen oder Dateien dorthin oder von dort übertragen. Offen bis {until}; ohne deine Erlaubnis startet dort nichts. Sieh dir im Auftrag an, womit es beginnt: in Lumen im Browser oder am iPhone unter Einstellungen → Technische Aufträge.",
                "In this task, Lumen wants to run commands on “Büro” or transfer files to or from there. Open until {until}; nothing starts there without your permission. See in the task what it starts with: in Lumen in the browser or on the iPhone under Settings → Technical tasks.",
            ),
            (
                "Nach einer Unterbrechung könnte eine Änderung doppelt erfolgen. Prüfe sie im Browser im Auftrag. Ohne deine Erlaubnis bleibt sie aus. Offen bis {until}.",
                "A change might be repeated after the interruption. Review the task in your browser. The change requires your permission. You have until {until} to decide.",
            ),
        ] {
            // Written by the server as `taskexec.rs` writes it; a notice stored before its time had " um " says the same.
            for (more, said, until, shown) in [
                ("", "", "26.12.2026, 14:03", "26 Dec 2026 at 14:03"),
                (
                    " und 2 weitere",
                    " and 2 more",
                    "05.09.2027, 08:00",
                    "5 Sept 2027 at 08:00",
                ),
                ("", "", "26.12.2026 um 14:03", "26 Dec 2026 at 14:03"),
            ] {
                let stored = german.replace("{more}", more).replace("{until}", until);
                let wanted = english.replace("{more}", said).replace("{until}", shown);
                // A message and a mark ask in the same breath; a request of the computer or a repeat has no others.
                if !german.contains("{more}") && !more.is_empty() {
                    continue;
                }
                assert_eq!(tr(&stored), wanted, "{stored}");
            }
        }
    }

    /// A step done in part names each thing on a line of its own, up to the fifty one call may take: every line is
    /// translated by itself, in no time.
    #[test]
    fn what_did_not_work_of_many_things_comes_out_in_english_line_by_line() {
        let lines = |one: &str| format!("\n{one}").repeat(50);
        let stayed =
            lines("„Haus und Hof“: Geplante und gesendete Nachrichten bleiben, wie sie sind.");
        let mut steps =
            serde_json::json!([{ "error": format!("Nicht gelungen:{stayed}\nNicht gefunden.") }]);
        translate_steps(&mut steps);
        let stayed = lines("“Haus und Hof”: Scheduled and sent messages stay as they are.");
        assert_eq!(
            steps[0]["error"],
            format!("Did not work:{stayed}\nNot found.")
        );
    }

    /// What goes to who looks after a Bestand names people and systems joined by „und“, a long list cut short.
    #[test]
    fn the_names_in_the_mitteilung_of_a_shared_bestand_are_joined_in_english() {
        assert_eq!(
            tr(
                "Im Bestand von Ada Owner wartet für „mail-01, web-02 und 22 weitere“ ein Plan auf Erlaubnis. Öffne die Infrastruktur-App: Was du dort sehen und erlauben darfst, richtet sich nach deiner Rolle.\n\nInformiert: Ada Owner, Bo Bauer und Mia Weber."
            ),
            "In Ada Owner’s inventory a plan for “mail-01, web-02 and 22 more” is waiting for permission. Open the Infrastructure app: what you can see and allow there depends on your role.\n\nInformed: Ada Owner, Bo Bauer and Mia Weber."
        );
    }

    #[test]
    fn the_steps_of_a_run_keep_translating_their_errors_and_now_their_names() {
        assert_eq!(shown("/api/tasks/7/tools"), ["error", "progress", "label"]);
        assert_eq!(shown("/api/tasks/7"), ["error", "progress"]);
    }

    #[test]
    fn only_the_app_on_a_device_that_is_not_german_is_translated() {
        let headers = |agent: &str, language: &str| {
            let mut headers = HeaderMap::new();
            headers.insert(header::USER_AGENT, agent.parse().unwrap());
            headers.insert(header::ACCEPT_LANGUAGE, language.parse().unwrap());
            headers
        };
        let app = "LumenMobile/53 CFNetwork/1600 Darwin/25.0";
        assert!(app_in_english(&headers(app, "en-GB,en;q=0.9")));
        assert!(!app_in_english(&headers(app, "de-CH,de;q=0.9")));
        assert!(!app_in_english(&headers("Mozilla/5.0", "en-GB")));
        for path in [
            "/api/notifications",
            "/api/notifications/feed",
            "/api/notifications/7",
        ] {
            assert_eq!(shown(path), ["title", "body"], "{path}");
        }
        assert!(shown("/api/notifications/7/context").is_empty() && shown("/api/notes").is_empty());
    }

    #[tokio::test]
    async fn the_app_gets_an_error_in_english_and_the_browser_as_before() {
        use tower_service::Service;
        let mut router = axum::Router::new()
            .route("/x", axum::routing::get(|| async { crate::api::invalid() }))
            .layer(axum::middleware::from_fn(for_the_app));
        for (agent, expected) in [
            ("LumenMobile/53 CFNetwork/1600", "Please check your input."),
            ("Mozilla/5.0", "Bitte prüfe deine Eingaben."),
        ] {
            let request = Request::builder()
                .uri("/x")
                .header(header::USER_AGENT, agent)
                .header(header::ACCEPT_LANGUAGE, "en-US")
                .body(Body::empty())
                .unwrap();
            let response = router.call(request).await.unwrap();
            let body = axum::body::to_bytes(response.into_body(), 1024)
                .await
                .unwrap();
            let body: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(body["detail"], expected);
        }
    }
}
