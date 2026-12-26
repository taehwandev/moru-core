//! owner: MaintenanceSkillRetentionPolicy; allowed imports: serde_json and std::collections::{HashMap, HashSet};
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_skill_retention.py, maintenance_skill_retention_policy_tests.rs, test_agent_os_maintenance_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_maintenance_phase2_native tests.test_agent_skill_retention tests.test_agent_skill_history.

use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

pub(super) struct MaintenanceSkillRetentionPolicy;

impl MaintenanceSkillRetentionPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "prune_plan" => prune_plan(obj),
            "spent_drafts" => spent_drafts(obj),
            "unreviewable_queue" => unreviewable_queue(obj),
            _ => None,
        }
    }
}

fn str_vec<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Vec<&'a str>> {
    obj.get(key)?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()
}

fn prune_plan(obj: &Map<String, Value>) -> Option<Value> {
    let max_observations = obj.get("max_observations")?.as_i64()?;
    let max_completed = obj.get("max_completed")?.as_i64()?;
    let default_threshold = obj.get("default_review_threshold")?.as_i64()?;
    if default_threshold < 1 {
        return None;
    }
    let completed_ids = str_vec(obj, "completed_ids")?;
    let observation_ids = str_vec(obj, "observation_ids")?;
    let expired_obs_list = str_vec(obj, "expired_observation_ids")?;

    let observation_limit = usize::try_from(max_observations.max(default_threshold)).ok()?;
    let completed_limit = usize::try_from(max_completed.max(1)).ok()?;

    let split_at = completed_ids.len().min(completed_limit);
    let expired_completed_ids: Vec<&str> = completed_ids[split_at..].to_vec();
    let kept_completed_count = split_at;

    let expired_set: HashSet<&str> = expired_obs_list.into_iter().collect();
    let available: Vec<&str> = observation_ids
        .iter()
        .copied()
        .filter(|id| !expired_set.contains(id))
        .collect();
    let keep_count = available.len().min(observation_limit);
    let keep_observation_ids: Vec<&str> = available[..keep_count].to_vec();
    let keep_set: HashSet<&str> = keep_observation_ids.iter().copied().collect();
    let remove_observation_ids: Vec<&str> = observation_ids
        .into_iter()
        .filter(|id| !keep_set.contains(id))
        .collect();

    Some(json!({
        "observation_limit": observation_limit,
        "completed_limit": completed_limit,
        "expired_completed_ids": expired_completed_ids,
        "keep_observation_ids": keep_observation_ids,
        "remove_observation_ids": remove_observation_ids,
        "kept_completed_count": kept_completed_count,
    }))
}

fn file_stem(name: &str) -> &str {
    match name.rsplit_once('.') {
        Some((stem, _)) if !stem.is_empty() => stem,
        _ => name,
    }
}

fn spent_drafts(obj: &Map<String, Value>) -> Option<Value> {
    let draft_names = str_vec(obj, "draft_names")?;
    let completed: HashSet<&str> = str_vec(obj, "completed_names")?.into_iter().collect();
    let staged: HashSet<&str> = str_vec(obj, "staged_names")?.into_iter().collect();
    let live: HashSet<&str> = str_vec(obj, "live_candidates")?.into_iter().collect();

    let mut spent_names: Vec<&str> = Vec::new();
    let mut kept_names: Vec<&str> = Vec::new();
    for name in draft_names {
        let stem = file_stem(name);
        let is_spent = completed.contains(name) || (!live.contains(stem) && !staged.contains(name));
        if is_spent {
            spent_names.push(name);
        } else {
            kept_names.push(name);
        }
    }
    Some(json!({"spent_names": spent_names, "kept_names": kept_names}))
}

fn unreviewable_queue(obj: &Map<String, Value>) -> Option<Value> {
    let default_threshold = obj.get("default_threshold")?.as_i64()?;
    if default_threshold < 1 {
        return None;
    }
    let counts_map = obj.get("counts")?.as_object()?;
    let mut counts: HashMap<&str, i64> = HashMap::with_capacity(counts_map.len());
    for (k, v) in counts_map {
        counts.insert(k.as_str(), v.as_i64()?);
    }
    let entries = obj.get("entries")?.as_array()?;
    let mut drop_stems: Vec<&str> = Vec::new();
    let mut keep_stems: Vec<&str> = Vec::new();
    for item in entries {
        let row = item.as_object()?;
        let stem = row.get("stem")?.as_str()?;
        let threshold = match row.get("threshold") {
            Some(Value::Number(num)) => match num.as_i64() {
                Some(v) if v >= 1 => v,
                _ => default_threshold,
            },
            _ => default_threshold,
        };
        let count = counts.get(stem).copied().unwrap_or(0);
        if count < threshold {
            drop_stems.push(stem);
        } else {
            keep_stems.push(stem);
        }
    }
    Some(json!({"drop_stems": drop_stems, "keep_stems": keep_stems}))
}

#[cfg(test)]
#[path = "maintenance_skill_retention_policy_tests.rs"]
mod tests;
