//! Tools a run loads when it needs them. One mechanism for every run (docs/lumen-agent/zielbild.md, one run path):
//! a tool whose contract says `direct: false` is not listed with its definition. Its name stands in the one list of
//! `lumen_tool_call`, `lumen_tool_describe` answers its definition, and `lumen_tool_call` carries the call to the tool
//! itself. `tool_dispatch` unpacks the call before anything else, so rights, receipt, consent, write limit and replay
//! protection are those of a direct call; this module holds no state and decides nothing about rights.
use serde_json::{Value, json};

/// The two tools of the mechanism. They are no tools of the contract: they have no effect of their own.
pub(crate) const DESCRIBE: &str = "lumen_tool_describe";
pub(crate) const CALL: &str = "lumen_tool_call";
/// How many names one `lumen_tool_describe` takes, and how much of definitions it answers at once (bytes of their
/// JSON): what does not fit is named, and asked for again. The answer stays below the limit of every tool answer.
const NAMES: usize = 8;
const ANSWER: usize = 12_000;

/// The two entries of the listing, for the tools of this run that are not listed with their definition. `names` is
/// that set, in one order; the list of `CALL` is the only place the model learns them.
pub(crate) fn listing(names: &[String]) -> [Value; 2] {
    [
        json!({"name":DESCRIBE,
            "description":"Definitions of the tools of Lumen that are not listed with their definition (their names are in lumen_tool_call). Read a definition before you call the tool for the first time: what it does, when to use it and its parameters. Up to 8 names per call.",
            "inputSchema":{"type":"object","properties":{"names":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":NAMES}},"required":["names"],"additionalProperties":false}}),
        json!({"name":CALL,
            "description":"Call a tool of Lumen that is not listed with its definition: name is one of the names of this list, arguments are as its definition from lumen_tool_describe says. The call is checked, recorded and answered exactly like a call of a listed tool. Before you use a shell or the web for something an app of Lumen does (mail, calendar, Drive, notes, projects, notifications, vault, infrastructure, media), look in this list for its tool.",
            "inputSchema":{"type":"object","properties":{"name":{"type":"string","enum":names},"arguments":{"type":"object","additionalProperties":true}},"required":["name"],"additionalProperties":false}}),
    ]
}

/// The tool a `CALL` names and its arguments. A model that writes the arguments as a JSON text is understood; any
/// other form is refused with the reason, to be read by the model.
pub(crate) fn inner(arguments: &Value) -> Result<(&str, Value), &'static str> {
    let name = arguments["name"]
        .as_str()
        .filter(|name| !name.is_empty())
        .ok_or("lumen_tool_call needs name: the tool to call, one of the names of its list.")?;
    let given = match &arguments["arguments"] {
        Value::Null => json!({}),
        Value::String(text) => serde_json::from_str(text).unwrap_or(Value::Null),
        other => other.clone(),
    };
    if !given.is_object() {
        return Err(
            "lumen_tool_call: arguments must be an object with the parameters of the tool.",
        );
    }
    Ok((name, given))
}

/// What the engine's call means to the tool host: the call of the tool that stands inside a `CALL`, with the engine's
/// own request id, or the call itself. `Err` is a malformed `CALL`, answered to the model without any tool running.
pub(crate) fn unpack(data: &Value) -> Result<(Value, bool), &'static str> {
    if data["name"] != CALL {
        return Ok((data.clone(), false));
    }
    let (name, arguments) = inner(&data["arguments"])?;
    Ok((
        json!({"id":data["id"],"name":name,"arguments":arguments}),
        true,
    ))
}

/// The names one `DESCRIBE` asks for: one to `NAMES` different tool names.
pub(crate) fn asked(arguments: &Value) -> Result<Vec<String>, &'static str> {
    const WRONG: &str =
        "lumen_tool_describe needs names: one to eight names from the list of lumen_tool_call.";
    let mut names: Vec<String> = vec![];
    for name in arguments["names"].as_array().ok_or(WRONG)? {
        let name = name.as_str().filter(|name| !name.is_empty()).ok_or(WRONG)?;
        if !names.iter().any(|known| known == name) {
            names.push(name.to_owned());
        }
    }
    if names.is_empty() || names.len() > NAMES {
        return Err(WRONG);
    }
    Ok(names)
}

/// Whether one more definition of `bytes` still fits into an answer that holds `size` bytes of definitions. The first
/// one always does, so that every tool can be described.
pub(crate) fn fits(size: usize, bytes: usize) -> bool {
    size == 0 || size + bytes <= ANSWER
}

/// The answer of `DESCRIBE`: the definitions as they are listed for tools that have one, `unavailable` for names this
/// run may not use, `more` for what did not fit into one answer.
pub(crate) fn answer(tools: Vec<Value>, unavailable: Vec<String>, more: Vec<String>) -> Value {
    let mut answer = json!({ "tools": tools });
    if !unavailable.is_empty() {
        answer["unavailable"] = json!(unavailable);
    }
    if !more.is_empty() {
        answer["more"] = json!(more);
        answer["hint"] = json!("These did not fit into one answer: ask for them again.");
    }
    answer
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_call_unpacks_to_the_call_of_its_tool_and_keeps_the_request_id() {
        let data = json!({"id":7,"name":CALL,"arguments":{"name":"lumen_notes_create","arguments":{"title":"A"}}});
        let (inner, wrapped) = unpack(&data).unwrap();
        assert!(wrapped);
        assert_eq!(
            inner,
            json!({"id":7,"name":"lumen_notes_create","arguments":{"title":"A"}})
        );
        // No arguments mean none; arguments written as a JSON text are the same arguments.
        let bare = json!({"id":1,"name":CALL,"arguments":{"name":"lumen_wait"}});
        assert_eq!(unpack(&bare).unwrap().0["arguments"], json!({}));
        let text = json!({"id":1,"name":CALL,"arguments":{"name":"lumen_wait","arguments":"{\"seconds\":1}"}});
        assert_eq!(unpack(&text).unwrap().0["arguments"], json!({"seconds":1}));
        // Any other call passes as it is.
        let direct = json!({"id":2,"name":"lumen_wait","arguments":{"seconds":1}});
        assert_eq!(unpack(&direct).unwrap(), (direct, false));
    }

    #[test]
    fn a_malformed_call_is_refused_for_the_model_to_read() {
        for arguments in [
            json!({}),
            json!({"name":""}),
            json!({"name":3}),
            json!({"name":"lumen_wait","arguments":[1]}),
            json!({"name":"lumen_wait","arguments":"seconds"}),
        ] {
            let data = json!({"id":1,"name":CALL,"arguments":arguments});
            assert!(unpack(&data).is_err(), "{data}");
        }
    }

    #[test]
    fn the_listing_enumerates_the_names_once() {
        let names = vec!["lumen_a".to_owned(), "lumen_b".to_owned()];
        let [describe, call] = listing(&names);
        assert_eq!(describe["name"], DESCRIBE);
        assert_eq!(call["name"], CALL);
        assert_eq!(
            call["inputSchema"]["properties"]["name"]["enum"],
            json!(["lumen_a", "lumen_b"])
        );
        assert!(
            describe["inputSchema"]
                .to_string()
                .matches("lumen_a")
                .count()
                == 0
        );
    }

    #[test]
    fn a_description_asks_for_one_to_eight_different_names_and_says_what_does_not_fit() {
        assert_eq!(
            asked(&json!({"names":["lumen_a","lumen_a","lumen_b"]})).unwrap(),
            ["lumen_a", "lumen_b"]
        );
        let nine: Vec<String> = (0..9).map(|i| format!("lumen_{i}")).collect();
        for names in [
            json!([]),
            json!([""]),
            json!([1]),
            json!(nine),
            json!("lumen_a"),
        ] {
            assert!(asked(&json!({ "names": names })).is_err());
        }
        assert!(asked(&json!({})).is_err());
        // The first definition always fits; further ones only while the answer stays below the limit.
        assert!(fits(0, ANSWER * 2) && fits(ANSWER - 10, 10) && !fits(ANSWER - 10, 11));
        let answered = answer(
            vec![json!({"name":"lumen_a"})],
            vec!["lumen_x".into()],
            vec!["lumen_b".into()],
        );
        assert_eq!(answered["unavailable"], json!(["lumen_x"]));
        assert_eq!(answered["more"], json!(["lumen_b"]));
        assert!(answer(vec![], vec![], vec![]).get("more").is_none());
    }
}
