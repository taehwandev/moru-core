//! owner: finish worker boundary, retrospective/drift decision, read-only mode, and no-change test exemption policy.
//! allowed imports: JSON and standard library collections.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion probe, agent-finish-check, and finish admission parity tests.
//! verification: exact worker boundary guards, stale-review/drift classification, read-only floors, and no-change exemption bounds.
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const MAX_ITEMS: usize = 512;
const MAX_CMD_LEN: usize = 128;
const MAX_SCOPE_LEN: usize = 64;
const DRIFT_SIZE_PREFIX: &str = "execution capsule required doc size changed: ";
const DRIFT_HASH_PREFIX: &str = "execution capsule required doc hash changed: ";

pub(super) struct FinishAdmissionPolicy;

impl FinishAdmissionPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "finish-worker-boundary" => Self::worker_boundary(payload),
            "finish-retrospective-decision" => Self::retrospective_decision(payload),
            "finish-read-only-mode" => Self::read_only_mode(payload),
            "finish-no-change-exemption" => Self::no_change_exemption(payload),
            _ => None,
        }
    }

    fn worker_boundary(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let parent_readonly = obj.get("parent_readonly")?.as_str()?;
        let expected = obj.get("expected_evidence")?.as_str()?;
        let actual_raw = obj.get("actual_evidence")?;
        let actual = if actual_raw.is_null() {
            None
        } else {
            Some(actual_raw.as_str()?)
        };
        if parent_readonly == "1" {
            return Some(json!({
                "ok": false,
                "error": "reusable worker capsule cannot run a finish check against parent evidence",
                "evidence": null,
            }));
        }
        if expected.is_empty() {
            return Some(json!({"ok": true, "error": "", "evidence": actual}));
        }
        if let Some(path) = actual {
            if path != expected {
                return Some(json!({
                    "ok": false,
                    "error": "worker finish check must use the launcher-issued isolated evidence path",
                    "evidence": null,
                }));
            }
        }
        Some(json!({"ok": true, "error": "", "evidence": expected}))
    }

    fn retrospective_decision(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let missed = Self::str_list(obj.get("missed_gates")?)?;
        let policy = Self::str_list(obj.get("gate_policy_failures")?)?;
        let failures = Self::str_list(obj.get("failures")?)?;

        let has_repair = failures
            .iter()
            .any(|item| !Self::is_intrinsic_analysis_drift(item));
        let base_retro = !missed.is_empty() || !policy.is_empty() || has_repair;
        let stale_review_only = !failures.is_empty()
            && failures.iter().all(|item| {
                matches!(
                    *item,
                    "review hook attestation project worktree binding is stale"
                        | "review hook attestation rules worktree binding is stale"
                        | "missing required gate evidence: review hook"
                )
            })
            && failures
                .iter()
                .any(|item| item.contains("binding is stale"));
        let retro_required = if stale_review_only
            && policy.is_empty()
            && missed.iter().all(|gate| *gate == "review hook")
        {
            false
        } else {
            base_retro
        };
        let mut drifted = BTreeSet::new();
        for item in &failures {
            if let Some(rel) = item
                .strip_prefix(DRIFT_SIZE_PREFIX)
                .or_else(|| item.strip_prefix(DRIFT_HASH_PREFIX))
            {
                drifted.insert(rel);
            }
        }
        let drifted_docs: Vec<&str> = drifted.into_iter().collect();
        Some(json!({
            "retrospective_required": retro_required,
            "stale_review_only": stale_review_only,
            "drifted_required_docs": drifted_docs,
        }))
    }

    fn read_only_mode(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let command = obj.get("command")?.as_str()?;
        if command.len() > MAX_CMD_LEN {
            return None;
        }
        let declared = Self::b(obj, "declared_read_only")?;
        let floor = match command {
            "ambiguity" | "analysis" | "docs-review" | "review" | "triage" | "plan"
            | "planning" => "read",
            "small-change" | "bugfix" | "build" | "code-simplify" | "docs" | "writing"
            | "editorial" | "feature" | "multi-agent" | "prd" | "product" | "refactor"
            | "retrospective" | "spec" | "task" | "test" | "webperf" | "workflow-setup" => {
                "local_write"
            }
            "cleanup" | "commit" | "git_commit" => "git_write",
            "release" | "ship" | "pr" | "pull-request" => "external_write",
            _ => "external_write",
        };
        let read_only = declared || floor == "read";
        Some(json!({
            "route_minimum_effect": floor,
            "read_only": read_only,
        }))
    }

    fn no_change_exemption(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 7 {
            return None;
        }
        let route_has_tests = Self::b(obj, "route_has_tests")?;
        let tests_in_evidence = Self::b(obj, "tests_in_evidence")?;
        let has_observed_attempt = Self::b(obj, "has_observed_test_attempt")?;
        let tests_has_errors = Self::b(obj, "tests_has_ledger_errors")?;
        let review_in_evidence = Self::b(obj, "review_hook_in_evidence")?;
        let review_valid = Self::b(obj, "review_attestation_valid")?;
        let review_scope = obj.get("review_scope")?.as_str()?;
        if review_scope.len() > MAX_SCOPE_LEN {
            return None;
        }
        let eligible = route_has_tests
            && !tests_in_evidence
            && !has_observed_attempt
            && !tests_has_errors
            && review_in_evidence
            && review_valid
            && review_scope == "no-change";
        Some(json!({"eligible": eligible}))
    }

    fn is_intrinsic_analysis_drift(failure: &str) -> bool {
        failure.starts_with("read-only execution was declared but the ")
            && failure.contains(" root changed after start; ")
            && failure.contains(
                "the analysis route is intrinsically read-only; wait for concurrent writers to settle, then rerun start and finish with refreshed workspace fingerprints",
            )
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        let arr = value.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter().map(Value::as_str).collect()
    }
}

#[cfg(test)]
#[path = "finish_admission_policy_tests.rs"]
mod tests;
