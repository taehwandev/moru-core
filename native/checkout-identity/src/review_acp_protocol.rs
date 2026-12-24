//! owner: ACP review setup capability validation, time-limit checks, and turn outcome verdict table.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, subprocesses, threads, signals, network, and provider SDKs.
//! callers/tests: scripts/agent_review_acp.py and tests/test_agent_review_acp.py.
//! verification: protocolVersion/loadSession/plan-mode checks, verdict table parity, and inline tests.

use serde_json::{json, Value};

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-acp-setup-validate" => validate_setup(payload),
        "review-acp-turn-verdict" => turn_verdict(payload),
        _ => None,
    }
}

fn initialize(protocol_one: bool, resume: bool, load: bool) -> Value {
    if !protocol_one {
        json!({"ok": false, "error": "unsupported_protocol"})
    } else if resume && !load {
        json!({"ok": false, "error": "session_observation_unavailable"})
    } else {
        json!({"ok": true})
    }
}

fn validate_setup(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    let mode = map.get("mode")?.as_str()?;
    match mode {
        "initialize" if map.len() == 4 => Some(initialize(
            map.get("protocol_one")?.as_bool()?,
            map.get("resume_requested")?.as_bool()?,
            map.get("load_session")?.as_bool()?,
        )),
        // Earlier callers supplied the capability document and resume identifier.
        "initialize" if map.len() == 3 => {
            let initial = map.get("initial")?.as_object()?;
            let resume = map.get("resume_session")?.as_str()?;
            let proto_ok = initial
                .get("protocolVersion")
                .filter(|v| !v.is_boolean())
                .and_then(Value::as_i64)
                == Some(1);
            let load_ok = initial
                .get("agentCapabilities")
                .and_then(|c| c.get("loadSession"))
                .and_then(Value::as_bool)
                == Some(true);
            Some(initialize(proto_ok, !resume.is_empty(), load_ok))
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
            let Some(session) = result
                .get("sessionId")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
            else {
                return Some(json!({"ok": false, "error": "missing_session"}));
            };
            let has_plan = result
                .get("modes")
                .and_then(Value::as_object)
                .and_then(|m| m.get("availableModes"))
                .and_then(Value::as_array)
                .is_some_and(|modes| {
                    modes.iter().any(|m| {
                        m.as_object()
                            .and_then(|o| o.get("id"))
                            .and_then(Value::as_str)
                            == Some("plan")
                    })
                });
            if !has_plan {
                return Some(
                    json!({"ok": false, "error": "read_only_mode_unavailable", "session_id": session}),
                );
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
    let map = payload.as_object()?;
    let denied = match map.len() {
        4 => map.get("permissions_denied")?.as_bool()?,
        7 => map.get("permissions_denied")?.as_u64()? > 0,
        _ => return None,
    };
    let stop_reason = match map.get("stop_reason")? {
        Value::Null => None,
        Value::String(s) if map.len() == 7 || matches!(s.as_str(), "cancelled" | "end_turn") => {
            Some(s.as_str())
        }
        _ => return None,
    };
    let response_nonempty = map.get("response_nonempty")?.as_bool()?;
    let prompt_sent = map.get("prompt_sent")?.as_bool()?;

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

    let changes = if denied {
        json!({"status":"blocked", "failure_code":"permission_denied",
               "next_action":"review_supplied_source_without_tools"})
    } else if stop_reason == Some("end_turn") && response_nonempty {
        json!({"status":"ok", "failure_code":"", "next_action":"inspect_review_findings"})
    } else if stop_reason == Some("end_turn") {
        json!({"status":"needs_inspection", "failure_code":"missing_final_response",
               "next_action":"inspect_completed_session"})
    } else if cancellation_confirmed {
        json!({"next_action":"narrow_review_or_use_available_evidence"})
    } else if prompt_sent {
        json!({"status":"needs_inspection", "next_action":"observe_existing_session"})
    } else {
        json!({})
    };
    if map.len() == 4 {
        return Some(json!({"changes":changes, "checkpoint_event":checkpoint_event}));
    }

    // Older callers expect the entire state, including unchanged fields.
    let mut result = json!({
        "cancellation_confirmed": cancellation_confirmed,
        "checkpoint_event": checkpoint_event,
    });
    for field in ["status", "failure_code", "next_action"] {
        let previous = map.get(field)?.as_str()?;
        result[field] = json!(changes
            .get(field)
            .and_then(Value::as_str)
            .unwrap_or(previous));
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn setup_checks_projected_flags_and_preserves_legacy_readers() {
        let setup = |payload| evaluate("review-acp-setup-validate", &payload);
        let mut input = json!({
            "mode":"initialize", "protocol_one":true, "resume_requested":true, "load_session":false
        });
        assert_eq!(
            setup(input.clone()).unwrap()["error"],
            "session_observation_unavailable"
        );
        input["protocol_one"] = json!(false);
        assert_eq!(
            setup(input.clone()).unwrap()["error"],
            "unsupported_protocol"
        );
        input["protocol_one"] = json!(1);
        assert_eq!(setup(input), None);
        assert_eq!(
            setup(json!({
                "mode":"initialize", "initial":{"protocolVersion":1}, "resume_session":""
            })),
            Some(json!({"ok":true}))
        );
        assert_eq!(
            setup(json!({
                "mode":"should-launch", "phase":"finished", "status":"needs_inspection", "cleanup_error":true
            })),
            Some(json!({"launch":false}))
        );
    }

    #[test]
    fn projected_turn_updates_preserve_other_fields_and_independent_events() {
        let verdict = |reason: Value, nonempty, denied| {
            turn_verdict(&json!({
                "stop_reason":reason, "response_nonempty":nonempty,
                "permissions_denied":denied, "prompt_sent":true
            }))
        };
        assert_eq!(
            verdict(json!("cancelled"), true, false),
            Some(json!({
                "changes":{"next_action":"narrow_review_or_use_available_evidence"},
                "checkpoint_event":"review.cancel_confirmed"
            }))
        );
        assert_eq!(
            verdict(Value::Null, true, false),
            Some(json!({
                "changes":{"status":"needs_inspection","next_action":"observe_existing_session"},
                "checkpoint_event":"review.submission_ambiguous"
            }))
        );
        let denied = verdict(json!("end_turn"), false, true).unwrap();
        assert_eq!(denied["changes"]["failure_code"], "permission_denied");
        assert_eq!(denied["checkpoint_event"], "review.empty_result");
        assert_eq!(
            verdict(json!("end_turn"), false, false).unwrap()["changes"]["failure_code"],
            "missing_final_response"
        );
        assert_eq!(
            verdict(json!("end_turn"), true, false).unwrap()["changes"]["status"],
            "ok"
        );
        assert_eq!(verdict(json!("opaque"), true, false), None);
    }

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
            evaluate(
                "review-acp-setup-validate",
                &json!({
                    "mode": "session-new",
                    "result": {"sessionId": "s1", "modes": {"availableModes": [{"id": "default"}]}},
                })
            ),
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
