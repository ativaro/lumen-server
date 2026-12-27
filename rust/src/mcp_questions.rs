//! A connected service asks the person something in the middle of a call (MCP elicitation, form mode): what it
//! asks, the card it makes and what goes back with her answer. Nothing here knows of runs: whoever calls a service
//! reads the question (`read`), keeps and shows `card`, checks her values (`answers`) and sends them with the
//! repeated call (`retry`). Its words are the service's: they are shown as such and steer nothing.
//!
//! Protocol 2026-07-28 answers the call with `resultType: input_required`; the client repeats it with
//! `inputResponses` and `requestState`. Protocol 2025-11-25 sends an `elicitation/create` request on the stream of
//! the call. Both become the same card.
use crate::{
    api::{ApiError, invalid},
    english::say,
};
use serde_json::{Map, Value, json};

/// Bounds of what a service may put on one card.
const MESSAGE: usize = 8000;
const FIELDS: usize = 30;
const OPTIONS: usize = 100;

/// A form field that asks for one of these is refused: no passwords, keys, tokens or payment data go through a form
/// (MCP, "Elicitation"). Looked for in the name, title and description of every field that is typed by hand.
// a word list; a secret worded otherwise is not caught, the card still says which service asks.
const SECRET: [&str; 17] = [
    "passwor",
    "passwd",
    "kennwort",
    "passphrase",
    "secret",
    "geheim",
    "token",
    "apikey",
    "api key",
    "private key",
    "privatekey",
    "credit card",
    "creditcard",
    "kreditkarte",
    "card number",
    "seed phrase",
    "one-time",
];
const SECRET_WORDS: [&str; 7] = ["pin", "cvv", "cvc", "otp", "tan", "pwd", "iban"];

pub(crate) struct Question {
    /// One form each: `{"key","message","schema"}`; the key names it in `inputRequests` (2026-07-28), null for a
    /// request on the stream.
    pub forms: Vec<Value>,
    /// `requestState` (2026-07-28), returned exactly as it came.
    pub state: Option<String>,
    /// The id of the request on the stream (2025-11-25), which her answer names.
    pub request: Option<Value>,
}

/// Whether the service's message asks the person before it goes on.
pub(crate) fn asks(message: &Value) -> bool {
    message["method"] == "elicitation/create" && message.get("id").is_some()
        || message["result"]["resultType"] == "input_required"
}

fn secret(name: &str, schema: &Value) -> bool {
    let typed = schema["type"] != "boolean"
        && schema.get("enum").is_none()
        && schema.get("oneOf").is_none()
        && schema["type"] != "array";
    if !typed {
        return false;
    }
    let words = [
        name,
        schema["title"].as_str().unwrap_or(""),
        schema["description"].as_str().unwrap_or(""),
    ]
    .join(" ")
    .to_lowercase();
    schema["format"] == "password"
        || SECRET.iter().any(|word| words.contains(word))
        || words
            .split(|c: char| !c.is_alphanumeric())
            .any(|word| SECRET_WORDS.contains(&word))
}

/// The options of a single or multiple choice, as `(value, label)`, exactly as the service gives them.
fn options(schema: &Value) -> Option<Vec<(Value, String)>> {
    let listed = |values: &[Value], names: Option<&Vec<Value>>| {
        values
            .iter()
            .enumerate()
            .map(|(at, value)| {
                let text = value.as_str()?;
                let name = names
                    .and_then(|names| names.get(at))
                    .and_then(Value::as_str);
                Some((value.clone(), name.unwrap_or(text).to_owned()))
            })
            .collect::<Option<Vec<_>>>()
    };
    let titled = |values: &[Value]| {
        values
            .iter()
            .map(|option| {
                let text = option["const"].as_str()?;
                Some((
                    option["const"].clone(),
                    option["title"].as_str().unwrap_or(text).to_owned(),
                ))
            })
            .collect::<Option<Vec<_>>>()
    };
    let of = if schema["type"] == "array" {
        &schema["items"]
    } else {
        schema
    };
    let found = if let Some(values) = of["enum"].as_array() {
        listed(values, of["enumNames"].as_array())
    } else if let Some(values) = of["oneOf"].as_array().or_else(|| of["anyOf"].as_array()) {
        titled(values)
    } else {
        None
    };
    found.filter(|found| !found.is_empty() && found.len() <= OPTIONS)
}

