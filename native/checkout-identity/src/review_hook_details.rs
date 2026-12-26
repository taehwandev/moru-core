//! owner: review hook failure classification and verdict detail line rendering.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, subprocesses, network, and gate ledger writes.
//! callers/tests: scripts/agent_review_hook.py and tests/test_review_inputs_native_batch3.py.
//! verification: invocation-error classification, detail rendering parity, and inline tests.

use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 2048;
const STRUCTURE_PREFIXES: [&str; 3] = [
    "structure review evidence is required: ",
    "structure boundary note evidence is required for ",
    "per-file addition limit was raised to ",
];

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    match map.get("mode")?.as_str()? {
        "invocation-classify" => classify_invocation(map),
        "verdict-details" => render_verdict_details(map),
        "workflow-validate-detail" => workflow_validate_detail(map),
        _ => None,
    }
}

fn is_stale_base(failure: &str) -> bool {
    failure.starts_with("this checkout is ")
        && failure.contains(" commits behind ")
        && failure.contains("rewrites paths that already moved on ")
        && failure.contains("Stop before review.")
}

fn is_vibeguard_advisory(failure: &str) -> bool {
    failure == "VibeGuard overall is Needs review"
}

fn is_structure_evidence(failure: &str) -> bool {
    STRUCTURE_PREFIXES.iter().any(|p| failure.starts_with(p))
}

fn format_checked_paths(paths: &[&str]) -> String {
    if paths.is_empty() {
        return "none".to_string();
    }
    let visible: Vec<&str> = paths.iter().take(8).copied().collect();
    let mut out = visible.join(", ");
    if paths.len() > visible.len() {
        out.push_str(&format!(" ... (+{} more)", paths.len() - visible.len()));
    }
    out
}

fn classify_invocation(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let failures: Vec<&str> = map.get("failures")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    if failures.len() > MAX_ITEMS {
        return None;
    }
    let has_stale_base = failures.iter().any(|f| is_stale_base(f));
    let has_structure = failures.iter().any(|f| is_structure_evidence(f));
    let has_vg = failures.iter().any(|f| is_vibeguard_advisory(f));
    let invocation_failure = !failures.is_empty()
        && failures
            .iter()
            .all(|f| is_structure_evidence(f) || is_stale_base(f) || is_vibeguard_advisory(f));
    Some(json!({
        "invocation_failure": invocation_failure,
        "has_stale_base": has_stale_base,
        "has_structure_evidence": has_structure,
        "has_vibeguard_advisory": has_vg,
    }))
}

fn render_verdict_details(map: &Map<String, Value>) -> Option<Value> {
    let kind = map.get("kind")?.as_str()?;
    let review_scope = map.get("review_scope")?.as_str()?;
    let structure_scope = map.get("structure_scope")?.as_str()?;
    let net_deletions: Vec<&str> = map
        .get("net_deletions")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    if net_deletions.len() > MAX_ITEMS {
        return None;
    }
    if map.len() != 8 {
        return None;
    }
    let failures: Vec<&str> = map.get("failures")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    let checked_paths: Vec<&str> = map.get("checked_paths")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    let template = map.get("evidence_template")?.as_str()?;
    let mut details = vec![
        format!("review scope: {review_scope}"),
        format!("structure scope: {structure_scope}"),
        format!("checked development source/style files: {}", format_checked_paths(&checked_paths)),
    ];
    let has_struct = failures.iter().any(|f| is_structure_evidence(f));
    if kind == "invocation" {
        details.extend(failures.iter().map(|f| format!("invocation detail: {f}")));
        details.extend(net_deletions.into_iter().map(ToString::to_string));
        if failures.iter().any(|f| is_stale_base(f)) {
            details.push(
                "invocation request: integrate the current base according to repository policy and user authority, resolve overlapping paths, rerun affected verification, and rerun the same review hook; no lifecycle checkpoint failed".to_string(),
            );
        }
        if has_struct {
            details.push(template.to_string());
            details.push(
                "invocation request: correct --structure-review-evidence with every required boundary field and rerun the same review hook; no lifecycle checkpoint failed".to_string(),
            );
        }
        if failures.iter().any(|f| is_vibeguard_advisory(f)) {
            details.push(
                "invocation request: when the reported VibeGuard Needs review advisory is acceptable, rerun the same review hook with --allow-vibeguard-review and a concrete reason; otherwise resolve the finding first; no lifecycle checkpoint failed".to_string(),
            );
        }
        return Some(json!({"details": details}));
    }
    if kind == "failure" {
        details.extend(failures.iter().map(|f| format!("failure detail: {f}")));
        details.extend(net_deletions.into_iter().map(ToString::to_string));
        if has_struct {
            details.push(template.to_string());
        }
        details.push("Correct the reported failure at its owner, verify the correction, and rerun review.".to_string());
        details.push("do not finalize with FAIL; ask only when recovery needs a scope decision, destructive action, credential change, external state, or a broader refactor".to_string());
        return Some(json!({"details": details}));
    }
    None
}

fn workflow_validate_detail(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 3 {
        return None;
    }
    let stderr = map.get("stderr")?.as_str()?;
    let stdout = map.get("stdout")?.as_str()?;
    let raw = if !stderr.is_empty() { stderr } else { stdout }.trim();
    if raw.is_empty() {
        return Some(json!({"detail": "workflow validate failed without diagnostic output"}));
    }
    let compact: String = raw
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect::<Vec<_>>()
        .join("; ");
    let truncated: String = compact.chars().take(800).collect();
    Some(json!({"detail": format!("workflow validate failed: {truncated}")}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_invocation_failures() {
        let cls = evaluate(&json!({
            "mode": "invocation-classify",
            "failures": ["VibeGuard overall is Needs review"],
        }))
        .unwrap();
        assert_eq!(cls["invocation_failure"], json!(true));
    }
}
