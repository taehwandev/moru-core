//! owner: ReviewAcpPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, signals, network;
//! callers/tests: scripts/agent_review_acp.py, review_acp_policy_tests.rs, test_agent_review_acp_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_review_acp tests.test_agent_review_acp_policy_native.

use serde_json::{json, Map, Value};

pub(super) struct ReviewAcpPolicy;

impl ReviewAcpPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "review-acp-cli-validate" => validate_cli(payload),
            "review-acp-frame-policy" => classify_frame(payload),
            "review-acp-retry-cleanup" => retry_cleanup(payload),
            "review-acp-cli-output" => cli_output(payload),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn positive_limit(obj: &Map<String, Value>, finite_key: &str, value_key: &str) -> Option<bool> {
    let finite = obj.get(finite_key)?.as_bool()?;
    let val = obj.get(value_key)?.as_f64()?;
    Some(finite && val.is_finite() && val > 0.0)
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let exec_ok = obj.get("executable_present")?.as_bool()?;
    let idle_ok = positive_limit(obj, "idle_timeout_finite", "idle_timeout")?;
    let max_ok = positive_limit(obj, "max_seconds_finite", "max_seconds")?;
    let cancel_ok = positive_limit(obj, "cancel_timeout_finite", "cancel_timeout")?;
    if !exec_ok {
        return Some(json!({
            "valid": false,
            "error_kind": "missing_executable",
            "error": "an existing ACP executable is required; no runtime is installed automatically",
        }));
    }
    if !idle_ok || !max_ok || !cancel_ok {
        return Some(json!({
            "valid": false,
            "error_kind": "invalid_time_limits",
            "error": "time limits must be finite and positive",
        }));
    }
    Some(json!({"valid": true, "error_kind": Value::Null, "error": ""}))
}

fn frame_reply(
    kind: &str,
    activity_delta: u64,
    append_text: &str,
    error: Option<&str>,
    error_code: Option<i64>,
    reply_frame: Value,
) -> Value {
    json!({
        "kind": kind,
        "activity_delta": activity_delta,
        "append_text": append_text,
        "error": error,
        "error_code": error_code,
        "reply_frame": reply_frame,
    })
}

fn classify_frame(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let session_id = obj.get("session_id")?.as_str()?;
    let expected_id = obj.get("expected_request_id")?;
    let response_len = usize::try_from(obj.get("response_len")?.as_u64()?).ok()?;
    let max_chars = usize::try_from(obj.get("max_response_chars")?.as_u64()?).ok()?;
    let msg = obj.get("message")?.as_object()?;

    if msg.get("method").and_then(Value::as_str) == Some("session/update") {
        let Some(params) = msg.get("params").and_then(Value::as_object) else {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        };
        if params.get("sessionId").and_then(Value::as_str) != Some(session_id) {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        }
        let Some(update) = params.get("update").and_then(Value::as_object) else {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        };
        let Some(update_kind) = update.get("sessionUpdate").and_then(Value::as_str) else {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        };
        if !matches!(update_kind, "agent_message_chunk" | "agent_thought_chunk") {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        }
        let Some(content) = update.get("content").and_then(Value::as_object) else {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        };
        let Some(text) = content
            .get("text")
            .and_then(Value::as_str)
            .filter(|t| !t.is_empty())
        else {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        };
        if content.get("type").and_then(Value::as_str) != Some("text") {
            return Some(frame_reply("ignore", 0, "", None, None, Value::Null));
        }
        if update_kind == "agent_message_chunk" {
            if response_len.saturating_add(text.chars().count()) > max_chars {
                return Some(frame_reply(
                    "error",
                    1,
                    "",
                    Some("review_response_too_large"),
                    None,
                    Value::Null,
                ));
            }
            return Some(frame_reply("progress", 1, text, None, None, Value::Null));
        }
        return Some(frame_reply("progress", 1, "", None, None, Value::Null));
    }

    let has_truthy_method = msg
        .get("method")
        .and_then(Value::as_str)
        .is_some_and(|m| !m.is_empty());
    if has_truthy_method && msg.contains_key("id") {
        let req_id = &msg["id"];
        if msg.get("method").and_then(Value::as_str) == Some("session/request_permission") {
            let reply = json!({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"outcome": {"outcome": "cancelled"}},
            });
            return Some(frame_reply("permission_denied", 0, "", None, None, reply));
        }
        let reply = json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": "Review tools disabled"},
        });
        return Some(frame_reply("method_disabled", 0, "", None, None, reply));
    }

    if msg.get("id") == Some(expected_id) {
        if msg.get("result").is_some_and(Value::is_object) {
            return Some(frame_reply("response", 0, "", None, None, Value::Null));
        }
        let code = msg
            .get("error")
            .and_then(Value::as_object)
            .and_then(|e| e.get("code"))
            .and_then(Value::as_i64);
        return Some(frame_reply(
            "protocol_error",
            0,
            "",
            Some("protocol_error"),
            code,
            Value::Null,
        ));
    }

    Some(frame_reply("ignore", 0, "", None, None, Value::Null))
}

fn retry_cleanup(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "startup_retry" => {
            let retry = obj.get("transport_error")?.as_bool()?
                && obj.get("client_created")?.as_bool()?
                && !obj.get("prompt_sent")?.as_bool()?
                && obj.get("resume_session")?.as_str()?.is_empty()
                && obj.get("attempt")?.as_u64()? == 0
                && obj.get("cleanup_error")?.as_str()?.is_empty();
            let event = if retry {
                Some("review.startup_retry")
            } else {
                None
            };
            Some(json!({"retry": retry, "checkpoint_event": event}))
        }
        "cleanup_failure" => {
            let cleanup_err = obj.get("cleanup_error")?.as_str()?;
            let existing = obj.get("existing_failure_code")?.as_str()?;
            let stop_reason = opt_str(obj, "stop_reason")?;
            if cleanup_err.is_empty() {
                return Some(json!({
                    "has_cleanup_error": false,
                    "status": Value::Null,
                    "next_action": Value::Null,
                    "failure_code": existing,
                    "end_turn_observed": stop_reason == Some("end_turn"),
                }));
            }
            let failure_code = if existing.is_empty() {
                format!("cleanup_{cleanup_err}")
            } else {
                existing.to_owned()
            };
            Some(json!({
                "has_cleanup_error": true,
                "status": "needs_inspection",
                "next_action": "inspect_owned_process",
                "failure_code": failure_code,
                "end_turn_observed": stop_reason == Some("end_turn"),
            }))
        }
        _ => None,
    }
}

fn cli_output(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "error_result" => {
            let is_val_err = obj.get("is_value_error")?.as_bool()?;
            let msg = obj.get("error_message")?.as_str()?;
            let code = if is_val_err {
                msg
            } else {
                "review_record_unavailable"
            };
            Some(json!({
                "status": "blocked",
                "failure_code": code,
                "next_action": "inspect_existing_record",
            }))
        }
        "project_output" => {
            let result = obj.get("result")?.as_object()?;
            let mut stripped = Map::new();
            for (k, v) in result {
                if k != "response" {
                    stripped.insert(k.clone(), v.clone());
                }
            }
            let exit_code = if result.get("status").and_then(Value::as_str) == Some("ok") {
                0
            } else {
                1
            };
            Some(json!({"stdout_payload": Value::Object(stripped), "exit_code": exit_code}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "review_acp_policy_tests.rs"]
mod tests;
