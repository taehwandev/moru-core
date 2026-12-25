//! owner: UnittestResultVerdictPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, test execution or state writers;
//! callers/tests: unittest_result_policy.rs, scripts/agent_unittest_result.py, unittest_result_policy_tests.rs, test_agent_unittest_result_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_verification_hook tests.test_agent_unittest_result_policy_native.

use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const MAX_ID_BYTES: usize = 512;
const MAX_TOTAL_ID_BYTES: usize = 65536;
const MAX_BUCKET_IDS: usize = 1024;

pub(super) struct UnittestResultVerdictPolicy;

struct ProjectedEvents {
    passed_ids: Vec<String>,
    failed_ids: Vec<String>,
    passed_selectors: Vec<String>,
    failed_selectors: Vec<String>,
    ids_complete: bool,
}

impl UnittestResultVerdictPolicy {
    pub(super) fn verdict(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let tests_run = obj.get("tests_run")?.as_u64()?;
        let was_successful = obj.get("was_successful")?.as_bool()?;
        let skipped_methods = obj.get("skipped_methods")?.as_u64()?;
        let skip_events = obj.get("skip_events")?.as_u64()?;
        let expected_failures = obj.get("expected_failures")?.as_u64()?;
        let passed_count = obj.get("passed_count")?.as_u64()?;
        let selected = selector_set(obj.get("selected_names")?)?;
        let events = parse_events(obj.get("events")?)?;

        let executed =
            i128::from(tests_run) - i128::from(skipped_methods) - i128::from(expected_failures);
        let receipt_successful = was_successful && executed > 0;
        let exit_code = if was_successful { 0 } else { 1 };
        let projected = project_events(&events, &selected);
        let executed_i64 = i64::try_from(executed).ok()?;

        Some(json!({
            "executed": executed_i64,
            "exit_code": exit_code,
            "receipt": {
                "tests_run": tests_run,
                "successful": receipt_successful,
                "passed_ids": projected.passed_ids,
                "failed_ids": projected.failed_ids,
                "passed_selectors": projected.passed_selectors,
                "failed_selectors": projected.failed_selectors,
                "ids_complete": projected.ids_complete,
                "passed_count": passed_count,
                "skip_events": skip_events,
            }
        }))
    }

    pub(super) fn bound_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let Some(report) = obj.get("report").and_then(Value::as_object) else {
            return Some(json!({"bound": false, "mismatch_reason": "report_not_object"}));
        };
        if !has_exact_report_keys(report) {
            return Some(json!({"bound": false, "mismatch_reason": "invalid_report_keys"}));
        }
        let tests_run = obj.get("tests_run")?.as_u64()?;
        let was_successful = obj.get("was_successful")?.as_bool()?;
        let skipped_methods = obj.get("skipped_methods")?.as_u64()?;
        let skip_events = obj.get("skip_events")?.as_u64()?;
        let expected_failures = obj.get("expected_failures")?.as_u64()?;
        let passed_count = obj.get("passed_count")?.as_u64()?;
        let selected = selector_set(obj.get("selected_names")?)?;
        let events = parse_events(obj.get("events")?)?;

        let executed =
            i128::from(tests_run) - i128::from(skipped_methods) - i128::from(expected_failures);
        let expected_success = was_successful && executed > 0;
        if report.get("successful").and_then(Value::as_bool) != Some(expected_success) {
            return Some(json!({"bound": false, "mismatch_reason": "successful_mismatch"}));
        }
        if report.get("passed_count").and_then(Value::as_u64) != Some(passed_count) {
            return Some(json!({"bound": false, "mismatch_reason": "passed_count_mismatch"}));
        }
        if report.get("skip_events").and_then(Value::as_u64) != Some(skip_events) {
            return Some(json!({"bound": false, "mismatch_reason": "skip_events_mismatch"}));
        }

        let projected = project_events(&events, &selected);
        if report.get("ids_complete").and_then(Value::as_bool) != Some(projected.ids_complete) {
            return Some(json!({"bound": false, "mismatch_reason": "ids_complete_mismatch"}));
        }
        if !matches_str_list(report.get("passed_ids"), &projected.passed_ids) {
            return Some(json!({"bound": false, "mismatch_reason": "passed_ids_mismatch"}));
        }
        if !matches_str_list(report.get("failed_ids"), &projected.failed_ids) {
            return Some(json!({"bound": false, "mismatch_reason": "failed_ids_mismatch"}));
        }
        if !matches_str_list(report.get("passed_selectors"), &projected.passed_selectors) {
            return Some(json!({"bound": false, "mismatch_reason": "passed_selectors_mismatch"}));
        }
        if !matches_str_list(report.get("failed_selectors"), &projected.failed_selectors) {
            return Some(json!({"bound": false, "mismatch_reason": "failed_selectors_mismatch"}));
        }
        Some(json!({"bound": true, "mismatch_reason": Value::Null}))
    }
}

fn has_exact_report_keys(report: &Map<String, Value>) -> bool {
    const KEYS: &[&str] = &[
        "successful",
        "passed_ids",
        "failed_ids",
        "passed_selectors",
        "failed_selectors",
        "ids_complete",
        "passed_count",
        "skip_events",
    ];
    report.len() == KEYS.len() && KEYS.iter().all(|key| report.contains_key(*key))
}

fn selector_set(value: &Value) -> Option<BTreeSet<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn parse_events(value: &Value) -> Option<Vec<(bool, &str)>> {
    value
        .as_array()?
        .iter()
        .map(|item| {
            let [passed, id] = item.as_array()?.as_slice() else {
                return None;
            };
            Some((passed.as_bool()?, id.as_str()?))
        })
        .collect()
}

fn matches_str_list(value: Option<&Value>, expected: &[String]) -> bool {
    let Some(items) = value.and_then(Value::as_array) else {
        return false;
    };
    items.len() == expected.len()
        && items
            .iter()
            .zip(expected.iter())
            .all(|(val, exp)| val.as_str() == Some(exp.as_str()))
}

fn project_events(events: &[(bool, &str)], selected: &BTreeSet<&str>) -> ProjectedEvents {
    let (mut passed_ids, mut failed_ids) = (Vec::new(), Vec::new());
    let (mut passed_sel, mut failed_sel) = (BTreeSet::new(), BTreeSet::new());
    let (mut recorded_bytes, mut ids_complete) = (0usize, true);

    for &(passed, value) in events {
        if !selected.is_empty() {
            let labels = if passed {
                &mut passed_sel
            } else {
                &mut failed_sel
            };
            if selected.contains(value) {
                labels.insert(value);
            }
            for (idx, ch) in value.char_indices() {
                if ch == '.' && selected.contains(&value[..idx]) {
                    labels.insert(&value[..idx]);
                }
            }
        }
        let target = if passed {
            &mut passed_ids
        } else {
            &mut failed_ids
        };
        let len = value.len();
        if len > MAX_ID_BYTES
            || recorded_bytes + len > MAX_TOTAL_ID_BYTES
            || target.len() >= MAX_BUCKET_IDS
        {
            ids_complete = false;
        } else {
            target.push(value.to_string());
            recorded_bytes += len;
        }
    }

    ProjectedEvents {
        passed_ids,
        failed_ids,
        passed_selectors: passed_sel.into_iter().map(str::to_string).collect(),
        failed_selectors: failed_sel.into_iter().map(str::to_string).collect(),
        ids_complete,
    }
}
