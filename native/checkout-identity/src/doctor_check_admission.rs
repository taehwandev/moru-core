//! owner: doctor partial check admission; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_doctor.py, test_agent_doctor_phase2_native.py;
//! verification: rustfmt and focused doctor tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let fields = payload.get("fields")?;
    let unknown = payload.get("unknown")?.as_bool()?;
    let count = payload.get("count")?;
    if !fields.is_array() || !(count.is_null() || count.is_u64()) {
        return None;
    }
    let accept = !unknown
        && (fields == &json!(["facts", "memory", "open_cards"])
            || fields == &json!(["facts", "memory", "open_cards", "preview"]));
    Some(json!({"accept": accept, "reuse_cards": accept && count.is_u64()}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partial_cards_require_a_known_envelope() {
        let mut row = json!({"fields":["facts","memory","open_cards"],"unknown":false,"count":0});
        assert_eq!(plan(&row), Some(json!({"accept":true,"reuse_cards":true})));
        row["count"] = Value::Null;
        assert_eq!(plan(&row), Some(json!({"accept":true,"reuse_cards":false})));
        row["unknown"] = json!(true);
        assert_eq!(
            plan(&row),
            Some(json!({"accept":false,"reuse_cards":false}))
        );
        row["count"] = json!(true);
        assert_eq!(plan(&row), None);
    }
}
