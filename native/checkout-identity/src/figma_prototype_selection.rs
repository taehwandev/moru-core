//! owner: prototype edge visibility in oversized summaries; allowed imports: Figma IDs,
//! interaction labels, ordered JSON and collections; forbidden imports: I/O, provider APIs;
//! callers/tests: bundle projection and offline selection fixtures;
//! verification: repeated sources, label restoration and malformed selections.
use super::super::super::prototype_interactions::links::resolve;
use super::{Target, Value};
use std::collections::{HashMap, HashSet};

fn indexed_mask(ids: &Value, rendered: &HashSet<&str>) -> Option<String> {
    let sources = ids.get("sources")?.as_array()?;
    let order = ids.get("order")?.as_str()?;
    if ids.as_object()?.len() != 2
        || order.len() > 4 * 32000
        || order.len() % 4 != 0
        || sources.is_empty()
        || sources.len() >= order.len() / 4
        || !order.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return None;
    }
    let mut seen = HashSet::new();
    let mut bits = Vec::with_capacity(sources.len());
    let mut mask = String::with_capacity(order.len() / 4);
    for chunk in order.as_bytes().chunks_exact(4) {
        let slot = usize::from_str_radix(std::str::from_utf8(chunk).ok()?, 16).ok()?;
        if slot == bits.len() {
            let source = sources.get(slot)?.as_str()?;
            if !seen.insert(source) {
                return None;
            }
            let visible = rendered.contains(Target::offline_id(source)?.as_str());
            bits.push(if visible { '1' } else { '0' });
        }
        mask.push(*bits.get(slot)?);
    }
    (bits.len() == sources.len()).then_some(mask)
}

pub(super) fn selection(
    sources: &Value,
    ids: &Value,
    rendered: &HashSet<&str>,
) -> Option<Vec<Value>> {
    let mask = if ids.is_object() {
        indexed_mask(ids, rendered)?
    } else {
        literal_mask(ids.as_array()?, rendered)?
    };
    // A large interaction expansion may decline independently of visibility.
    let rows = resolve(sources, None, mask.len()).unwrap_or(Value::Null);
    let tag = if matches!(rows, Value::String(_)) {
        "prototype-plan"
    } else if sources.get("indexed").is_some() {
        "prototype-indexed"
    } else {
        "prototype-selection"
    };
    Some(vec![Value::String(tag.into()), rows, Value::String(mask)])
}

fn literal_mask(ids: &[Value], rendered: &HashSet<&str>) -> Option<String> {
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
    Some(mask)
}

#[test]
fn indexed_sources_keep_aliases_and_reject_malformed_or_unused_slots() {
    use super::Py;
    use serde_json::json;
    let rendered = HashSet::from(["1:2", "٣:４"]);
    let run = |sources: serde_json::Value, order: &str| {
        let input = Py::parse(&json!({"sources":sources,"order":order}).to_string()).unwrap();
        indexed_mask(&input, &rendered)
    };
    let ids = json!(["1-2", "1%3A2", "hidden", "٣-４"]);
    assert_eq!(
        run(ids, &"00000001000200030000".repeat(6400)),
        Some("11011".repeat(6400))
    );
    for bad in ["00010000", "00000003", "0000000x", "00000", "0000+000"] {
        assert!(run(json!(["1-2"]), bad).is_none());
    }
    assert!(run(json!(["a", "b"]), "000000000000").is_none());
    assert!(run(json!(["a", "a"]), "000000010000").is_none());
    assert!(run(json!(["a"]), &"0000".repeat(32001)).is_none());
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
        .zip(["[0, 1, 1]", "[0, 1, 2]", "[0, 2, 0]", "[1, 0, 0]"])
    {
        let pair = row.as_array().unwrap();
        assert_eq!(Py::render(&pair[0], false, false).as_deref(), Some(slot));
        assert!(pair[1].get("rawAction").is_none());
        assert_eq!(
            pair[1]["toNodeId"].as_str(),
            Some(if slot == "[0, 1, 1]" { "5:6" } else { "3:4" })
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
