//! owner: auxiliary worktree owner/provenance settlement, porcelain/removal-guard classification, lsof cwd matching, and CLI validation policy.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_aux_worktrees, aux_worktrees_policy_tests, and test_agent_aux_worktrees_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};

pub(super) struct AuxWorktreesPolicy;

impl AuxWorktreesPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "aux-worktree-owner-policy" => Self::owner_policy(payload),
            "aux-worktree-guard-policy" => Self::guard_policy(payload),
            "aux-worktree-cwd-policy" => Self::cwd_policy(payload),
            "aux-worktree-cli-policy" => Self::cli_policy(payload),
            _ => None,
        }
    }

    fn owner_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "marker" if obj.len() == 6 => {
                let project = opt_str(obj.get("project")?)?;
                let run_id = opt_str(obj.get("run_id")?)?;
                let is_absolute = obj.get("is_absolute")?.as_bool()?;
                let canonical_str_match = obj.get("canonical_str_match")?.as_bool()?;
                let is_resolved_same = obj.get("is_resolved_same")?.as_bool()?;
                let valid = project.is_some()
                    && run_id.is_some_and(|s| !s.trim_matches(PythonText::whitespace).is_empty())
                    && is_absolute
                    && canonical_str_match
                    && is_resolved_same;
                Some(json!({"valid": valid}))
            }
            "provenance" if obj.len() == 5 => {
                let sibling_ok = obj.get("sibling_ok")?.as_bool()?;
                let owner_name = obj.get("owner_name")?.as_str()?;
                let source = opt_str(obj.get("source")?)?;
                let tip = opt_str(obj.get("tip")?)?;
                if !sibling_ok || owner_name.is_empty() || matches!(owner_name, "." | "..") {
                    return Some(json!({
                        "valid": false,
                        "matched": false,
                        "error": "owner is not a direct sibling",
                    }));
                }
                if source != Some(owner_name) {
                    return Some(json!({"valid": true, "matched": false, "error": null}));
                }
                if !tip.is_some_and(valid_sha) {
                    return Some(json!({
                        "valid": false,
                        "matched": false,
                        "error": "invalid archive provenance",
                    }));
                }
                Some(json!({"valid": true, "matched": true, "error": null}))
            }
            "registry" if obj.len() == 4 => {
                let mode = obj.get("mode")?.as_str()?;
                let run_id = obj.get("run_id")?.as_str()?;
                let entries = obj.get("entries")?.as_array()?;
                let mut pairs = Vec::with_capacity(entries.len());
                for item in entries {
                    let pair = item.as_array().filter(|a| a.len() == 2)?;
                    pairs.push((opt_str(&pair[0])?, opt_str(&pair[1])?));
                }
                let matched = match mode {
                    "settled" => {
                        let states: Vec<Option<&str>> = pairs
                            .into_iter()
                            .filter_map(|(id, state)| (id == Some(run_id)).then_some(state))
                            .collect();
                        states.len() == 1 && matches!(states[0], Some("completed" | "cancelled"))
                    }
                    "running" => pairs
                        .into_iter()
                        .any(|(id, state)| id == Some(run_id) && state == Some("running")),
                    _ => return None,
                };
                Some(json!({"matched": matched}))
            }
            _ => None,
        }
    }

    fn guard_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "porcelain_block" if obj.len() == 6 => {
                let fields = obj
                    .get("fields")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let work_parent_matches = obj.get("work_parent_matches")?.as_bool()?;
                let only_matches = obj.get("only_matches")?.as_bool()?;
                let work_is_dir = obj.get("work_is_dir")?.as_bool()?;
                let work_resolved_same = obj.get("work_resolved_same")?.as_bool()?;
                if fields.is_empty()
                    || !fields[0].starts_with("worktree ")
                    || !work_parent_matches
                    || !fields.iter().any(|f| *f == "detached")
                    || !only_matches
                {
                    return Some(json!({"candidate": false, "reason": "", "tip": null}));
                }
                if !work_resolved_same
                    || !work_is_dir
                    || fields
                        .iter()
                        .any(|f| f.starts_with("locked") || f.starts_with("prunable"))
                {
                    return Some(json!({
                        "candidate": true,
                        "reason": "locked, missing or unsafe path",
                        "tip": null,
                    }));
                }
                let tip = (fields.len() == 3 && fields[2] == "detached")
                    .then(|| fields[1].strip_prefix("HEAD "))
                    .flatten()
                    .filter(|sha| valid_sha(sha));
                match tip {
                    Some(sha) => Some(json!({"candidate": true, "reason": "", "tip": sha})),
                    None => Some(json!({
                        "candidate": true,
                        "reason": "unverified detached registration",
                        "tip": null,
                    })),
                }
            }
            "removal_guard" if obj.len() == 7 => {
                let current_listing = obj.get("current_listing")?.as_str()?;
                let work_path = obj.get("work_path")?.as_str()?;
                let expected_block = obj.get("expected_block")?.as_str()?;
                let identity_matches = obj.get("identity_matches")?.as_bool()?;
                let owner_matches = obj.get("owner_matches")?.as_bool()?;
                let status_dirty = obj.get("status_dirty")?.as_bool()?;
                let prefix = format!("worktree {work_path}\0");
                let entries: Vec<&str> = current_listing
                    .split("\0\0")
                    .filter(|entry| entry.starts_with(&prefix))
                    .collect();
                let reason = if entries.as_slice() != [expected_block] || !identity_matches {
                    "checkout changed during inspection"
                } else if !owner_matches {
                    "owning run changed during inspection"
                } else if status_dirty {
                    "dirty or ignored files"
                } else {
                    ""
                };
                Some(json!({"reason": reason}))
            }
            _ => None,
        }
    }

    fn cwd_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "parse_lsof" if obj.len() == 4 => {
                let returncode = obj.get("returncode")?.as_i64()?;
                let stdout = obj.get("stdout")?.as_str()?;
                let stderr = obj.get("stderr")?.as_str()?;
                if returncode != 0 || !stderr.trim_matches(PythonText::whitespace).is_empty() {
                    return Some(json!({
                        "ok": false,
                        "error": "process cwd inspection unavailable",
                        "paths": [],
                    }));
                }
                let paths: Vec<&str> = PythonText::splitlines(stdout)
                    .into_iter()
                    .filter_map(|line| line.starts_with("n/").then(|| &line[1..]))
                    .collect();
                Some(json!({"ok": true, "error": null, "paths": paths}))
            }
            "in_use" if obj.len() == 3 => {
                let work_parts = obj
                    .get("work_parts")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let cwd_paths = obj.get("cwd_paths_parts")?.as_array()?;
                let mut in_use = false;
                for entry in cwd_paths {
                    let parts = entry
                        .as_array()?
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()?;
                    if parts.len() >= work_parts.len()
                        && parts[..work_parts.len()] == work_parts[..]
                    {
                        in_use = true;
                        break;
                    }
                }
                Some(json!({"in_use": in_use}))
            }
            _ => None,
        }
    }

    fn cli_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_cli" if obj.len() == 9 => {
                let minimum_age = obj.get("minimum_age")?.as_i64()?;
                let create = opt_str(obj.get("create")?)?;
                let dry_run = obj.get("dry_run")?.as_bool()?;
                let has_owner_project = obj.get("has_owner_project")?.as_bool()?;
                let has_run_id = obj.get("has_run_id")?.as_bool()?;
                let owner_running = opt_bool(obj.get("owner_running")?)?;
                let work_parent_matches = opt_bool(obj.get("work_parent_matches")?)?;
                let work_resolved_same = opt_bool(obj.get("work_resolved_same")?)?;
                let error = if minimum_age < 0 {
                    Some("minimum age must be nonnegative")
                } else if create.is_some_and(|s| !s.is_empty())
                    && (!has_owner_project || !has_run_id || dry_run)
                {
                    Some("creation requires owner project and run id")
                } else if create.is_some_and(|s| !s.is_empty()) && owner_running == Some(false) {
                    Some("owner must be a running Moru run")
                } else if create.is_some_and(|s| !s.is_empty())
                    && (work_parent_matches == Some(false) || work_resolved_same == Some(false))
                {
                    Some("creation requires a direct, canonical worktree name")
                } else {
                    None
                };
                Some(json!({"valid": error.is_none(), "error": error}))
            }
            "reclaim_row" if obj.len() == 4 => {
                let path = obj.get("path")?.as_str()?;
                let reason = obj.get("reason")?.as_str()?;
                let dry_run = obj.get("dry_run")?.as_bool()?;
                let removed = reason.is_empty() && !dry_run;
                let kept = if !reason.is_empty() {
                    reason
                } else if dry_run {
                    "eligible"
                } else {
                    ""
                };
                Some(json!({"path": path, "removed": removed, "kept": kept}))
            }
            _ => None,
        }
    }
}

fn valid_sha(value: &str) -> bool {
    matches!(value.len(), 40 | 64)
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn opt_bool(value: &Value) -> Option<Option<bool>> {
    match value {
        Value::Null => Some(None),
        Value::Bool(flag) => Some(Some(*flag)),
        _ => None,
    }
}

#[cfg(test)]
#[path = "aux_worktrees_policy_tests.rs"]
mod tests;
