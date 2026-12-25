//! owner: ContextBundlePolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: scripts/agent_context_bundle.py, context_bundle_policy_tests.rs, test_agent_context_bundle_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_context_bundle tests.test_agent_context_bundle_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const MAX_MEMORY_ITEMS: usize = 3;
const MAX_MEMORY_CHARS: usize = 1200;
const CLI_OPTS: &str = "--help --project --route --required-doc --query --worker-id";
const WORKER_KEYS: &str =
    "id role isolation contract owned_scope forbidden_scope acceptance verification";
const WORKER_SEQS: &str = "owned_scope forbidden_scope acceptance verification";
const BUNDLE_KEYS: &str =
    "schema_version stage project route required_docs project_memory memory_limits worker_slice";

pub(super) struct ContextBundlePolicy;

impl ContextBundlePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "context-bundle-cli-parse" => parse_cli(payload),
            "context-bundle-terms-policy" => resolve_terms(payload),
            "context-bundle-budget-policy" => bound_memories(payload),
            "context-bundle-validate-bundle" => validate_bundle(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn str_array<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn match_long_option(name: &str) -> Option<Result<&'static str, ()>> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    let mut found = None;
    for candidate in CLI_OPTS.split(' ') {
        if candidate.starts_with(name) {
            if found.is_some() {
                return Some(Err(()));
            }
            found = Some(candidate);
        }
    }
    found.map(Ok)
}

fn cli_non_ok(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "project": Value::Null, "route": Value::Null,
        "required_docs": Vec::<&str>::new(), "query": Value::Null, "worker_id": Value::Null,
        "exit_code": code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_non_ok("error", 2, Some(kind), Some(detail))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_array(payload.as_object()?.get("argv")?)?;
    let (mut project, mut route, mut query, mut worker_id) = (None, "small-change", "", None);
    let (mut required_docs, mut extras) = (Vec::new(), Vec::new());
    let (mut after_dd, mut idx) = (false, 0usize);
    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if after_dd || token == "--" {
            after_dd = true;
            extras.push(token);
            continue;
        }
        if token == "-h" {
            return Some(cli_non_ok("help", 0, None, None));
        }
        if token.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (opt_name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_long_option(opt_name) {
            Some(Err(())) => return Some(cli_err("ambiguous_option", opt_name)),
            Some(Ok("--help")) => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_non_ok("help", 0, None, None)
                });
            }
            Some(Ok(flag)) => {
                let value = match inline {
                    Some(val) => val,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let val = argv[idx];
                        idx += 1;
                        val
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                match flag {
                    "--project" => project = Some(value),
                    "--route" => route = value,
                    "--required-doc" => required_docs.push(value),
                    "--query" => query = value,
                    "--worker-id" => worker_id = Some(value),
                    _ => {}
                }
            }
            None => extras.push(token),
        }
    }
    let Some(project_val) = project else {
        return Some(cli_err("missing_required", "--project"));
    };
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok", "project": project_val, "route": route,
        "required_docs": required_docs, "query": query, "worker_id": worker_id,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}

fn resolve_terms(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let query = obj.get("query")?.as_str()?;
    let scope = str_array(obj.get("worker_scope_terms")?)?;
    let terms: Vec<&str> = query
        .split(PythonText::whitespace)
        .filter(|tok| tok.chars().count() >= 2)
        .collect();
    if !terms.is_empty() {
        return Some(json!({"terms": terms, "source": "query"}));
    }
    if !scope.is_empty() {
        return Some(json!({"terms": &scope[..scope.len().min(4)], "source": "worker_scope"}));
    }
    Some(json!({"terms": Vec::<&str>::new(), "source": "empty"}))
}

