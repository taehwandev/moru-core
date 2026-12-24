//! Owner: hook gate-record parsing, normalization, hook-owned filtering, and progress/summary decisions.
//! Allowed imports: serde_json, std collections and Python whitespace helpers.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_hook_gate_records; test_agent_hook_gate_records.
//! Verification: focused Python adapter/parity tests and rustfmt --check.

use crate::text::Text;
use serde_json::{json, Map, Value};

const IGNORED_HOOK_OWNED: &str = "review hook record ignored: the review hook records its own gate; no separate record is needed";

pub(super) struct HookGateRecords;

impl HookGateRecords {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "parse_batch" | "prepare_batch" => Self::parse_batch(obj),
            "normalize_one" => Self::normalize_one(obj),
            "filter_hook_owned" => Self::filter_hook_owned(obj),
            "progress_and_summary" => Self::progress_and_summary(obj),
            _ => None,
        }
    }

    fn parse_batch(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 2 {
            return None;
        }
        let prepare = obj.get("kind")? == "prepare_batch";
        let mut ignored = 0usize;
        let mut records = Vec::new();
        for item in obj.get("raw_records")?.as_array()? {
            let parsed: Value = match serde_json::from_str(item.as_str()?) {
                Ok(v) => v,
                Err(e) => {
                    return Some(json!({"ok": false, "error_kind": "json", "error": e.to_string()}))
                }
            };
            let slice = match &parsed {
                Value::Array(items) => items.as_slice(),
                other => std::slice::from_ref(other),
            };
            for entry in slice {
                let record = match normalize_gate_record(entry) {
                    Ok(record) => record,
                    Err(e) => return Some(json!({"ok": false, "error_kind": "value", "error": e})),
                };
                if prepare && hook_owned(&record)? {
                    ignored += 1;
                } else {
                    records.push(record);
                }
            }
        }
        if prepare {
            return Some(filtered_batch(records, ignored));
        }
        Some(json!({"ok": true, "records": records}))
    }

    fn normalize_one(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 2 {
            return None;
        }
        match normalize_gate_record(obj.get("payload")?) {
            Ok(record) => Some(json!({"ok": true, "record": record})),
            Err(error) => Some(json!({"ok": false, "error": error})),
        }
    }

    fn filter_hook_owned(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 2 {
            return None;
        }
        let records = obj.get("records")?.as_array()?;
        let mut kept = Vec::with_capacity(records.len());
        for record in records {
            if !hook_owned(record)? {
                kept.push(record.clone());
            }
        }
        let ignored = records.len() - kept.len();
        Some(filtered_batch(kept, ignored))
    }

    fn progress_and_summary(obj: &Map<String, Value>) -> Option<Value> {
        // The dispatcher retains "kind" alongside all six summary inputs.
        if obj.len() != 7 {
            return None;
        }
        let hook = obj.get("hook")?.as_str()?;
        let evidence = obj.get("evidence")?.as_object()?;
        let has_warnings = obj.get("has_warnings")?.as_bool()?;
        let ignored = obj.get("ignored_hook_owned_gates")?.as_u64()?;
        let gate_names: Vec<String> = obj
            .get("entry_gates")?
            .as_array()?
            .iter()
            .map(|item| item.as_str().map(str::to_string))
            .collect::<Option<_>>()?;
        let details = match hook {
            "gate" => vec![gate_names
                .first()
                .map(|g| format!("gate evidence recorded: {g}"))
                .unwrap_or_else(|| IGNORED_HOOK_OWNED.to_string())],
            "gate-batch" => {
                let mut lines = vec![format!(
                    "{} gate evidence entries recorded",
                    gate_names.len()
                )];
                if ignored > 0 {
                    lines.push(IGNORED_HOOK_OWNED.to_string());
                }
                lines.extend(
                    gate_names
                        .iter()
                        .take(8)
                        .map(|g| format!("recorded gate: {g}")),
                );
                if gate_names.len() > 8 {
                    lines.push(format!(
                        "recorded gates truncated: {} more",
                        gate_names.len() - 8
                    ));
                }
                lines
            }
            _ => return None,
        };
        let (remaining, complete) = compute_remaining(obj.get("gates")?, evidence, has_warnings);
        Some(json!({"details": details, "remaining_gates": remaining, "ledger_complete": complete}))
    }
}

