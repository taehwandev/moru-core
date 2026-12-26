//! Owner: project the gate list after verified no-change test exemption.
//! Allowed imports: serde_json. Forbidden imports: Git, files, environment, processes.
//! Callers/tests: agent-finish-check and test_agent_finish_admission_native.
//! Verification: preserve all other gates in order and emit one exemption signal.
use serde_json::{json, Value};

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let gates = fields.get("gates")?.as_array()?;
    if fields.len() != 2 || !fields.get("tests_not_applicable")?.as_bool()? || gates.len() > 512 {
        return None;
    }
    let mut required = Vec::new();
    for gate in gates {
        let name = gate.as_str()?;
        if name != "tests" {
            required.push(name);
        }
    }
    if required.len() == gates.len() {
        return None;
    }
    Some(json!({
        "gates": required,
        "signal": {"gate":"tests", "signal":"SUCCESS", "status":"not applicable",
                   "evidence":"verified no-change review"}
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_verified_exemption_and_removes_only_tests() {
        let mut request =
            json!({"gates":["tests","a","tests","a","review hook"],"tests_not_applicable":true});
        let result = probe(&request).unwrap();
        assert_eq!(result["gates"], json!(["a", "a", "review hook"]));
        assert_eq!(result["signal"]["gate"], "tests");
        for invalid in [json!(false), json!(1), Value::Null] {
            request["tests_not_applicable"] = invalid;
            assert_eq!(probe(&request), None);
        }
        request["tests_not_applicable"] = json!(true);
        for gates in [json!(["review hook"]), json!(["tests", null])] {
            request["gates"] = gates;
            assert_eq!(probe(&request), None);
        }
    }
}