/// What kind of field the card shows; `None` for a schema outside the flat ones of the protocol.
fn kind(schema: &Value) -> Option<&'static str> {
    let choices =
        schema.get("enum").is_some() || schema.get("oneOf").is_some() || schema["type"] == "array";
    match schema["type"].as_str()? {
        "string" | "array" if choices => {
            options(schema)?;
            Some(if schema["type"] == "array" {
                "choices"
            } else {
                "choice"
            })
        }
        "string" => Some("text"),
        "number" => Some("number"),
        "integer" => Some("integer"),
        "boolean" => Some("yesno"),
        _ => None,
    }
}

fn form(key: Option<&str>, params: &Value) -> Result<Value, &'static str> {
    const SHAPE: &str = "It asks with a form Lumen cannot show.";
    if !params["mode"].is_null() && params["mode"] != "form" {
        return Err("It asks her to open another page, which Lumen does not do.");
    }
    let message = params["message"].as_str().ok_or(SHAPE)?;
    let schema = &params["requestedSchema"];
    let empty = Map::new();
    let properties = match schema.get("properties") {
        Some(properties) => properties.as_object().ok_or(SHAPE)?,
        None => &empty,
    };
    if message.chars().count() > MESSAGE
        || properties.len() > FIELDS
        || schema.to_string().len() > 65536
    {
        return Err("It asks for more than a card can hold.");
    }
    for (name, property) in properties {
        if secret(name, property) {
            return Err(
                "It asks for a password, key, token or payment detail, which no form may ask for.",
            );
        }
        kind(property).ok_or(SHAPE)?;
    }
    let schema = if schema.is_object() {
        schema.clone()
    } else {
        json!({"type":"object","properties":{}})
    };
    Ok(json!({"key": key, "message": message, "schema": schema}))
}

/// The question in a message for which `asks` holds; the error says, for the model, why nobody can answer it.
pub(crate) fn read(message: &Value) -> Result<Question, &'static str> {
    if message["method"] == "elicitation/create" {
        return Ok(Question {
            forms: vec![form(None, &message["params"])?],
            state: None,
            request: Some(message["id"].clone()),
        });
    }
    let result = &message["result"];
    let requests = result["inputRequests"]
        .as_object()
        .filter(|requests| !requests.is_empty() && requests.len() <= 8)
        .ok_or("It asks that the call is made again later.")?;
    let forms = requests
        .iter()
        .map(|(key, request)| {
            if request["method"] != "elicitation/create" {
                return Err("It asks for something other than an answer of the person.");
            }
            form(Some(key), &request["params"])
        })
        .collect::<Result<Vec<_>, _>>()?;
    let state = match result.get("requestState") {
        None | Some(Value::Null) => None,
        Some(state) => Some(
            state
                .as_str()
                .ok_or("It asks with a form Lumen cannot show.")?
                .to_owned(),
        ),
    };
    Ok(Question {
        forms,
        state,
        request: None,
    })
}

/// The fields of the card, in the order of the forms; `at` says which form a value belongs to. Required fields come
/// first, in the order the service names them (the order of the others is not kept by the JSON reader).
fn fields(forms: &[Value]) -> Vec<Value> {
    let mut out = Vec::new();
    for (at, form) in forms.iter().enumerate() {
        let schema = &form["schema"];
        let required: Vec<&str> = schema["required"]
            .as_array()
            .map(|names| names.iter().filter_map(Value::as_str).collect())
            .unwrap_or_default();
        let Some(properties) = schema["properties"].as_object() else {
            continue;
        };
        let mut names: Vec<&String> = properties.keys().collect();
        names.sort_by_key(|name| {
            required
                .iter()
                .position(|other| *other == name.as_str())
                .unwrap_or(required.len())
        });
        for name in names {
            let property = &properties[name];
            let Some(kind) = kind(property) else {
                continue;
            };
            let mut field = json!({"at": at, "name": name, "type": kind,
                "label": property["title"].as_str().unwrap_or(name),
                "required": required.contains(&name.as_str())});
            for (from, to) in [
                ("description", "help"),
                ("default", "value"),
                ("format", "format"),
                ("minimum", "min"),
                ("maximum", "max"),
                ("maxLength", "maxLength"),
                ("minLength", "minLength"),
            ] {
                if let Some(value) = property.get(from) {
                    field[to] = value.clone();
                }
            }
            if let Some(options) = options(property) {
                field["options"] = options
                    .into_iter()
                    .map(|(value, label)| json!({"value": value, "label": label}))
                    .collect();
            }
            out.push(field);
        }
    }
    out
}

