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
    let (rows, cutoff) = if let Some(rows) = payload.get("source_rows") {
        let rows = rows.as_array()?;
        let cutoff = payload.get("min_seen_offset")?.as_i64()?;
        if rows.len() > 4096
            || cutoff > 0
            || payload.get("rows").is_some()
            || payload.get("recurrence").is_some()
            || payload.get("recent_rows").is_none()
        {
            return None;
        }
        (rows, Some(cutoff))
    } else {
        (payload.get("rows")?.as_array()?, None)
    };
    let mut open_offsets = cutoff.map(|_| Vec::with_capacity(rows.len()));
    let mut identities = HashSet::new();
    let mut top = None;
    let mut best_count = 0;
    for (ordinal, row) in rows.iter().enumerate() {
        let [identity, marked, count, tail @ ..] = row.as_array()?.as_slice() else {
            return None;
        };
        if !identity.is_null() {
            identities.insert(identity.as_u64()?);
        }
        let mut stale = marked.as_bool()?;
        match (cutoff, tail) {
            (Some(cutoff), [offset]) => {
                let seen = if offset.is_null() {
                    None
                } else {
                    Some(offset.as_i64()?)
                };
                stale |= seen.is_some_and(|time| time < cutoff);
                open_offsets.as_mut()?.push(seen.filter(|_| !stale));
            }
            (None, []) => {}
            _ => return None,
        }
        let count = if count.is_null() { 0 } else { count.as_i64()? };
        if !stale && count > best_count {
            top = Some(ordinal);
            best_count = count;
        }
    }
    let mut result = json!({"candidate_count": identities.len(), "top": top});
    if payload.get("recent_rows").is_some() {
        result["recent_ranked"] = json!(lesson_recent_ranking::rank(
            payload,
            rows.len(),
            open_offsets.as_deref()
        )?);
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

    fn summary(rows: Value, recent: Value) -> Option<Value> {
        RegistryRead::inspect(
            "lesson-inbox-summary",
            &json!({
                "source_rows": rows, "min_seen_offset": -14,
                "recent_window": ["2026-12-01", "2026-12-07"],
                "recent_threshold": 3, "recurrence_limit": 3, "recent_rows": recent
            }),
        )
    }

    #[test]
    fn exact_cutoff_is_open_older_rows_still_count_as_identities() {
        let rows = json!([[0, false, 89, -15], [1, false, 5, -14]]);
        let recent = json!([[0, {"2026-12-01": 90}], [1, {"2026-12-01": 3}]]);
        assert_eq!(
            summary(rows, recent),
            Some(json!({
                "candidate_count": 2, "top": 1, "recent_ranked": [[1, 3]]
            }))
        );
    }

    #[test]
    fn marked_stale_overrides_even_a_future_sighting() {
        let result = summary(json!([[0, true, 55, 1]]), json!([[0, {"2026-12-07": 6}]]));
        assert_eq!(
            result,
            Some(json!({"candidate_count": 1, "top": null, "recent_ranked": []}))
        );
    }

    #[test]
    fn missing_or_invalid_dates_allow_notice_but_never_recent_ranking() {
        let rows = json!([[0, false, 6, null], [1, false, 3, 0]]);
        let recent = json!([[0, {"2026-12-02": 9}], [1, {"2026-12-07": 4}]]);
        assert_eq!(
            summary(rows, recent),
            Some(json!({
                "candidate_count": 2, "top": 0, "recent_ranked": [[1, 4]]
            }))
        );
    }

    #[test]
    fn duplicate_ids_count_once_and_first_maximum_wins() {
        let rows = json!([[0, true, 80, null], [0, false, 7, -1], [null, false, 7, 0]]);
        assert_eq!(
            summary(rows, json!([])),
            Some(json!({
                "candidate_count": 1, "top": 1, "recent_ranked": []
            }))
        );
    }

    #[test]
    fn recent_window_includes_both_endpoints_and_ignores_lifetime_count() {
        let rows = json!([[0, false, 500, 0], [1, false, 1, -1]]);
        let recent = json!([
            [0, {"2026-11-30": 75, "2026-12-05": 2, "2026-12-08": 100}],
            [1, {"2026-12-01": 1, "2026-12-07": 2}]
        ]);
        let value = summary(rows, recent).unwrap();
        assert_eq!(value["top"], 0);
        assert_eq!(value["recent_ranked"], json!([[1, 3]]));
    }

    #[test]
    fn recent_ties_use_sighting_then_source_ordinal_before_limiting() {
        let rows = json!([
            [0, false, 8, -1],
            [1, false, 2, 1],
            [2, false, 5, 0],
            [3, false, 4, 0]
        ]);
        let recent = json!([[3, {"2026-12-06": 3}], [2, {"2026-12-06": 3}],
                            [0, {"2026-12-06": 3}], [1, {"2026-12-06": 3}]]);
        assert_eq!(
            summary(rows, recent).unwrap()["recent_ranked"],
            json!([[1, 3], [2, 3], [3, 3]])
        );
    }

    #[test]
    fn nonpositive_and_absent_counts_never_win_top_notice() {
        let rows = json!([[null, false, null, 1], [0, false, -1, -1], [1, false, 0, 0]]);
        assert!(summary(rows, json!([])).unwrap()["top"].is_null());
    }

    #[test]
    fn untyped_facts_or_private_identity_decline_the_batch() {
        for row in [
            json!(["legacy", false, 5, 0]),
            json!([1, false, true, 0]),
            json!([0, false, 5, "yesterday"]),
            json!([0, false, u64::MAX, 0]),
        ] {
            assert_eq!(summary(json!([row]), json!([])), None);
        }
    }

    #[test]
    fn recent_rows_must_identify_unique_admitted_ordinals() {
        let rows = json!([[0, false, 7, 0]]);
        assert_eq!(summary(rows.clone(), json!([[1, {}]])), None);
        assert_eq!(summary(rows, json!([[0, {}], [0, {}]])), None);
    }

    #[test]
    fn recent_bucket_overflow_declines_instead_of_truncating() {
        let recent = json!([[0, {"2026-12-02": u64::MAX, "2026-12-03": 1}]]);
        assert_eq!(summary(json!([[0, false, 5, 0]]), recent), None);
    }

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
