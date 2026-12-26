//! owner: ordered capsule identity drift diagnostics; allowed imports: std and serde_json;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_agent_execution_capsule_phase2_native;
//! verification: focused capsule tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let mode = payload.get("mode")?.as_str()?;
    let phase = payload.get("phase")?.as_bool()?;
    let route = payload.get("route")?.as_bool()?;
    let request = payload.get("request")?.as_bool()?;
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let (subject, suffix) = match mode {
        "execution" => ("execution capsule", ""),
        "docs" => ("execution capsule", " source docs"),
        "snapshot" if !phase => ("preflight snapshot", " source docs"),
        _ => return None,
    };
    let mut failures = Vec::new();
    if phase {
        let reason = if mode == "docs" {
            " for source docs"
        } else {
            ""
        };
        failures.push(format!("{subject} phase is not ready{reason}"));
    }
    for (field, changed) in [("route", route), ("request", request)] {
        if changed {
            failures.push(format!(
                "{subject} {field} fingerprint does not match{suffix}"
            ));
        }
    }
    Some(json!({"failures": failures}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_has_no_phase() {
        let mut input = json!({"mode":"snapshot","phase":false,"route":true,"request":false});
        assert_eq!(
            project(&input),
            Some(
                json!({"failures":["preflight snapshot route fingerprint does not match source docs"]})
            )
        );
        input["phase"] = json!(true);
        assert_eq!(project(&input), None);
    }
}
