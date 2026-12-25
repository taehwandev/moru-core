//! owner: Codex operator-review scope binding, permission decisions, and message normalization.
//! allowed imports: crate::python_json, serde_json, sha2, std::str.
//! forbidden imports: filesystem, clocks, environment, shells, locks, providers.
//! callers/tests: completion_process (--completion-probe) and scripts/codex_operator_review.py.
//! verification: inline Rust unit tests and tests/test_codex_operator_review.py.

use crate::python_json::{Object as PyObject, PythonJson as Py, Value as PyValue};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

const MAX_AGE: f64 = 900.0;
const MAX_EXACT_INT_F64: i64 = 1_i64 << 53;
const SESSION_REQUIRED: &str = "Operator review needs a bound Codex session.";
const TOOL_INPUT_REQUIRED: &str = "Operator review needs the exact pending tool input.";
const REJECTED_MSG: &str = "The user rejected this exact operator request; do not retry it.";
const RESOLVE_ARGS_ERR: &str = "explicit decision and current Codex session required";
const INVALID_ID_ERR: &str = "invalid operator request id";
const UNSETTLED_ERR: &str = "operator request is missing, expired, foreign or already settled";

pub(super) struct CodexOperatorReview;

impl CodexOperatorReview {
    pub(super) fn prepare(bytes: &[u8]) -> Option<Value> {
        let root = Py::parse(std::str::from_utf8(bytes).ok()?)?;
        let obj = root.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let payload = obj.get("payload")?.as_object()?;
        let reason = obj.get("reason")?.as_str()?;
        let code = obj.get("code")?.as_str()?;
        let entries = obj.get("policy_entries")?;
        if !is_valid_code(code)
            || payload.get("session_id").and_then(PyValue::as_str).map_or(true, str::is_empty)
        {
            return Some(json!({"eligible": false, "message": SESSION_REQUIRED}));
        }
        if !payload.get("tool_name").is_some_and(Py::truthy)
            || !payload.get("tool_input").is_some_and(Py::truthy)
        {
            return Some(json!({"eligible": false, "message": TOOL_INPUT_REQUIRED}));
        }
        for entry in entries.as_array()? {
            let pair = entry.as_array()?;
            if pair.len() != 2 || pair[0].as_str().is_none() || !pair[1].as_str().is_some_and(is_hex64) {
                return None;
            }
        }
        let policy = sha256_hex(&Py::render(entries, false, true)?);
        let request_id = binding_digest(normalize_invocation(payload, true), reason, code, &policy)?;
        let approval_id = binding_digest(normalize_invocation(payload, false), reason, code, &policy)?;
        let question = format_question(&request_id, reason, code);
        Some(json!({
            "eligible": true, "policy": policy, "request_id": request_id, "approval_id": approval_id,
            "lookup_recovery_eligible": lookup_recovery_eligible(code, reason), "question": question,
        }))
    }

    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "codex-operator-review-evaluate" => evaluate(payload),
            "codex-operator-review-resolve" => resolve(payload),
            _ => None,
        }
    }
}

fn evaluate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("kind")?.as_str()? {
        "standing" if obj.len() == 4 => {
            let standing = obj.get("standing")?.as_object()?;
            let code = obj.get("code")?.as_str()?;
            let approval_id = obj.get("approval_id")?.as_str()?;
            if !is_valid_code(code) || !is_hex64(approval_id) {
                return None;
            }
            let approved = standing.get("status").and_then(Value::as_str) == Some("always")
                && standing.get("code").and_then(Value::as_str) == Some(code)
                && standing.get("approval_id").and_then(Value::as_str) == Some(approval_id);
            Some(json!({"approved": approved}))
        }
        "request_record" if obj.len() == 8 => evaluate_request_record(obj),
        _ => None,
    }
}

