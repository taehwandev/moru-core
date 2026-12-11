//! owner: read-only registry snapshots, grouped lesson summaries and latest bindings;
//! allowed imports: existing source/lock guards, std and JSON;
//! forbidden imports: writes, claims, authority policy or blocking locks;
//! callers/tests: registry adapter, global lessons, native registry and runtime sessions;
//! verification: lesson recurrence and registry read fixtures.
use crate::{callback_state::LocalState, pretool_guard::CallbackGuard};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    ffi::OsString,
    io::{Read, Write},
    path::Path,
};

pub(crate) struct RegistryRead;

#[path = "registry_evidence_candidates.rs"]
mod evidence_candidates;
#[path = "registry_evidence_session.rs"]
mod evidence_session;
#[path = "retention/registry_identity.rs"]
mod identity;
#[path = "lesson_candidate_snapshot.rs"]
mod lesson_candidate_snapshot;
#[path = "lesson_recent_ranking.rs"]
mod lesson_recent_ranking;
#[path = "lesson_summary_records.rs"]
mod lesson_summary_records;
#[path = "retention/registry_retention.rs"]
mod retention;
#[path = "retention/registry_retention_args.rs"]
mod retention_args;
#[path = "retention/registry_retention_plan.rs"]
mod retention_plan;
#[path = "retention/registry_retention_report.rs"]
mod retention_report;
#[path = "retention/skill_summary.rs"]
mod skill_summary;

impl RegistryRead {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 2 || CallbackGuard::root(launcher, "registry-read").is_none() {
            return 125;
        }
        let mut bytes = Vec::new();
        if std::io::stdin()
            .take(1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .is_err()
            || bytes.len() > 1024 * 1024
        {
            return 125;
        }
        let Some(result) = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|payload| Self::inspect(args[1].to_str()?, &payload))
        else {
            return 125;
        };
        let Ok(mut output) =
            serde_json::to_vec(&json!({"schema_version":1,"result":{"value":result}}))
        else {
            return 125;
        };
        output.push(b'\n');
        if output.len() > 1024 * 1024 {
            return 125;
        }
        if std::io::stdout().write_all(&output).is_ok() {
            0
        } else {
            1
        }
    }

    pub(super) fn inspect(operation: &str, payload: &Value) -> Option<Value> {
        if operation == "lesson-candidate-snapshot" {
            return lesson_candidate_snapshot::read(payload);
        }
        if operation == "lesson-inbox-summary" {
            return lesson_inbox_summary(payload);
        }
        if operation == "lesson-summary-group" {
            if payload.as_object()?.len() != 2 {
                return None;
            }
            let inbox = lesson_inbox_summary(payload.get("inbox")?)?;
            let records = lesson_summary_records::snapshot(payload.get("records")?)?;
            return Some(json!({"inbox": inbox, "records": records}));
        }
        if operation == "lesson-summary-records" {
            return lesson_summary_records::snapshot(payload);
        }
        if operation == "skill-retention-summary" {
            return skill_summary::read(payload);
        }
        if operation == "evidence-candidates" {
            return Self::evidence_candidates(payload);
        }
        if operation == "evidence-session-matches" {
            return Self::evidence_session_matches(payload);
        }
        if operation == "completed-session-evidence" {
            return Self::completed_session_evidence(payload);
        }
        if operation == "retention-plan" {
            return Self::retention_plan(payload);
        }
        if operation == "retention-bytes" {
            return Self::retention_bytes(payload);
        }
        if operation == "retention-identities" {
            return Self::retention_identities(payload);
        }
        if operation == "retention-states" {
            return Self::retention_states(payload);
        }
        if !["active", "bindings", "latest", "completed-binding"].contains(&operation) {
            return None;
        }
        let dir = Path::new(payload.get("state_dir")?.as_str()?);
        if !dir.is_absolute() || dir.canonicalize().ok()?.as_path() != dir {
            return None;
        }
        LocalState::safe_path(Path::new("/"), dir)?;
        let _project = LocalState::lock(&dir.join(".state.lock.lock"))?;
        let _registry = LocalState::lock(&dir.join(".run-registry.json.lock"))?;
        let raw = LocalState::read(&dir.join("run-registry.json"), 1024 * 1024)?;
        let data: Value = serde_json::from_str(&raw).ok()?;
        if data.get("schema_version")?.as_u64()? != 1 || !lossless(&data) {
            return None;
        }
        let mut runs = data.get("runs")?.as_array()?.clone();
        for run in &mut runs {
            let row = run.as_object_mut()?;
            row.entry("resume_generation").or_insert(json!(0));
            for name in ["evidence_key", "evidence_name", "run_id", "state"] {
                if row
                    .get(name)
                    .is_some_and(|v| !v.is_null() && !v.is_string())
                {
                    return None;
                }
            }
        }
        if operation == "latest" {
            let key = payload.get("evidence_key")?.as_str()?;
            let legacy = payload.get("legacy_default")?.as_bool()?;
            let name = payload.get("evidence_name")?.as_str()?;
            let found = runs.iter().rev().find(|run| {
                let own = run
                    .get("evidence_key")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                if !own.is_empty() {
                    own == key
                } else {
                    legacy && run.get("evidence_name").and_then(Value::as_str) == Some(name)
                }
            });
            return Some(
                found
                    .and_then(|run| run.get("run_id"))
                    .and_then(Value::as_str)
                    .filter(|id| !id.is_empty())
                    .map_or(Value::Null, |id| json!(id)),
            );
        }
        if operation == "completed-binding" {
            let key = payload.get("evidence_key")?.as_str()?;
            let legacy = payload.get("legacy_key")?.as_str()?;
            let latest = runs
                .iter()
                .rev()
                .find(|run| binding_key(run, legacy) == Some(key));
            return Some(json!(
                latest
                    .and_then(|run| run.get("state"))
                    .and_then(Value::as_str)
                    == Some("completed")
            ));
        }
        let states = payload
            .get("states")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let selected = |run: &Value| {
            run.get("state")
                .and_then(Value::as_str)
                .is_some_and(|state| states.contains(&state))
        };
        if operation == "active" {
            return Some(Value::Array(runs.into_iter().filter(selected).collect()));
        }
        let legacy = payload.get("legacy_key")?.as_str()?;
        let mut indexes = HashMap::new();
        let mut latest: Vec<(String, Value)> = Vec::new();
        for run in runs {
            let Some(key) = binding_key(&run, legacy) else {
                continue;
            };
            if let Some(index) = indexes.get(key).copied() {
                latest[index] = (key.to_owned(), run);
            } else {
                indexes.insert(key.to_owned(), latest.len());
                latest.push((key.to_owned(), run));
            }
        }
        Some(Value::Array(
            latest
                .into_iter()
                .filter(|(_, run)| selected(run))
                .map(|(key, run)| json!([key, run]))
                .collect(),
        ))
    }
}

