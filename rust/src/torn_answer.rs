//! A model answer that breaks off. The provider charges what it began; the engine counts only an answer that ended in
//! order with its closing event, and asks for every other one again. What the engine leaves out is counted here, from
//! what the relay (`tool_proxy`) passed on: the provider's own numbers where it had named them by then, otherwise an
//! estimate of four characters to a token. Where a stream ends in order without that event, only the forms tried with
//! the engine count (chat completions, Anthropic, OpenAI Responses): in another one the end may be unknown here, and a
//! finished answer must not count twice.
use axum::body::Bytes;
use lumen_engine::frames::Events;
use serde_json::{Map, Value, json};

pub(crate) struct Answer {
    request: Bytes,
    /// `None`: no event stream (Bedrock's binary frames). Of such an answer only a break is known.
    events: Option<Events>,
    usage: Map<String, Value>,
    /// Characters of the answer that arrived.
    received: usize,
    began: bool,
    /// Chat completions, Anthropic or OpenAI Responses.
    known: bool,
    /// The provider refused inside the stream.
    refused: bool,
    /// Why the answer stopped has arrived (chat completions, Gemini).
    stopped: bool,
    /// The provider's numbers for the whole answer have arrived.
    settled: bool,
    /// The closing event has arrived, or the reason to stop.
    closed: bool,
    /// The event at which the engine takes the answer as complete has arrived.
    over: bool,
}

impl Answer {
    pub(crate) fn new(request: Bytes, event_stream: bool) -> Self {
        Self {
            request,
            events: event_stream.then(Events::default),
            usage: Map::new(),
            received: 0,
            began: false,
            known: false,
            refused: false,
            stopped: false,
            settled: false,
            closed: false,
            over: false,
        }
    }

    /// The stream has said that the answer is complete, and the engine counts it from then on: a connection that breaks
    /// afterwards breaks no answer.
    pub(crate) fn over(&self) -> bool {
        self.over
    }

    /// The provider refused inside the stream: no whole answer, though the stream may end in order.
    pub(crate) fn refused(&self) -> bool {
        self.refused
    }

    pub(crate) fn read(&mut self, bytes: &[u8]) {
        let Some(events) = &mut self.events else {
            self.began |= !bytes.is_empty();
            return;
        };
        match events.push(bytes, false) {
            Ok(frames) => {
                for line in frames.into_iter().flatten() {
                    if let Some(data) = line.strip_prefix(b"data:") {
                        self.event(data.trim_ascii());
                    }
                }
            }
            Err(_) => self.events = None,
        }
    }

    fn event(&mut self, data: &[u8]) {
        // Chat completions' closing line. Without a reason to stop before it the engine asks again.
        if data == b"[DONE]" {
            self.over |= self.stopped;
            return;
        }
        let Ok(event) = serde_json::from_slice::<Value>(data) else {
            return;
        };
        let kind = event["type"]
            .as_str()
            .or_else(|| event["event_type"].as_str())
            .unwrap_or_default();
        // A refusal told inside the stream is no part of an answer.
        if kind == "error" || !event["error"].is_null() {
            self.refused = true;
            return;
        }
        self.refused |= kind == "response.failed";
        self.began = true;
        self.known |=
            event["choices"].is_array() || kind == "message_start" || kind.starts_with("response.");
        let closing = matches!(
            kind,
            "message_stop" | "response.completed" | "response.incomplete" | "interaction.completed"
        );
        self.over |= closing;
        self.stopped |= ["/choices/0/finish_reason", "/candidates/0/finishReason"]
            .iter()
            .any(|at| event.pointer(at).is_some_and(Value::is_string));
        for usage in [
            "/usage",
            "/message/usage",
            "/response/usage",
            "/interaction/usage",
            "/usageMetadata",
        ]
        .iter()
        .filter_map(|at| event.pointer(at)?.as_object())
        {
            // A later report leaves what it does not name as `null` (Anthropic).
            self.usage.extend(
                usage
                    .iter()
                    .filter(|(_, count)| !count.is_null())
                    .map(|(name, count)| (name.clone(), count.clone())),
            );
            // Anthropic names the input at the start and Gemini counts along: neither is the whole answer yet.
            self.settled |=
                kind != "message_start" && (event.get("usageMetadata").is_none() || self.stopped);
        }
        // An answer with its reason to stop is finished even without the closing line.
        self.closed |= self.stopped || closing;
        self.received += chars(&event["delta"], false);
        for list in ["choices", "candidates"] {
            for choice in event[list].as_array().into_iter().flatten() {
                self.received += chars(&choice["delta"], false) + chars(&choice["content"], false);
            }
        }
    }