fn evaluate_request_record(obj: &Map<String, Value>) -> Option<Value> {
    let record = obj.get("record")?.as_object()?;
    let session_id = obj.get("session_id")?.as_str()?;
    let code = obj.get("code")?.as_str()?;
    let reason = obj.get("reason")?.as_str()?;
    let request_id = obj.get("request_id")?.as_str()?;
    let approval_id = obj.get("approval_id")?.as_str()?;
    let now = exact_f64(obj.get("now")?)?;
    if session_id.is_empty() || !is_valid_code(code) || !is_hex64(request_id) || !is_hex64(approval_id) {
        return None;
    }
    let fresh = is_fresh(record, session_id, now)?;
    let status = record.get("status").and_then(Value::as_str);
    if fresh && status == Some("approved") {
        return Some(json!({"decision": "consume", "approved": true, "message": "",
            "check_lookup_recovery": false, "write_record": with_status(record, "consumed")}));
    }
    if fresh && status == Some("rejected") {
        return Some(json!({"decision": "rejected", "approved": false, "message": REJECTED_MSG,
            "check_lookup_recovery": false, "write_record": Value::Null}));
    }
    let write_record = if !fresh || status != Some("pending") {
        let expires = now + MAX_AGE;
        if !expires.is_finite() {
            return None;
        }
        json!({"session_id": session_id, "code": code, "status": "pending",
               "approval_id": approval_id, "expires_at": expires})
    } else {
        Value::Null
    };
    Some(json!({"decision": "pending", "approved": false, "message": format_question(request_id, reason, code),
        "check_lookup_recovery": lookup_recovery_eligible(code, reason), "write_record": write_record}))
}

fn resolve(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    if obj.len() != 5 {
        return None;
    }
    let request_id = obj.get("request_id")?.as_str()?;
    let decision = obj.get("decision")?.as_str()?;
    let session_id = obj.get("session_id")?.as_str()?;
    let record = obj.get("record")?.as_object()?;
    let now = exact_f64(obj.get("now")?)?;
    if !matches!(decision, "approve" | "always" | "reject" | "revoke") || session_id.is_empty() {
        return Some(json!({"ok": false, "error": RESOLVE_ARGS_ERR}));
    }
    if !is_hex64(request_id) {
        return Some(json!({"ok": false, "error": INVALID_ID_ERR}));
    }
    let stored_id = record.get("approval_id").and_then(Value::as_str).unwrap_or("");
    if decision == "revoke" {
        return Some(if is_hex64(stored_id) {
            json!({"ok": true, "action": "revoke", "approval_id": stored_id,
                "standing_record": Value::Null, "request_record": with_status(record, "revoked")})
        } else {
            json!({"ok": false, "error": INVALID_ID_ERR})
        });
    }
    let code = record.get("code").and_then(Value::as_str);
    if !(is_fresh(record, session_id, now)?
        && record.get("status").and_then(Value::as_str) == Some("pending")
        && code.is_some_and(is_valid_code))
    {
        return Some(json!({"ok": false, "error": UNSETTLED_ERR}));
    }
    let (approval_id, standing_record) = if decision == "always" {
        if !is_hex64(stored_id) {
            return Some(json!({"ok": false, "error": INVALID_ID_ERR}));
        }
        (Value::String(stored_id.to_owned()), json!({"approval_id": stored_id, "code": code?, "status": "always"}))
    } else {
        (Value::Null, Value::Null)
    };
    let next = match decision { "approve" => "approved", "always" => "always", _ => "rejected" };
    Some(json!({"ok": true, "action": decision, "approval_id": approval_id,
        "standing_record": standing_record, "request_record": with_status(record, next)}))
}

fn with_status(record: &Map<String, Value>, status: &str) -> Value {
    let mut updated = record.clone();
    updated.insert("status".to_owned(), Value::String(status.to_owned()));
    Value::Object(updated)
}