fn binding_key<'a>(run: &'a Value, legacy: &'a str) -> Option<&'a str> {
    match run.get("evidence_key").and_then(Value::as_str) {
        Some(key) if !key.is_empty() => Some(key),
        _ if !legacy.is_empty()
            && run.get("evidence_name").and_then(Value::as_str) == Some("preflight.json") =>
        {
            Some(legacy)
        }
        _ => None,
    }
}

// Python preserves arbitrary-size integers. Decline float-decoded numbers,
// including oversized integers, rather than silently changing a copied row.
fn lossless(value: &Value) -> bool {
    match value {
        Value::Number(n) => !n.is_f64(),
        Value::Array(rows) => rows.iter().all(lossless),
        Value::Object(row) => row.values().all(lossless),
        _ => true,
    }
}

fn lesson_inbox_summary(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    let mut identities = HashSet::new();
    let mut top = None;
    let mut best_count = 0;
    for (ordinal, row) in rows.iter().enumerate() {
        let [identity, stale, count] = row.as_array()?.as_slice() else {
            return None;
        };
        if !identity.is_null() {
            identities.insert(identity.as_u64()?);
        }
        let stale = stale.as_bool()?;
        let count = if count.is_null() { 0 } else { count.as_i64()? };
        if !stale && count > best_count {
            top = Some(ordinal);
            best_count = count;
        }
    }
    let mut result = json!({"candidate_count": identities.len(), "top": top});
    if payload.get("recent_rows").is_some() {
        result["recent_ranked"] = json!(lesson_recent_ranking::rank(payload, rows.len())?);
    }
    if let Some(recurrence) = payload.get("recurrence") {
        let limit = usize::try_from(payload.get("recurrence_limit")?.as_u64()?).ok()?;
        result["ranked"] = json!(rank_lesson_recurrence(recurrence, limit)?);
    }
    Some(result)
}

fn rank_lesson_recurrence(input: &Value, limit: usize) -> Option<Vec<usize>> {
    use std::cmp::Reverse;

    let candidates = input.as_array()?;
    if limit > 4096 || candidates.len() > 4096 {
        return None;
    }
    let mut ranked = Vec::with_capacity(candidates.len());
    for (ordinal, row) in candidates.iter().enumerate() {
        let [count, seen] = row.as_array()?.as_slice() else {
            return None;
        };
        ranked.push((Reverse(count.as_u64()?), Reverse(seen.as_i64()?), ordinal));
    }
    ranked.sort_unstable();
    Some(
        ranked
            .into_iter()
            .take(limit)
            .map(|(_, _, ordinal)| ordinal)
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranks_by_recent_count_then_time_and_keeps_scan_order_for_ties() {
        let input = json!({
            "rows": [[0, false, 12], [1, false, 50], [2, false, 1], [3, false, 4]],
            "recurrence": [[5, 20], [5, 10], [6, 0], [5, 20]],
            "recurrence_limit": 3
        });
        assert_eq!(
            lesson_inbox_summary(&input),
            Some(json!({"candidate_count": 4, "top": 1, "ranked": [2, 0, 3]}))
        );
        assert_eq!(rank_lesson_recurrence(&json!([[true, 10]]), 3), None);
        assert_eq!(rank_lesson_recurrence(&json!([[5, 10]]), 4097), None);
    }
}
