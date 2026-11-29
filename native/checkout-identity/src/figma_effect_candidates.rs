//! owner: Figma visible effect counts and source attribution; allowed imports:
//! shared paint/number projection and ordered Python JSON; forbidden imports:
//! filesystem, providers and named-style parsing; callers/tests: guarded paint
//! candidate request and test_native_figma_validate; verification: Python
//! `_summarize_effects` parity fixtures with Python fallback on decline.
use super::paint::Paint;
use crate::python_json::{Number, Object, PythonJson, Value};
use std::{cmp::Reverse, collections::HashMap};

fn rounded(value: &Value) -> Option<Value> {
    Paint::rounded(value)
}

struct Candidate {
    effect: Object,
    count: usize,
    sources: Vec<String>,
}

/// Mirrors `_parse_effect_entry`; `None` declines inputs Python would reject.
fn project(effect: &Value) -> Option<Object> {
    let kind = match effect.get("type") {
        None => Value::String(String::new()),
        // Python raises on an unhashable set membership test.
        Some(Value::Array(_) | Value::Object(_)) => return None,
        Some(value) => value.clone(),
    };
    let shadow = matches!(kind.as_str(), Some("DROP_SHADOW" | "INNER_SHADOW"));
    let blur = matches!(kind.as_str(), Some("LAYER_BLUR" | "BACKGROUND_BLUR"));
    let mut entry = Object::new();
    entry.insert("type".into(), kind);
    if shadow {
        let color = &effect["color"];
        let hex = if color.is_object() {
            Paint::solid(color, &Value::Null)?
        } else {
            None
        };
        entry.insert("color".into(), hex.map(Value::String).unwrap_or(Value::Null));
        let offset = match effect.get("offset") {
            None => &Value::Null,
            // Python calls `.get` on the present offset value.
            Some(value) if value.is_object() => value,
            Some(_) => return None,
        };
        entry.insert("offsetX".into(), rounded(&offset["x"])?);
        entry.insert("offsetY".into(), rounded(&offset["y"])?);
        entry.insert("radius".into(), rounded(&effect["radius"])?);
        entry.insert("spread".into(), rounded(&effect["spread"])?);
    } else if blur {
        entry.insert("radius".into(), rounded(&effect["radius"])?);
    }
    Some(entry)
}

pub(super) fn summarize(nodes: &[Value]) -> Option<Vec<Value>> {
    let mut positions = HashMap::new();
    let mut groups: Vec<Candidate> = Vec::new();
    let mut source_bytes = 0;
    for node in nodes {
        node.as_object()?;
        let effects = &node["effects"];
        if !PythonJson::truthy(effects) {
            continue;
        }
        let source = node.get("name").map(PythonJson::string).unwrap_or_default();
        for effect in effects.as_array()? {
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
            group.count += 1;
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
