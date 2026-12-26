//! Owner: closeout reminder gate selection. Allowed imports: serde_json.
//! Forbidden imports: filesystem, subprocess, lifecycle mutation.
//! Callers/tests: agent-hook.py, test_agent_hook_summary and local fixtures.
//! Verification: Python summary parity and rustfmt.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let gates = payload.get("gates")?.as_array()?;
    if gates.len() > 4096 {
        return None;
    }
    let mut selected = Vec::new();
    let mut reviewed = false;
    for item in gates {
        let gate = item.as_str()?;
        match gate {
            "review hook" if !reviewed => {
                // The first review supersedes the no-review defaults.
                selected.clear();
                reviewed = true;
            }
            "review hook" | "commit readiness" | "request intake" => {}
            "retrospective check" | "handoff" | "cycle contract" => selected.push(gate),
            _ if reviewed => selected.push(gate),
            _ => {}
        }
    }
    Some(json!({"gates": selected}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_review_replaces_default_selection() {
        let gates = json!({"gates": ["handoff", "review hook", "tests", "review hook",
            "commit readiness", "request intake", "tests"]});
        assert_eq!(select(&gates), Some(json!({"gates": ["tests", "tests"]})));
    }

    #[test]
    fn no_review_and_invalid_inputs() {
        let gates = json!({"gates": ["tests", "cycle contract", "handoff"]});
        assert_eq!(
            select(&gates),
            Some(json!({"gates": ["cycle contract", "handoff"]}))
        );
        assert_eq!(select(&json!({"gates": [false, "review hook"]})), None);
        assert_eq!(select(&json!({"gates": vec!["tests"; 4097]})), None);
    }
}
