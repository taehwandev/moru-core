//! owner: ACP review setup capability validation, time-limit checks, and turn outcome verdict table.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, subprocesses, threads, signals, network, and provider SDKs.
//! callers/tests: scripts/agent_review_acp.py and tests/test_agent_review_acp.py.
//! verification: protocolVersion/loadSession/plan-mode checks, verdict table parity, and inline tests.

use serde_json::{json, Map, Value};

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-acp-setup-validate" => validate_setup(payload),
        "review-acp-turn-verdict" => turn_verdict(payload),
        _ => None,
    }
}

fn validate_setup(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    let mode = map.get("mode")?.as_str()?;
    match mode {
        "initialize" => {
            if map.len() != 3 {
                return None;
            }
            let initial = map.get("initial")?.as_object()?;
            let resume = map.get("resume_session")?.as_str()?;
            let proto_ok = initial
                .get("protocolVersion")
                .filter(|v| !v.is_boolean())
                .and_then(Value::as_i64)
                == Some(1);
            if !proto_ok {
                return Some(json!({"ok": false, "error": "unsupported_protocol"}));
            }
            if !resume.is_empty() {
                let load_ok = initial
                    .get("agentCapabilities")
                    .and_then(Value::as_object)
                    .and_then(|c| c.get("loadSession"))
                    .and_then(Value::as_bool)
                    == Some(true);
                if !load_ok {
                    return Some(json!({"ok": false, "error": "session_observation_unavailable"}));
                }
            }
            Some(json!({"ok": true}))
        }
        "session-new-plan" if map.len() == 2 => {
            let ids = map.get("ids")?.as_array()?;
            if !(1..=256).contains(&ids.len()) {
                return None;
            }
            let mut plan = None;
            for (index, id) in ids.iter().enumerate() {
                let id = id.as_str()?;
                if id.chars().count() > 128 {
                    return None;
                }
                if id == "plan" && plan.is_none() {
                    plan = Some(index);
                }
            }
            Some(json!({"plan_index": plan}))
        }
        "session-new" => {
            if map.len() != 2 {
                return None;
            }
            let result = map.get("result")?.as_object()?;
            let Some(session) = result.get("sessionId").and_then(Value::as_str).filter(|s| !s.is_empty()) else {
                return Some(json!({"ok": false, "error": "missing_session"}));
            };
            let has_plan = result
                .get("modes")
                .and_then(Value::as_object)
                .and_then(|m| m.get("availableModes"))
                .and_then(Value::as_array)
                .is_some_and(|modes| {
                    modes
                        .iter()
                        .any(|m| m.as_object().and_then(|o| o.get("id")).and_then(Value::as_str) == Some("plan"))
                });
            if !has_plan {
                return Some(json!({"ok": false, "error": "read_only_mode_unavailable", "session_id": session}));
            }
            Some(json!({"ok": true, "session_id": session}))
        }
        "should-launch" => {
            if map.len() != 4 {
                return None;
            }
            let cleanup_error = map.get("cleanup_error")?.as_bool()?;
            let phase = map.get("phase")?.as_str()?;
            let status = map.get("status")?.as_str()?;
            let launch = !cleanup_error && (phase != "finished" || status == "needs_inspection");
            Some(json!({"launch": launch}))
        }
        _ => None,
    }
}

fn turn_verdict(payload: &Value) -> Option<Value> {
    let map: &Map<String, Value> = payload.as_object()?;
    if map.len() != 7 {
        return None;
    }
    let stop_reason = match map.get("stop_reason")? {
        Value::Null => None,
        Value::String(s) => Some(s.as_str()),
        _ => return None,
    };
    let response_nonempty = map.get("response_nonempty")?.as_bool()?;
    let permissions_denied = map.get("permissions_denied")?.as_u64()?;
    let prompt_sent = map.get("prompt_sent")?.as_bool()?;
    let mut status = map.get("status")?.as_str()?.to_string();
    let mut failure_code = map.get("failure_code")?.as_str()?.to_string();
    let mut next_action = map.get("next_action")?.as_str()?.to_string();

    let cancellation_confirmed = stop_reason == Some("cancelled");
    let checkpoint_event: Option<&'static str> = if cancellation_confirmed {
        Some("review.cancel_confirmed")
    } else if prompt_sent && stop_reason != Some("end_turn") {
        Some("review.submission_ambiguous")
    } else if stop_reason == Some("end_turn") && !response_nonempty {
        Some("review.empty_result")
    } else {
        None
    };

    if stop_reason == Some("end_turn") && response_nonempty && permissions_denied == 0 {
        status = "ok".to_string();
        failure_code.clear();
        next_action = "inspect_review_findings".to_string();
    } else if permissions_denied > 0 {
        status = "blocked".to_string();
        failure_code = "permission_denied".to_string();
        next_action = "review_supplied_source_without_tools".to_string();
    } else if stop_reason == Some("end_turn") {
        status = "needs_inspection".to_string();
        failure_code = "missing_final_response".to_string();
        next_action = "inspect_completed_session".to_string();
    } else if prompt_sent && !cancellation_confirmed {
        status = "needs_inspection".to_string();
        next_action = "observe_existing_session".to_string();
    } else if cancellation_confirmed {
        next_action = "narrow_review_or_use_available_evidence".to_string();
    }

    Some(json!({
        "status": status,
        "failure_code": failure_code,
        "next_action": next_action,
        "cancellation_confirmed": cancellation_confirmed,
        "checkpoint_event": checkpoint_event,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plan_selection_checks_all_ids_without_session_data() {
        let select = |ids: Value| {
            evaluate(
                "review-acp-setup-validate",
                &json!({"mode": "session-new-plan", "ids": ids}),
            )
        };
        assert_eq!(
            select(json!(["default", "plan", "plan"])),
            Some(json!({"plan_index": 1}))
        );
        assert_eq!(select(json!(["Plan"])), Some(json!({"plan_index": null})));
        assert_eq!(select(json!(["plan", false])), None);
        assert_eq!(select(json!(["한".repeat(129)])), None);
        assert_eq!(select(json!(vec!["plan"; 257])), None);
    }

    #[test]
    fn validates_setup_and_decides_turn_verdicts() {
        assert_eq!(
            evaluate("review-acp-setup-validate", &json!({
                "mode": "session-new",
                "result": {"sessionId": "s1", "modes": {"availableModes": [{"id": "default"}]}},
            })),
            Some(json!({"ok": false, "error": "read_only_mode_unavailable", "session_id": "s1"}))
        );
        let verdict = evaluate("review-acp-turn-verdict", &json!({
            "stop_reason": "end_turn", "response_nonempty": true, "permissions_denied": 1,
            "prompt_sent": true, "status": "blocked", "failure_code": "", "next_action": "correct_review_invocation",
        }))
        .unwrap();
        assert_eq!(verdict["status"], json!("blocked"));
        assert_eq!(verdict["failure_code"], json!("permission_denied"));
    }
}
