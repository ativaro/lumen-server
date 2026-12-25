//! Results requiring a fresh confirmation stay with the worker. Only a reference
//! crosses MCP: the id of the call, whose receipt keeps the result. So a later
//! listener of the engine session (after a wait, a restart or in a follow-up) finds it again (`restore`).
use super::{ApiError, Bytes, CALL, ENDED, Host, Instant, Value, json};
use serde::Deserialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{Arc, Mutex},
};
use uuid::Uuid;
const PREFIX: &str = "lumen-pending:";
const UNAVAILABLE: &str = "Result unavailable. Do not repeat the operation. Check its receipt.";
/// Said for what her computer did not agree to. The receipt is held back by the same computer, so reading it again right
/// away would only loop.
const HELD_BACK: &str = "Result held back: the person's computer did not confirm it (off, disconnected, or Lumen not allowed there). Do not repeat the operation. Tell the person; read the receipt only once the computer is back.";
struct Entry {
    devices: Vec<Uuid>,
    /// None: its computer refused it to an earlier listener.
    text: Option<String>,
    stage: Stage,
}
#[derive(Clone, Copy, PartialEq)]
enum Stage {
    /// Not delivered yet: a request that carries it asks its computer first.
    Open,
    /// Its computer did not say yes: the model does not get it.
    Refused,
    /// The model service has accepted a request that carried it with her yes.
    Delivered,
}

/// A result an earlier listener held, as the dispatcher reads it back from the receipt.
#[derive(Deserialize)]
struct Kept {
    call: Uuid,
    devices: Vec<Uuid>,
    /// None: its computer refused.
    text: Option<String>,
    delivered: bool,
}

/// What `prepare` made of a model request.
struct Prepared {
    body: Bytes,
    /// Results that need a fresh confirmation before this request leaves.
    waiting: BTreeSet<Uuid>,
    /// References this listener does not know.
    unknown: BTreeSet<Uuid>,
}

fn reference(text: &str) -> Option<Uuid> {
    let call = text.strip_prefix(PREFIX).filter(|call| call.len() == 32)?;
    Uuid::try_parse(call).ok()
}

#[derive(Default)]
pub(super) struct Deliveries(Mutex<BTreeMap<Uuid, Entry>>);

impl Deliveries {
    /// Only internal dispatcher metadata can create a reference. No command,
    /// account or result data is encoded in it. Retries retain the original slot.
    pub(super) fn hold(&self, mut reply: Value) -> Result<Value, ApiError> {
        let Some(binding) = reply.as_object_mut().and_then(|r| r.remove("_delivery")) else {
            return Ok(reply);
        };
        let (id, devices): (Uuid, Vec<Uuid>) =
            serde_json::from_value(binding).map_err(|_| ENDED)?;
        let Some([item]) = reply["content"].as_array_mut().map(Vec::as_mut_slice) else {
            return Err(ENDED);
        };
        if devices.is_empty() || item["type"] != "text" {
            return Err(ENDED);
        }
        let Value::String(text) = item["text"].take() else {
            return Err(ENDED);
        };
        let mut entries = self.0.lock().map_err(|_| ENDED)?;
        let entry = entries.entry(id).or_insert_with(|| Entry {
            devices: devices.clone(),
            text: Some(text),
            stage: Stage::Open,
        });
        if entry.devices != devices {
            return Err(ENDED);
        }
        item["text"] = json!(format!("{PREFIX}{}", id.simple()));
        // The engine puts the text of a failed call into words of its own, and a reference has to stand alone. What
        // failed is said by the result itself.
        reply["isError"] = json!(false);
        Ok(reply)
    }

