//! owner: required gate evidence presence signals; allowed imports: serde_json and std;
//! forbidden imports: filesystem, environment and processes;
//! callers/tests: completion_process and test_agent_finish_admission_native;
//! verification: focused finish signal tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let present = payload.get("present")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=256).contains(&present.len()) {
        return None;
    }
    // Execution signals are independent of subsequent policy failures.
    let mut signals = Vec::with_capacity(present.len());
    for flag in present {
        signals.push(if flag.as_bool()? {
            ["SUCCESS", "executed"]
        } else {
            ["FAIL", "missed"]
        });
    }
    Some(json!({"signals": signals}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_order_and_requires_boolean_flags() {
        assert_eq!(
            project(&json!({"present":[false,true,false]})),
            Some(json!({"signals":[["FAIL","missed"],["SUCCESS","executed"],["FAIL","missed"]]}))
        );
        assert_eq!(project(&json!({"present":[1]})), None);
        assert_eq!(project(&json!({"present":[true],"extra":true})), None);
    }
}
