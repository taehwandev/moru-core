//! owner: capsule check report and exit status; allowed imports: serde_json;
//! forbidden imports: filesystem, process, validation; callers/tests: agent_execution_capsule,
//! test_agent_execution_capsule_phase2_native; verification: focused report tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    let path = payload.get("capsule")?;
    let reasons = payload.get("reasons")?.as_array()?;
    if payload.as_object()?.len() != 2 || reasons.len() > 256 {
        return None;
    }
    let mut remaining = 65536usize;
    for reason in reasons {
        remaining = remaining.checked_sub(reason.as_str()?.len())?;
    }
    let reusable = reasons.is_empty();
    let mut report = json!({"reusable": reusable, "reasons": reasons});
    if path.is_null() {
        if reasons.len() != 1 {
            return None;
        }
    } else {
        if path.as_str()?.len() > remaining {
            return None;
        }
        report["capsule"] = path.clone();
    }
    Some(json!({"report": report, "exit": if reusable { 0 } else { 1 }}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn errors_cannot_be_reusable() {
        assert_eq!(project(&json!({"capsule":null,"reasons":[]})), None);
        let error = json!({"capsule":null,"reasons":["missing"]});
        let expected = json!({"exit":1,"report":{"reusable":false,"reasons":["missing"]}});
        assert_eq!(project(&error), Some(expected));
    }
}