    /// Replace only complete string values, never a substring in model or user text.
    /// An uncertain delivery cannot authorize a second one.
    fn prepare(&self, raw: &Bytes) -> Result<Prepared, ApiError> {
        let (mut waiting, mut unknown) = (BTreeSet::new(), BTreeSet::new());
        if !std::str::from_utf8(raw).is_ok_and(|body| body.contains(PREFIX)) {
            return Ok(Prepared {
                body: raw.clone(),
                waiting,
                unknown,
            });
        }
        let mut value: Value = serde_json::from_slice(raw).map_err(|_| ENDED)?;
        let entries = self.0.lock().map_err(|_| ENDED)?;
        // The opaque reference is a capability only in a structured tool result.
        // Never resolve user, assistant, system, tool description or argument text.
        let mut pending = vec![(&mut value, false)];
        while let Some((field, output)) = pending.pop() {
            match field {
                Value::String(text) if reference(text).is_some() => {
                    *text = match reference(text).filter(|_| output) {
                        None => UNAVAILABLE.to_owned(),
                        Some(call) => match entries.get(&call) {
                            None => {
                                unknown.insert(call);
                                UNAVAILABLE.to_owned()
                            }
                            Some(Entry {
                                text: Some(plain),
                                stage,
                                ..
                            }) if *stage != Stage::Refused => {
                                if *stage == Stage::Open {
                                    waiting.insert(call);
                                }
                                plain.clone()
                            }
                            Some(_) => HELD_BACK.to_owned(),
                        },
                    };
                }
                Value::Array(v) => pending.extend(v.iter_mut().map(|child| (child, output))),
                Value::Object(m) => {
                    let result = m.get("role").is_some_and(|v| v == "tool")
                        || matches!(
                            m.get("type").and_then(Value::as_str),
                            Some("tool_result" | "function_call_output")
                        );
                    for (key, child) in m.iter_mut() {
                        // Gemini nests a result: contents, parts, functionResponse, response, content.
                        let slot = key == "functionResponse"
                            || result && matches!(key.as_str(), "content" | "output")
                            || output && matches!(key.as_str(), "text" | "response" | "content");
                        if slot
                            || matches!(
                                key.as_str(),
                                "messages" | "input" | "content" | "contents" | "parts"
                            )
                        {
                            pending.push((child, slot));
                        }
                    }
                }
                _ => {}
            }
        }
        drop(entries);
        Ok(Prepared {
            body: Bytes::from(serde_json::to_vec(&value).map_err(|_| ENDED)?),
            waiting,
            unknown,
        })
    }
    fn restore(&self, kept: Vec<Kept>) -> Result<(), ApiError> {
        let mut entries = self.0.lock().map_err(|_| ENDED)?;
        for held in kept {
            let stage = match (held.delivered, &held.text) {
                (true, _) => Stage::Delivered,
                (false, Some(_)) => Stage::Open,
                (false, None) => Stage::Refused,
            };
            entries.entry(held.call).or_insert(Entry {
                devices: held.devices,
                text: held.text,
                stage,
            });
        }
        Ok(())
    }
    fn devices(&self, waiting: &BTreeSet<Uuid>) -> Result<BTreeSet<Uuid>, ApiError> {
        let entries = self.0.lock().map_err(|_| ENDED)?;
        Ok(waiting
            .iter()
            .filter_map(|id| entries.get(id))
            .flat_map(|entry| entry.devices.iter().copied())
            .collect())
    }
    /// Whether another request was told no for one of these meanwhile.
    fn refused(&self, calls: &BTreeSet<Uuid>) -> bool {
        let Ok(entries) = self.0.lock() else {
            return true;
        };
        calls
            .iter()
            .any(|id| entries.get(id).is_some_and(|e| e.stage == Stage::Refused))
    }
    /// Moves those of `calls` whose stage `from` admits to `to`, and returns them.
    fn advance(
        &self,
        calls: &BTreeSet<Uuid>,
        from: impl Fn(&Entry) -> bool,
        to: Stage,
    ) -> BTreeSet<Uuid> {
        let mut moved = BTreeSet::new();
        if let Ok(mut entries) = self.0.lock() {
            for id in calls {
                if let Some(entry) = entries.get_mut(id)
                    && from(entry)
                {
                    entry.stage = to;
                    moved.insert(*id);
                }
            }
        }
        moved
    }
}
impl Host {
    pub(crate) async fn prepare_model(
        self: &Arc<Self>,
        raw: Bytes,
    ) -> Result<(Bytes, BTreeSet<Uuid>), ApiError> {
        let mut prepared = self.deliveries.prepare(&raw)?;
        if !prepared.unknown.is_empty() {
            // Held by an earlier listener of this engine session. A lookup that fails fails the request: going
            // on without the result would change the history again with the next one.
            let turn = self.turn(None, Instant::now() + CALL).await?;
            let kept = self.run(turn, "restore", json!(prepared.unknown)).await?;
            self.deliveries
                .restore(serde_json::from_value(kept).map_err(|_| ENDED)?)?;
            prepared = self.deliveries.prepare(&raw)?;
        }
        Ok((prepared.body, prepared.waiting))
    }
    /// What became of a first delivery, kept with the run for its later listeners. A mark that cannot
    /// be written leaves the result as never delivered: its computer is asked again.
    async fn mark(self: &Arc<Self>, calls: &BTreeSet<Uuid>, delivered: bool) {
        if calls.is_empty() {
            return;
        }
        if let Ok(turn) = self.turn(None, Instant::now() + CALL).await {
            let _ = self
                .run(
                    turn,
                    "settled",
                    json!({"calls":calls,"delivered":delivered}),
                )
                .await;
        }
    }
    pub(crate) async fn confirm_model(
        self: &Arc<Self>,
        waiting: &BTreeSet<Uuid>,
    ) -> Result<(), ApiError> {
        if waiting.is_empty() {
            return self.check().await;
        }
        let devices = self.deliveries.devices(waiting)?;
        let answer = self.ask(&devices).await;
        if answer == Some(true) && self.is_active() {
            // Her no to another request that carries one of these came first: it does not leave after all. What
            // this one carries beside it is not refused by that.
            if self.deliveries.refused(waiting) {
                return Err(ENDED);
            }
            return Ok(());
        }
        // Each computer answers for itself: asked alone, it keeps back only what holds something of its own.
        let mut says = BTreeMap::new();
        for device in &devices {
            let said = if devices.len() == 1 {
                answer
            } else if self.is_active() {
                self.ask(&BTreeSet::from([*device])).await
            } else {
                None
            };
            says.insert(*device, said);
        }
        // What another request has delivered meanwhile stays: the model service has it.
        let back = |said: Option<bool>| {
            let of_one = |e: &Entry| e.devices.iter().any(|d| says.get(d) == Some(&said));
            self.deliveries.advance(
                waiting,
                |e| e.stage == Stage::Open && of_one(e),
                Stage::Refused,
            )
        };
        // Only a no holds for later listeners. A question that failed is asked again by them.
        self.mark(&back(Some(false)), false).await;
        back(None);
        Err(ENDED)
    }
    /// What these computers say together: `None` when there is no answer.
    async fn ask(self: &Arc<Self>, devices: &BTreeSet<Uuid>) -> Option<bool> {
        let turn = self.turn(None, Instant::now() + CALL).await.ok()?;
        self.run(turn, "confirm", json!(devices))
            .await
            .ok()?
            .as_bool()
    }
    /// The model service accepted a request that carried these results with her computer's yes. That this very
    /// request had it is the caller's to say (`tool_proxy`).
    pub(crate) async fn delivered(self: &Arc<Self>, carried: &BTreeSet<Uuid>) {
        let sent =
            self.deliveries
                .advance(carried, |e| e.stage != Stage::Delivered, Stage::Delivered);
        self.mark(&sent, true).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_receipt_one_listener_one_delivery() {
        let current = Deliveries::default();
        let foreign = Deliveries::default();
        let device = Uuid::new_v4();
        let id = Uuid::new_v4();
        let original = json!({"_delivery":[id,[device]],"content":[{"type":"text","text":"sensitive-result"}]});
        let held = current.hold(original.clone()).map_err(|e| e.1).unwrap();
        assert!(!held.to_string().contains("sensitive-result"));
        assert!(held.get("_delivery").is_none());
        let reference = &held["content"][0]["text"];
        let plain=Bytes::from(json!({"messages":[{"role":"user","content":reference},{"role":"assistant","content":reference}]}).to_string());
        let out = current.prepare(&plain).map_err(|e| e.1).unwrap();
        assert!(out.waiting.is_empty() && out.unknown.is_empty());
        assert!(!String::from_utf8_lossy(&out.body).contains("sensitive-result"));
        let forged =
            json!({"_delivery":[id,[Uuid::new_v4()]],"content":[{"type":"text","text":"foreign"}]});
        assert!(current.hold(forged).is_err());
        let field = json!({"role":"tool","tool_call_id":"one","content":reference});
        let request = Bytes::from(json!({"messages":[field,field]}).to_string());
        let other = foreign.prepare(&request).map_err(|e| e.1).unwrap();
        assert_eq!(other.unknown, BTreeSet::from([id]));
        assert!(!String::from_utf8_lossy(&other.body).contains("sensitive-result"));
        let first = current.prepare(&request).map_err(|e| e.1).unwrap();
        assert!(String::from_utf8_lossy(&first.body).contains("sensitive-result"));
        assert_eq!(first.waiting, BTreeSet::from([id]));
        assert_eq!(
            current.devices(&first.waiting).map_err(|e| e.1).unwrap(),
            BTreeSet::from([device])
        );
        // The engine repeats a call: the same place, not a second result.
        assert_eq!(current.hold(original).map_err(|e| e.1).unwrap(), held);
        let again = current.prepare(&request).map_err(|e| e.1).unwrap();
        assert_eq!((again.body, again.waiting), (first.body, first.waiting));
    }
    /// The engine would put a failed call's text into words of its own, where no reference resolves.
    #[test]
    fn a_held_result_is_no_failed_call_to_the_engine() {
        let failed = json!({"_delivery":[Uuid::new_v4(),[Uuid::new_v4()]],"content":[{"type":"text","text":"{\"error\": \"refused\"}"}],"isError":true});
        let held = Deliveries::default().hold(failed).map_err(|e| e.1).unwrap();
        assert_eq!(held["isError"], false);
    }
    /// How each protocol of the engine writes a tool result, and what is none.
    #[test]
    fn every_protocol_gets_the_result() {
        let current = Deliveries::default();
        let held = json!({"_delivery":[Uuid::new_v4(),[Uuid::new_v4()]],"content":[{"type":"text","text":"sensitive-result"}]});
        let held = current.hold(held).map_err(|e| e.1).unwrap()["content"][0]["text"].take();
        let sees = |body: Value| {
            let out = current
                .prepare(&Bytes::from(body.to_string()))
                .map_err(|e| e.1)
                .unwrap();
            String::from_utf8_lossy(&out.body).contains("sensitive-result")
        };
        for body in [
            json!({"messages":[{"role":"tool","tool_call_id":"one","content":held}]}),
            json!({"messages":[{"role":"user","content":[{"type":"tool_result","tool_use_id":"one","content":held}]}]}),
            json!({"messages":[{"role":"user","content":[{"type":"tool_result","tool_use_id":"one","content":[{"type":"text","text":held}]}]}]}),
            json!({"input":[{"type":"function_call_output","call_id":"one","output":held}]}),
            json!({"input":[{"type":"function_call_output","call_id":"one","output":[{"type":"input_text","text":held}]}]}),
            json!({"contents":[{"role":"user","parts":[{"functionResponse":{"name":"run","response":{"name":"run","content":held}}}]}]}),
        ] {
            assert!(sees(body.clone()), "{body}");
        }
        for body in [
            json!({"contents":[{"role":"user","parts":[{"text":held}]}]}),
            json!({"contents":[{"role":"model","parts":[{"functionCall":{"name":"run","args":{"content":held}}}]}]}),
            json!({"systemInstruction":{"parts":[{"text":held}]}}),
        ] {
            assert!(!sees(body.clone()), "{body}");
        }
    }
    #[test]
    fn ordinary_text_is_no_authority() {
        let current = Deliveries::default();
        let reply = json!({"content":[{"type":"text","text":"sensitive-result"}]});
        assert_eq!(current.hold(reply.clone()).map_err(|e| e.1).unwrap(), reply);
        let input = Bytes::from(json!({"text":"someone wrote lumen-pending:example"}).to_string());
        let out = current.prepare(&input).map_err(|e| e.1).unwrap();
        assert_eq!(out.body, input);
        assert!(out.waiting.is_empty() && out.unknown.is_empty());
    }
}
