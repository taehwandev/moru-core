//! owner: RunsPruneRetentionPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, locks or deletion writers;
//! callers/tests: runs_prune_policy.rs, scripts/runs-prune.py, runs_prune_policy_tests.rs, test_runs_prune_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_runs_prune tests.test_runs_prune_policy_native.

use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) struct RunsPruneRetentionPolicy;

impl RunsPruneRetentionPolicy {
    pub(super) fn classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let entries = obj.get("entries")?.as_array()?;
        let registry_states = match obj.get("registry_states")? {
            Value::Null => None,
            Value::Object(map) => Some(map),
            _ => return None,
        };
        let registry_uncertain = obj.get("registry_uncertain")?.as_bool()?;
        let protected = str_set(obj.get("protected")?)?;
        let holding_states = str_set(obj.get("holding_states")?)?;
        let settled_states = str_set(obj.get("settled_states")?)?;
        let finished_phases = str_set(obj.get("finished_phases")?)?;
        let keep = obj.get("keep")?.as_i64()?;
        let cutoff = obj.get("cutoff")?.as_f64().filter(|v| v.is_finite())?;
        let orphan_cutoff = obj
            .get("orphan_cutoff")?
            .as_f64()
            .filter(|v| v.is_finite())?;
        let run_id_len = usize::try_from(obj.get("run_id_length")?.as_u64()?).ok()?;

        let mut finished: Vec<(usize, f64)> = Vec::new();
        let mut unfinished: Vec<usize> = Vec::new();
        let mut abandoned: Vec<usize> = Vec::new();
        let mut orphaned: Vec<usize> = Vec::new();
        let mut removable_orphans: Vec<usize> = Vec::new();
        let mut unclassified: Vec<usize> = Vec::new();

        for (idx, item) in entries.iter().enumerate() {
            let entry = item.as_object()?;
            let name = entry.get("name")?.as_str()?;
            let is_dir = entry.get("is_dir")?.as_bool()?;
            let is_symlink = entry.get("is_symlink")?.as_bool()?;
            if !is_run_dir_name(name, is_dir, is_symlink, run_id_len) {
                unclassified.push(idx);
                continue;
            }
            let mtime = entry.get("mtime")?.as_f64().filter(|v| v.is_finite())?;
            let phase = entry.get("phase")?.as_str()?;
            let state = match registry_states {
                None => None,
                Some(map) => match map.get(name) {
                    None => None,
                    Some(Value::String(s)) => Some(s.as_str()),
                    _ => return None,
                },
            };
            if registry_uncertain
                || protected.contains(name)
                || state.is_some_and(|s| holding_states.contains(s))
            {
                unfinished.push(idx);
            } else if registry_states.is_some() && state.is_none() {
                orphaned.push(idx);
                if mtime < orphan_cutoff {
                    removable_orphans.push(idx);
                }
            } else if finished_phases.contains(phase)
                || state.is_some_and(|s| settled_states.contains(s))
            {
                finished.push((idx, mtime));
            } else if !phase.is_empty() && mtime < cutoff {
                abandoned.push(idx);
            } else {
                unfinished.push(idx);
            }
        }

        finished.sort_by(|a, b| b.1.total_cmp(&a.1));
        let finished_indices: Vec<usize> = finished.into_iter().map(|(idx, _)| idx).collect();
        let keep_count = usize::try_from(keep.max(0))
            .unwrap_or(0)
            .min(finished_indices.len());
        let kept = finished_indices[..keep_count].to_vec();
        let mut removable = finished_indices[keep_count..].to_vec();
        removable.extend(&abandoned);
        removable.extend(&removable_orphans);

        Some(json!({
            "finished": finished_indices,
            "unfinished": unfinished,
            "abandoned": abandoned,
            "orphaned": orphaned,
            "unclassified": unclassified,
            "kept": kept,
            "removable": removable,
        }))
    }

    pub(super) fn apply_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let is_removal_candidates = obj.get("is_removal_candidates")?.as_bool()?;
        let run_id_len = usize::try_from(obj.get("run_id_length")?.as_u64()?).ok()?;
        let candidates = obj.get("candidates")?.as_array()?;

        let mut approved = Vec::new();
        let mut skipped = Vec::new();
        let mut expected_freed_bytes: u64 = 0;

        for (idx, item) in candidates.iter().enumerate() {
            let row = item.as_object()?;
            let name = row.get("name")?.as_str()?;
            let is_dir = row.get("is_dir")?.as_bool()?;
            let is_symlink = row.get("is_symlink")?.as_bool()?;
            let in_live = row.get("in_live_removable")?.as_bool()?;
            let has_identity = row.get("has_observed_identity")?.as_bool()?;
            let identity_matches = row.get("identity_matches")?.as_bool()?;
            let bytes = row.get("observed_regular_bytes")?.as_u64()?;

            if !is_removal_candidates {
                skipped.push(json!({"index": idx, "reason": "unplanned_path_list"}));
            } else if !in_live {
                skipped.push(json!({"index": idx, "reason": "not_in_live_removable"}));
            } else if !is_run_dir_name(name, is_dir, is_symlink, run_id_len) {
                skipped.push(json!({"index": idx, "reason": "not_run_directory"}));
            } else if !has_identity {
                skipped.push(json!({"index": idx, "reason": "missing_identity"}));
            } else if !identity_matches {
                skipped.push(json!({"index": idx, "reason": "identity_changed"}));
            } else {
                approved.push(idx);
                expected_freed_bytes = expected_freed_bytes.checked_add(bytes)?;
            }
        }

        let all_approved = skipped.is_empty();
        Some(json!({
            "approved_indices": approved,
            "skipped": skipped,
            "expected_freed_bytes": expected_freed_bytes,
            "all_approved": all_approved,
        }))
    }
}

fn str_set(value: &Value) -> Option<HashSet<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn is_run_dir_name(name: &str, is_dir: bool, is_symlink: bool, run_id_len: usize) -> bool {
    is_dir
        && !is_symlink
        && name.len() == run_id_len
        && name.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}
