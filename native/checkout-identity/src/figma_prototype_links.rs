//! owner: bounded prototype interaction labels; allowed imports: parent visitor and ordered JSON;
//! forbidden imports: I/O and provider APIs; callers/tests: flow bundle projection and offline fixtures;
//! verification: legacy targets, explicit actions, blank labels and bounded expansion.
use super::{visit, Number, Object, PythonJson, Value};

fn indexed_link(position: [usize; 3], row: Value) -> Option<Value> {
    let mut fields = Object::new();
    for (key, value) in row.as_object()?.iter() {
        if !matches!(key.as_str(), "rawAction" | "rawTrigger" | "fromName") {
            fields.insert(key.clone(), value.clone());
        }
    }
    let slot = position.map(|n| Value::Number(Number::Integer(n.to_string())));
    Some(Value::Array(vec![
        Value::Array(slot.into()),
        Value::Object(fields),
    ]))
}

pub(in super::super) fn resolve(nodes: &Value, names: &Object) -> Option<Vec<Value>> {
    let mut rows = Vec::new();
    let mut remaining = 1024usize * 1024 - 2;
    let indexed = nodes.get("indexed");
    if indexed.is_some() && (nodes.as_object()?.len() != 1 || !names.is_empty()) {
        return None;
    }
    visit(indexed.unwrap_or(nodes), |position, row| {
        let labeled = if indexed.is_some() {
            indexed_link(position, row)?
        } else {
            let Value::Object(mut fields) = row else {
                return None;
            };
            let name = fields
                .get("toNodeId")?
                .as_str()
                .and_then(|id| names.get(id))
                .map_or(Some(""), Value::as_str)?;
            fields.insert("toName".into(), Value::String(name.into()));
            Value::Object(fields)
        };
        remaining = remaining.checked_sub(PythonJson::render(&labeled, false, false)?.len() + 2)?;
        rows.push(labeled);
        Some(())
    })?;
    Some(rows)
}

#[test]
fn resolves_legacy_and_action_destinations_in_source_order() {
    let nodes = PythonJson::parse(r#"[{"id":"1-1","transitionNodeID":"2-2"},{"id":"1:2","interactions":[{"actions":[{"destinationID":"3-3"},{}]}]}]"#).unwrap();
    let names = PythonJson::parse(r#"{"2:2":"화면","3:3":"Next"}"#).unwrap();
    let rows = resolve(&nodes, names.as_object().unwrap()).unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0]["toName"].as_str(), Some("화면"));
    assert_eq!(rows[1]["toName"].as_str(), Some("Next"));
    assert_eq!(rows[2]["toName"].as_str(), Some(""));
    let mut large = Object::new();
    large.insert("2:2".into(), Value::String("x".repeat(1024 * 1024)));
    assert!(resolve(&nodes, &large).is_none());
}
