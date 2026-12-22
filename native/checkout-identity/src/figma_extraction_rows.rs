//! owner: offline Figma extraction rows; allowed imports: ordered JSON,
//! paint, text and effect projections; forbidden: provider and file I/O;
//! callers/tests: guarded Figma probe and Python extraction reference tests.
use super::{effect_projection, paint::Paint, text_style};
use crate::python_json::{Object, PythonJson, Value};
use serde_json::{json, Value as Json};
use std::collections::{HashMap, HashSet};

#[path = "figma_bundle_projection.rs"]
mod bundle_projection;
#[path = "figma_flow_admission.rs"]
mod flow_admission;
#[path = "figma_flow_frontier.rs"]
mod flow_frontier;
#[path = "figma_named_slots.rs"]
mod named_slots;
#[path = "figma_nodes_partition.rs"]
mod nodes_partition;
#[path = "figma_render_cap.rs"]
mod render_cap;
#[path = "figma_render_selection.rs"]
mod render_selection;

pub(super) fn compute(text: &str, operation: &str) -> Option<String> {
    if operation == "figma-bundle-projection" {
        return bundle_projection::compute(text);
    }
    if operation.starts_with("figma-named-") {
        return styles(text, operation);
    }
    let input = serde_json::from_str(text).ok()?;
    let rows = match operation {
        "figma-render-group" => group(&input)?,
        "figma-render-fallbacks" if input.get(2).is_some() => resolve_assets(&input)?,
        "figma-render-fallbacks" => fallbacks(&input)?,
        "figma-render-propagate" => propagate(&input)?,
        "figma-nodes-partition" => nodes_partition::partition(&input)?,
        "figma-render-cap" => render_cap::retained_prefix(&input)?,
        "figma-flow-admission" => flow_admission::admit(&input)?,
        "figma-flow-frontier" => flow_frontier::select(&input)?,
        "figma-render-response"
        | "figma-render-warnings"
        | "figma-style-missing"
        | "figma-frame-eligibility" => render_selection::compute(operation, &input)?,
        "figma-flow-edges" => edges(&input)?,
        _ => return None,
    };
    serde_json::to_string(&rows).ok()
}

fn styles(text: &str, kind: &str) -> Option<String> {
    let input = PythonJson::parse(text)?;
    if let Some(packet) = input.as_object() {
        let slot = match kind {
            "figma-named-fill" => 0,
            "figma-named-text" => 1,
            "figma-named-effect" => 2,
            _ => return None,
        };
        let groups = named_style_groups(packet.get("named")?)?;
        return PythonJson::render(&groups[slot], false, false);
    }
    let mut rows = Vec::new();
    for pair in input.as_array()? {
        let pair = pair.as_array()?;
        rows.push(style_row(
            pair.first()?.as_object()?.clone(),
            pair.get(1)?,
            kind,
        )?);
    }
    PythonJson::render(&Value::Array(rows), false, false)
}

fn style_row(mut row: Object, source: &Value, kind: &str) -> Option<Value> {
    match kind {
        "figma-named-fill" => {
            let mut colors = Vec::new();
            let mut gradients = Vec::new();
            for paint in source.as_array()? {
                if let Some(gradient) = Paint::gradient(paint)? {
                    gradients.push(gradient);
                }
                if paint["type"].as_str() == Some("SOLID")
                    && !matches!(&paint["visible"], Value::Bool(false))
                {
                    let color = &paint["color"];
                    if ["r", "g", "b"].iter().any(|key| {
                        color.get(key).is_some_and(|channel| {
                            !matches!(channel, Value::Number(_) | Value::Bool(_))
                        })
                    }) {
                        return None;
                    }
                    if let Some(color) = Paint::solid(&paint["color"], &paint["opacity"])? {
                        colors.push(Value::String(color));
                    }
                }
            }
            row.insert("hexValues".into(), Value::Array(colors));
            row.insert("gradientValues".into(), Value::Array(gradients));
        }
        "figma-named-text" => {
            let projected = text_style::project(source.as_object()?, None)?;
            for (key, value) in projected.iter() {
                row.insert(key.clone(), value.clone());
            }
        }
        "figma-named-effect" => {
            let mut effects = Vec::new();
            for effect in source.as_array()? {
                if effect.is_object() && !matches!(&effect["visible"], Value::Bool(false)) {
                    if ["r", "g", "b"].iter().any(|key| {
                        effect["color"].get(key).is_some_and(|channel| {
                            !matches!(channel, Value::Number(_) | Value::Bool(_))
                        })
                    }) {
                        return None;
                    }
                    effects.push(Value::Object(effect_projection::project(effect)?));
                }
            }
            row.insert("effects".into(), Value::Array(effects));
        }
        _ => return None,
    }
    Some(Value::Object(row))
}

