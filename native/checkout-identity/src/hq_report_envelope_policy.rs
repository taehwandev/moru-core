//! owner: HqReportEnvelopePolicy; allowed imports: serde_json and parent hq_report_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: native/checkout-identity/src/hq_report_policy.rs, hq_report_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_hq_report tests.test_agent_hq_report_policy_native.

use super::{is_safe_run_id, one_line, opt_str, str_vec};
use serde_json::{json, Map, Value};

const FINISH_KEYS: &str =
    "schema runId projectId taskId operatorLabel status result evidence decisionNeeded finishedAt";
const DECISION_KEYS: &str = "schema runId projectId taskId operatorLabel status result evidence decisionNeeded decisionOptions finishedAt";
const MAX_OPTION_CHARS: usize = 60;
const MAX_DECISION_OPTIONS: usize = 3;

pub(super) struct HqReportEnvelopePolicy;

impl HqReportEnvelopePolicy {
    pub(super) fn normalize_fields(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "finish_fields" => {
                let mut result =
                    first_clean(obj, &["env_result", "preflight_result", "target_summary"])?;
                if result.is_empty() {
                    let cmd = clean_opt(obj, "route_command")?;
                    result = if cmd.is_empty() {
                        "finish passed".into()
                    } else {
                        format!("finish passed ({cmd})")
                    };
                }
                let evidence = finish_evidence(obj)?;
                let decision = first_clean(obj, &["env_decision", "preflight_decision"])?;
                Some(json!({"result": result, "evidence": evidence, "decision_needed": decision}))
            }
            "decision_options" => {
                let question = clean_opt(obj, "question")?;
                let question_valid = !question.is_empty();
                let ev = clean_opt(obj, "evidence")?;
                let res = clean_opt(obj, "result")?;
                let mut choices = Vec::new();
                if let Some(raw) = obj.get("options").filter(|v| !v.is_null()) {
                    for item in str_vec(raw)? {
                        let cleaned = one_line(item);
                        if !cleaned.is_empty() && choices.len() < MAX_DECISION_OPTIONS {
                            choices
                                .push(cleaned.chars().take(MAX_OPTION_CHARS).collect::<String>());
                        }
                    }
                }
                let res = if res.is_empty() {
                    "stopped before building on a contradiction".into()
                } else {
                    res
                };
                let ev = if ev.is_empty() {
                    "contradiction found".into()
                } else {
                    ev
                };
                Some(json!({
                    "question": question, "question_valid": question_valid,
                    "result": res, "evidence": ev, "options": choices,
                }))
            }
            _ => None,
        }
    }

    pub(super) fn overwrite_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let run_id = obj.get("run_id")?.as_str()?;
        let bytes = obj.get("encoded_bytes")?.as_i64()?;
        let max = obj.get("max_bytes")?.as_i64()?;
        let failure = obj.get("failure_present")?.as_bool()?;
        let prev = opt_str(obj, "previous_status")?;
        let path_ok = obj.get("target_parent_matches")?.as_bool()?
            && obj.get("target_name_matches")?.as_bool()?;
        let reason = if !is_safe_run_id(run_id) {
            Some("unsafe_run_id")
        } else if bytes <= 0 || bytes > max {
            Some("exceeds_byte_budget")
        } else if !path_ok {
            Some("target_path_mismatch")
        } else if failure && prev == Some("decision_needed") {
            Some("preserve_decision_needed")
        } else {
            None
        };
        Some(json!({"allow_write": reason.is_none(), "reason": reason}))
    }

    pub(super) fn validate_envelope(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let bytes = obj.get("encoded_bytes")?.as_i64()?;
        let max = obj.get("max_bytes")?.as_i64()?;
        let reason = match obj.get("payload")?.as_object() {
            None => Some("envelope_shape"),
            Some(p) => envelope_reason(p, bytes, max),
        };
        Some(json!({"valid": reason.is_none(), "reason": reason}))
    }
}

