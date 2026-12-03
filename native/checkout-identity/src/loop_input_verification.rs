//! Owner: comparisons over captured loop input identities.
//! Allowed: serde_json. Forbidden: filesystem access, execution, or state writes.
//! Callers/tests: loop scope and rejected-attempt restoration, test_agent_loop_inputs.
//! Verification: fixed diagnostic order and decline on noncanonical identity shapes.
use serde_json::{json, Map, Value};

const OUTSIDE_FIELDS: [&str; 4] = ["head", "index", "outside", "verifiers"];

pub(crate) fn verify(payload: &Value, restored: bool) -> Option<Value> {
    let current = snapshot(payload.get("current")?)?;
    let accepted = snapshot(payload.get("accepted")?)?;
    let current_owned = current.get("owned")?.as_object()?;
    let accepted_owned = accepted.get("owned")?.as_object()?;
    let status = if current_owned.len() != accepted_owned.len()
        || current_owned
            .keys()
            .any(|key| !accepted_owned.contains_key(key))
    {
        "invalid"
    } else if let Some(field) = OUTSIDE_FIELDS
        .into_iter()
        .find(|field| current.get(*field) != accepted.get(*field))
    {
        field
    } else if restored && current_owned != accepted_owned {
        "owned"
    } else {
        "ok"
    };
    Some(json!({"status": status}))
}

fn snapshot(value: &Value) -> Option<&Map<String, Value>> {
    let snapshot = value.as_object()?;
    if snapshot.len() != 5 {
        return None;
    }
    for field in ["head", "index", "outside"] {
        snapshot.get(field)?.as_str()?;
    }
    for field in ["owned", "verifiers"] {
        for entry in snapshot.get(field)?.as_object()?.values() {
            let row = entry.as_object()?;
            if row.len() == 1 && row.get("missing").and_then(Value::as_bool) == Some(true) {
                continue;
            }
            if row.len() != 2 {
                return None;
            }
            row.get("mode")?.as_u64()?;
            row.get("sha256")?.as_str()?;
        }
    }
    Some(snapshot)
}