fn hook_owned(record: &Value) -> Option<bool> {
    let gate = record.as_object()?.get("gate").and_then(Value::as_str);
    Some(gate.is_some_and(|s| Text::py_strip(s) == "review hook"))
}

fn filtered_batch(kept: Vec<Value>, ignored: usize) -> Value {
    let mut result = json!({"ignored_hook_owned_gates": ignored});
    result["kept"] = Value::Array(kept);
    result
}

fn normalize_gate_record(payload: &Value) -> Result<Value, String> {
    let Some(obj) = payload.as_object() else {
        return Err("gate record JSON must be an object or an array of objects".to_string());
    };
    let gate = first_truthy(obj.get("gate"), obj.get("gate_name"))
        .map(py_str)
        .unwrap_or_default()
        .trim_matches(Text::is_py_space)
        .to_string();
    if gate.is_empty() {
        return Err("gate record JSON requires gate".to_string());
    }
    if obj.contains_key("reuse_from") {
        if obj
            .keys()
            .any(|k| !matches!(k.as_str(), "gate" | "reuse_from" | "reuse_reason"))
        {
            return Err("gate reuse accepts only gate, reuse_from and reuse_reason".to_string());
        }
        return Ok(Value::Object(obj.clone()));
    }
    let raw = obj
        .get("status")
        .map(py_str)
        .unwrap_or_else(|| "SUCCESS".to_string());
    let trimmed = Text::py_strip(&raw);
    let status = if matches!(
        trimmed.to_ascii_lowercase().as_str(),
        "pass" | "passed" | "ok"
    ) {
        "SUCCESS".to_string()
    } else {
        trimmed.to_string()
    };
    if status != "SUCCESS" && status != "FAIL" {
        return Err(format!(
            "gate record JSON has invalid status: {status}; example: \"status\":\"SUCCESS\""
        ));
    }
    let fields_map = match obj.get("fields") {
        Some(v) if py_truthy(v) => v
            .as_object()
            .cloned()
            .ok_or_else(|| format!("gate record for {gate} has non-object fields"))?,
        _ => Map::new(),
    };
    let normalized_fields = normalize_fields(&gate, &fields_map)?;
    let source = obj
        .get("source")
        .filter(|v| py_truthy(v))
        .map(py_str)
        .unwrap_or_else(|| "manual".to_string());
    let evidence = first_truthy(obj.get("evidence"), obj.get("gate_evidence"))
        .map(py_str)
        .unwrap_or_default();

    let mut record = Map::new();
    record.insert("gate".to_string(), Value::String(gate));
    record.insert("status".to_string(), Value::String(status));
    record.insert("source".to_string(), Value::String(source));
    record.insert("evidence".to_string(), Value::String(evidence));
    record.insert("fields".to_string(), Value::Object(normalized_fields));
    if let Some(paths_val) = obj.get("input_paths") {
        let paths = paths_val
            .as_array()
            .filter(|items| items.iter().all(Value::is_string))
            .ok_or_else(|| "input_paths must be a list of relative files".to_string())?;
        record.insert("input_paths".to_string(), Value::Array(paths.clone()));
    }
    Ok(Value::Object(record))
}

fn normalize_fields(gate: &str, fields: &Map<String, Value>) -> Result<Map<String, Value>, String> {
    let mut normalized = Map::new();
    for (key, value) in fields {
        if value.is_null() {
            continue;
        }
        if gate == "tests"
            && matches!(
                key.as_str(),
                "executed" | "passed" | "failed" | "skipped" | "exit_code"
            )
            && matches!(value, Value::Number(n) if n.is_i64() || n.is_u64())
        {
            normalized.insert(key.clone(), Value::String(value.to_string()));
            continue;
        }
        if let Some(text) = value.as_str() {
            normalized.insert(key.clone(), Value::String(text.to_string()));
            continue;
        }
        let kind = match value {
            Value::Bool(_) => "boolean",
            Value::Number(_) => "number",
            Value::Array(_) => "array",
            Value::Object(_) => "object",
            Value::Null => "NoneType",
            Value::String(_) => "str",
        };
        let guidance = if kind == "array" {
            "gate field values must be strings, so pass \"a.md, b.md\" rather than [\"a.md\", \"b.md\"]"
        } else {
            "gate field values must be strings, so send the value as a quoted JSON string"
        };
        return Err(format!(
            "gate record for {gate} has non-string field {key}: received JSON {kind}; {guidance}"
        ));
    }
    Ok(normalized)
}

