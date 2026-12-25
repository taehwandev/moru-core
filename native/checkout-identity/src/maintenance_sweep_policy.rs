//! owner: MaintenanceSweepPolicy; allowed imports: serde_json and std::collections::HashSet;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: native/checkout-identity/src/maintenance_policy.rs, maintenance_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_os_maintenance_projects tests.test_agent_os_maintenance_policy_native.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

const PRIVACY_FOLDERS: &[&str] = &["Desktop", "Documents", "Downloads"];
const SKIPPED_SCAN_NAMES: &[&str] = &["node_modules", "build", "dist", "target"];

pub(super) struct MaintenanceSweepPolicy;

impl MaintenanceSweepPolicy {
    pub(super) fn retention_options(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let stale = obj.get("stale_after_seconds")?.as_i64()?;
        let retention = obj.get("retention_seconds")?.as_i64()?;
        let orphan = obj.get("orphan_after_seconds")?.as_i64()?;
        let max_records = obj.get("max_records")?.as_i64()?;
        let dry_run = obj.get("dry_run")?.as_bool()?;
        let all_projects = obj.get("all_projects")?.as_bool()?;
        let curate_skills = obj.get("curate_skills")?.as_bool()?;

        let mut reasons: Vec<&'static str> = Vec::new();
        if stale < 0 {
            reasons.push("negative_stale_after");
        }
        if retention < 0 {
            reasons.push("negative_retention");
        }
        if orphan < 0 {
            reasons.push("negative_orphan_after");
        }
        if max_records < 0 {
            reasons.push("negative_max_records");
        }
        let valid = reasons.is_empty();
        let skill_curation_scope = if dry_run {
            "none"
        } else if all_projects {
            "batch_once"
        } else if curate_skills {
            "per_project"
        } else {
            "disabled"
        };
        let mode_label = if dry_run {
            "dry run, nothing changed"
        } else {
            "applied"
        };
        Some(json!({
            "valid": valid,
            "reasons": reasons,
            "skill_curation_scope": skill_curation_scope,
            "evidence_orphan_within_retention": orphan <= retention,
            "mode_label": mode_label,
        }))
    }

    pub(super) fn sweep_admit(payload: &Value) -> Option<Value> {
        let entries = payload.as_object()?.get("entries")?.as_array()?;
        let mut seen: HashSet<&str> = HashSet::new();
        let mut admitted: Vec<&str> = Vec::new();
        let mut skipped: Vec<Value> = Vec::new();
        for item in entries {
            let row = item.as_object()?;
            let path = row.get("path")?.as_str()?;
            let name = row.get("name")?.as_str()?;
            let is_dir = row.get("is_dir")?.as_bool()?;
            let is_default_root = row.get("is_default_root")?.as_bool()?;
            let is_explicit = row.get("is_explicit_candidate")?.as_bool()?;
            let is_worktree = row.get("is_worktree")?.as_bool()?;
            let has_state_dir = row.get("has_state_dir")?.as_bool()?;
            let has_registry = row.get("has_run_registry")?.as_bool()?;
            let has_runs_dir = row.get("has_runs_dir")?.as_bool()?;

            let skip_reason = if path.is_empty() || path.contains('\0') {
                Some("invalid_path")
            } else if is_default_root && !is_explicit && PRIVACY_FOLDERS.contains(&name) {
                Some("privacy_protected_home_folder")
            } else if !is_explicit
                && !is_worktree
                && (name.starts_with('.') || SKIPPED_SCAN_NAMES.contains(&name))
            {
                Some("excluded_scan_name")
            } else if !is_dir || !has_state_dir {
                Some("missing_moru_state")
            } else if !is_explicit && !is_worktree && !has_registry && !has_runs_dir {
                Some("no_run_state")
            } else if !seen.insert(path) {
                Some("duplicate_checkout")
            } else {
                None
            };
            if let Some(reason) = skip_reason {
                skipped.push(json!({"path": path, "reason": reason}));
            } else {
                admitted.push(path);
            }
        }
        let admitted_count = admitted.len();
        let skipped_count = skipped.len();
        Some(json!({
            "admitted": admitted,
            "skipped": skipped,
            "admitted_count": admitted_count,
            "skipped_count": skipped_count,
        }))
    }

    pub(super) fn batch_summary(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let dry_run = obj.get("dry_run")?.as_bool()?;
        let projects = obj.get("projects")?.as_object()?;
        let removal_key = if dry_run { "removable" } else { "removed" };
        let mut failed: usize = 0;
        let (mut total_settled, mut total_pruned, mut total_evidence, mut total_bytes) =
            (0u64, 0u64, 0u64, 0u64);
        for val in projects.values() {
            let row = val.as_object()?;
            if row.contains_key("error") {
                failed += 1;
                continue;
            }
            let settled = opt_u64(row, "settled_runs")?;
            let pruned = nested_u64(row, "pruned", "runs")?;
            let evidence = nested_u64(row, "pruned_run_evidence", removal_key)?;
            let bytes = nested_u64(row, "pruned_run_evidence", "removable_bytes")?;
            total_settled = total_settled.checked_add(settled)?;
            total_pruned = total_pruned.checked_add(pruned)?;
            total_evidence = total_evidence.checked_add(evidence)?;
            total_bytes = total_bytes.checked_add(bytes)?;
        }
        let checkout_count = projects.len();
        let succeeded_count = checkout_count - failed;
        let exit_code = if failed > 0 { 1 } else { 0 };
        let status = if failed > 0 { "failed" } else { "ok" };
        Some(json!({
            "checkout_count": checkout_count,
            "succeeded_count": succeeded_count,
            "failed_count": failed,
            "total_settled_runs": total_settled,
            "total_pruned_runs": total_pruned,
            "total_evidence_count": total_evidence,
            "total_removable_bytes": total_bytes,
            "exit_code": exit_code,
            "status": status,
        }))
    }
}

fn opt_u64(obj: &Map<String, Value>, key: &str) -> Option<u64> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(0),
        Some(v) => v.as_u64(),
    }
}

fn nested_u64(row: &Map<String, Value>, outer: &str, inner: &str) -> Option<u64> {
    match row.get(outer) {
        None | Some(Value::Null) => Some(0),
        Some(Value::Object(map)) => opt_u64(map, inner),
        _ => None,
    }
}
