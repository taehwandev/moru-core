//! owner: review finding verification receipt matching and resolution state machine.
//! allowed imports: serde_json, std::collections::BTreeSet.
//! forbidden imports: filesystem, git/process execution, network, and gate mutation.
//! callers/tests: review_findings_normalize.rs and scripts/agent_review_findings.py.
//! verification: observed-only closure, before_fail/after_pass checks, and summary projection.

use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const MAX_FINDINGS_LIMIT: usize = 256;

pub(super) struct FindingResolution;

impl FindingResolution {
    pub(super) fn resolve(
        entry: &Map<String, Value>,
        observed: Option<&Map<String, Value>>,
    ) -> (&'static str, Option<&'static str>) {
        let claimed = entry.get("claimed_state").and_then(Value::as_str).unwrap_or("open");
        let empty = Map::new();
        let binding = entry.get("source_binding").and_then(Value::as_object).unwrap_or(&empty);
        let bstatus = binding.get("status").and_then(Value::as_str).unwrap_or("unverified_file");
        if !matches!(claimed, "closed" | "resolved" | "fixed" | "wontfix" | "false_positive") {
            let st = if claimed == "reopened" {
                "reopened"
            } else if matches!(bstatus, "changed" | "missing_source") {
                "stale"
            } else {
                "open"
            };
            return (st, None);
        }
        if binding.get("current_sha256").and_then(Value::as_str).is_none()
            || matches!(bstatus, "missing_source" | "unverified_file")
        {
            return ("reopened", Some("missing_source_binding"));
        }
        let fid = entry.get("id").and_then(Value::as_str).unwrap_or("");
        let file = entry.get("file").and_then(Value::as_str).unwrap_or("");
        let ver = entry.get("verification").and_then(Value::as_object).unwrap_or(&empty);
        if let Some(before) = ver.get("before_fail") {
            let before_map = before.as_object().unwrap_or(&empty);
            let obs_before = observed.and_then(|o| o.get("before_fail")).and_then(Value::as_object);
            if let Some(r) = matches_reference(before_map, obs_before, fid, file, binding, true) {
                return ("reopened", Some(r));
            }
        }
        let after_ref = ver.get("after_pass").and_then(Value::as_object).unwrap_or(ver);
        let obs_after = observed.and_then(|o| o.get("after_pass")).and_then(Value::as_object);
        if let Some(r) = matches_reference(after_ref, obs_after, fid, file, binding, false) {
            return ("reopened", Some(r));
        }
        let reproducible = entry.get("reproducible").and_then(Value::as_bool) == Some(true);
        let severity = entry.get("severity").and_then(Value::as_str).unwrap_or("info");
        let low = matches!(severity, "low" | "info" | "nit" | "style");
        if after_ref.get("kind").and_then(Value::as_str) == Some("source_review")
            && (reproducible || (!low && !matches!(claimed, "false_positive" | "wontfix")))
        {
            return ("reopened", Some("test_verification_required"));
        }
        ("resolved", None)
    }

    pub(super) fn build_summary(payload: &Value) -> Option<Value> {
        let map = payload.as_object()?;
        if map.len() != 3 {
            return None;
        }
        let findings = map.get("findings")?.as_array()?;
        let provenance = map.get("provenance")?.as_str()?;
        let changed_set: BTreeSet<&str> = map
            .get("changed_repo_paths")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        if findings.len() > MAX_FINDINGS_LIMIT {
            return None;
        }
        let (mut open, mut reopened_n, mut stale_n, mut resolved) = (0usize, 0usize, 0usize, 0usize);
        let (mut unresolved, mut reopened, mut stale, mut paths) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        let mut seen_paths = BTreeSet::new();
        for entry in findings {
            let obj = entry.as_object()?;
            let state = obj.get("state")?.as_str()?;
            let fid = obj.get("id")?.as_str()?;
            let file = obj.get("file")?.as_str()?;
            match state {
                "open" => open += 1,
                "reopened" => reopened_n += 1,
                "stale" => stale_n += 1,
                "resolved" => resolved += 1,
                _ => return None,
            }
            if state != "resolved" {
                unresolved.push(fid);
                if state == "reopened" {
                    reopened.push(fid);
                }
                let bstatus = obj
                    .get("source_binding")
                    .and_then(Value::as_object)
                    .and_then(|b| b.get("status"))
                    .and_then(Value::as_str);
                let is_changed = matches!(bstatus, Some("changed" | "missing_source"));
                if is_changed || state == "stale" {
                    stale.push(fid);
                }
                if !file.is_empty() && (changed_set.contains(file) || is_changed) && seen_paths.insert(file) {
                    paths.push(file);
                }
            }
        }
        Some(json!({
            "provenance": provenance,
            "total": findings.len(),
            "counts": {"open": open, "reopened": reopened_n, "stale": stale_n, "resolved": resolved},
            "unresolved_ids": unresolved,
            "reopened_ids": reopened,
            "stale_ids": stale,
            "changed_paths": paths,
        }))
    }
}

fn matches_reference(
    r: &Map<String, Value>,
    fact: Option<&Map<String, Value>>,
    fid: &str,
    file: &str,
    binding: &Map<String, Value>,
    before: bool,
) -> Option<&'static str> {
    let Some(fact) = fact else {
        return Some("unobserved_verification");
    };
    if fact.get("ok").and_then(Value::as_bool) != Some(true) {
        return Some("unobserved_verification");
    }
    if r.get("execution_id").or_else(|| fact.get("id")) != fact.get("id") {
        return Some("mismatched_execution_id");
    }
    if r.get("finding_id").and_then(Value::as_str).unwrap_or(fid) != fid {
        return Some("mismatched_finding_id");
    }
    if r.get("file").and_then(Value::as_str).unwrap_or(file) != file {
        return Some("mismatched_verification_file");
    }
    let expected = binding.get(if before { "original_sha256" } else { "current_sha256" });
    if r.get("source_sha256").or(expected) != expected {
        return Some("stale_verification_source");
    }
    if before {
        if fact.get("successful").and_then(Value::as_bool) != Some(false)
            || r.get("outcome").and_then(Value::as_str) == Some("pass")
            || r.get("exit_code").and_then(Value::as_i64) == Some(0)
        {
            return Some("before_fail_did_not_fail");
        }
    } else {
        if fact.get("successful").and_then(Value::as_bool) != Some(true)
            && fact.get("kind").and_then(Value::as_str) != Some("source_review")
        {
            return Some("unobserved_verification");
        }
        if r.get("outcome").and_then(Value::as_str).unwrap_or("pass") != "pass"
            || r.get("exit_code").and_then(Value::as_i64).unwrap_or(0) != 0
        {
            return Some("verification_not_passing");
        }
        if r.get("tests_run").and_then(Value::as_i64).unwrap_or(1) <= 0
            || r.get("executed").and_then(Value::as_i64).unwrap_or(1) <= 0
        {
            return Some("skip_only_or_zero_executed");
        }
    }
    None
}
