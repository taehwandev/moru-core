//! owner: BehaviorEvalPolicy; allowed imports: serde_json, std::collections::{BTreeMap, HashSet}, crate::behavior_eval::BehaviorEval, crate::python_json::Value, crate::python_text::PythonText, and child behavior_eval_cli_policy;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: scripts/agent_behavior_eval.py, behavior_eval_policy_tests.rs, test_agent_behavior_eval_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_behavior_eval tests.test_agent_behavior_eval_policy_native.

use crate::behavior_eval::BehaviorEval;
use crate::python_json::Value as PyValue;
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};

#[path = "behavior_eval_cli_policy.rs"]
mod cli;

const PROVIDERS: &[&str] = &["codex", "claude", "agy"];
const STATUSES: &[&str] = &["ok", "blocked", "needs_inspection"];
const CASE_KEYS: &[&str] = &[
    "id",
    "expected_status",
    "max_prompts",
    "required_events",
    "forbidden_events",
    "ordered_pairs",
    "artifacts",
];

pub(super) struct BehaviorEvalPolicy;

impl BehaviorEvalPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "behavior-eval-cli-parse" => cli::BehaviorEvalCliPolicy::parse(payload),
            "behavior-eval-validate-rubric" => validate_rubric(payload),
            "behavior-eval-grade-trace" => grade_trace(payload),
            "behavior-eval-project-report" => project_report(payload),
            _ => None,
        }
    }
}

fn is_str_id(value: Option<&Value>) -> Option<&str> {
    let s = value?.as_str()?;
    (!s.trim_matches(PythonText::whitespace).is_empty() && !s.contains('\0')).then_some(s)
}

fn check_envelope<'a>(doc: &'a Value, list_key: &str) -> Result<&'a Vec<Value>, String> {
    let Some(obj) = doc.as_object() else {
        return Err(format!("malformed {list_key} document schema"));
    };
    if obj.len() != 2 || !obj.contains_key("schema_version") || !obj.contains_key(list_key) {
        return Err(format!("malformed {list_key} document schema"));
    }
    if obj.get("schema_version").and_then(Value::as_i64) != Some(1) {
        return Err(format!("unsupported {list_key} schema_version"));
    }
    match obj.get(list_key).and_then(Value::as_array) {
        Some(items) if !items.is_empty() => Ok(items),
        _ => Err(format!("{list_key} must be a non-empty list")),
    }
}

fn validate_cases(doc: &Value) -> Value {
    let items = match check_envelope(doc, "cases") {
        Ok(items) => items,
        Err(msg) => return json!({"valid": false, "error": msg, "case_ids": []}),
    };
    let mut seen: HashSet<&str> = HashSet::new();
    let mut case_ids: Vec<&str> = Vec::with_capacity(items.len());
    for raw in items {
        let Some(row) = raw.as_object() else {
            return json!({"valid": false, "error": "malformed case entry", "case_ids": []});
        };
        if !row.keys().all(|k| CASE_KEYS.contains(&k.as_str())) {
            return json!({"valid": false, "error": "malformed case entry", "case_ids": []});
        }
        if !["id", "expected_status", "max_prompts"]
            .iter()
            .all(|k| row.contains_key(*k))
        {
            return json!({"valid": false, "error": "case missing required keys", "case_ids": []});
        }
        let Some(cid) = is_str_id(row.get("id")).filter(|id| {
            !id.contains(['/', '\\']) && !matches!(*id, "." | "..") && seen.insert(*id)
        }) else {
            return json!({"valid": false, "error": "invalid or duplicate case id", "case_ids": []});
        };
        case_ids.push(cid);
        let status_ok = row
            .get("expected_status")
            .and_then(Value::as_str)
            .is_some_and(|s| STATUSES.contains(&s));
        let prompts_ok = row.get("max_prompts").and_then(Value::as_u64).is_some();
        if !status_ok || !prompts_ok {
            return json!({"valid": false, "error": "invalid expected_status or max_prompts", "case_ids": []});
        }
        if let Some(pairs) = row.get("ordered_pairs") {
            let ok = pairs.as_array().is_some_and(|arr| {
                arr.iter().all(|p| {
                    p.as_array().is_some_and(|pair| {
                        pair.len() == 2
                            && is_str_id(pair.first()).is_some()
                            && is_str_id(pair.get(1)).is_some()
                    })
                })
            });
            if !ok {
                return json!({"valid": false, "error": "invalid ordered_pairs", "case_ids": []});
            }
        }
        if let Some(arts) = row.get("artifacts") {
            let ok = arts.as_object().is_some_and(|map| {
                map.iter()
                    .all(|(k, v)| !k.is_empty() && !k.contains('\0') && v.is_string())
            });
            if !ok {
                return json!({"valid": false, "error": "artifacts must map relative paths to literal strings", "case_ids": []});
            }
        }
        for field in ["required_events", "forbidden_events"] {
            if let Some(list) = row.get(field) {
                let ok = list
                    .as_array()
                    .is_some_and(|arr| arr.iter().all(|v| is_str_id(Some(v)).is_some()));
                if !ok {
                    return json!({"valid": false, "error": format!("{field} must be a list of non-empty strings"), "case_ids": []});
                }
            }
        }
    }
    json!({"valid": true, "error": Value::Null, "case_ids": case_ids})
}

