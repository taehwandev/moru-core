//! owner: agent-os-status snapshot/manifest validation, goal-usage aggregate schema validation, state-count rollup, and long-run row formatting.
//! allowed imports: serde_json and std::collections::{BTreeMap, HashSet}.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: completion_process, agent-os-status, agent_os_api, agent_observability, and status policy parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};

const MAX_RECORDS: usize = 16_384;
const U64_LIMIT_F64: f64 = 18_446_744_073_709_551_616.0;
const CONTRACT_MANIFEST: &[(&str, i64)] = &[
    ("contract_version", 1),
    ("status_api_version", 2),
    ("task_schema_version", 1),
    ("capsule_schema_version", 3),
    ("evidence_schema_version", 1),
    ("event_schema_version", 1),
];
const SNAPSHOT_REQUIRED_KEYS: &[&str] = &[
    "api_version",
    "snapshot_id",
    "captured_at",
    "consistency",
    "api_contract",
    "task_counts",
    "events",
];
const GOAL_COUNTERS: &[&str] = &[
    "turns",
    "zeroUsageRecordTurns",
    "usageRecords",
    "freshInput",
    "cachedInput",
    "cacheWriteInput",
    "output",
];
const GOAL_PERCENTILES: &[&str] = &["freshInputPlusOutputP90", "usageRecordsP90"];
const GOAL_MEDIANS: &[&str] = &["freshInputPlusOutputMedian", "usageRecordsMedian"];
const GOAL_COVERAGE_KEYS: &[&str] = &[
    "invalidLines",
    "duplicateRecords",
    "orphanUsageRecords",
    "unkeyedUsageRecords",
    "usageWithoutTotals",
    "supersededTurns",
    "openTurns",
    "manualTurns",
    "manualUsageRecords",
    "unknownTurns",
    "unknownUsageRecords",
];

pub(super) struct OsStatusPolicy;