fn shared_details(documents: &Value) -> Option<HashMap<&str, (usize, &Value)>> {
    let mut by_id = HashMap::new();
    if documents.is_object() {
        return Some(by_id);
    }
    let [tag, groups] = documents.as_array()?.as_slice() else {
        return None;
    };
    if tag.as_str()? != "named-details" {
        return None;
    }
    let groups = groups.as_array()?;
    let mut remaining = 32000_usize;
    for (index, group) in groups.iter().enumerate() {
        let [ids, doc] = group.as_array()?.as_slice() else {
            return None;
        };
        let ids = ids.as_array()?;
        if ids.is_empty() || !doc.is_object() {
            return None;
        }
        remaining = remaining.checked_sub(3 + ids.len())?;
        for id in ids {
            if by_id.insert(id.as_str()?, (index, doc)).is_some() {
                return None;
            }
        }
    }
    (groups.len() < by_id.len()).then_some(by_id)
}

fn named_style_groups(data: &Value) -> Option<Vec<Value>> {
    let [styles, documents] = data.as_array()?.as_slice() else {
        return None;
    };
    if styles.is_object() {
        return named_slots::project(styles, documents);
    }
    let shared = shared_details(documents)?;
    let mut projections = HashMap::new();
    let mut groups: [Vec<Value>; 3] = Default::default();
    let empty_list = Value::Array(Vec::new());
    let empty_map = Value::Object(Object::new());
    let mut remaining = 1024 * 1024usize;
    for style in styles.as_array()? {
        let style = style.as_object()?;
        let (slot, field, kind) = match style.get("style_type").and_then(Value::as_str) {
            Some("FILL") => (0, "fills", "figma-named-fill"),
            Some("TEXT") => (1, "style", "figma-named-text"),
            Some("EFFECT") => (2, "effects", "figma-named-effect"),
            _ => continue,
        };
        let raw = match style.get("node_id") {
            Some(value) => value.as_str()?,
            None => "",
        };
        let id = super::target::Target::offline_id(raw)?;
        let mut base = Object::new();
        for key in ["key", "name", "description"] {
            let value = style
                .get(key)
                .cloned()
                .unwrap_or_else(|| Value::String(String::new()));
            base.insert(key.into(), value);
        }
        let detail = shared.get(id.as_str()).copied();
        let source = detail
            .map(|(_, doc)| doc)
            .or_else(|| documents.get(&id))
            .and_then(|doc| doc.get(field))
            .filter(|v| PythonJson::truthy(v))
            .unwrap_or(if slot == 1 { &empty_map } else { &empty_list });
        base.insert("nodeId".into(), Value::String(id));
        let row = if let Some((index, _)) = detail {
            // Different kinds can resolve to the same document. Keep their
            // projections independent and evaluate only requested fields.
            let fields = match projections.entry((index, slot)) {
                std::collections::hash_map::Entry::Occupied(entry) => entry.into_mut(),
                std::collections::hash_map::Entry::Vacant(entry) => {
                    entry.insert(style_row(Object::new(), source, kind)?)
                }
            };
            for (key, value) in fields.as_object()?.iter() {
                base.insert(key.clone(), value.clone());
            }
            Value::Object(base)
        } else {
            style_row(base, source, kind)?
        };
        // Repeated IDs can expand one input document into many output rows.
        remaining = remaining.checked_sub(PythonJson::render(&row, false, false)?.len())?;
        groups[slot].push(row);
    }
    Some(groups.into_iter().map(Value::Array).collect())
}