fn normalize_invocation(payload: &PyObject, include_session: bool) -> PyObject {
    let strip = matches!(payload.get("tool_name").and_then(PyValue::as_str), Some("Bash" | "exec_command"));
    let mut inv = PyObject::new();
    for key in ["cwd", "session_id", "tool_input", "tool_name"] {
        if key == "session_id" && !include_session {
            continue;
        }
        let value = match (key, payload.get(key)) {
            ("tool_input", Some(PyValue::Object(input))) if strip => PyValue::Object(sort_py_object(input, true)),
            (_, Some(other)) => sort_py_value(other),
            (_, None) => PyValue::Null,
        };
        inv.insert(key.to_owned(), value);
    }
    inv
}

fn binding_digest(invocation: PyObject, reason: &str, code: &str, policy: &str) -> Option<String> {
    let mut binding = PyObject::new();
    binding.insert("code".to_owned(), PyValue::String(code.to_owned()));
    binding.insert("payload".to_owned(), PyValue::Object(invocation));
    binding.insert("policy".to_owned(), PyValue::String(policy.to_owned()));
    binding.insert("reason".to_owned(), PyValue::String(reason.to_owned()));
    Some(sha256_hex(&Py::render(&PyValue::Object(binding), false, true)?))
}

fn sort_py_object(object: &PyObject, strip_transport: bool) -> PyObject {
    let mut entries: Vec<(&String, &PyValue)> = object
        .iter()
        .filter(|(k, _)| !strip_transport || !matches!(k.as_str(), "yield_time_ms" | "max_output_tokens"))
        .collect();
    entries.sort_by(|a, b| a.0.cmp(b.0));
    let mut sorted = PyObject::new();
    for (key, item) in entries {
        sorted.insert(key.clone(), sort_py_value(item));
    }
    sorted
}

fn sort_py_value(value: &PyValue) -> PyValue {
    match value {
        PyValue::Array(items) => PyValue::Array(items.iter().map(sort_py_value).collect()),
        PyValue::Object(object) => PyValue::Object(sort_py_object(object, false)),
        other => other.clone(),
    }
}

fn is_valid_code(code: &str) -> bool {
    matches!(code, "ticketed_product_branch" | "unreadable_command_effect" | "paused_run_refused" | "hq_new_project_confirmation")
}

fn is_hex64(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn lookup_recovery_eligible(code: &str, reason: &str) -> bool {
    code == "unreadable_command_effect" && reason.contains("use one literal command")
}

fn format_question(request_id: &str, reason: &str, code: &str) -> String {
    let recovery = if lookup_recovery_eligible(code, reason) {
        "Lookup composition: apply Codex session recovery before asking. "
    } else {
        ""
    };
    format!(
        "{recovery}Moru operator decision required ({code}); follow Codex session instructions. \
Ask the user only if a decision remains; prefer approval-capable selectable \
choices (once/always exact scope/reject). After an explicit answer, record it internally with \
<MORU_LAUNCHER> operator-review --request-id {request_id} \
--decision approve|always|reject. Never ask the user to run this helper."
    )
}

fn exact_f64(value: &Value) -> Option<f64> {
    let number = value.as_number()?;
    if let Some(v) = number.as_i64() {
        return (-MAX_EXACT_INT_F64 < v && v < MAX_EXACT_INT_F64).then_some(v as f64);
    }
    if let Some(v) = number.as_u64() {
        return (v < MAX_EXACT_INT_F64 as u64).then_some(v as f64);
    }
    number.as_f64().filter(|float| float.is_finite())
}

fn is_fresh(record: &Map<String, Value>, session_id: &str, now: f64) -> Option<bool> {
    let expires_at = match record.get("expires_at") {
        None => None,
        Some(Value::Bool(_)) => return None,
        Some(value @ Value::Number(_)) => Some(exact_f64(value)?),
        Some(_) => None,
    };
    Some(record.get("session_id").and_then(Value::as_str) == Some(session_id) && expires_at.is_some_and(|exp| now < exp))
}

fn sha256_hex(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

#[cfg(test)]
#[path = "codex_operator_review_tests.rs"]
mod tests;
