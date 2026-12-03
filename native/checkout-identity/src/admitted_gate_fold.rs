//! owner: ordered projection of an already admitted gate ledger;
//! allowed imports: std collections and JSON; forbidden imports: filesystem,
//! admission, freshness, publication and worker actions;
//! callers/tests: agent_gate_evidence through the completion probe, inline fold tests;
//! verification: last-record ordering and sticky test-attempt parity.
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(super) fn fold(payload: &Value) -> Option<Value> {
    let gates = payload.get("gates")?.as_array()?;
    let entries = payload.get("entries")?.as_array()?;
    if entries.len() > 512 || gates.len() > 128 {
        return None;
    }
    let mut latest = BTreeMap::new();
    let mut first_attempt = None;
    for (index, entry) in entries.iter().enumerate() {
        let record = entry.as_object()?;
        let gate = record.get("gate")?.as_str()?;
        if !gates.iter().any(|value| value.as_str() == Some(gate)) {
            continue;
        }
        if record.contains_key("reuse_snapshot") {
            return None;
        }
        record.get("status")?.as_str()?;
        let fields = record.get("fields")?.as_object()?;
        if fields.values().any(|field| !field.is_string()) {
            return None;
        }
        if gate == "tests"
            && record.get("source").and_then(Value::as_str) == Some("execution")
            && (fields.contains_key("execution") || fields.contains_key("execution_started"))
        {
            first_attempt.get_or_insert(index);
        }
        latest.insert(gate, index);
    }
    let mut indexes: Vec<_> = latest.into_values().chain(first_attempt).collect();
    indexes.sort_unstable();
    indexes.dedup();
    Some(json!({"indexes": indexes}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_last_records_in_order_and_first_test_attempt() {
        assert_eq!(
            fold(&json!({
                "gates": ["tests", "review"],
                "entries": [
                    {"gate": "tests", "status": "FAIL", "source": "execution",
                     "fields": {"execution_started": "yes"}},
                    {"gate": "tests", "status": "SUCCESS", "fields": {}},
                    {"gate": "review", "status": "SUCCESS", "fields": {}},
                    {"gate": "tests", "status": "INVALID", "fields": {}}
                ]
            })),
            Some(json!({"indexes": [0, 2, 3]}))
        );
    }

    #[test]
    fn declines_snapshot_bearing_entries() {
        assert!(fold(&json!({
            "gates": ["tests"],
            "entries": [{"gate": "tests", "status": "SUCCESS", "fields": {},
                         "reuse_snapshot": {}}]
        }))
        .is_none());
    }
}
