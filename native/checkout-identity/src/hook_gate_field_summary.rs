//! Owner: compact reused gate-field guidance. Allowed imports: serde_json.
//! Forbidden imports: filesystem, process, evidence writes.
//! Callers/tests: agent-hook.py, test_agent_hook_summary and local fixtures.
//! Verification: focused summary tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let rows = payload.get("required")?.as_array()?;
    let contract = payload.get("contract")?.as_str()?;
    if rows.is_empty() || rows.len() > 4096 || !matches!(contract, "compact_v1" | "causal_v1") {
        return None;
    }
    let mut parts = Vec::with_capacity(rows.len());
    let mut retrospective = false;
    let mut tests = false;
    for row in rows {
        let [gate, fields] = row.as_array()?.as_slice() else {
            return None;
        };
        let gate = gate.as_str()?;
        let names = fields
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        if names.is_empty() {
            return None;
        }
        parts.push(format!("{gate}: {}", names.join(", ")));
        retrospective |= gate == "retrospective check";
        tests |= gate == "tests";
    }
    if retrospective {
        let mut clause = format!("{contract} requires learning_decision");
        if contract != "compact_v1" {
            clause.push_str(
                ", alignment_evidence, causal_assessment, memory_decision, memory_reason",
            );
        }
        parts.push(clause);
    }
    Some(json!({"summary": parts.join("; "), "tests": tests}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repeated_gates_keep_order_and_one_contract() {
        let mut data = json!({"contract":"compact_v1","required":[
            ["tests",["check","result"]],["retrospective check",["outcome"]],["tests",["check","result"]]
        ]});
        assert_eq!(
            render(&data),
            Some(
                json!({"tests":true,"summary":"tests: check, result; retrospective check: outcome; tests: check, result; compact_v1 requires learning_decision"})
            )
        );
        data["contract"] = json!("causal_v1");
        assert!(render(&data).unwrap()["summary"]
            .as_str()
            .unwrap()
            .ends_with("memory_decision, memory_reason"));
        data["required"][0][1] = json!([false]);
        assert_eq!(render(&data), None);
    }
}