#[test]
fn shared_detail_projections_match_raw_groups_for_each_requested_kind() {
    let rows = json!([{"style_type":"TEXT","node_id":"1-2","name":"Title"},
        {"style_type":"FILL","node_id":"1:1","key":"k"},
        {"style_type":"TEXT","node_id":"1:1","name":"Body"},
        {"style_type":"EFFECT","node_id":"1:2"},{"style_type":"TEXT","node_id":"missing"}]);
    let detail = json!({"fills":[{"type":"SOLID","color":{"r":1,"g":0,"b":0}}],
        "style":{"fontFamily":"Inter"},"effects":[{"type":"LAYER_BLUR","radius":4}]});
    let direct = json!([rows,{"1:1":detail,"1:2":detail}]);
    let shared = json!([rows, ["named-details", [[["1:2", "1:1"], detail]]]]);
    for kind in ["figma-named-text", "figma-named-fill", "figma-named-effect"] {
        let render = |data: &Json| styles(&json!({"named":data}).to_string(), kind).unwrap();
        assert_eq!(render(&direct), render(&shared));
    }
    let bundled = |data: &Json| {
        bundle_projection::compute(&json!(["named-style-groups", data]).to_string()).unwrap()
    };
    assert_eq!(bundled(&direct), bundled(&shared));
}

#[test]
fn invalid_shared_detail_groups_never_partially_resolve() {
    for groups in [
        json!([[[], {}]]),
        json!([[["a", "a"], {}]]),
        json!([[["a", "b"], {}], [["a"], {}]]),
        json!([[["a", false], {}]]),
        json!([[["a", "b"], null]]),
        json!([[["a", "b"]]]),
    ] {
        let packet = json!({"named":[[],["named-details",groups]]});
        assert!(styles(&packet.to_string(), "figma-named-text").is_none());
    }
}

