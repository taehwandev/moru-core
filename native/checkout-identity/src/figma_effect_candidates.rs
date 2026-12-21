//! owner: Figma visible effect counts and source attribution; allowed imports:
//! shared paint/number projection and ordered Python JSON; forbidden imports:
//! filesystem and providers; callers/tests: guarded paint and named-style
//! candidate request and test_native_figma_validate; verification: Python
//! `_summarize_effects` parity fixtures with Python fallback on decline.
use super::{effect_projection::project, paint::Paint};
use crate::python_json::{Number, Object, PythonJson, Value};
use std::{cmp::Reverse, collections::HashMap};

struct Candidate {
    effect: Object,
    count: usize,
    sources: Vec<String>,
}

pub(super) fn summarize(nodes: &[Value]) -> Option<Vec<Value>> {
    let mut positions = HashMap::new();
    let mut groups: Vec<Candidate> = Vec::new();
    let mut source_bytes = 0;
    for (node, weight) in Paint::observations(nodes)? {
        node.as_object()?;
        let effects = Paint::items(&node["effects"])?;
        if effects.is_empty() {
            continue;
        }
        let source = node.get("name").map(PythonJson::string).unwrap_or_default();
        for effect in effects {
            if !effect.is_object() || matches!(&effect["visible"], Value::Bool(false)) {
                continue;
            }
            let entry = Value::Object(project(effect)?);
            // Each effect type has one fixed key order, so ordered rendering is a stable key.
            let key = PythonJson::render(&entry, false, false)?;
            let index = *positions.entry(key).or_insert_with(|| groups.len());
            if index == groups.len() {
                let Value::Object(effect) = entry else {
                    return None;
                };
                groups.push(Candidate {
                    effect,
                    count: 0,
                    sources: Vec::new(),
                });
            }
            let group = &mut groups[index];
            group.count += weight;
            if !source.is_empty() && group.sources.len() < 5 && !group.sources.contains(&source) {
                source_bytes += source.len();
                if source_bytes > 1024 * 1024 {
                    return None;
                }
                group.sources.push(source.clone());
            }
        }
    }
    groups.sort_by_key(|group| Reverse(group.count));
    Some(
        groups
            .into_iter()
            .map(|mut group| {
                group.effect.insert(
                    "count".into(),
                    Value::Number(Number::Integer(group.count.to_string())),
                );
                group.effect.insert(
                    "sources".into(),
                    Value::Array(group.sources.into_iter().map(Value::String).collect()),
                );
                Value::Object(group.effect)
            })
            .collect(),
    )
}

#[test]
fn repeated_effects_preserve_ties_multiplicity_and_sample_limits() {
    use serde_json::json;
    let mut templates = Vec::new();
    for name in ["a", "b", "c", "d", "e", "f"] {
        templates.push(
            json!({"name":name,"effects":[{"type":"LAYER_BLUR","radius":2},
            {"type":"LAYER_BLUR","radius":2},{"type":"HIDDEN","visible":false}]}),
        );
    }
    templates.push(json!({"name":"g","effects":[{"type":"BACKGROUND_BLUR"}]}));
    let mut order = vec![0usize, 1, 0, 2, 3, 4, 5];
    order.extend([6; 14]);
    let expanded: Vec<_> = order
        .iter()
        .map(|i| Value::from(templates[*i].clone()))
        .collect();
    let packet = Value::from(json!(["paint-templates", templates, order]));
    let render = |nodes: &[Value]| {
        PythonJson::render(&Value::Array(summarize(nodes).unwrap()), false, false).unwrap()
    };
    assert_eq!(render(packet.as_array().unwrap()), render(&expanded));
}

#[test]
fn invalid_templates_never_drop_or_reorder_effects() {
    use serde_json::json;
    for order in [
        json!([1, 0, 0]),
        json!([0, 0, 0]),
        json!([0, 1, 2]),
        json!([0, 1, true]),
        json!([0, 1, -1]),
        json!([0, 1, 0.0]),
        json!(vec![0; 32001]),
    ] {
        let packet = Value::from(json!(["paint-templates", [{}, {}], order]));
        assert!(summarize(packet.as_array().unwrap()).is_none());
    }
    let invalid = Value::from(json!(["paint-templates",[{"effects":[
        {"type":"DROP_SHADOW","offset":null}]}],[0,0]]));
    assert!(summarize(invalid.as_array().unwrap()).is_none());
}
