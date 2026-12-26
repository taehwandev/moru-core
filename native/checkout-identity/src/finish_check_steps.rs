//! Owner: finish check-step policy decisions (read-only drift, preflight VibeGuard, capsule bindings, stale signals, Grill-Me dispatch).
//! Allowed imports: serde_json, std collections, and private finish_check_grill_me submodule.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_check_steps; test_finish_check_steps_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

#[path = "finish_check_grill_me.rs"]
mod grill_me;

use grill_me::FinishGrillMe;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub(super) struct FinishCheckSteps;

impl FinishCheckSteps {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "finish-request-intake-check" => FinishGrillMe::request_intake(payload),
            "finish-grill-me-check" => FinishGrillMe::grill_me_check(payload),
            "finish-readonly-and-vibeguard" => Self::readonly_and_vibeguard(payload),
            "finish-reconcile-signals" => Self::reconcile_signals(payload),
            "finish-gate-bindings-check" => Self::gate_bindings(payload),
            _ => None,
        }
    }

    // Freshness was already rejected by the caller. Never accept evidence here.
    fn reconcile_signals(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let target = obj.get("target")?.as_str()?;
        let gates = obj.get("gates")?.as_array()?;
        if obj.len() != 2 || gates.len() > 512 {
            return None;
        }
        if !matches!(target, "review hook" | "retrospective check") {
            return None;
        }
        let mut keep = Vec::with_capacity(gates.len());
        for gate in gates {
            match gate.as_str()? {
                name @ ("review hook" | "retrospective check" | "other") => {
                    keep.push(name != target);
                }
                _ => return None,
            }
        }
        Some(json!({
            "keep": keep,
            "replacement": {"gate": target, "signal": "FAIL", "status": "failed"}
        }))
    }

    fn is_sha256(value: &str) -> bool {
        value.len() == 64
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn is_workspace_state(value: &Value) -> bool {
        let Some(map) = value.as_object() else {
            return false;
        };
        map.len() == 3
            && map
                .get("head")
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty())
            && map
                .get("worktree_fingerprint")
                .and_then(Value::as_str)
                .is_some_and(Self::is_sha256)
            && map
                .get("worktree_signature")
                .and_then(Value::as_str)
                .is_some_and(Self::is_sha256)
    }

    fn readonly_and_vibeguard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "preflight_summary" if obj.len() == 6 => {
                let read_only = obj.get("read_only")?.as_bool()?;
                let failures = [
                    !obj.get("present")?.as_bool()?,
                    obj.get("skipped")?.as_bool()? && !read_only,
                    !obj.get("succeeded")?.as_bool()?,
                    obj.get("unknown")?.as_bool()?,
                ];
                Some(json!({"issue": failures.iter().position(|failed| *failed)}))
            }
            "preflight_vibeguard" => {
                if obj.len() != 3 {
                    return None;
                }
                let read_only = obj.get("read_only")?.as_bool()?;
                let vg = obj.get("vibeguard")?.as_object()?;
                let overall = vg.get("overall").and_then(Value::as_object);
                let mut failures = Vec::new();
                if overall.map_or(true, Map::is_empty) {
                    failures.push("preflight evidence is missing VibeGuard result");
                } else if vg.get("skipped").and_then(Value::as_bool) == Some(true) && !read_only {
                    failures
                        .push("preflight VibeGuard was skipped without read-only execution mode");
                } else if vg.get("returncode").and_then(Value::as_i64) != Some(0) {
                    failures.push("preflight VibeGuard audit failed");
                } else if overall
                    .and_then(|o| o.get("status"))
                    .and_then(Value::as_str)
                    == Some("unknown")
                {
                    failures.push("preflight VibeGuard overall status could not be parsed");
                }
                Some(json!({"failures": failures}))
            }
            "read_only_execution" => Self::read_only_execution(obj),
            _ => None,
        }
    }

    fn read_only_execution(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 9 {
            return None;
        }
        let recorded = obj.get("recorded")?;
        let valid_rec = recorded.as_object().is_some_and(|r| {
            r.len() == 2
                && r.get("project").is_some_and(Self::is_workspace_state)
                && r.get("rules").is_some_and(Self::is_workspace_state)
        });
        if !valid_rec {
            return Some(
                json!({"failures": ["read-only execution is missing its strong start-time workspace fingerprint for the project and rules roots; rerun start before finishing"]}),
            );
        }
        if !obj.get("rules_present")?.as_bool()? {
            return Some(
                json!({"failures": ["read-only execution cannot be verified without the rules root recorded at start"]}),
            );
        }
        let same_root = obj.get("same_root")?.as_bool()?;
        let cur_proj = obj.get("current_project")?.as_object()?;
        let cur_rules = obj.get("current_rules")?.as_object()?;
        let intrinsic = obj.get("intrinsically_read_only")?.as_bool()?;
        let command = obj.get("command")?.as_str()?;
        let min_effect = obj.get("route_min_effect")?.as_str()?;
        let rec_obj = recorded.as_object()?;
        let mut checked = vec![("project", cur_proj)];
        if !same_root {
            checked.push(("rules", cur_rules));
        }
        let mut failures = Vec::new();
        for (root, cur) in checked {
            let rec = rec_obj.get(root)?.as_object()?;
            let head_changed = cur.get("head")?.as_str()? != rec.get("head")?.as_str()?;
            let wt_changed = cur.get("worktree_fingerprint")?.as_str()?
                != rec.get("worktree_fingerprint")?.as_str()?;
            if head_changed || wt_changed {
                let attribution = if head_changed && !wt_changed {
                    "a clean worktree cannot attribute the revision change to an external actor, so "
                } else {
                    "the recorded worktree state no longer matches, so "
                };
                let recovery = if intrinsic {
                    "the analysis route is intrinsically read-only; wait for concurrent writers to settle, then rerun start and finish with refreshed workspace fingerprints".to_owned()
                } else if !command.is_empty() && min_effect == "read" {
                    format!("route `{command}` is intrinsically read-only; preserve changes and start an authorized writable route before further writes; if concurrent work caused drift, refresh the read-only evidence")
                } else {
                    "read-only skips VibeGuard; rerun the lifecycle without --read-only".to_owned()
                };
                failures.push(format!(
                    "read-only execution was declared but the {root} root changed after start; {attribution}{recovery}"
                ));
            }
        }
        Some(json!({"failures": failures}))
    }

    fn gate_bindings(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() == 2 || obj.len() == 3 {
            let completed = obj.get("completed_bindings")?.as_array()?;
            let expected = obj.get("expected_binding")?.as_str()?;
            let mut mismatches = Vec::new();
            for (index, value) in completed.iter().enumerate() {
                if value.is_null() || value.as_str()? != expected {
                    mismatches.push(index);
                }
            }
            let mut result = json!({"mismatches": mismatches});
            if obj.len() == 3 {
                result["intake"] = FinishGrillMe::request_intake(obj.get("intake")?)?;
            }
            return Some(result);
        }
        if obj.len() != 4 {
            return None;
        }
        let required_gates: Vec<&str> = obj
            .get("required_gates")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let gate_evidence = obj.get("gate_evidence")?.as_object()?;
        let bindings = obj.get("capsule_bindings")?.as_object()?;
        let expected = obj.get("expected_binding")?.as_str()?;
        let mut seen = HashSet::new();
        let mut failures = Vec::new();
        for gate in required_gates {
            if !gate_evidence
                .get(gate)
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty())
            {
                continue;
            }
            if bindings.get(gate).and_then(Value::as_str) != Some(expected) {
                let msg = format!(
                    "gate evidence for {gate} is not bound to the current execution capsule"
                );
                if seen.insert(msg.clone()) {
                    failures.push(msg);
                }
            }
        }
        Some(json!({"failures": failures}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reconciliation_removes_every_stale_row_only() {
        let gates = json!(["review hook", "other", "retrospective check", "review hook"]);
        for (target, keep) in [
            ("review hook", [false, true, true, false]),
            ("retrospective check", [true, true, false, true]),
        ] {
            let plan = FinishCheckSteps::probe(
                "finish-reconcile-signals",
                &json!({"target": target, "gates": gates}),
            );
            assert_eq!(
                plan,
                Some(json!({
                    "keep": keep,
                    "replacement": {"gate": target, "signal": "FAIL", "status": "failed"}
                }))
            );
        }
        assert!(FinishCheckSteps::reconcile_signals(&json!({
            "target": "tests", "gates": gates
        }))
        .is_none());
    }

    #[test]
    fn combined_bindings_validate_optional_intake_and_keep_standalone_result() {
        let mut request = json!({
            "completed_bindings": ["old", "current", null],
            "expected_binding": "current"
        });
        let probe = |input: &Value| FinishCheckSteps::probe("finish-gate-bindings-check", input);
        let mut expected = json!({"mismatches": [0, 2]});
        assert_eq!(probe(&request), Some(expected.clone()));
        let intake = json!({
            "request_classified": true,
            "classification_evidence": "",
            "block_reason": null,
            "clarification_required": false,
            "request_text": "",
            "request_classification": {"grill_me": true},
            "gate_evidence": {}
        });
        expected["intake"] =
            FinishCheckSteps::probe("finish-request-intake-check", &intake).unwrap();
        assert_eq!(
            expected["intake"]["missed_gates"],
            json!(["request intake", "grill-me"])
        );
        request["intake"] = intake;
        assert_eq!(probe(&request), Some(expected));
        request["intake"]["request_classified"] = json!(1);
        assert_eq!(probe(&request), None);
        request["intake"] = Value::Null;
        assert_eq!(probe(&request), None);
    }
}