#[test]
fn named_groups_preserve_style_order_and_normalize_document_keys() {
    let data = PythonJson::parse(r#"[[{"style_type":"EFFECT","node_id":"3-1"},{"style_type":"FILL","node_id":"١-２","name":"색"},{"style_type":"GRID"},{"style_type":"FILL","node_id":"١:２"}],{"١:２":{"fills":[]}}]"#).unwrap();
    let groups = named_style_groups(&data).unwrap();
    let fills = groups[0].as_array().unwrap();
    assert_eq!(fills.len(), 2);
    assert_eq!(fills[0]["nodeId"].as_str(), Some("١:２"));
    assert_eq!(fills[0]["name"].as_str(), Some("색"));
    assert_eq!(fills[1]["name"].as_str(), Some(""));
    assert!(groups[1].as_array().unwrap().is_empty());
    assert_eq!(groups[2].as_array().unwrap().len(), 1);
    let bad = PythonJson::parse(r#"[[{"style_type":"TEXT","node_id":false}],{}]"#).unwrap();
    assert!(named_style_groups(&bad).is_none());
}

fn group(input: &Json) -> Option<Json> {
    let mut nodes = HashSet::new();
    let mut positions = HashMap::new();
    let mut groups: Vec<(usize, Vec<&str>)> = Vec::new();
    for (index, row) in input.as_array()?.iter().enumerate() {
        if row.is_null() {
            continue;
        }
        let node = row.get(0)?.as_str()?;
        let key = row.get(1)?.as_str()?;
        if nodes.insert(node) {
            let position = *positions.entry(key).or_insert(groups.len());
            if position == groups.len() {
                groups.push((index, Vec::new()));
            }
            groups[position].1.push(node);
        }
    }
    Some(json!(groups))
}

fn fallbacks(input: &Json) -> Option<Json> {
    let paths: HashMap<(&str, &str), &str> = input
        .get(1)?
        .as_array()?
        .iter()
        .map(|row| {
            Some((
                (row.get(0)?.as_str()?, row.get(1)?.as_str()?),
                row.get(2)?.as_str()?,
            ))
        })
        .collect::<Option<_>>()?;
    let mut updates = Vec::new();
    for row in input.get(0)?.as_array()? {
        let format = row.get(1)?.as_str()?;
        for ancestor in row.get(2)?.as_array()? {
            if let Some(path) = paths.get(&(ancestor.as_str()?, format)) {
                updates.push(json!([row.get(0)?, path]));
                break;
            }
        }
    }
    Some(json!(updates))
}

fn resolve_assets(input: &Json) -> Option<Json> {
    let mut result = input.get(2)?.as_object()?.clone();
    let mut updates = fallbacks(input)?.as_array()?.clone();
    for row in &updates {
        result.insert(row.get(0)?.as_str()?.to_owned(), row.get(1)?.clone());
    }
    let duplicates = propagate(&json!([input.get(3)?, result]))?;
    updates.extend(duplicates.as_array()?.iter().cloned());
    for row in duplicates.as_array()? {
        result.insert(row.get(0)?.as_str()?.to_owned(), row.get(1)?.clone());
    }
    let mut missing = Vec::new();
    for (index, node) in input.get(4)?.as_array()?.iter().enumerate() {
        if !result.contains_key(node.as_str()?) {
            missing.push(index);
        }
    }
    Some(json!([{"updates":updates,"missing":missing}]))
}

#[cfg(test)]
#[test]
fn resolution_keeps_format_and_missing_order() {
    let input = json!([
        [["a","png",["p"]],["b","svg",["p"]]],
        [["p","png","x.png"]],{"c":"c.svg"},
        [["a",["a","d"]],["b",["b"]],["c",["c"]]],["a","b","c"]
    ]);
    assert_eq!(
        resolve_assets(&input),
        Some(json!([{
            "updates":[["a","x.png"],["a","x.png"],["d","x.png"],["c","c.svg"]],
            "missing":[1]
        }]))
    );
}

fn propagate(input: &Json) -> Option<Json> {
    let mut result = input.get(1)?.as_object()?.clone();
    let mut updates = Vec::new();
    for group in input.get(0)?.as_array()? {
        let representative = group.get(0)?.as_str()?;
        let Some(path) = result.get(representative).and_then(Json::as_str) else {
            continue;
        };
        if !path.is_empty() {
            let path = json!(path);
            for node in group.get(1)?.as_array()? {
                result.insert(node.as_str()?.to_owned(), path.clone());
                updates.push(json!([node, path]));
            }
        }
    }
    Some(json!(updates))
}

fn edges(input: &Json) -> Option<Json> {
    let mut seen = HashSet::new();
    let mut indices = Vec::new();
    for (index, edge) in input.as_array()?.iter().enumerate() {
        let key = (
            edge.get("fromNodeId")?.as_str()?,
            edge.get("toNodeId")?.as_str()?,
        );
        if seen.insert(key) {
            indices.push(index);
        }
    }
    Some(json!(indices))
}

#[test]
fn individual_named_styles_join_normalized_ids() {
    let packet = r#"{"named":[[{"style_type":"EFFECT","node_id":"2-3"}],{"2:3":{"effects":[]}}]}"#;
    let rows = styles(packet, "figma-named-effect").unwrap();
    let parsed = PythonJson::parse(&rows).unwrap();
    assert_eq!(parsed.as_array().unwrap()[0]["nodeId"].as_str(), Some("2:3"));
    assert_eq!(styles(packet, "figma-named-text").unwrap(), "[]");
    assert!(styles(r#"{"named":[]}"#, "figma-named-fill").is_none());
}