fn clean_opt(obj: &Map<String, Value>, key: &str) -> Option<String> {
    Some(opt_str(obj, key)?.map(one_line).unwrap_or_default())
}

fn first_clean(obj: &Map<String, Value>, keys: &[&str]) -> Option<String> {
    let mut chosen = String::new();
    for key in keys {
        let text = clean_opt(obj, key)?;
        if chosen.is_empty() && !text.is_empty() {
            chosen = text;
        }
    }
    Some(chosen)
}

fn push_unique_line(items: &mut Vec<String>, text: &str) {
    let cleaned = one_line(text);
    if !cleaned.is_empty() && !items.contains(&cleaned) {
        items.push(cleaned);
    }
}

fn finish_evidence(obj: &Map<String, Value>) -> Option<String> {
    let explicit = clean_opt(obj, "env_evidence")?;
    if !explicit.is_empty() {
        return Some(explicit);
    }
    let mut deduped = Vec::new();
    match obj.get("gate_signals") {
        Some(Value::Array(signals)) => {
            for row in signals {
                let ro = row.as_object()?;
                if opt_str(ro, "signal")? == Some("SUCCESS") {
                    if let Some(g) = opt_str(ro, "gate")? {
                        push_unique_line(&mut deduped, g);
                    }
                }
            }
        }
        None | Some(Value::Null) => {
            if let Some(passed) = obj.get("passed_gates").filter(|v| !v.is_null()) {
                for g in str_vec(passed)? {
                    push_unique_line(&mut deduped, g);
                }
            }
        }
        _ => return None,
    }
    Some(if deduped.is_empty() {
        "all required gates passed".into()
    } else {
        deduped.join(", ")
    })
}

fn has_exact_keys(obj: &Map<String, Value>, expected: &str) -> bool {
    let mut count = 0usize;
    for key in expected.split(' ') {
        if !obj.contains_key(key) {
            return false;
        }
        count += 1;
    }
    obj.len() == count
}

fn non_empty_str(obj: &Map<String, Value>, key: &str) -> bool {
    obj.get(key)
        .and_then(Value::as_str)
        .is_some_and(|s| !s.is_empty())
}

fn valid_options(val: &Value) -> bool {
    str_vec(val).is_some_and(|opts| {
        opts.len() <= MAX_DECISION_OPTIONS
            && opts
                .iter()
                .all(|o| !o.is_empty() && o.chars().count() <= MAX_OPTION_CHARS)
    })
}

fn envelope_reason(p: &Map<String, Value>, bytes: i64, max: i64) -> Option<&'static str> {
    if bytes <= 0 || bytes > max {
        return Some("exceeds_byte_budget");
    }
    if p.get("schema").and_then(Value::as_i64) != Some(1) {
        return Some("invalid_schema");
    }
    if !p
        .get("runId")
        .and_then(Value::as_str)
        .is_some_and(is_safe_run_id)
    {
        return Some("unsafe_run_id");
    }
    if !["projectId", "taskId", "operatorLabel"]
        .iter()
        .all(|k| non_empty_str(p, k))
    {
        return Some("missing_identity");
    }
    if p.get("finishedAt").and_then(Value::as_i64).is_none() {
        return Some("invalid_finished_at");
    }
    match p.get("status").and_then(Value::as_str) {
        Some("finished" | "failed") => {
            (!has_exact_keys(p, FINISH_KEYS)).then_some("envelope_shape")
        }
        Some("decision_needed") if !has_exact_keys(p, DECISION_KEYS) => Some("envelope_shape"),
        Some("decision_needed") if !non_empty_str(p, "decisionNeeded") => Some("empty_question"),
        Some("decision_needed") if !p.get("decisionOptions").is_some_and(valid_options) => {
            Some("invalid_decision_options")
        }
        Some("decision_needed") => None,
        _ => Some("invalid_status"),
    }
}
