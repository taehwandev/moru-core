//! owner: ExperienceEvalPacketPolicy; allowed imports: serde_json, std::collections, std::path, crate::python_text;
//! forbidden imports: filesystem reads/writes, subprocesses, environment, or clocks;
//! callers/tests: experience_eval_policy.rs, experience_eval_policy_tests.rs, test_agent_experience_eval_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_experience_eval tests.test_agent_experience_eval_policy_native.

use super::str_list;
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;
use std::path::Path;

fn exact_keys(obj: &Map<String, Value>, expected: &[&str]) -> bool {
    obj.len() == expected.len() && expected.iter().all(|k| obj.contains_key(*k))
}

fn is_sha256_hex(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn valid_input_entry(value: &Value, expected_path: Option<&str>) -> bool {
    let Some(map) = value.as_object() else {
        return false;
    };
    if !exact_keys(map, &["path", "sha256"]) {
        return false;
    }
    let (Some(path), Some(sha)) = (
        map.get("path").and_then(Value::as_str),
        map.get("sha256").and_then(Value::as_str),
    ) else {
        return false;
    };
    let path_ok = match expected_path {
        Some(exp) => path == exp,
        None => Path::new(path).is_absolute(),
    };
    path_ok && is_sha256_hex(sha)
}

fn valid_reply(valid: bool, reason: Option<&str>) -> Option<Value> {
    Some(json!({"valid": valid, "reason": reason}))
}

pub(super) fn validate_report_packet(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "metrics_response" => {
            let expected = usize::try_from(obj.get("expected_count")?.as_u64()?).ok()?;
            let Some(res) = obj.get("result")?.as_object() else {
                return valid_reply(false, Some("not_an_object"));
            };
            if !exact_keys(
                res,
                &[
                    "case_count",
                    "retrieval_case_count",
                    "total_payload_characters",
                    "metrics",
                    "cases",
                ],
            ) {
                return valid_reply(false, Some("unexpected_fields"));
            }
            let got_count = res
                .get("case_count")
                .and_then(Value::as_u64)
                .and_then(|n| usize::try_from(n).ok());
            if got_count != Some(expected) {
                return valid_reply(false, Some("case_count_mismatch"));
            }
            if !res.get("metrics").is_some_and(Value::is_object) {
                return valid_reply(false, Some("invalid_metrics"));
            }
            if !res
                .get("cases")
                .and_then(Value::as_array)
                .is_some_and(|rows| rows.len() == expected && rows.iter().all(Value::is_object))
            {
                return valid_reply(false, Some("invalid_cases"));
            }
            valid_reply(true, None)
        }
        "input_provenance" => {
            let Some(res) = obj.get("result")?.as_object() else {
                return valid_reply(false, Some("not_an_object"));
            };
            if !exact_keys(res, &["engine", "fixture"]) {
                return valid_reply(false, Some("unexpected_keys"));
            }
            if !res.values().all(|row| valid_input_entry(row, None)) {
                return valid_reply(false, Some("invalid_entry"));
            }
            valid_reply(true, None)
        }
        "report_packet" => validate_packet_body(obj),
        _ => None,
    }
}

fn validate_packet_body(obj: &Map<String, Value>) -> Option<Value> {
    let today = obj.get("today")?.as_str()?;
    let observed_today = obj.get("observed_today")?.as_str()?;
    let expected_fixture = obj.get("expected_fixture_path")?.as_str()?;
    let expected_engine = obj.get("expected_engine_path")?.as_str()?;
    let custom = obj.get("custom_fixture")?.as_bool()?;
    let expected_ids = match obj.get("expected_ids") {
        None | Some(Value::Null) => None,
        Some(Value::Array(items)) => Some(
            items
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<&str>>>()?,
        ),
        _ => return None,
    };
    let Some(res) = obj.get("result")?.as_object() else {
        return valid_reply(false, Some("not_an_object"));
    };
    let custom_ids = if custom {
        let Some(ids) = str_list(res, "case_ids").filter(|ids| !ids.is_empty()) else {
            return valid_reply(false, Some("invalid_case_ids"));
        };
        let mut uniq = BTreeSet::new();
        if !ids.iter().all(|s| {
            let len = s.chars().count();
            (1..=80).contains(&len) && s.chars().all(PythonText::printable) && uniq.insert(*s)
        }) {
            return valid_reply(false, Some("invalid_case_ids"));
        }
        if !exact_keys(res, &["text", "case_count", "evaluation_date", "case_ids"]) {
            return valid_reply(false, Some("unexpected_keys"));
        }
        Some(ids)
    } else {
        if !exact_keys(res, &["text", "case_count", "evaluation_date"]) {
            return valid_reply(false, Some("unexpected_keys"));
        }
        None
    };
    if res.get("evaluation_date").and_then(Value::as_str) != Some(today) || observed_today != today
    {
        return valid_reply(false, Some("date_mismatch"));
    }
    let Some(count) = res
        .get("case_count")
        .and_then(Value::as_i64)
        .filter(|&n| n > 0)
        .and_then(|n| usize::try_from(n).ok())
    else {
        return valid_reply(false, Some("invalid_case_count"));
    };
    let Some(text) = res
        .get("text")
        .and_then(Value::as_str)
        .filter(|s| !s.ends_with('\n'))
    else {
        return valid_reply(false, Some("invalid_text"));
    };
    let Ok(report_val) = serde_json::from_str::<Value>(text) else {
        return valid_reply(false, Some("invalid_json"));
    };
    let Some(report) = report_val.as_object() else {
        return valid_reply(false, Some("invalid_report"));
    };
    let report_count = report
        .get("case_count")
        .and_then(Value::as_u64)
        .and_then(|n| usize::try_from(n).ok());
    if report.get("synthetic").and_then(Value::as_bool) != Some(true)
        || report.get("evaluation_date").and_then(Value::as_str) != Some(today)
        || report_count != Some(count)
    {
        return valid_reply(false, Some("invalid_report"));
    }
    let Some(case_ids) = report
        .get("cases")
        .and_then(Value::as_array)
        .filter(|r| r.len() == count)
        .and_then(|rows| {
            rows.iter()
                .map(|r| r.as_object()?.get("id")?.as_str())
                .collect::<Option<Vec<&str>>>()
        })
    else {
        return valid_reply(false, Some("invalid_cases"));
    };
    if let Some(required) = custom_ids.as_deref().or(expected_ids.as_deref()) {
        if case_ids.as_slice() != required {
            return valid_reply(false, Some("case_order_mismatch"));
        }
    }
    let Some(inputs) = report
        .get("inputs")
        .and_then(Value::as_object)
        .filter(|m| exact_keys(m, &["engine", "fixture"]))
    else {
        return valid_reply(false, Some("invalid_inputs"));
    };
    if !valid_input_entry(&inputs["fixture"], Some(expected_fixture))
        || !valid_input_entry(&inputs["engine"], Some(expected_engine))
    {
        return valid_reply(false, Some("invalid_inputs"));
    }
    valid_reply(true, None)
}
