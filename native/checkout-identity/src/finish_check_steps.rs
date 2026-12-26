//! Owner: read-only workspace drift diagnostics at finish.
//! Allowed imports: serde_json.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_check_steps; test_finish_check_steps_native_callers.
//! Verification: focused Python adapter tests and Rust finish_check_steps tests.

use serde_json::{json, Map, Value};

pub(super) struct FinishCheckSteps;

impl FinishCheckSteps {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.get("kind")?.as_str()? != "read_only_execution" {
            return None;
        }
        Self::read_only_execution(obj)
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
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_only_read_only_workspace_diagnostics() {
        let state = json!({"head": "old", "worktree_fingerprint": "a".repeat(64),
            "worktree_signature": "b".repeat(64)});
        let mut input = json!({
            "kind": "read_only_execution", "recorded": {"project": state, "rules": state},
            "rules_present": true, "same_root": false, "current_project": state,
            "current_rules": state, "intrinsically_read_only": false,
            "command": "query", "route_min_effect": "read"
        });
        input["current_project"]["head"] = json!("new");
        let reply = FinishCheckSteps::probe(&input).unwrap();
        let failures = reply["failures"].as_array().unwrap();
        assert_eq!(failures.len(), 1);
        let message = failures[0].as_str().unwrap();
        assert!(message.contains("project root changed"));
        assert!(message.contains("route `query` is intrinsically read-only"));
        input["kind"] = json!("other");
        assert!(FinishCheckSteps::probe(&input).is_none());
    }
}