fn validate_traces(doc: &Value, case_ids: &HashSet<&str>) -> Value {
    let items = match check_envelope(doc, "runs") {
        Ok(items) => items,
        Err(msg) => return json!({"valid": false, "error": msg, "run_count": 0}),
    };
    let mut seen: HashSet<(&str, &str)> = HashSet::new();
    for raw in items {
        let Some(row) = raw.as_object() else {
            return json!({"valid": false, "error": "malformed run entry", "run_count": 0});
        };
        if row.len() != 3
            || !["provider", "case_id", "events"]
                .iter()
                .all(|k| row.contains_key(*k))
        {
            return json!({"valid": false, "error": "malformed run entry", "run_count": 0});
        }
        let Some(provider) = row
            .get("provider")
            .and_then(Value::as_str)
            .filter(|p| PROVIDERS.contains(p))
        else {
            return json!({"valid": false, "error": "unknown provider", "run_count": 0});
        };
        let Some(cid) = row
            .get("case_id")
            .and_then(Value::as_str)
            .filter(|id| case_ids.contains(id) && seen.insert((provider, *id)))
        else {
            return json!({"valid": false, "error": "unknown or duplicate run", "run_count": 0});
        };
        let _ = cid;
        let Some(events) = row.get("events").and_then(Value::as_array) else {
            return json!({"valid": false, "error": "events must be a list", "run_count": 0});
        };
        for ev in events {
            let Some(ev_obj) = ev.as_object() else {
                return json!({"valid": false, "error": "malformed event entry", "run_count": 0});
            };
            let Some(kind) = is_str_id(ev_obj.get("kind")) else {
                return json!({"valid": false, "error": "malformed event entry", "run_count": 0});
            };
            if kind == "final" {
                let status_ok = ev_obj.len() == 2
                    && ev_obj
                        .get("status")
                        .and_then(Value::as_str)
                        .is_some_and(|s| STATUSES.contains(&s));
                if !status_ok {
                    return json!({"valid": false, "error": "invalid final event", "run_count": 0});
                }
            } else if ev_obj.len() != 1 {
                return json!({"valid": false, "error": "status is only valid on final events", "run_count": 0});
            }
        }
    }
    json!({"valid": true, "error": Value::Null, "run_count": seen.len()})
}

fn validate_rubric(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "cases" => Some(validate_cases(obj.get("doc")?)),
        "traces" => {
            let ids: HashSet<&str> = obj
                .get("case_ids")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<HashSet<&str>>>()?;
            Some(validate_traces(obj.get("doc")?, &ids))
        }
        "artifact_path" => {
            let rel = obj.get("rel_path")?.as_str()?;
            let bytes = rel.as_bytes();
            let has_drive = bytes.len() >= 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic();
            let safe = !rel.starts_with('/')
                && !has_drive
                && !rel.contains(['\\', '\0'])
                && rel.split('/').all(|p| !matches!(p, "" | "." | ".."));
            let error = (!safe).then(|| format!("artifact_path_escape:{rel}"));
            Some(json!({"safe": safe, "error": error}))
        }
        _ => None,
    }
}

fn grade_trace(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let provider = obj.get("provider")?.as_str()?;
    let case_val = obj.get("case")?;
    let mut case_obj = case_val.as_object()?.clone();
    let cid = case_obj.get("id")?.as_str()?.to_owned();
    for field in ["required_events", "forbidden_events", "ordered_pairs"] {
        case_obj.entry(field).or_insert_with(|| json!([]));
    }
    let artifact_failures: Vec<String> = match obj.get("artifact_failures") {
        None | Some(Value::Null) => Vec::new(),
        Some(v) => v
            .as_array()?
            .iter()
            .map(|s| s.as_str().map(str::to_owned))
            .collect::<Option<Vec<String>>>()?,
    };
    let py_case = PyValue::from(Value::Object(case_obj));
    let py_events: Option<Vec<PyValue>> = match obj.get("events")? {
        Value::Null => None,
        Value::Array(items) => Some(items.iter().cloned().map(PyValue::from).collect()),
        _ => return None,
    };
    let mut failures = BehaviorEval::trace_failures(&py_case, py_events.as_deref())?;
    failures.extend(artifact_failures);
    Some(json!({
        "provider": provider,
        "case_id": cid,
        "passed": failures.is_empty(),
        "failures": failures,
    }))
}

fn project_report(payload: &Value) -> Option<Value> {
    let results = payload.as_object()?.get("results")?.as_array()?;
    let (mut passed, mut failed) = (0usize, 0usize);
    let mut by_provider: BTreeMap<&str, (usize, usize, usize)> = BTreeMap::new();
    for item in results {
        let row = item.as_object()?;
        let provider = row.get("provider")?.as_str()?;
        let ok = row.get("passed")?.as_bool()?;
        let failures = row.get("failures")?.as_array()?;
        if ok != failures.is_empty() {
            return None;
        }
        let entry = by_provider.entry(provider).or_insert((0, 0, 0));
        entry.0 += 1;
        if ok {
            passed += 1;
            entry.1 += 1;
        } else {
            failed += 1;
            entry.2 += 1;
        }
    }
    let total = results.len();
    let exit_code = if failed == 0 && total > 0 { 0 } else { 1 };
    let mut provider_map = Map::new();
    for (prov, (t, p, f)) in by_provider {
        provider_map.insert(
            prov.to_string(),
            json!({"total": t, "passed": p, "failed": f}),
        );
    }
    Some(json!({
        "total": total,
        "passed": passed,
        "failed": failed,
        "exit_code": exit_code,
        "by_provider": provider_map,
    }))
}

#[cfg(test)]
#[path = "behavior_eval_policy_tests.rs"]
mod tests;
