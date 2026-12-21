//! owner: prototype edge visibility in oversized summaries; allowed imports: Figma IDs,
//! interaction labels, ordered JSON and collections; forbidden imports: I/O, provider APIs;
//! callers/tests: bundle projection and offline selection fixtures;
//! verification: repeated sources, label restoration and malformed selections.
use super::super::super::prototype_interactions::links::resolve;
use super::{Object, Target, Value};
use std::collections::{HashMap, HashSet};

pub(super) fn selection(
    sources: &Value,
    ids: &Value,
    rendered: &HashSet<&str>,
) -> Option<Vec<Value>> {
    let ids = ids.as_array()?;
    let mut mask = String::with_capacity(ids.len());
    let mut decisions = HashMap::new();
    for id in ids {
        let source = id.as_str()?;
        let bit = match decisions.get(source) {
            Some(&bit) => bit,
            None => {
                let visible = rendered.contains(Target::offline_id(source)?.as_str());
                let bit = if visible { '1' } else { '0' };
                decisions.insert(source, bit);
                bit
            }
        };
        mask.push(bit);
    }
    // A large interaction expansion may decline independently of visibility.
    let rows = resolve(sources, &Object::new());
    let tag = if sources.get("indexed").is_some() {
        "prototype-indexed"
    } else {
        "prototype-selection"
    };
    Some(vec![
        Value::String(tag.into()),
        rows.map(Value::Array).unwrap_or(Value::Null),
        Value::String(mask),
    ])
}

#[test]
fn indexed_actions_keep_explicit_and_legacy_targets_and_positions() {
    use super::Py;
    let sources = Py::parse(r#"{"indexed":[
        {"id":"1-1","transitionNodeID":"3-4","interactions":[
            {"trigger":{"type":"CLICK"},"actions":[{"destinationID":"5-6","transition":{"duration":250}},{}]},{}]},
        {"id":"7-1","transitionNodeID":"3-4"}]}"#).unwrap();
    let result = selection(&sources, &Value::Array(vec![]), &HashSet::new()).unwrap();
    assert_eq!(result[0].as_str(), Some("prototype-indexed"));
    let rows = result[1].as_array().unwrap();
    assert_eq!(rows.len(), 4);
    for (row, slot) in rows
        .iter()
        .zip(["[0,1,1]", "[0,1,2]", "[0,2,0]", "[1,0,0]"])
    {
        let pair = row.as_array().unwrap();
        assert_eq!(Py::render(&pair[0], false, false).as_deref(), Some(slot));
        assert!(pair[1].get("rawAction").is_none());
        assert_eq!(
            pair[1]["toNodeId"].as_str(),
            Some(if slot == "[0,1,1]" { "5:6" } else { "3:4" })
        );
    }
    let first = &rows[0].as_array().unwrap()[1];
    assert_eq!(
        Py::render(&first["transition"]["durationSeconds"], false, false).as_deref(),
        Some("0.25")
    );
    let invalid = Py::parse(r#"{"indexed":[false]}"#).unwrap();
    let partial = selection(&invalid, &Py::parse(r#"["1-2"]"#).unwrap(), &HashSet::new()).unwrap();
    assert!(matches!(partial[1], Value::Null));
    assert_eq!(partial[2].as_str(), Some("0"));
}

#[test]
fn repeated_source_visibility_is_positional_and_independent_of_actions() {
    use crate::python_json::PythonJson;
    let ids = PythonJson::parse(r#"["1-2","3:1","1-2","1%3A2",""]"#).unwrap();
    let rendered = HashSet::from(["1:2"]);
    let sources = PythonJson::parse(r#"[{"id":"1-2","transitionNodeID":"2-3"}]"#).unwrap();
    let result = selection(&sources, &ids, &rendered).unwrap();
    assert_eq!(result[2].as_str(), Some("10110"));
    let row = &result[1].as_array().unwrap()[0];
    assert_eq!(row["toNodeId"].as_str(), Some("2:3"));
    assert_eq!(row["toName"].as_str(), Some(""));
    let bad = PythonJson::parse("[false]").unwrap();
    assert!(selection(&sources, &bad, &rendered).is_none());
    let partial = selection(&bad, &ids, &rendered).unwrap();
    assert!(matches!(partial[1], Value::Null));
    assert_eq!(partial[2].as_str(), Some("10110"));
}
