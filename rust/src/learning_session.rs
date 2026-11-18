//! Pure learning-tool state: evidence and one submission, with no database or provider access.
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::io::{Read, Write};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Context {
    user_message: String,
    existing: Vec<Value>,
    previous_answer: Value,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct State {
    context: Context,
    solutions: bool,
    read: bool,
    calls: u64,
    items: Option<Vec<Item>>,
    accepted: Option<Vec<Value>>,
}
#[derive(Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Item {
    title: String,
    text: String,
    evidence: String,
    path: String,
    source_answer: String,
    kind: String,
    scope: String,
    correction: bool,
    confirmed: bool,
}
#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Input {
    New {
        parent: i32,
        context: Context,
        solutions: bool,
    },
    Call {
        parent: i32,
        state: State,
        name: String,
        arguments: Value,
    },
}
fn valid_text(value: &str, max: usize) -> bool {
    value.chars().count() <= max && !value.contains('\0')
}

fn call(state: &mut State, name: &str, arguments: Value) -> Result<Value, &'static str> {
    state.calls = state.calls.saturating_add(1);
    if state.calls > 6 || !arguments.is_object() {
        return Err("Learning tool limit");
    }
    if name == "lumen_memory_learning_context"
        && arguments.as_object().is_some_and(|v| v.is_empty())
    {
        state.read = true;
        return Ok(json!(state.context));
    }
    if name != "lumen_memory_learn"
        || arguments
            .as_object()
            .is_none_or(|v| v.len() != 1 || !v.contains_key("memories"))
        || !state.read
    {
        return Err("Read the authorized learning context first");
    }
    let items: Vec<Item> = serde_json::from_value(arguments["memories"].clone())
        .map_err(|_| "Invalid learning fields")?;
    if let Some(previous) = &state.items {
        if *previous != items {
            return Err("Learning already submitted");
        }
        return Ok(json!({"submitted":previous.len(),"state":"pending_validation"}));
    }
    if items.len() > 3 {
        return Err("Invalid learning items");
    }
    let mut accepted = Vec::new();
    for item in &items {
        if !matches!(
            item.kind.as_str(),
            "preference" | "fact" | "decision" | "solution"
        ) || !matches!(item.scope.as_str(), "global" | "project")
            || !valid_text(&item.title, 120)
            || !valid_text(&item.text, if item.kind == "solution" { 1600 } else { 800 })
            || !valid_text(&item.evidence, 500)
            || !valid_text(&item.path, 1000)
            || !valid_text(&item.source_answer, 200)
            || item
                .title
                .trim_matches(lumen_memory::unicode::whitespace)
                .is_empty()
            || item
                .text
                .trim_matches(lumen_memory::unicode::whitespace)
                .is_empty()
            || item
                .evidence
                .trim_matches(lumen_memory::unicode::whitespace)
                .is_empty()
            || !state.context.user_message.contains(&item.evidence)
        {
            return Err("Invalid learning evidence");
        }
        if item.kind == "solution" {
            let context = &state.context.previous_answer;
            if !state.solutions
                || !item.confirmed
                || context["id"].as_str().is_none_or(str::is_empty)
                || context["id"] != item.source_answer
                || context["answer"]
                    .as_str()
                    .is_none_or(|v| v.is_empty() || v.chars().count() > 8000)
            {
                return Err("Invalid learning evidence");
            }
        }
        if !item.path.is_empty()
            && !state
                .context
                .existing
                .iter()
                .any(|old| old["path"] == item.path && old["memory"]["automatic"] == true)
        {
            return Err("Existing memory is not an automatic candidate");
        }
        accepted.push(json!({"title":item.title,"text":item.text,"evidence":item.evidence,"path":item.path,"kind":item.kind,"scope":item.scope,"correction":item.kind!="solution" && item.correction,"verification":if item.kind=="solution"{"user"}else{""}}));
    }
    state.items = Some(items);
    state.accepted = Some(accepted);
    Ok(json!({"submitted":state.items.as_ref().map_or(0,Vec::len),"state":"pending_validation"}))
}

fn opened(context: Context, solutions: bool) -> Result<State, &'static str> {
    if context
        .user_message
        .trim_matches(lumen_memory::unicode::whitespace)
        .is_empty()
        || !valid_text(&context.user_message, 6000)
        || context.existing.len() > 40
    {
        return Err("Invalid learning event");
    }
    Ok(State {
        context,
        solutions,
        read: false,
        calls: 0,
        items: None,
        accepted: None,
    })
}

/// taskexec: the learning tool of one bound run, held by the worker instead of a state file.
pub(crate) struct Session(State);
impl Session {
    pub(crate) fn new(
        user_message: &str,
        existing: Vec<Value>,
        previous_answer: Value,
        solutions: bool,
    ) -> Result<Self, &'static str> {
        let context = Context {
            user_message: user_message.to_owned(),
            existing,
            previous_answer,
        };
        opened(context, solutions).map(Self)
    }
    pub(crate) fn call(&mut self, name: &str, arguments: Value) -> Result<Value, &'static str> {
        call(&mut self.0, name, arguments)
    }
    pub(crate) fn calls(&self) -> u64 {
        self.0.calls
    }
    pub(crate) fn items(&self) -> Option<Value> {
        self.0.items.as_ref().map(|items| json!(items))
    }
}

pub(crate) fn accepted(
    context: Value,
    solutions: bool,
    items: Value,
) -> Result<Vec<Value>, crate::api::ApiError> {
    let mut state = State {
        context: serde_json::from_value(context).map_err(|_| crate::api::invalid())?,
        solutions,
        read: true,
        calls: 0,
        items: None,
        accepted: None,
    };
    call(&mut state, "lumen_memory_learn", json!({"memories":items}))
        .map_err(|_| crate::api::invalid())?;
    state.accepted.ok_or_else(crate::api::invalid)
}

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(4 * 1024 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = (|| -> Result<Value, &'static str> {
        if raw.len() > 4 * 1024 * 1024 {
            return Err("Learning state exceeds budget");
        }
        let input: Input = serde_json::from_slice(&raw).map_err(|_| "Invalid learning input")?;
        let parent = match &input {
            Input::New { parent, .. } | Input::Call { parent, .. } => *parent,
        };
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(parent) {
            return Err("Invalid learning parent");
        }
        match input {
            Input::New {
                context, solutions, ..
            } => Ok(json!({"state":opened(context, solutions)?})),
            Input::Call {
                mut state,
                name,
                arguments,
                ..
            } => {
                let result = call(&mut state, &name, arguments);
                Ok(match result {
                    Ok(result) => json!({"state":state,"result":result}),
                    Err(error) => json!({"state":state,"error":error}),
                })
            }
        }
    })();
    let value = match result {
        Ok(result) => json!({"result":result}),
        Err(error) => json!({"status":422,"detail":error}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
