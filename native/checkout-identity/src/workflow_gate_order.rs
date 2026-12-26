//! owner: automatic workflow gate placement.
//! allowed imports: std and serde_json. forbidden imports: environment, filesystem and processes.
//! callers/tests: completion_process, workflow_gate_policy and test_workflow_gate_order.
//! verification: anchor priority, duplicate suppression, missing anchors and exact fallback.
use serde_json::{json, Value};

const IMPLEMENTATION: &[&str] = &[
    "act",
    "implementation",
    "code work",
    "fix",
    "small refactor",
    "install or repair",
];
const ALIGNMENT: &[&str] = &[
    "PRD/ARD applicability",
    "PRD",
    "PRD draft",
    "ARD",
    "acceptance criteria",
    "scope",
    "act",
    "implementation",
    "code work",
    "fix",
    "baseline",
    "measure",
    "test scope",
    "run checks",
    "simplification plan",
    "small refactor",
    "edit",
    "install or repair",
    "sources",
    "options",
    "recommendation",
    "roles",
    "write scopes",
    "agent briefs",
    "package",
    "config",
    "grill-me if needed",
    "question drill if needed",
    "route recommendation",
    "ask blockers",
    "record assumptions",
];

fn placement(gate: &str) -> (bool, &'static [&'static str]) {
    match gate {
        "source docs" => (true, &["work surface resolution", "orient"]),
        "work surface resolution" => (true, &["orient"]),
        "ambiguity check" => (
            true,
            &[
                "source docs",
                "orient",
                "PRD/ARD applicability",
                "reproduce",
            ],
        ),
        "documentation impact" => (true, &["source docs", "orient"]),
        "alignment brief" => (false, ALIGNMENT),
        "agentic run state" => (
            true,
            &[
                "alignment brief",
                "ambiguity check",
                "source docs",
                "orient",
            ],
        ),
        "cycle contract" | "boundary plan" | "multi-agent split decision" => {
            (false, IMPLEMENTATION)
        }
        "product route re-entry" => (
            false,
            &[
                "route recommendation",
                "recommendation",
                "grill-me if needed",
                "handoff",
                "report",
            ],
        ),
        "side-effect audit" | "documentation" | "tests" => (
            false,
            &["verify", "verification", "handoff", "commit readiness"],
        ),
        "retrospective check" => (false, &["handoff", "report", "commit readiness"]),
        _ => (false, &[]),
    }
}

fn labels(value: &Value) -> Option<Vec<&str>> {
    let values = value.as_array()?;
    if values.len() > 128 {
        return None;
    }
    values
        .iter()
        .map(|v| v.as_str().filter(|s| s.len() <= 256))
        .collect()
}

pub(super) fn order(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    let mut gates = labels(payload.get("gates")?)?;
    for gate in labels(payload.get("automatic")?)? {
        if gates.contains(&gate) {
            continue;
        }
        let (after, anchors) = placement(gate);
        // Anchor preference outranks the position of the anchor in the route.
        let index = anchors
            .iter()
            .find_map(|anchor| gates.iter().position(|item| item == anchor))
            .map(|i| i + usize::from(after))
            .unwrap_or(if after { 0 } else { gates.len() });
        gates.insert(index, gate);
    }
    Some(json!({"gates": gates}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn priority_and_new_anchors() {
        let input = json!({
            "gates": ["handoff","verify","verify"],
            "automatic": ["work surface resolution","source docs","tests","tests","alignment brief"]
        });
        assert_eq!(
            order(&input),
            Some(json!({"gates":[
                "work surface resolution","source docs","handoff","tests","verify","verify","alignment brief"
            ]}))
        );
        assert!(order(&json!({"gates":[],"automatic":[true]})).is_none());
    }
}
