//! owner: workflow review gate placement; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_workflow_routing_policy_native;
//! verification: focused route policy tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn place(payload: &Value) -> Option<Value> {
    let input = payload.get("gates")?.as_array()?;
    if payload.as_object()?.len() != 1 || input.len() > 128 {
        return None;
    }
    let mut gates = input
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    if gates.contains(&"review hook") {
        return None;
    }
    // Anchor priority takes precedence over position in the route.
    let position = [
        "retrospective check",
        "commit readiness",
        "handoff",
        "report",
    ]
    .iter()
    .find_map(|anchor| gates.iter().position(|gate| gate == anchor))
    .unwrap_or(gates.len());
    gates.insert(position, "review hook");
    Some(json!({"gates": gates}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn anchors_by_priority_and_declines_duplicate_review() {
        assert_eq!(
            place(&json!({"gates":["report","handoff","handoff"]})),
            Some(json!({"gates":["report","review hook","handoff","handoff"]}))
        );
        assert_eq!(
            place(&json!({"gates":[]})),
            Some(json!({"gates":["review hook"]}))
        );
        assert_eq!(place(&json!({"gates":["review hook"]})), None);
        assert_eq!(place(&json!({"gates":[false]})), None);
    }
}
