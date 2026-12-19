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
            && (record.get("attempt") == Some(&Value::Bool(true))
                || record.get("source").and_then(Value::as_str) == Some("execution")
                    && (fields.contains_key("execution")
                        || fields.contains_key("execution_started")))
        {
            first_attempt.get_or_insert(index);
        }
        latest.insert(gate, index);
    }
    let mut indexes: Vec<_> = latest.values().copied().chain(first_attempt).collect();
    // Replacing an existing failure keeps its insertion order. Replay transitions
    // for unresolved gates, including snapshots that may have failed locally.
    if payload.get("requirements").is_some() {
        for (index, entry) in entries.iter().enumerate() {
            if let Some(&last) = latest.get(entry["gate"].as_str()?) {
                if entries[last]["status"] != "SUCCESS" {
                    indexes.push(index);
                }
            }
        }
    }
    indexes.sort_unstable();
    indexes.dedup();
    if payload.get("requirements").is_none() {
        return Some(json!({"indexes": indexes}));
    }
    let missing = indexes
        .iter()
        .map(|&i| missing_fields(payload, &entries[i]))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"indexes": indexes, "missing": missing}))
}

fn missing_fields<'a>(policy: &'a Value, entry: &Value) -> Option<Vec<&'a str>> {
    let gate = entry["gate"].as_str()?;
    if entry["status"] != "SUCCESS"
        || (entry["prose"].as_bool()? && policy["prose"].as_array()?.contains(&entry["gate"]))
    {
        return Some(Vec::new());
    }
    let fields = entry["fields"].as_object()?;
    let mut required: Vec<_> = policy["requirements"][gate]
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    if gate == "tests" {
        let counts: Vec<_> = policy["structured"]
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        if counts.iter().any(|name| fields.contains_key(*name)) {
            required.retain(|name| *name != "result");
            required.extend(counts);
        }
    } else if gate == "multi-agent split decision"
        && !policy["serial"].as_array()?.contains(&entry["mode"])
    {
        for field in policy["parallel"].as_array()? {
            let name = field.as_str()?;
            if !required.contains(&name) {
                required.push(name);
            }
        }
    }
    required.retain(|name| !fields.contains_key(*name));
    Some(required)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unresolved_gates_keep_failure_transitions() {
        let result = fold(&json!({
            "gates":["a","b"],"requirements":{},
            "entries":[
                {"gate":"a","status":"FAIL","fields":{}},
                {"gate":"b","status":"FAIL","fields":{}},
                {"gate":"a","status":"FAIL","fields":{}}
            ]
        }))
        .unwrap();
        assert_eq!(result["indexes"], json!([0, 1, 2]));
    }

    #[test]
    fn compact_fields_apply_conditional_requirements() {
        let result = fold(&json!({
            "gates":["tests","multi-agent split decision","alignment brief"],
            "entries":[
                {"gate":"tests","status":"FAIL","fields":{},"attempt":true},
                {"gate":"tests","status":"SUCCESS","fields":{"check":"1","passed":"1","result":"1"},"prose":false},
                {"gate":"multi-agent split decision","status":"SUCCESS","mode":"parallel","fields":{"mode":"1"},"prose":false},
                {"gate":"alignment brief","status":"SUCCESS","fields":{},"prose":true}
            ],
            "requirements":{"tests":["check","result"],"multi-agent split decision":["mode"],"alignment brief":["text"]},
            "structured":["passed","failed"],"serial":["serial"],"parallel":["scope"],"prose":["alignment brief"]
        }));
        assert_eq!(
            result,
            Some(json!({"indexes":[0,1,2,3],"missing":[[],["failed"],["scope"],[]]}))
        );
    }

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
