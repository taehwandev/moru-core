//! owner: AndroidManifestPolicy; allowed imports: serde_json, std::collections::BTreeSet;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/check_android_external_skill_manifest.py, android_manifest_policy_tests.rs, test_android_external_skill_manifest_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_android_external_skill_manifest_policy_native tests.test_path_inventory.

use serde_json::{json, Value};
use std::collections::BTreeSet;

const RELEVANT_BASENAMES: &[&str] = &[
    "SKILL.md",
    "README.md",
    "INDEX.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
    "CLAUDE.md",
    "skills.schema.json",
];

pub(super) struct AndroidManifestPolicy;

impl AndroidManifestPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "android-manifest-delegation-policy" => delegation_policy(payload),
            "android-manifest-filter-policy" => filter_policy(payload),
            "android-manifest-drift-report" => drift_report(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a serde_json::Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => Some(Some(v.as_str()?)),
    }
}

fn delegation_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "try_native" => {
            let backend = optional_str(obj, "backend")?;
            let pointer_resolved = optional_str(obj, "pointer_resolved")?;
            let script_root = obj.get("script_root")?.as_str()?;
            let native_exists = obj.get("native_exists")?.as_bool()?;
            let is_package = obj.get("is_package")?.as_bool()?;
            let delegate = !is_package
                && backend != Some("python")
                && pointer_resolved.is_some()
                && pointer_resolved == Some(script_root)
                && native_exists;
            Some(json!({"delegate": delegate}))
        }
        "child_status" => {
            let returncode = obj.get("returncode")?.as_i64()?;
            let accepted = matches!(returncode, 0 | 1);
            Some(json!({
                "accepted": accepted,
                "exit_code": if accepted { Some(returncode) } else { None },
            }))
        }
        "entry_guard" => {
            let native_attempt = optional_str(obj, "native_attempt")?;
            let manifest_exists = obj.get("manifest_exists")?.as_bool()?;
            let manifest_path = obj.get("manifest_path")?.as_str()?;
            if native_attempt == Some("1") {
                return Some(json!({
                    "action": "defer_fallback",
                    "exit_code": 125,
                    "stderr": Value::Null,
                }));
            }
            if !manifest_exists {
                return Some(json!({
                    "action": "missing_manifest",
                    "exit_code": 1,
                    "stderr": format!("missing manifest: {manifest_path}\n"),
                }));
            }
            Some(json!({
                "action": "run",
                "exit_code": 0,
                "stderr": Value::Null,
            }))
        }
        _ => None,
    }
}

fn is_relevant_relative(relative: &str) -> bool {
    let basename = relative.rsplit('/').next().unwrap_or("");
    RELEVANT_BASENAMES.contains(&basename)
        || relative.contains("/references/")
        || relative.starts_with("docs/")
}

fn filter_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "filter_relevant" => {
            let items = obj.get("paths")?.as_array()?;
            let mut relevant = BTreeSet::new();
            let mut excluded_count: u64 = 0;
            for item in items {
                let rel = item.as_str()?;
                if is_relevant_relative(rel) {
                    relevant.insert(rel);
                } else {
                    excluded_count += 1;
                }
            }
            let ordered: Vec<&str> = relevant.into_iter().collect();
            Some(json!({
                "relevant": ordered,
                "excluded_count": excluded_count,
            }))
        }
        "extract_doc_candidates" => {
            let text = obj.get("text")?.as_str()?;
            let mut candidates = BTreeSet::new();
            let mut tail = text;
            while let Some((_, after_open)) = tail.split_once('`') {
                let Some((candidate, after_close)) = after_open.split_once('`') else {
                    break;
                };
                tail = if candidate.is_empty() {
                    after_open
                } else {
                    after_close
                };
                if !candidate.is_empty()
                    && !candidate.starts_with('/')
                    && !candidate.contains('\0')
                    && (candidate.ends_with(".md") || candidate.ends_with(".json"))
                {
                    candidates.insert(candidate);
                }
            }
            let ordered: Vec<&str> = candidates.into_iter().collect();
            Some(json!({"candidates": ordered}))
        }
        _ => None,
    }
}

fn drift_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let entries = obj.get("sources")?.as_array()?;
    let mut failed = false;
    let mut stdout_lines: Vec<String> = Vec::new();
    let mut stderr_lines: Vec<String> = Vec::new();
    let mut source_reports: Vec<Value> = Vec::with_capacity(entries.len());

    for entry in entries {
        let src = entry.as_object()?;
        let name = src.get("name")?.as_str()?;
        let source_root = src.get("source_root")?.as_str()?;
        let exists = src.get("exists")?.as_bool()?;
        if !exists {
            failed = true;
            stderr_lines.push(format!("[{name}] missing source snapshot: {source_root}"));
            source_reports.push(json!({
                "name": name,
                "status": "missing_snapshot",
                "commit": Value::Null,
                "actual_count": 0,
                "listed_count": 0,
                "missing": [],
                "stale": [],
            }));
            continue;
        }
        let commit = src.get("commit")?.as_str()?;
        let actual_raw = src.get("actual")?.as_array()?;
        let listed_raw = src.get("listed")?.as_array()?;
        let mut actual = BTreeSet::new();
        for item in actual_raw {
            actual.insert(item.as_str()?);
        }
        let mut listed = BTreeSet::new();
        for item in listed_raw {
            listed.insert(item.as_str()?);
        }
        let missing: Vec<&str> = actual.difference(&listed).copied().collect();
        let stale: Vec<&str> = listed.difference(&actual).copied().collect();
        stdout_lines.push(format!(
            "[{name}] commit={commit} actual={} listed={} missing={} stale={}",
            actual.len(),
            listed.len(),
            missing.len(),
            stale.len()
        ));
        if !missing.is_empty() {
            failed = true;
            stdout_lines.push("missing:".into());
            for item in &missing {
                stdout_lines.push(format!("- {item}"));
            }
        }
        if !stale.is_empty() {
            failed = true;
            stdout_lines.push("stale:".into());
            for item in &stale {
                stdout_lines.push(format!("- {item}"));
            }
        }
        let status = if missing.is_empty() && stale.is_empty() {
            "ok"
        } else {
            "drift"
        };
        source_reports.push(json!({
            "name": name,
            "status": status,
            "commit": commit,
            "actual_count": actual.len(),
            "listed_count": listed.len(),
            "missing": missing,
            "stale": stale,
        }));
    }

    Some(json!({
        "failed": failed,
        "exit_code": if failed { 1 } else { 0 },
        "stdout_lines": stdout_lines,
        "stderr_lines": stderr_lines,
        "sources": source_reports,
    }))
}

#[cfg(test)]
#[path = "android_manifest_policy_tests.rs"]
mod tests;
