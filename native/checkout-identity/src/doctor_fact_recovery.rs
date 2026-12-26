//! owner: partial doctor fact recovery; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_doctor.py, test_agent_doctor_phase2_native.py;
//! verification: rustfmt and focused doctor tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = ["files", "permissions", "active_runs"];
    if payload.as_object()?.len() != fields.len() {
        return None;
    }
    let mut retry = Vec::new();
    let mut invalid = false;
    for key in fields {
        match payload.get(key)?.as_str()? {
            "valid" => (),
            "missing" => retry.push(key),
            "invalid" => invalid = true,
            _ => return None,
        }
    }
    if invalid {
        retry = fields.to_vec();
    }
    Some(json!({"retry": retry}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_sibling_requires_all_reads() {
        let mut row = json!({"files":"valid","permissions":"missing","active_runs":"valid"});
        assert_eq!(plan(&row), Some(json!({"retry":["permissions"]})));
        row["active_runs"] = json!("invalid");
        assert_eq!(
            plan(&row),
            Some(json!({"retry":["files","permissions","active_runs"]}))
        );
        row["files"] = Value::Null;
        assert!(plan(&row).is_none());
    }
}