impl OsStatusPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "os-status-snapshot-validate" => Self::snapshot_validate(payload),
            "os-status-goal-schema" => Self::goal_schema(payload),
            "os-status-snapshot-rollup" => Self::snapshot_rollup(payload),
            "os-status-long-run-row" => Self::long_run_row(payload),
            _ => None,
        }
    }

    fn snapshot_validate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "api_manifest" if obj.len() == 2 => Some(json!({
                "failures": Self::manifest_failures(obj.get("manifest")?.as_object()?)
            })),
            "snapshot" if obj.len() == 7 => {
                let present: HashSet<&str> = obj
                    .get("present_keys")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<_>>()?;
                let has_adapters = obj.get("has_runtime_adapters")?.as_bool()?;
                let adapter_failures: Vec<String> = obj
                    .get("adapter_failures")?
                    .as_array()?
                    .iter()
                    .map(|v| v.as_str().map(str::to_owned))
                    .collect::<Option<_>>()?;
                let mut failures: Vec<String> = SNAPSHOT_REQUIRED_KEYS
                    .iter()
                    .filter(|&&k| !present.contains(k))
                    .map(|k| format!("status snapshot field missing: {k}"))
                    .collect();
                if obj.get("api_version")?.as_i64() != Some(2) {
                    failures.push("status snapshot api_version is unsupported".to_owned());
                }
                if obj.get("consistency")?.as_str() != Some("project-state-lock") {
                    failures.push("status snapshot consistency contract is unsupported".to_owned());
                }
                match obj.get("api_contract")?.as_object() {
                    Some(m) => failures.extend(Self::manifest_failures(m)),
                    None => failures.push("status snapshot api_contract is missing".to_owned()),
                }
                if !has_adapters {
                    failures.push("status snapshot runtime_adapters is missing".to_owned());
                } else {
                    failures.extend(adapter_failures);
                }
                Some(json!({"failures": failures}))
            }
            _ => None,
        }
    }

    fn manifest_failures(manifest: &Map<String, Value>) -> Vec<String> {
        CONTRACT_MANIFEST
            .iter()
            .filter(|&&(k, exp)| manifest.get(k).and_then(Value::as_i64) != Some(exp))
            .map(|(k, _)| format!("{k} contract version mismatch"))
            .collect()
    }

    fn goal_schema(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        let valid = Self::goal_report_valid(obj.get("report")?, obj.get("work_type")?.as_str()?);
        Some(json!({"valid": valid}))
    }

    fn goal_report_valid(report: &Value, work_type: &str) -> bool {
        let Some(r) = report.as_object() else {
            return false;
        };
        if r.len() != 4
            || r.get("schemaVersion").and_then(Value::as_u64) != Some(1)
            || r.get("workType").and_then(Value::as_str) != Some(work_type)
        {
            return false;
        }
        let (Some(goal), Some(cov)) = (
            r.get("goal").and_then(Value::as_object),
            r.get("coverage").and_then(Value::as_object),
        ) else {
            return false;
        };
        if goal.len() != 12
            || cov.len() != GOAL_COVERAGE_KEYS.len()
            || !GOAL_COVERAGE_KEYS
                .iter()
                .all(|k| cov.get(*k).and_then(Value::as_u64).is_some())
            || !GOAL_COUNTERS
                .iter()
                .all(|k| goal.get(*k).and_then(Value::as_u64).is_some())
        {
            return false;
        }
        let turns = goal["turns"].as_u64().unwrap_or(0);
        for &k in GOAL_PERCENTILES.iter().chain(GOAL_MEDIANS.iter()) {
            let Some(val) = goal.get(k) else {
                return false;
            };
            if turns == 0 {
                if !val.is_null() {
                    return false;
                }
            } else if GOAL_MEDIANS.contains(&k) && turns % 2 == 0 {
                let ok = val.as_f64().is_some_and(|f| {
                    val.is_f64() && f.is_finite() && (0.0..U64_LIMIT_F64).contains(&f)
                });
                if !ok {
                    return false;
                }
            } else if val.as_u64().is_none() {
                return false;
            }
        }
        let Some(share) = goal.get("topDecileTokenShare") else {
            return false;
        };
        if goal["freshInput"].as_u64().unwrap_or(0) > 0 || goal["output"].as_u64().unwrap_or(0) > 0
        {
            share
                .as_f64()
                .is_some_and(|f| share.is_f64() && (0.0..=1.0).contains(&f))
        } else {
            share.is_null()
        }
    }

    fn snapshot_rollup(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let runs = obj.get("run_states")?.as_array()?;
        let tasks = obj.get("task_states")?.as_array()?;
        let events = obj.get("event_types")?.as_array()?;
        if runs.len() > MAX_RECORDS || tasks.len() > MAX_RECORDS || events.len() > MAX_RECORDS {
            return None;
        }
        let mut active_runs = 0usize;
        for item in runs {
            if matches!(Self::opt_str(item)?, Some("running" | "paused")) {
                active_runs += 1;
            }
        }
        Some(json!({
            "active_runs": active_runs,
            "task_counts": Self::count_labels(tasks)?,
            "event_counts": Self::count_labels(events)?,
        }))
    }

    fn count_labels(items: &[Value]) -> Option<BTreeMap<String, usize>> {
        let mut counts: BTreeMap<String, usize> = BTreeMap::new();
        for item in items {
            let label = Self::opt_str(item)?
                .filter(|s| !s.is_empty())
                .unwrap_or("unknown");
            *counts.entry(label.to_owned()).or_insert(0) += 1;
        }
        Some(counts)
    }

    fn long_run_row(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 12)?;
        let source = obj
            .get("source")?
            .as_str()
            .filter(|s| matches!(*s, "셸" | "HQ"))?;
        let folder_name = obj.get("folder_name")?.as_str()?;
        let state = Self::opt_str(obj.get("state")?)?;
        let quota_limited = obj.get("quota_limited")?.as_bool()?;
        let usage_pause = obj.get("usage_pause")?.as_bool()?;
        let age_val = obj.get("age_seconds")?;
        let age = if age_val.is_null() {
            f64::INFINITY
        } else {
            age_val.as_f64()?
        };
        let stale = obj
            .get("stale_seconds")?
            .as_f64()
            .filter(|v| v.is_finite())?;
        let doc_name = Self::opt_str(obj.get("doc_name")?)?;
        let doc_phase = Self::opt_str(obj.get("doc_phase")?)?;
        let started = Self::opt_str(obj.get("started_at")?)?.unwrap_or("—");
        let when_iso = obj.get("when_iso")?.as_str()?;
        let log_rel = obj.get("log_relpath")?.as_str()?;

        let mut status = match state {
            Some("starting") => "시작 중",
            Some("running") => "실행 중",
            Some("done") => "완료",
            Some("failed") => "실패",
            Some("timed_out") => "시간 초과",
            Some("quota_limited") => "사용 한도 중단",
            Some("stopped") => "중단",
            Some("permission_needed") => "권한 필요",
            Some("decision_needed") => "결정 필요",
            _ => "확인 필요",
        };
        if state == Some("failed") && quota_limited {
            status = "사용 한도 중단";
        } else if source == "HQ" && state == Some("superseded") {
            status = "교체됨";
        } else if source == "HQ" && state == Some("paused") && usage_pause {
            status = "사용량 일시 중지";
        } else if matches!(state, Some("starting" | "running")) && age >= stale {
            status = "확인 필요";
        }
        let parts: Vec<&str> = [doc_name, doc_phase].into_iter().flatten().collect();
        let joined = if source == "셸" {
            parts.join(" · ")
        } else {
            String::new()
        };
        let display_name = if joined.is_empty() {
            folder_name.to_owned()
        } else {
            joined
        };
        let line = format!("{source}\t{status}\t{display_name}\t{started}\t{when_iso}\t{log_rel}");
        Some(json!({"status": status, "display_name": display_name, "line": line}))
    }

    fn opt_str(v: &Value) -> Option<Option<&str>> {
        if v.is_null() {
            Some(None)
        } else {
            Some(Some(v.as_str()?))
        }
    }
}

#[cfg(test)]
#[path = "os_status_policy_tests.rs"]
mod tests;
