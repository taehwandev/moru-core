//! owner: group parsed asset rows in deterministic usage order; allowed imports: parent grouping helpers, Python JSON, std;
//! forbidden imports: filesystem, network; callers/tests: candidate and inventory probes, inventory fixtures;
//! verification: compare standalone and enriched inventory rows and empty grouping keys.
use super::{present, Group, PythonJson, Value};
use crate::python_json::Number;
use std::collections::HashMap;

fn direct(rows: &[Value]) -> Option<Vec<(&str, Group)>> {
    let mut groups = HashMap::new();
    for candidate in rows {
        candidate.as_object()?;
        let key = match present(candidate, "dedupKey").or_else(|| present(candidate, "id")) {
            Some(value) => value.as_str()?,
            None => "",
        };
        groups
            .entry(key)
            .or_insert_with(|| Group::new(candidate))
            .add(candidate)?;
    }
    Some(groups.into_iter().collect())
}

fn repeated(input: &Value) -> Option<Vec<(&str, Group)>> {
    let templates = input["templates"].as_array()?;
    let order = input["order"].as_array()?;
    let ids = input["ids"].as_array()?;
    if input.as_object()?.len() != 3
        || ids.len() != order.len()
        || templates.len() >= order.len()
        || order.len() * 2 + 7 > 32000
    {
        return None;
    }
    let mut groups = Vec::new();
    let mut positions = HashMap::new();
    let mut slots = Vec::new();
    for (slot, id) in order.iter().zip(ids) {
        let Value::Number(Number::Integer(index)) = slot else {
            return None;
        };
        let index = index.parse::<usize>().ok()?;
        // The encoder assigns slots on first use. New metadata can change
        // the preferred name even if this occurrence has an empty ID.
        if index == slots.len() {
            let row = templates.get(index)?;
            let key = row.get("dedupKey")?.as_str()?;
            if key.is_empty() || row.get("id").is_some() {
                return None;
            }
            let position = *positions.entry(key).or_insert_with(|| {
                groups.push((key, Group::new(row)));
                groups.len() - 1
            });
            groups[position].1.add(row)?;
            slots.push(position);
        }
        let position = *slots.get(index)?;
        if !id.as_str()?.is_empty() {
            groups[position].1.ids.push(id.clone());
        }
    }
    (slots.len() == templates.len()).then_some(groups)
}

pub(in super::super) fn inventory(input: &Value) -> Option<String> {
    let mut ordered = match input {
        Value::Array(rows) => direct(rows)?,
        Value::Object(_) => repeated(input)?,
        _ => return None,
    };
    ordered.sort_by(|(ka, a), (kb, b)| b.ids.len().cmp(&a.ids.len()).then_with(|| ka.cmp(kb)));
    let inventory = Value::Array(
        ordered
            .into_iter()
            .map(|(key, group)| group.finish(key))
            .collect(),
    );
    PythonJson::render(&inventory, false, false)
}

#[test]
fn repeated_metadata_keeps_first_group_fields_and_all_nonempty_ids() {
    let packet = r#"{"templates":[{"dedupKey":"x","type":"VECTOR","name":"Vector","nearestComponentName":"Button"},
        {"dedupKey":"a","name":"Other"},{"dedupKey":"x","type":"IMAGE","name":"Save"}],
        "order":[0,1,2,0,1],"ids":["1","2","","1","4"]}"#;
    let direct = r#"[{"dedupKey":"x","type":"VECTOR","name":"Vector","nearestComponentName":"Button","id":"1"},
        {"dedupKey":"a","name":"Other","id":"2"},{"dedupKey":"x","type":"IMAGE","name":"Save","id":""},
        {"dedupKey":"x","type":"VECTOR","name":"Vector","nearestComponentName":"Button","id":"1"},
        {"dedupKey":"a","name":"Other","id":"4"}]"#;
    let project = |text: &str| inventory(&PythonJson::parse(text).unwrap()).unwrap();
    assert_eq!(project(packet), project(direct));
}

#[test]
fn malformed_template_references_decline_without_partial_groups() {
    use serde_json::json;
    let packet = json!({"templates":[{"dedupKey":"x"},{"dedupKey":"y"}],
        "ids":["a","b","c"],"order":[0,1,0]});
    for order in [
        json!([0]),
        json!([0, 0, 0]),
        json!([1, 0, 1]),
        json!([0, 1, 2]),
        json!([0, 1, true]),
    ] {
        let mut bad = packet.clone();
        bad["order"] = order;
        assert!(inventory(&PythonJson::parse(&bad.to_string()).unwrap()).is_none());
    }
}
