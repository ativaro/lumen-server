//! Results requiring a fresh confirmation stay with the worker. Only a reference
//! crosses MCP. Its namespace is a single listener (one task generation).
use super::{ApiError, Bytes, CALL, ENDED, Host, Instant, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{Arc, Mutex},
};
use uuid::Uuid;
const PREFIX: &str = "lumen-pending:";
const UNAVAILABLE: &str = "Result unavailable. Do not repeat the operation. Check its receipt.";
struct Entry {
    reference: String,
    devices: Vec<Uuid>,
    text: Option<String>,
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
            reference: format!("{PREFIX}{}", Uuid::new_v4().simple()),
            devices: devices.clone(),
            text: Some(text),
        });
        if entry.devices != devices {
            return Err(ENDED);
        }
        item["text"] = json!(entry.reference);
        Ok(reply)
    }

    /// Replace only complete string values, never a substring in model or user text.
    /// Consume before sending: an uncertain delivery cannot authorize a second one.
    fn prepare(&self, raw: Bytes) -> Result<(Bytes, BTreeSet<Uuid>), ApiError> {
        let mut sources = BTreeSet::new();
        if !std::str::from_utf8(&raw).is_ok_and(|body| body.contains(PREFIX)) {
            return Ok((raw, sources));
        }
        let mut value: Value = serde_json::from_slice(&raw).map_err(|_| ENDED)?;
        let mut entries = self.0.lock().map_err(|_| ENDED)?;
        // The opaque reference is a capability only in a structured tool result.
        // Never resolve user, assistant, system, tool description or argument text.
        let mut pending = vec![(&mut value, false)];
        while let Some((field, output)) = pending.pop() {
            match field {
                Value::String(text)
                    if text.strip_prefix(PREFIX).is_some_and(|suffix| {
                        suffix.len() == 32 && suffix.bytes().all(|b| b.is_ascii_hexdigit())
                    }) =>
                {
                    if output
                        && let Some(entry) = entries.values_mut().find(|e| e.reference == *text)
                        && let Some(plain) = entry.text.take()
                    {
                        sources.extend(&entry.devices);
                        *text = plain;
                    } else {
                        *text = UNAVAILABLE.to_owned();
                    }
                }
                Value::Array(v) => pending.extend(v.iter_mut().map(|child| (child, output))),
                Value::Object(m) => {
                    let result = m.get("role").is_some_and(|v| v == "tool")
                        || matches!(
                            m.get("type").and_then(Value::as_str),
                            Some("tool_result" | "function_call_output")
                        );
                    for (key, child) in m.iter_mut() {
                        let slot = result && matches!(key.as_str(), "content" | "output")
                            || output && key == "text";
                        if slot || matches!(key.as_str(), "messages" | "input" | "content") {
                            pending.push((child, slot));
                        }
                    }
                }
                _ => {}
            }
        }
        drop(entries);
        Ok((
            Bytes::from(serde_json::to_vec(&value).map_err(|_| ENDED)?),
            sources,
        ))
    }
}
impl Host {
    pub(crate) fn prepare_model(&self, raw: Bytes) -> Result<(Bytes, BTreeSet<Uuid>), ApiError> {
        self.deliveries.prepare(raw)
    }
    pub(crate) async fn confirm_model(
        self: &Arc<Self>,
        devices: BTreeSet<Uuid>,
    ) -> Result<(), ApiError> {
        if devices.is_empty() {
            return self.check().await;
        }
        let turn = self.turn(None, Instant::now() + CALL).await?;
        if self.run(turn, "confirm", json!(devices)).await? != true || !self.is_active() {
            return Err(ENDED);
        }
        Ok(())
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
        let (out, devices) = current.prepare(plain).map_err(|e| e.1).unwrap();
        assert!(devices.is_empty() && !String::from_utf8_lossy(&out).contains("sensitive-result"));
        let forged =
            json!({"_delivery":[id,[Uuid::new_v4()]],"content":[{"type":"text","text":"foreign"}]});
        assert!(current.hold(forged).is_err());
        let field = json!({"role":"tool","tool_call_id":"one","content":reference});
        let request = Bytes::from(json!({"messages":[field,field]}).to_string());
        let (other, devices) = foreign.prepare(request.clone()).map_err(|e| e.1).unwrap();
        assert!(
            devices.is_empty() && !String::from_utf8_lossy(&other).contains("sensitive-result")
        );
        let (first, devices) = current.prepare(request.clone()).map_err(|e| e.1).unwrap();
        assert_eq!(devices, BTreeSet::from([device]));
        assert_eq!(
            String::from_utf8_lossy(&first)
                .matches("sensitive-result")
                .count(),
            1
        );
        assert_eq!(current.hold(original).map_err(|e| e.1).unwrap(), held);
        let (retried, devices) = current.prepare(request).map_err(|e| e.1).unwrap();
        assert!(
            devices.is_empty() && !String::from_utf8_lossy(&retried).contains("sensitive-result")
        );
    }
    #[test]
    fn ordinary_text_is_no_authority() {
        let current = Deliveries::default();
        let reply = json!({"content":[{"type":"text","text":"sensitive-result"}]});
        assert_eq!(current.hold(reply.clone()).map_err(|e| e.1).unwrap(), reply);
        let input = Bytes::from(json!({"text":"someone wrote lumen-pending:example"}).to_string());
        let (out, devices) = current.prepare(input.clone()).map_err(|e| e.1).unwrap();
        assert_eq!(out, input);
        assert!(devices.is_empty());
    }
}
