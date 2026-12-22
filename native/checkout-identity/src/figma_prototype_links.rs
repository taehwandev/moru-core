//! owner: bounded prototype interaction labels; allowed imports: parent visitor and ordered JSON;
//! forbidden imports: I/O and provider APIs; callers/tests: flow bundle projection and offline fixtures;
//! verification: legacy targets, explicit actions, blank labels and bounded expansion.
use super::{indexed_fields, visit, Number, Object, PythonJson, Value};

fn indexed_link(position: [usize; 3], row: Value) -> Option<Value> {
    let slot = position.map(|n| Value::Number(Number::Integer(n.to_string())));
    Some(Value::Array(vec![
        Value::Array(slot.into()),
        indexed_fields(row)?,
    ]))
}

pub(in super::super) fn resolve(
    nodes: &Value,
    names: Option<&Object>,
    mask_bytes: usize,
) -> Option<Value> {
    let indexed = nodes.get("indexed");
    if indexed.is_some() && (nodes.as_object()?.len() != 1 || names.is_some()) {
        return None;
    }
    if let Some(names) = names {
        return labeled_rows(nodes, Some(names), false, 0).map(Value::Array);
    }
    let sources = indexed.unwrap_or(nodes);
    // Raw triggers and names can be large even for very small action lists.
    // The caller still has the originals, so send resolved slots directly.
    if indexed.is_none()
        && sources.as_array()?.iter().any(|node| {
            node["interactions"]
                .as_array()
                .is_some_and(|groups| !groups.is_empty())
        })
    {
        return super::plan(sources).map(Value::String);
    }
    labeled_rows(sources, None, indexed.is_some(), mask_bytes)
        .map(Value::Array)
        .or_else(|| super::plan(sources).map(Value::String))
}

fn labeled_rows(
    nodes: &Value,
    names: Option<&Object>,
    indexed: bool,
    mask_bytes: usize,
) -> Option<Vec<Value>> {
    let mut rows = Vec::new();
    // A selection is embedded in result_json. Reserve the transport margin,
    // tag, punctuation and mask before charging each escaped row.
    let mut remaining = if names.is_none() {
        (1024usize * 1024 - 64 - 64).checked_sub(mask_bytes)?
    } else {
        1024usize * 1024 - 2
    };
    visit(nodes, |position, row| {
        let labeled = if indexed {
            indexed_link(position, row)?
        } else {
            let Value::Object(mut fields) = row else {
                return None;
            };
            let name = fields
                .get("toNodeId")?
                .as_str()
                .and_then(|id| names?.get(id))
                .map_or(Some(""), Value::as_str)?;
            fields.insert("toName".into(), Value::String(name.into()));
            Value::Object(fields)
        };
        let text = PythonJson::render(&labeled, false, false)?;
        let width = if names.is_some() {
            text.len() + 2
        } else {
            // The two surrounding quotes account for the row separator.
            serde_json::to_vec(&text).ok()?.len()
        };
        remaining = remaining.checked_sub(width)?;
        rows.push(labeled);
        Some(())
    })?;
    Some(rows)
}

#[test]
fn resolves_legacy_and_action_destinations_in_source_order() {
    let nodes = PythonJson::parse(r#"[{"id":"1-1","transitionNodeID":"2-2"},{"id":"1:2","interactions":[{"actions":[{"destinationID":"3-3"},{}]}]}]"#).unwrap();
    let names = PythonJson::parse(r#"{"2:2":"화면","3:3":"Next"}"#).unwrap();
    let resolved = resolve(&nodes, names.as_object(), 0).unwrap();
    let rows = resolved.as_array().unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0]["toName"].as_str(), Some("화면"));
    assert_eq!(rows[1]["toName"].as_str(), Some("Next"));
    assert_eq!(rows[2]["toName"].as_str(), Some(""));
    let mut large = Object::new();
    large.insert("2:2".into(), Value::String("x".repeat(1024 * 1024)));
    assert!(resolve(&nodes, Some(&large), 0).is_none());
}