/// What a card of this question keeps for the call that goes back: `answered` are the questions of the same call she
/// answered before (a service on the stream asks them again each time).
fn kept(question: &Question, answered: Vec<Value>) -> Result<Value, ApiError> {
    let mut kept = json!({"forms": question.forms, "stream": question.request.is_some()});
    if let Some(state) = &question.state {
        kept["state"] = json!(crate::file_storage::encrypt_config(state.as_bytes())?);
    }
    if !answered.is_empty() {
        kept["before"] = json!(answered);
    }
    Ok(kept)
}

/// What becomes of a question asked during a call that already carries her answer.
pub(crate) enum Known {
    /// A service on the stream (2025-11-25) asks again what she answered: this goes back to it.
    Give(Value),
    /// She is asked; `before` are the questions of this call she answered, `again` if this very one is one of them.
    Ask { before: Vec<Value>, again: bool },
}

/// `answered` is the card she answered (`question` and `answer`), if the call carries one, `given` what already went
/// back on this exchange. An answer goes back only to the very same words and form, once an exchange.
pub(crate) fn known(
    answered: Option<&Value>,
    question: &Question,
    given: &mut Vec<Value>,
) -> Known {
    let Some(card) = answered else {
        return Known::Ask {
            before: Vec::new(),
            again: false,
        };
    };
    let mut all = card["question"]["before"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    all.push(json!({"forms":card["question"]["forms"],"answer":card["answer"]}));
    let same = all.iter().find(|one| one["forms"] == json!(question.forms));
    if let (Some(request), Some(one)) = (&question.request, same)
        && !given.contains(&one["forms"])
    {
        given.push(one["forms"].clone());
        return Known::Give(json!({"jsonrpc":"2.0","id":request,
            "result":{"action":"accept","content":one["answer"][0]}}));
    }
    let again = same.is_some();
    if question.request.is_none() {
        all.clear();
    }
    Known::Ask { before: all, again }
}

/// A list or an object as the card shows it: long texts inside, a file's bytes for one, are cut short.
fn brief(value: &Value) -> Value {
    match value {
        Value::String(text) if text.chars().count() > 80 => {
            json!(text.chars().take(80).chain(['…']).collect::<String>())
        }
        Value::Array(list) => list.iter().map(brief).collect(),
        Value::Object(map) => map
            .iter()
            .map(|(key, value)| (key.clone(), brief(value)))
            .collect::<Map<_, _>>()
            .into(),
        other => other.clone(),
    }
}

/// The card: Lumen says who asks and for what, the service's own words are the body. `again`: she answered this very
/// question before and the service asks it once more.
pub(crate) fn card(
    english: bool,
    service: &str,
    tool: &str,
    arguments: &Value,
    question: &Question,
    again: bool,
    answered: Vec<Value>,
) -> Result<Value, ApiError> {
    let words: Vec<&str> = question
        .forms
        .iter()
        .filter_map(|form| form["message"].as_str())
        .collect();
    // What the call would do, argument by argument as it was made; long values are cut.
    let mut lines = vec![json!({"label": say(english, "Aufruf"), "text": tool})];
    for (name, value) in arguments.as_object().into_iter().flatten().take(20) {
        let mut text = value
            .as_str()
            .map_or_else(|| brief(value).to_string(), str::to_owned);
        if text.chars().count() > 500 {
            text = text.chars().take(500).chain(['…']).collect();
        }
        lines.push(json!({"label": name, "text": text}));
    }
    // What she fills in stands among the lines, one field to a line.
    for field in fields(&question.forms) {
        lines.push(json!({"label": field["label"], "text": "", "field": field}));
    }
    let mut note = say(
        english,
        "Die Frage stammt vom Dienst, nicht von Lumen. Ohne deine Antwort bleibt der Aufruf aus.",
    );
    if again {
        note.push('\n');
        note.push_str(&say(
            english,
            "Der Dienst hat deine frühere Antwort nicht angenommen, vielleicht war seine Frage abgelaufen. Darum fragt er noch einmal.",
        ));
    }
    Ok(json!({
        "title": say(english, &format!("„{service}“ fragt nach")),
        "body": words.join("\n\n"),
        "lines": lines,
        // `body` is the service's Markdown.
        "code": "markdown",
        "note": note,
        "notice": {"title": "Ein Dienst fragt nach",
            "body": format!("„{service}“ braucht deine Antwort, bevor der Auftrag weitergeht. Antworte in Lumen im Browser im Auftrag. Offen bis {{until}}.")},
        "outcome": {
            "allowed": "she answered the service's question. Nothing was carried out yet: make exactly the same call again now, with the same arguments; her answer goes with it",
            "restarted": "she answered the service's question. If that call is listed as carried out, do not make it again; otherwise make exactly the same call again, her answer goes with it",
            "declined": "she declined; nothing was carried out. Do not make that call again in this run, and say that it was not done",
            "expired": "no answer arrived within seven days; nothing was carried out. Do not make that call again in this run, and say that it was not done"},
        "question": kept(question, answered)?,
    }))
}

/// The card of a call that may change something at a service while nobody watches its run: the call itself, every
/// word of it. Her yes lets exactly this call go, made again by the run; `command`: by the command that made it.
pub(crate) fn permission(
    english: bool,
    service: &str,
    tool: &str,
    arguments: &Value,
    command: bool,
) -> Result<Value, ApiError> {
    // She reads what she allows: a character nobody sees is written out.
    let body: String = serde_json::to_string_pretty(arguments)
        .map_err(|_| invalid())?
        .chars()
        .map(|c| match crate::wake::hidden(c) {
            true => c.escape_unicode().to_string(),
            false => c.to_string(),
        })
        .collect();
    let (allowed, restarted, refused) = if command {
        (
            "she allowed this call. Nothing was carried out yet: the command that made it makes it again by itself. Call lumen_computer_status with that command's id and wait; do not make the call yourself",
            "she allowed this call. If it is listed as carried out, do not make it again; otherwise call lumen_computer_status with that command's id and wait: the command makes the call again by itself",
            " The command still waits: lumen_computer_status with its id and wait gives it the refusal",
        )
    } else {
        (
            "she allowed this call. Nothing was carried out yet: make exactly the same call again now, with the same arguments",
            "she allowed this call. If it is listed as carried out, do not make it again; otherwise make exactly the same call again",
            "",
        )
    };
    Ok(json!({
        // A question with no forms: her yes or no, kept and read like any answer (`answered`).
        "question": {"forms": []},
        "title": say(english, &format!("Änderung bei „{service}“ erlauben?")),
        "body": body,
        "code": true,
        "lines": [{"label": say(english, "Aufruf"), "text": tool}],
        "note": say(english, "Niemand schaut dem Lauf zu. Gesendet wird erst, wenn du es erlaubst, und nur dieser eine Aufruf mit genau diesen Angaben."),
        "notice": {"title": "Der Auftrag wartet auf deine Erlaubnis",
            "body": format!("Lumen möchte bei „{service}“ etwas ändern. Sieh dir den Aufruf im Auftrag an: in Lumen im Browser oder am iPhone unter Einstellungen → Technische Aufträge. Offen bis {{until}}; ohne deine Erlaubnis wird nichts gesendet.")},
        "outcome": {
            "allowed": allowed,
            "restarted": restarted,
            "declined": format!("she declined; nothing was carried out. Do not make that call again in this run, and say that it was not done.{refused}"),
            "expired": format!("no answer arrived within seven days; nothing was carried out. Do not make that call again in this run, and say that it was not done.{refused}")}
    }))
}

/// What goes on the receipt as her answer to `card`: her values, checked against the question the card keeps. None
/// where there is nothing to keep: the card asks nothing, or she said no. Values for a card that asks nothing are
/// refused.
pub(crate) fn answered(
    card: &Value,
    allow: bool,
    values: Option<&Value>,
) -> Result<Option<Value>, ApiError> {
    match card.get("question") {
        None if values.is_some() => Err(invalid()),
        Some(question) if allow => answers(question, values.unwrap_or(&Value::Null)).map(Some),
        _ => Ok(None),
    }
}

/// Her values as each form allows them, as the contents of the answers. `values` holds one object per form.
pub(crate) fn answers(question: &Value, values: &Value) -> Result<Value, ApiError> {
    let forms = question["forms"].as_array().ok_or_else(invalid)?;
    let mut contents = Vec::new();
    for (at, form) in forms.iter().enumerate() {
        let schema = &form["schema"];
        let properties = schema["properties"].as_object();
        let mut content = Map::new();
        for (name, value) in values[at].as_object().into_iter().flatten() {
            if !properties.is_some_and(|properties| properties.contains_key(name)) {
                return Err(invalid());
            }
            if !value.is_null() && value != "" {
                content.insert(name.clone(), value.clone());
            }
        }
        let content = Value::Object(content);
        if content.to_string().len() > 16000 {
            return Err(invalid());
        }
        crate::mcp_schema::check(schema, &content).map_err(|why| {
            crate::api::carried(
                axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                &format!("Die Angaben passen nicht zur Frage: {why}."),
                "Die Angaben passen nicht zur Frage.",
            )
        })?;
        contents.push(content);
    }
    Ok(Value::Array(contents))
}

/// What the repeated call carries (2026-07-28): `inputResponses` under the service's own keys, and its
/// `requestState` as it came.
pub(crate) fn retry(question: &Value, answers: &Value) -> Result<Map<String, Value>, ApiError> {
    let mut responses = Map::new();
    for (form, content) in question["forms"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .zip(answers.as_array().ok_or_else(invalid)?)
    {
        responses.insert(
            form["key"].as_str().ok_or_else(invalid)?.to_owned(),
            json!({"action":"accept","content":content}),
        );
    }
    let mut out = Map::from_iter([("inputResponses".to_owned(), Value::Object(responses))]);
    if let Some(state) = question["state"].as_str() {
        let state = crate::file_storage::decrypt_secret(state)?;
        out.insert(
            "requestState".to_owned(),
            json!(std::str::from_utf8(&state).map_err(|_| invalid())?),
        );
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn asked(properties: Value) -> Value {
        json!({"jsonrpc":"2.0","id":7,"result":{"resultType":"input_required","requestState":"s",
            "inputRequests":{"go":{"method":"elicitation/create","params":{"mode":"form","message":"Go?",
                "requestedSchema":{"type":"object","properties":properties,"required":["b"]}}}}}})
    }

    #[test]
    fn a_form_is_shown_as_given_and_no_secret_is_asked_for() {
        let question = read(&asked(json!({
            "a": {"type":"string","title":"Note"},
            "b": {"type":"string","enum":["ALLOW_ONCE","DENY_ONCE"],"enumNames":["Allow once","Don't allow"]}})))
        .unwrap();
        let fields = fields(&question.forms);
        assert_eq!(fields[0]["name"], "b");
        assert_eq!(
            fields[0]["options"][1],
            json!({"value":"DENY_ONCE","label":"Don't allow"})
        );
        let stored = json!({"forms": question.forms});
        assert!(answers(&stored, &json!([{"b":"ALLOW_ONCE","a":""}])).is_ok());
        assert!(answers(&stored, &json!([{"a":"x"}])).is_err());
        assert!(answers(&stored, &json!([{"b":"ALLOW_ONCE","c":1}])).is_err());
        assert!(answers(&stored, &json!([{"b":"SOMETHING_ELSE"}])).is_err());
        for secret in [
            json!({"password":{"type":"string"}}),
            json!({"value":{"type":"string","title":"Your API key"}}),
            json!({"code":{"type":"integer","description":"Enter your PIN"}}),
        ] {
            assert!(read(&asked(secret.clone())).is_err(), "{secret}");
        }
        assert!(read(&asked(json!({"shipping":{"type":"string"}}))).is_ok());
        assert!(read(&asked(json!({"nested":{"type":"object"}}))).is_err());
    }
}
