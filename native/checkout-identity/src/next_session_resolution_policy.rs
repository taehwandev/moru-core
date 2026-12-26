//! owner: NextSessionResolutionPolicy; allowed imports: serde_json, std::collections::HashSet, crate::overhead_stamp::OverheadStamp;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_runtime_session.py, next_session_resolution_policy_tests.rs, test_agent_next_action_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_next_action_phase2_native tests.test_agent_runtime_session tests.test_agent_runtime_session_lookup.

use crate::overhead_stamp::OverheadStamp;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const ACTIVE_STATES: &[&str] = &["running", "resuming"];
const RUN_ID_LENGTH: usize = 32;

pub(super) struct NextSessionResolutionPolicy;

impl NextSessionResolutionPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "cli_scope_admit" => cli_scope_admit(obj),
            "select_followup" => select_followup(obj),
            "select_superseded_paused" => select_superseded_paused(obj),
            "continuation_path_and_marker" => continuation_path_and_marker(obj),
            _ => None,
        }
    }
}

fn normalize_runtime(raw: &str) -> String {
    let cleaned = raw.trim().to_ascii_lowercase();
    if cleaned == "agy" {
        "antigravity".to_owned()
    } else {
        cleaned
    }
}

fn cli_scope_admit(obj: &Map<String, Value>) -> Option<Value> {
    let session_id = obj.get("session_id")?.as_str()?.trim();
    let requested = normalize_runtime(obj.get("requested_runtime")?.as_str()?);
    let detected = obj.get("detected_runtime")?.as_str()?;
    let native_id = obj.get("native_session_id")?.as_str()?;

    if session_id.is_empty()
        || (!native_id.is_empty()
            && (matches!(detected, "codex" | "claude")
                || (!requested.is_empty() && requested != detected)))
    {
        return Some(json!({"apply": false, "runtime": "", "session_id": ""}));
    }
    let cleaned_runtime = if !requested.is_empty() {
        requested
    } else if !detected.is_empty() {
        detected.to_owned()
    } else {
        "cli".to_owned()
    };
    Some(json!({
        "apply": true,
        "runtime": cleaned_runtime,
        "session_id": session_id,
    }))
}

fn select_followup(obj: &Map<String, Value>) -> Option<Value> {
    let paused_set: HashSet<&str> = obj
        .get("paused_states")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    let matches = obj.get("matches")?.as_array()?;
    let mut active_count = 0usize;
    let mut owned_active_count = 0usize;
    let mut paused_count = 0usize;
    let mut best_completed: Option<(usize, f64)> = None;

    for (idx, item) in matches.iter().enumerate() {
        let row = item.as_object()?;
        let state = row.get("state")?.as_str()?;
        let owner_matches = row.get("owner_matches")?.as_bool()?;
        if ACTIVE_STATES.contains(&state) {
            active_count += 1;
            if owner_matches {
                owned_active_count += 1;
            }
        } else if paused_set.contains(state) {
            paused_count += 1;
        } else if state == "completed" {
            let mtime = match row.get("mtime") {
                Some(Value::Null) | None => f64::NEG_INFINITY,
                Some(v) => v.as_f64()?,
            };
            let better = best_completed.map_or(true, |(_, bm)| mtime > bm);
            if better {
                best_completed = Some((idx, mtime));
            }
        }
    }

    if active_count == 1 || (active_count > 1 && owned_active_count == 1) || paused_count > 0 {
        return Some(json!({"status": "blocked", "selected_index": Value::Null}));
    }
    if let Some((idx, _)) = best_completed {
        return Some(json!({"status": "completed", "selected_index": idx}));
    }
    Some(json!({"status": "none", "selected_index": Value::Null}))
}

fn parse_utc_ticks(value: Option<&Value>) -> Option<Option<i64>> {
    match value {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => match OverheadStamp::parse(s)? {
            Some(stamp) => Some(Some(stamp.ticks())),
            None => Some(None),
        },
        _ => None,
    }
}

fn select_superseded_paused(obj: &Map<String, Value>) -> Option<Value> {
    let finished = obj.get("finished")?.as_array()?;
    let paused = obj.get("paused")?.as_array()?;
    let mut latest: Option<(&str, i64)> = None;

    for item in finished {
        let row = item.as_object()?;
        let run_id = match row.get("run_id") {
            Some(Value::String(s)) if !s.is_empty() => s.as_str(),
            _ => continue,
        };
        let Some(ticks) = parse_utc_ticks(row.get("started_at"))? else {
            continue;
        };
        if latest.map_or(true, |(_, best)| ticks > best) {
            latest = Some((run_id, ticks));
        }
    }

    let Some((superseded_by, latest_ticks)) = latest else {
        return Some(json!({"superseded_by": "", "paused_indexes": []}));
    };

    let mut paused_indexes: Vec<usize> = Vec::new();
    for (idx, item) in paused.iter().enumerate() {
        let row = item.as_object()?;
        let run_id = match row.get("run_id") {
            Some(Value::String(s)) if !s.is_empty() => s.as_str(),
            _ => continue,
        };
        let _ = run_id;
        let Some(moved_ticks) = parse_utc_ticks(row.get("updated_at"))? else {
            continue;
        };
        if latest_ticks > moved_ticks {
            paused_indexes.push(idx);
        }
    }
    Some(json!({
        "superseded_by": superseded_by,
        "paused_indexes": paused_indexes,
    }))
}

fn continuation_path_and_marker(obj: &Map<String, Value>) -> Option<Value> {
    let subkind = obj.get("subkind")?.as_str()?;
    match subkind {
        "continuation_rel_parts" => {
            let parts: Vec<&str> = obj
                .get("parts")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<_>>()?;
            let eligible = parts.len() == 2
                && parts[0].len() == RUN_ID_LENGTH
                && parts[0]
                    .bytes()
                    .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                && !parts[1].is_empty();
            Some(json!({"eligible": eligible}))
        }
        "close_marker_name" => {
            let sid = obj.get("session_id")?.as_str()?;
            let suffix = obj.get("suffix")?.as_str()?;
            let safe: String = sid
                .chars()
                .filter(|ch| ch.is_alphanumeric() || matches!(ch, '-' | '_'))
                .collect();
            let marker = if safe.is_empty() {
                String::new()
            } else {
                format!("{safe}{suffix}")
            };
            Some(json!({"marker_name": marker}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "next_session_resolution_policy_tests.rs"]
mod tests;