    /// The counters of an answer the engine does not count: one that broke off (`broke`), or one that ended without its
    /// closing event. `None` for every other, where nothing of an answer arrived, and for a refusal before any of its
    /// text. `estimated`: not every number is the provider's.
    pub(crate) fn torn(self, broke: bool) -> Option<Value> {
        if !self.began
            || self.refused && self.received == 0
            || !broke && (self.closed || self.events.is_none() || !self.known)
        {
            return None;
        }
        let usage = Value::Object(self.usage);
        let named = |paths: &[&str]| paths.iter().find_map(|path| usage.pointer(path)?.as_u64());
        let cached = named(&[
            "/prompt_tokens_details/cached_tokens",
            "/input_tokens_details/cached_tokens",
            "/cachedContentTokenCount",
            "/total_cached_tokens",
        ])
        .unwrap_or(0);
        let thought_within = named(&[
            "/completion_tokens_details/reasoning_tokens",
            "/output_tokens_details/reasoning_tokens",
        ])
        .unwrap_or(0);
        let thought_beside = named(&["/thoughtsTokenCount", "/total_thought_tokens"]).unwrap_or(0);
        let sent = named(&[
            "/prompt_tokens",
            "/input_tokens",
            "/promptTokenCount",
            "/total_input_tokens",
        ]);
        let said = named(&[
            "/completion_tokens",
            "/output_tokens",
            "/candidatesTokenCount",
            "/total_output_tokens",
        ]);
        // As the engine splits them: what was read from the cache and what was thought are counted apart.
        let input = sent.map_or_else(
            || {
                serde_json::from_slice::<Value>(&self.request)
                    .map_or(0, |request| tokens(chars(&request, true)))
            },
            |sent| sent.saturating_sub(cached),
        );
        let output = match said {
            Some(said) if self.settled => said.saturating_sub(thought_within),
            said => said.unwrap_or(0).max(tokens(self.received)),
        };
        Some(json!({
            "input": input,
            "output": output,
            "reasoning": thought_within + thought_beside,
            "cache_read": cached + named(&["/cache_read_input_tokens"]).unwrap_or(0),
            "cache_write": named(&["/cache_creation_input_tokens"]).unwrap_or(0),
            "estimated": sent.is_none() || said.is_none() || !self.settled,
        }))
    }
}

/// four characters to a token, and a picture or file sent along counts nothing; a tokenizer per model once
/// the estimate has to be closer than that.
fn tokens(chars: usize) -> u64 {
    (chars as u64).div_ceil(4)
}

/// The characters a model reads or writes in `value`; `keys` also counts the names of its fields, as tool schemas are
/// made of them. Without them `type` and `role` are left out too: they name the form of a piece of an answer, not its
/// text.
fn chars(value: &Value, keys: bool) -> usize {
    match value {
        Value::String(text) if !binary(text) => text.chars().count(),
        Value::Array(items) => items.iter().map(|item| chars(item, keys)).sum(),
        Value::Object(fields) => fields
            .iter()
            .filter(|(name, _)| keys || !matches!(name.as_str(), "type" | "role"))
            .map(|(name, item)| chars(item, keys) + if keys { name.len() } else { 0 })
            .sum(),
        _ => 0,
    }
}

