//! owner: review hook input/structure evidence validation and scope-policy dispatcher.
//! allowed imports: serde_json, std::path::Path, review_hook_scope_policy.
//! forbidden imports: subprocesses, writes, network, and gate ledger mutation.
//! callers/tests: scripts/agent_review_hook.py and tests/test_review_inputs_native_batch3.py.
//! verification: exact evidence/path-file checks, Korean/English raised-limit phrases, and inline tests.

#[path = "review_hook_scope_policy.rs"]
mod scope;

use scope::HookScopePolicy;
use serde_json::{json, Map, Value};
use std::path::Path;

const REVIEW_ADDED_LINE_LIMIT: i64 = 300;
const MAX_LINES: usize = 4096;
const MAX_TEXT_BYTES: usize = 256 * 1024;
const BOUNDARY_FIELDS: [(&str, &[&str]); 5] = [
    ("owner", &["owner"]),
    ("allowed imports", &["allowed imports", "allowed import", "allowed_imports"]),
    ("forbidden imports", &["forbidden imports", "forbidden import", "forbidden_imports"]),
    ("callers", &["callers", "caller", "tests", "consumers"]),
    ("verification", &["verification", "verify", "check", "command"]),
];
const RAISED_LIMIT_PHRASES: [&str; 10] = [
    "addition limit", "added line", "added-line", "single file", "single-file",
    "standalone", "cannot be split", "추가 줄", "단일 파일", "분할 불가",
];

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-hook-input-policy" => input_policy(payload),
        "review-hook-scope-policy" => HookScopePolicy::evaluate(payload),
        _ => None,
    }
}

fn input_policy(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    match map.get("mode")?.as_str()? {
        "input-evidence" => eval_input_evidence(map),
        "structure-evidence" => eval_structure_evidence(map),
        _ => None,
    }
}

fn eval_input_evidence(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 10 {
        return None;
    }
    let project_str = map.get("project")?.as_str()?;
    if project_str.is_empty() || project_str.contains('\0') {
        return None;
    }
    let outcome = map.get("review_outcome")?.as_str()?.trim();
    let read_only = map.get("read_only_run")?.as_bool()?;
    let gates: Vec<&str> = map.get("route_gates")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    let code_ev = map.get("code_review_evidence")?.as_str()?.trim();
    let docs_ev = map.get("docs_freshness_evidence")?.as_str()?.trim();
    let struct_ev = map.get("structure_review_evidence")?.as_str()?.trim();
    let boundary_ev = map.get("boundary_plan_evidence")?.as_str()?.trim();
    let side_ev = map.get("side_effect_audit_evidence")?.as_str()?.trim();

    let mut failures = Vec::new();
    let normalized = outcome.to_lowercase();
    let reported_findings = normalized == "findings" && read_only;
    if !reported_findings {
        if normalized == "findings" {
            failures.push("review outcome reports unresolved findings".to_string());
        } else if normalized != "pass" {
            failures.push("review outcome is required and must be pass or findings".to_string());
        }
    }
    let project = Path::new(project_str);
    for (flag, value) in [
        ("--code-review-evidence", code_ev),
        ("--docs-freshness-evidence", docs_ev),
        ("--structure-review-evidence", struct_ev),
        ("--boundary-plan-evidence", boundary_ev),
        ("--side-effect-audit-evidence", side_ev),
    ] {
        if value.is_empty() || value.chars().any(char::is_whitespace) || value.contains('\0') {
            continue;
        }
        let candidate = Path::new(value);
        let full = if candidate.is_absolute() { candidate.to_path_buf() } else { project.join(candidate) };
        if full.is_file() {
            failures.push(format!(
                "{flag} takes the evidence itself, and {value} names a file. \
                 The hook records this argument as written without opening it, \
                 so whatever that file holds would never reach the ledger."
            ));
        }
    }
    if code_ev.is_empty() {
        failures.push("code review evidence is required".to_string());
    }
    if docs_ev.is_empty() {
        failures.push("docs freshness evidence is required".to_string());
    }
    if gates.contains(&"boundary plan") && boundary_ev.is_empty() {
        failures.push("boundary plan evidence is required for this route".to_string());
    }
    if gates.contains(&"side-effect audit") && side_ev.is_empty() {
        failures.push("side-effect audit evidence is required for this route".to_string());
    }
    Some(json!({"reported_findings": reported_findings, "failures": failures}))
}