fn compute_remaining(
    gates_value: &Value,
    evidence: &Map<String, Value>,
    has_warnings: bool,
) -> (Value, bool) {
    if has_warnings {
        return (Value::Null, false);
    }
    let Some(gates) = gates_value.as_array() else {
        return (Value::Null, false);
    };
    let mut remaining = Vec::new();
    for item in gates {
        let Some(gate) = item.as_str() else {
            return (Value::Null, false);
        };
        if !evidence.get(gate).is_some_and(py_truthy) {
            remaining.push(Value::String(gate.to_string()));
        }
    }
    (Value::Array(remaining.clone()), remaining.is_empty())
}

fn first_truthy<'a>(a: Option<&'a Value>, b: Option<&'a Value>) -> Option<&'a Value> {
    a.filter(|v| py_truthy(v))
        .or_else(|| b.filter(|v| py_truthy(v)))
}

fn py_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|x| x != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn py_str(value: &Value) -> String {
    match value {
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prepare_uses_python_whitespace_for_status_gate_and_reuse() {
        let rows = json!([
            {"gate":"\u{1c}report\u{1d}", "status":"\u{1e}FAIL\u{1f}"},
            {"gate":"\u{1c}review hook\u{1f}", "reuse_from":"other"}
        ]);
        let request = json!({"kind":"prepare_batch", "raw_records":[rows.to_string()]});
        let result = HookGateRecords::probe(&request).unwrap();
        assert_eq!(result["ignored_hook_owned_gates"], json!(1));
        assert_eq!(
            result["kept"],
            json!([{"gate":"report","status":"FAIL","source":"manual","evidence":"","fields":{}}])
        );
        for status in ["\u{1c}", "FA\u{1d}IL", "unknown"] {
            assert!(normalize_gate_record(&json!({"gate":"report","status":status})).is_err());
        }
    }

    #[test]
    fn prepare_matches_parse_then_filter_and_validates_even_ignored_records() {
        for rows in [
            json!(["[]"]),
            json!([r#"{"gate_name":" review hook "}"#]),
            json!([
                r#"[{"gate":"tests","status":"ok","fields":{"executed":3,"null":null}},{"gate":"review hook"}]"#,
                r#"{"gate":"report","status":"FAIL"}"#,
                r#"{"gate":"tests","reuse_from":"run","reuse_reason":"verified"}"#,
            ]),
            json!([r#"{"gate":"review hook","status":"bad"}"#]),
            json!(["{}"]),
            json!(["["]),
        ] {
            let mut input = json!({"kind":"parse_batch","raw_records":rows});
            let parsed = HookGateRecords::probe(&input).unwrap();
            let expected = if parsed["ok"] == true {
                HookGateRecords::probe(&json!({
                    "kind":"filter_hook_owned","records":parsed["records"]
                }))
                .unwrap()
            } else {
                parsed
            };
            input["kind"] = json!("prepare_batch");
            assert_eq!(HookGateRecords::probe(&input), Some(expected));
        }
    }

    #[test]
    fn progress_accepts_the_seven_key_dispatch_payload_only() {
        let mut payload = json!({
            "kind": "progress_and_summary", "hook": "gate-batch",
            "gates": ["tests", "report", "tests"],
            "evidence": {"tests": false, "report": true}, "has_warnings": false,
            "entry_gates": ["report"], "ignored_hook_owned_gates": 1,
        });
        assert_eq!(
            HookGateRecords::probe(&payload),
            Some(json!({
                "remaining_gates": ["tests", "tests"], "ledger_complete": false,
                "details": ["1 gate evidence entries recorded", IGNORED_HOOK_OWNED, "recorded gate: report"],
            }))
        );
        payload["hook"] = json!("gate");
        payload["evidence"]["tests"] = json!(true);
        let complete = HookGateRecords::probe(&payload).unwrap();
        assert_eq!(complete["ledger_complete"], json!(true));
        assert_eq!(complete["remaining_gates"], json!([]));
        payload["has_warnings"] = json!(true);
        let stale = HookGateRecords::probe(&payload).unwrap();
        assert_eq!(stale["ledger_complete"], json!(false));
        assert!(stale["remaining_gates"].is_null());
        payload["extra"] = json!(0);
        assert!(HookGateRecords::probe(&payload).is_none());
        payload.as_object_mut().unwrap().remove("entry_gates");
        assert!(HookGateRecords::probe(&payload).is_none());
    }
}
