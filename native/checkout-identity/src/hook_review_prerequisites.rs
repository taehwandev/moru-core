//! Owner: review prerequisite reminder and plain evidence example selection.
//! Allowed imports: serde_json. Forbidden imports: process, filesystem, gate writes.
//! Callers/tests: agent-hook.py, test_agent_hook_summary and local fixtures.
//! Verification: summary parity tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let gates = payload.get("gates")?.as_array()?;
    let fielded = payload.get("fielded")?.as_array()?;
    if gates.len() > 4096 || gates.len() != fielded.len() {
        return None;
    }
    let mut prerequisites = Vec::new();
    let mut example = None;
    let mut has_fields = false;
    let mut found = false;
    for (gate, fields) in gates.iter().zip(fielded) {
        let name = gate.as_str()?;
        let required = fields.as_bool()?;
        if found || name == "request intake" {
            continue;
        }
        if name == "review hook" {
            found = true;
            continue;
        }
        prerequisites.push(name);
        has_fields |= required;
        if example.is_none() && name != "commit readiness" {
            example = Some(name);
        }
    }
    if !found {
        prerequisites.clear();
    }
    if !found || has_fields {
        example = None;
    }
    Some(json!({"prerequisites": prerequisites, "example": example}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_fields_before_first_review_suppress_example() {
        let mut data = json!({"gates":["request intake","act","act","review hook","tests"],
            "fielded":[true,false,false,false,true]});
        assert_eq!(
            select(&data),
            Some(json!({"prerequisites":["act","act"],"example":"act"}))
        );
        data["fielded"][2] = json!(true);
        assert_eq!(
            select(&data),
            Some(json!({"prerequisites":["act","act"],"example":null}))
        );
        data["fielded"][2] = json!(1);
        assert_eq!(select(&data), None);
    }
}