fn eval_structure_evidence(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 5 {
        return None;
    }
    let warnings: Vec<&str> = map.get("warnings")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    let max_added = match map.get("max_added_lines")? {
        Value::Null => None,
        v if !v.is_boolean() => v.as_i64(),
        _ => return None,
    };
    let boundary_reqs = map.get("boundary_note_requirements")?.as_array()?;
    let evidence = map.get("structure_evidence")?.as_str()?;
    if warnings.len() > MAX_LINES || boundary_reqs.len() > MAX_LINES || evidence.len() > MAX_TEXT_BYTES {
        return None;
    }
    let mut failures = Vec::new();
    if !warnings.is_empty() && evidence.is_empty() {
        let mut summary = warnings.iter().take(5).copied().collect::<Vec<_>>().join("; ");
        if warnings.len() > 5 {
            summary.push_str("; ...");
        }
        failures.push(format!(
            "structure review evidence is required: {summary}. \
             Pass --structure-review-evidence stating, for each file listed, \
             whether the addition expands that file's public owner surface and \
             why the code stays where it is; it holds that account itself, not \
             a path to a file holding it."
        ));
    }
    if let Some(limit) = max_added {
        if limit > REVIEW_ADDED_LINE_LIMIT {
            let lower = evidence.to_lowercase();
            if !RAISED_LIMIT_PHRASES.iter().any(|p| lower.contains(p)) {
                failures.push(format!(
                    "per-file addition limit was raised to {limit} from {REVIEW_ADDED_LINE_LIMIT}; \
                     structure-review-evidence must name the file that cannot be split and why, \
                     for example a source file distributed and installed as a single standalone artifact"
                ));
            }
        }
    }
    if !boundary_reqs.is_empty() {
        let lowered = evidence.to_lowercase().replace('_', " ").replace('-', " ");
        let normalized = lowered.split_whitespace().collect::<Vec<_>>().join(" ");
        let missing: Vec<&str> = BOUNDARY_FIELDS
            .iter()
            .filter(|(_, aliases)| !aliases.iter().any(|a| normalized.contains(a)))
            .map(|(label, _)| *label)
            .collect();
        if !missing.is_empty() {
            let mut visible = Vec::new();
            for req in boundary_reqs.iter().take(5) {
                let obj = req.as_object()?;
                visible.push(format!("{} ({})", obj.get("package")?.as_str()?, obj.get("reason")?.as_str()?));
            }
            let mut formatted = visible.join("; ");
            if boundary_reqs.len() > 5 {
                formatted.push_str(&format!("; ... (+{} more)", boundary_reqs.len() - 5));
            }
            failures.push(format!(
                "structure boundary note evidence is required for {formatted}; \
                 this applies when an added runtime file enters an existing multi-role package, \
                 not only when the diff creates a new package boundary; \
                 structure-review-evidence must explicitly include owner, allowed imports, \
                 forbidden imports, callers/tests, and verification. Missing: {}. \
                 Example: owner=domain; allowed imports=contracts; forbidden imports=ui; \
                 callers/tests=app and domain tests; verification=focused tests",
                missing.join(", ")
            ));
        }
    }
    Some(json!({"failures": failures}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn evaluates_raised_limit_and_base_drift() {
        let res = evaluate("review-hook-input-policy", &json!({
            "mode": "structure-evidence", "warnings": [], "max_added_lines": 400,
            "boundary_note_requirements": [], "structure_evidence": "단일 파일 배포",
        })).unwrap();
        assert_eq!(res, json!({"failures": []}));
        let drift = evaluate("review-hook-scope-policy", &json!({
            "mode": "base-drift", "base_ref": "origin/main", "behind": 3,
            "moved_stdout": "b.py\0a.py\0", "changed_paths": ["c.py", "a.py"],
        })).unwrap();
        assert_eq!(drift["drifted_paths"], json!(["a.py"]));
        assert!(drift["failure"].as_str().unwrap().contains("3 commits behind origin/main"));
    }
}