fn bound_memories(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let max_items = usize::try_from(obj.get("max_items")?.as_u64()?).ok()?;
    let max_chars = usize::try_from(obj.get("max_chars")?.as_u64()?).ok()?;
    let min_trunc = usize::try_from(obj.get("min_truncated_chars")?.as_u64()?).ok()?;
    if max_items == 0 || max_chars == 0 || min_trunc < 4 {
        return None;
    }
    let raw = obj.get("candidates")?.as_array()?;
    let mut rows: Vec<(u64, i64, &str)> = Vec::with_capacity(raw.len());
    for entry in raw {
        let entry_obj = entry.as_object()?;
        rows.push((
            entry_obj.get("index")?.as_u64()?,
            entry_obj.get("score")?.as_i64()?,
            entry_obj.get("summary")?.as_str()?,
        ));
    }
    rows.sort_by(|a, b| b.1.cmp(&a.1));
    let (mut selected, mut used_chars) = (Vec::new(), 0usize);
    for (index, _, summary) in rows {
        if selected.len() >= max_items {
            break;
        }
        let mut text_len = summary.chars().count();
        let (final_summary, truncated) = if used_chars + text_len > max_chars {
            let remaining = max_chars - used_chars;
            if remaining < min_trunc {
                break;
            }
            let prefix: String = summary.chars().take(remaining - 3).collect();
            text_len = remaining;
            (format!("{prefix}..."), true)
        } else {
            (summary.to_owned(), false)
        };
        selected.push(json!({"index": index, "summary": final_summary, "truncated": truncated}));
        used_chars += text_len;
    }
    Some(json!({"selected": selected, "used_chars": used_chars}))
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

fn valid_memory_items(items: &Value, today: &str) -> bool {
    let Some(arr) = items.as_array() else {
        return false;
    };
    if arr.len() > MAX_MEMORY_ITEMS {
        return false;
    }
    let mut remaining = MAX_MEMORY_CHARS;
    for item in arr {
        let Some(obj) = item.as_object() else {
            return false;
        };
        if !has_exact_keys(obj, "id review_on source_path summary") {
            return false;
        }
        let Some(summary) = obj.get("summary").and_then(Value::as_str) else {
            return false;
        };
        let char_len = summary.chars().count();
        if char_len > remaining || summary.trim_matches(PythonText::whitespace).is_empty() {
            return false;
        }
        if let Some(review) = obj.get("review_on").and_then(Value::as_str) {
            let prefix: String = review.chars().take(10).collect();
            if prefix.chars().count() == 10 && prefix.as_str() < today {
                return false;
            }
        }
        remaining -= char_len;
    }
    true
}

fn valid_worker_slice(worker: &Value, expected_worker_id: Option<&str>) -> bool {
    if worker.is_null() {
        return true;
    }
    let Some(expected_id) = expected_worker_id.filter(|id| !id.is_empty()) else {
        return false;
    };
    let Some(obj) = worker.as_object() else {
        return false;
    };
    has_exact_keys(obj, WORKER_KEYS)
        && obj.get("id").and_then(Value::as_str) == Some(expected_id)
        && WORKER_SEQS
            .split(' ')
            .all(|k| obj.get(k).is_some_and(Value::is_array))
}

fn validate_bundle(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let expected_project = obj.get("expected_project")?.as_str()?;
    let expected_route = obj.get("expected_route")?.as_str()?;
    let expected_docs = str_array(obj.get("expected_required_docs")?)?;
    let expected_worker = optional_str(obj, "expected_worker_id")?;
    let today = obj.get("today")?.as_str()?;
    let expected_stage = if expected_worker.is_some_and(|id| !id.is_empty()) {
        "subagent_slice"
    } else {
        "lead_pre_execution"
    };
    let reason = match obj.get("bundle")?.as_object() {
        None => Some("bundle_shape"),
        Some(b) if !has_exact_keys(b, BUNDLE_KEYS) => Some("bundle_shape"),
        Some(b) if b["schema_version"].as_i64() != Some(1) => Some("schema_version"),
        Some(b) if b["stage"].as_str() != Some(expected_stage) => Some("stage_mismatch"),
        Some(b) if b["project"].as_str() != Some(expected_project) => Some("project_mismatch"),
        Some(b) if b["route"].as_str() != Some(expected_route) => Some("route_mismatch"),
        Some(b) if str_array(&b["required_docs"]).as_deref() != Some(expected_docs.as_slice()) => {
            Some("required_docs_mismatch")
        }
        Some(b)
            if !b["memory_limits"].as_object().is_some_and(|m| {
                has_exact_keys(m, "max_items max_chars")
                    && m["max_items"].as_i64() == Some(MAX_MEMORY_ITEMS as i64)
                    && m["max_chars"].as_i64() == Some(MAX_MEMORY_CHARS as i64)
            }) =>
        {
            Some("memory_limits")
        }
        Some(b) if !valid_memory_items(&b["project_memory"], today) => Some("memory_invalid"),
        Some(b) if !valid_worker_slice(&b["worker_slice"], expected_worker) => {
            Some("worker_slice_invalid")
        }
        Some(_) => None,
    };
    Some(json!({"valid": reason.is_none(), "reason": reason}))
}

#[cfg(test)]
#[path = "context_bundle_policy_tests.rs"]
mod tests;
