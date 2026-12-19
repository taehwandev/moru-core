//! owner: offline Figma prototype flow-tree edge extraction; allowed imports:
//! ordered JSON, node ID normalization and std collections; forbidden imports:
//! I/O, network and Figma provider access; callers/tests: FigmaProcess and
//! flow-tree parity fixtures; verification: nested transition discovery, order,
//! ID normalization, self-loop filtering and non-ASCII fallback.
use super::target::Target;
use crate::python_json::{Object, PythonJson, Value};
use std::collections::HashSet;

enum WalkItem<'a> {
    Entry(&'a str, &'a Value),
    Value(&'a Value),
}

fn is_transition_key(key: &str) -> Option<bool> {
    if !key.is_ascii() {
        return None;
    }
    let lower = key.to_ascii_lowercase();
    Some(
        matches!(
            lower.as_str(),
            "transitionnodeid" | "destinationid" | "destinationnodeid"
        ) || (lower.contains("destination") && lower.contains("id")),
    )
}

fn looks_like_node_id(value: &str) -> Option<bool> {
    if !value.is_ascii() {
        return None;
    }
    Some(
        !value.is_empty()
            && value.split(';').all(|segment| {
                let body = segment.strip_prefix('I').unwrap_or(segment);
                let Some((left, right)) = body.split_once(':').or_else(|| body.split_once('-'))
                else {
                    return false;
                };
                !left.is_empty()
                    && !right.is_empty()
                    && left.bytes().all(|b| b.is_ascii_digit())
                    && right.bytes().all(|b| b.is_ascii_digit())
            }),
    )
}

fn find_transition_ids(node: &Object) -> Option<Vec<String>> {
    let mut stack: Vec<WalkItem<'_>> = node
        .iter()
        .filter(|(key, _)| key.as_str() != "children")
        .map(|(key, value)| WalkItem::Entry(key.as_str(), value))
        .collect();
    stack.reverse();
    let mut seen = HashSet::new();
    let mut targets = Vec::new();

    while let Some(item) = stack.pop() {
        match item {
            WalkItem::Entry(key, child) => {
                if is_transition_key(key)? {
                    if let Some(text) = child.as_str() {
                        if looks_like_node_id(text)? {
                            let target_id = Target::normalize(text)?;
                            if seen.insert(target_id.clone()) {
                                targets.push(target_id);
                            }
                            continue;
                        }
                    }
                }
                stack.push(WalkItem::Value(child));
            }
            WalkItem::Value(Value::Object(map)) => {
                let start = stack.len();
                stack.extend(
                    map.iter()
                        .map(|(key, value)| WalkItem::Entry(key.as_str(), value)),
                );
                stack[start..].reverse();
            }
            WalkItem::Value(Value::Array(items)) => {
                stack.extend(items.iter().rev().map(WalkItem::Value));
            }
            WalkItem::Value(_) => {}
        }
    }

    Some(targets)
}

pub(super) fn collect(text: &str) -> Option<serde_json::Value> {
    let root = PythonJson::parse(text)?;
    if !root.is_object() {
        return None;
    }
    let mut stack = vec![&root];
    let mut rows = Vec::new();
    let mut remaining: usize = 1024 * 1024 - 128;

    while let Some(node) = stack.pop() {
        let Some(obj) = node.as_object() else {
            continue;
        };
        match &node["children"] {
            Value::Array(children) => stack.extend(children.iter().rev()),
            // Python iter_nodes skips characters and mapping keys.
            Value::String(_) | Value::Object(_) => {}
            other if !PythonJson::truthy(other) => {}
            _ => return None,
        }
        let raw_id = obj.get("id").map(PythonJson::string).unwrap_or_default();
        let node_id = Target::normalize(&raw_id)?;
        if node_id.is_empty() {
            continue;
        }
        let from_name = obj.get("name").map(PythonJson::string).unwrap_or_default();
        for target_id in find_transition_ids(obj)? {
            if target_id == node_id {
                continue;
            }
            let mut edge = Object::new();
            edge.insert("fromNodeId".into(), Value::String(node_id.clone()));
            edge.insert("fromName".into(), Value::String(from_name.clone()));
            edge.insert("toNodeId".into(), Value::String(target_id));
            let row = PythonJson::render(&Value::Object(edge), false, false)?;
            remaining = remaining.checked_sub(row.len() + 1)?;
            rows.push(row);
        }
    }

    Some(serde_json::json!({
        "edges_json": format!("[{}]", rows.join(","))
    }))
}

#[cfg(test)]
#[path = "figma_flow_tree_tests.rs"]
mod tests;