/// A picture or file in the request: megabytes of base64 that cost a model far fewer tokens than their length.
fn binary(text: &str) -> bool {
    text.starts_with("data:") && text.contains(";base64,")
        || text.len() > 1000
            && text
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"+/=-_".contains(&b))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn answer(request: Value, events: &[Value]) -> Answer {
        let mut answer = Answer::new(request.to_string().into(), true);
        for event in events {
            answer.read(format!("data: {event}\n\n").as_bytes());
        }
        answer
    }

    #[test]
    fn a_refusal_inside_the_stream_and_a_silent_break_cost_nothing() {
        let error = json!({"type":"error","error":{"type":"overloaded_error"}});
        assert_eq!(answer(json!({}), &[error]).torn(true), None);
        assert_eq!(answer(json!({}), &[]).torn(true), None);
    }

    #[test]
    fn a_refusal_after_the_opening_event_costs_nothing_while_no_text_came() {
        let openings = [
            (
                json!({"type":"message_start","message":{"usage":{"input_tokens":900,"output_tokens":1}}}),
                json!({"type":"error","error":{"type":"overloaded_error"}}),
                json!({"type":"content_block_delta","delta":{"type":"text_delta","text":"Hallo"}}),
            ),
            (
                json!({"type":"response.created","response":{"usage":null}}),
                json!({"type":"response.failed","response":{"error":{"code":"server_error"}}}),
                json!({"type":"response.output_text.delta","delta":"Hallo"}),
            ),
            (
                json!({"choices":[{"delta":{"role":"assistant","content":""}}]}),
                json!({"error":{"message":"overloaded"}}),
                json!({"choices":[{"delta":{"content":"Hallo"}}]}),
            ),
        ];
        for (opening, refusal, text) in openings {
            for broke in [false, true] {
                let refused = answer(json!({}), &[opening.clone(), refusal.clone()]);
                assert_eq!(refused.torn(broke), None, "{opening} {broke}");
                let begun = answer(json!({}), &[opening.clone(), text.clone(), refusal.clone()]);
                assert!(begun.torn(broke).is_some(), "{opening} {broke}");
            }
        }
    }

    /// From these events on the engine counts the answer itself, however its connection ends.
    #[test]
    fn an_answer_is_over_with_the_event_that_closes_it() {
        let stop = json!({"choices":[{"delta":{},"finish_reason":"stop"}]});
        let text = json!({"choices":[{"delta":{"content":"Hallo"}}]});
        let done = |events: &[Value]| {
            let mut answer = answer(json!({}), events);
            answer.read(b"data: [DONE]\n\n");
            answer
        };
        assert!(!answer(json!({}), std::slice::from_ref(&stop)).over());
        assert!(done(std::slice::from_ref(&stop)).over());
        for kind in ["message_stop", "response.completed", "response.incomplete"] {
            assert!(answer(json!({}), &[json!({"type":kind})]).over(), "{kind}");
        }
        assert!(answer(json!({}), &[json!({"event_type":"interaction.completed"})]).over());
        // Without a reason to stop, a refusal or not, the engine asks again: the closing line makes nothing whole.
        let refused = json!({"error":{"message":"overloaded"}});
        for events in [vec![text.clone()], vec![text, refused]] {
            assert!(!done(&events).over(), "{events:?}");
            assert!(done(&events).torn(false).is_some(), "{events:?}");
        }
    }

    /// A finished answer in a form whose closing event is not known here must not count a second time.
    #[test]
    fn only_a_break_counts_in_a_form_whose_end_is_not_known() {
        let events = [
            json!({"type":"content-delta","delta":{"message":{"content":{"text":"Hallo"}}}}),
            json!({"type":"message-end","delta":{"finish_reason":"COMPLETE"}}),
        ];
        assert_eq!(answer(json!({}), &events).torn(false), None);
        assert!(answer(json!({}), &events).torn(true).is_some());
        // Chat completions with a reason to stop is finished, whether or not numbers came with it.
        let finished = json!({"choices":[{"delta":{},"finish_reason":"stop"}]});
        assert_eq!(answer(json!({}), &[finished]).torn(false), None);
    }

    #[test]
    fn only_a_break_is_known_of_an_answer_that_is_no_event_stream() {
        let mut binary = Answer::new("{}".into(), false);
        binary.read(&[0, 1, 2]);
        assert_eq!(binary.torn(false), None);
    }

    #[test]
    fn a_later_report_keeps_what_it_leaves_out() {
        let events = [
            json!({"type":"message_start","message":{"usage":{"input_tokens":900,"cache_read_input_tokens":50,"output_tokens":1}}}),
            json!({"type":"message_delta","usage":{"input_tokens":null,"cache_read_input_tokens":null,"output_tokens":20}}),
        ];
        let lost = answer(json!({}), &events).torn(true).unwrap();
        assert_eq!(
            lost,
            json!({"input":900,"output":20,"reasoning":0,"cache_read":50,"cache_write":0,"estimated":false})
        );
    }

    #[test]
    fn pictures_do_not_count_as_text() {
        let picture = "A".repeat(100_000);
        let request = json!({"messages":[{"content":[
            {"image_url":{"url":format!("data:image/png;base64,{picture}")}},
            {"source":{"type":"base64","data":picture}},
            {"text":"Wort ".repeat(800)}]}]});
        let chunk = json!({"choices":[{"delta":{"content":"abcdefgh"}}]});
        let lost = answer(request, &[chunk]).torn(true).unwrap();
        assert!(
            (1000..1100).contains(&lost["input"].as_u64().unwrap()),
            "{lost}"
        );
        assert_eq!(
            (&lost["output"], &lost["estimated"]),
            (&json!(2), &json!(true))
        );
    }

    #[test]
    fn gemini_counts_along_and_is_whole_with_its_reason_to_stop() {
        let part = |reason: Value, said: u64| {
            json!({"candidates":[{"content":{"parts":[{"text":"Hallo"}]},"finishReason":reason}],
                "usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":said,
                    "thoughtsTokenCount":3,"cachedContentTokenCount":40}})
        };
        let early = answer(json!({}), &[part(Value::Null, 1)])
            .torn(true)
            .unwrap();
        assert_eq!(
            (&early["input"], &early["estimated"]),
            (&json!(60), &json!(true))
        );
        assert_eq!(
            answer(json!({}), &[part(json!("STOP"), 9)]).torn(false),
            None
        );
        let whole = answer(json!({}), &[part(json!("STOP"), 9)])
            .torn(true)
            .unwrap();
        assert_eq!(
            whole,
            json!({"input":60,"output":9,"reasoning":3,"cache_read":40,"cache_write":0,"estimated":false})
        );
    }
}
