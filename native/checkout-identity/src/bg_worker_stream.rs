//! owner: background worker stream-json line parser for claude, codex, agy, and grok outputs.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: bg_worker_policy, bg_worker_protocol, bg_worker_policy_tests, and test_bg_worker_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[derive(Default)]
struct StreamUpdate {
    conversation_id: Option<String>,
    last_text: Option<String>,
    result: Option<String>,
    append_plain: Option<String>,
    denials: Option<Vec<Value>>,
    step: Option<String>,
}

impl StreamUpdate {
    fn into_json(self) -> Value {
        json!({
            "conversation_id": self.conversation_id,
            "last_text": self.last_text,
            "result": self.result,
            "append_plain": self.append_plain,
            "denials": self.denials,
            "step": self.step,
        })
    }
}

pub(super) struct BgWorkerStream;

impl BgWorkerStream {
    pub(super) fn parse_stream(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let runtime = obj.get("runtime")?.as_str()?;
        let line = obj.get("line")?.as_str()?;
        let prev_last = Self::opt_str(obj.get("prev_last_text")?)?;
        let Ok(parsed) = serde_json::from_str::<Value>(line) else {
            let mut update = StreamUpdate::default();
            if runtime == "grok" && !line.trim_matches(PythonText::whitespace).is_empty() {
                update.append_plain = Some(line.to_owned());
                update.step = Some(Self::clip(line, 120));
            }
            return Some(update.into_json());
        };
        let Some(map) = parsed.as_object() else {
            return Some(StreamUpdate::default().into_json());
        };
        let mut update = StreamUpdate {
            conversation_id: extract_cid(map),
            ..StreamUpdate::default()
        };
        match runtime {
            "agy" => parse_agy(map, prev_last, &mut update),
            "codex" => parse_codex(map, &mut update),
            _ => parse_claude(map, &mut update),
        }
        Some(update.into_json())
    }

    pub(super) fn opt_str(value: &Value) -> Option<Option<&str>> {
        match value {
            Value::Null => Some(None),
            Value::String(s) => Some(Some(s.as_str())),
            _ => None,
        }
    }

    pub(super) fn clip(text: &str, limit: usize) -> String {
        let clean = text
            .split(PythonText::whitespace)
            .filter(|part| !part.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        if clean.chars().count() <= limit {
            clean
        } else {
            let prefix: String = clean.chars().take(limit.saturating_sub(3)).collect();
            format!("{prefix}...")
        }
    }
}

fn extract_cid(map: &Map<String, Value>) -> Option<String> {
    for key in [
        "session_id",
        "conversation_id",
        "conversationId",
        "thread_id",
    ] {
        if let Some(val) = map.get(key).filter(|v| is_truthy(v)) {
            return val.as_str().filter(|s| !s.is_empty()).map(str::to_owned);
        }
    }
    None
}

fn parse_agy(map: &Map<String, Value>, prev_last: Option<&str>, out: &mut StreamUpdate) {
    let event_key = map.get("event").and_then(Value::as_str).unwrap_or("");
    let Some(body) = map.get(event_key).and_then(Value::as_object) else {
        return;
    };
    if let Some(cid) = body
        .get("conversation_id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    {
        out.conversation_id = Some(cid.to_owned());
    }
    if event_key == "result" {
        if let Some(resp) = body.get("response").and_then(Value::as_str) {
            out.result = Some(resp.to_owned());
        }
        return;
    }
    if event_key != "step_update" {
        return;
    }
    match body.get("step_type").and_then(Value::as_str) {
        Some("tool") => {
            if let Some(name) = body
                .get("tool_name")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
            {
                out.step = Some(BgWorkerStream::clip(name, 120));
            }
        }
        Some("agent_response") => {
            if let Some(delta) = body.get("text_delta").and_then(Value::as_str) {
                let combined = format!("{}{delta}", prev_last.unwrap_or(""));
                let first = PythonText::splitlines(&combined)
                    .into_iter()
                    .next()
                    .unwrap_or("");
                out.step = Some(BgWorkerStream::clip(first, 120));
                out.last_text = Some(combined);
            }
        }
        _ => {}
    }
}

fn parse_codex(map: &Map<String, Value>, out: &mut StreamUpdate) {
    let Some(item) = map.get("item").and_then(Value::as_object) else {
        return;
    };
    let kind = map.get("type").and_then(Value::as_str);
    if kind == Some("item.completed")
        && item.get("type").and_then(Value::as_str) == Some("agent_message")
    {
        if let Some(text) = item.get("text").and_then(Value::as_str) {
            let first = PythonText::splitlines(text)
                .into_iter()
                .next()
                .unwrap_or("");
            out.step = Some(BgWorkerStream::clip(first, 120));
            out.last_text = Some(text.to_owned());
        }
    } else if kind == Some("item.started") && item.get("type").is_some_and(is_truthy) {
        let label = item
            .get("command")
            .filter(|v| is_truthy(v))
            .or_else(|| item.get("type"))
            .and_then(Value::as_str);
        if let Some(text) = label {
            out.step = Some(BgWorkerStream::clip(text, 120));
        }
    }
}

fn parse_claude(map: &Map<String, Value>, out: &mut StreamUpdate) {
    match map.get("type").and_then(Value::as_str) {
        Some("assistant") => {
            let Some(blocks) = map
                .get("message")
                .and_then(Value::as_object)
                .and_then(|m| m.get("content"))
                .and_then(Value::as_array)
            else {
                return;
            };
            for block in blocks {
                let Some(b) = block.as_object() else { continue };
                match b.get("type").and_then(Value::as_str) {
                    Some("text") => {
                        if let Some(text) = b
                            .get("text")
                            .and_then(Value::as_str)
                            .filter(|s| !s.trim_matches(PythonText::whitespace).is_empty())
                        {
                            let first = PythonText::splitlines(text)
                                .into_iter()
                                .next()
                                .unwrap_or("");
                            out.step = Some(BgWorkerStream::clip(first, 120));
                            out.last_text = Some(text.to_owned());
                            break;
                        }
                    }
                    Some("tool_use") => {
                        if let Some(name) = b
                            .get("name")
                            .and_then(Value::as_str)
                            .filter(|s| !s.is_empty())
                        {
                            out.step = Some(BgWorkerStream::clip(name, 120));
                            break;
                        }
                    }
                    _ => {}
                }
            }
        }
        Some("result") => {
            if let Some(res) = map.get("result").and_then(Value::as_str) {
                out.result = Some(res.to_owned());
            }
            if let Some(items) = map.get("permission_denials").and_then(Value::as_array) {
                out.denials = Some(
                    items
                        .iter()
                        .filter(|v| v.is_object())
                        .take(20)
                        .cloned()
                        .collect(),
                );
            }
        }
        _ => {}
    }
}

fn is_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}
