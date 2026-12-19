//! owner: component blueprint structure extraction; allowed imports: pure JSON,
//! paint rounding, node IDs, text strip and collections; forbidden imports: I/O
//! and providers; callers/tests: FigmaProcess and blueprint parity fixtures;
//! verification: representative selection, nested-instance stop, limits, order.
use super::{paint::Paint, target::Target};
use crate::{
    python_json::{Number, Object, PythonJson, Value},
    text::Text,
};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, HashMap, HashSet},
};

fn blueprint_children(value: &Value) -> Option<&[Value]> {
    // Python iterates characters or mapping keys, which cannot be node dictionaries.
    if value.as_str().is_some() || value.is_object() {
        return Some(&[]);
    }
    Some(value.as_array()?.as_slice())
}

fn collect_instances<'a>(
    node: &'a Value,
    included: Option<&HashSet<&str>>,
    seen: &mut HashSet<String>,
    instances: &mut BTreeMap<String, Vec<&'a Value>>,
    depth: usize,
) -> Option<()> {
    if depth > 128 {
        return None;
    }
    if !node.is_object() {
        return Some(());
    }
    let id = Target::offline_id(&node.get("id").map(PythonJson::string).unwrap_or_default())?;
    let duplicate = !id.is_empty() && !seen.insert(id.clone());
    if included.is_some_and(|ids| !ids.contains(id.as_str())) {
        return Some(());
    }
    if !duplicate && node["type"].as_str() == Some("INSTANCE") {
        if let Some(component) = node["componentId"].as_str().filter(|s| !s.is_empty()) {
            instances
                .entry(Target::offline_id(component)?)
                .or_default()
                .push(node);
        }
    }
    if PythonJson::truthy(&node["children"]) {
        for child in blueprint_children(&node["children"])? {
            collect_instances(child, included, seen, instances, depth + 1)?;
        }
    }
    Some(())
}

fn descendant_count(root: &Value, included: Option<&HashSet<&str>>) -> Option<usize> {
    let mut count = 0usize;
    let mut stack = vec![(root, 0usize)];
    while let Some((node, depth)) = stack.pop() {
        if depth > 128 {
            return None;
        }
        count += 1;
        if PythonJson::truthy(&node["children"]) {
            for child in blueprint_children(&node["children"])? {
                if !child.is_object() {
                    continue;
                }
                if let Some(ids) = included {
                    let id = Target::offline_id(
                        &child.get("id").map(PythonJson::string).unwrap_or_default(),
                    )?;
                    if !ids.contains(id.as_str()) {
                        continue;
                    }
                }
                stack.push((child, depth + 1));
            }
        }
    }
    Some(count)
}

fn emit_structure(
    node: &Value,
    depth: usize,
    max_nodes: usize,
    included: Option<&HashSet<&str>>,
    dedup: &HashMap<&str, &Value>,
    out: &mut Vec<Value>,
) -> Option<()> {
    if depth > 128 {
        return None;
    }
    if out.len() >= max_nodes {
        return Some(());
    }
    let id = Target::offline_id(&node.get("id").map(PythonJson::string).unwrap_or_default())?;
    if included.is_some_and(|ids| !ids.contains(id.as_str())) {
        return Some(());
    }
    let bounds = &node["absoluteBoundingBox"];
    if PythonJson::truthy(bounds) {
        bounds.as_object()?;
    }
    let mut item = Object::new();
    item.insert(
        "name".into(),
        node.get("name")
            .cloned()
            .unwrap_or_else(|| Value::String(String::new())),
    );
    item.insert(
        "type".into(),
        node.get("type")
            .cloned()
            .unwrap_or_else(|| Value::String(String::new())),
    );
    item.insert(
        "depth".into(),
        Value::Number(Number::Integer(depth.to_string())),
    );
    if let Some(w) = bounds.get("width").filter(|v| !matches!(v, Value::Null)) {
        item.insert("w".into(), Paint::rounded(w)?);
    }
    if let Some(h) = bounds.get("height").filter(|v| !matches!(v, Value::Null)) {
        item.insert("h".into(), Paint::rounded(h)?);
    }
    let nested = node["type"].as_str() == Some("INSTANCE")
        && node["componentId"].as_str().is_some_and(|s| !s.is_empty());
    if nested {
        item.insert(
            "componentId".into(),
            Value::String(Target::offline_id(node["componentId"].as_str()?)?),
        );
    }
    if let Some(key) = dedup.get(id.as_str()).filter(|v| PythonJson::truthy(v)) {
        item.insert("assetDedupKey".into(), (*key).clone());
    }
    if node["type"].as_str() == Some("TEXT") {
        let raw = node
            .get("characters")
            .map(PythonJson::string)
            .unwrap_or_default()
            .replace('\n', " ");
        let trimmed = Text::py_strip(&raw);
        if !trimmed.is_empty() {
            item.insert(
                "text".into(),
                Value::String(trimmed.chars().take(40).collect()),
            );
        }
    }
    out.push(Value::Object(item));
    if !nested && PythonJson::truthy(&node["children"]) {
        for child in blueprint_children(&node["children"])? {
            if child.is_object() {
                emit_structure(child, depth + 1, max_nodes, included, dedup, out)?;
            }
        }
    }
    Some(())
}

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    let input = PythonJson::parse(text)?;
    let max_nodes = match &input["max_nodes"] {
        Value::Number(Number::Integer(digits)) => digits.parse::<i64>().ok()?.max(0) as usize,
        _ => return None,
    };
    let dedup: HashMap<&str, &Value> = match &input["asset_dedup_by_id"] {
        Value::Null => HashMap::new(),
        Value::Array(pairs) => {
            let mut by_id = HashMap::new();
            for pair in pairs {
                let [id, key] = pair.as_array()?.as_slice() else {
                    return None;
                };
                if PythonJson::truthy(id) && PythonJson::truthy(key) {
                    key.as_str()?;
                    by_id.insert(id.as_str()?, key);
                }
            }
            by_id
        }
        value => value
            .as_object()?
            .iter()
            .map(|(k, v)| (k.as_str(), v))
            .collect(),
    };
    let included = match &input["included"] {
        Value::Null => None,
        value => Some(
            value
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<HashSet<_>>>()?,
        ),
    };
    let mut catalog = HashMap::new();
    for entry in input["components"].as_array()? {
        catalog.insert(entry.as_object()?.get("componentId")?.as_str()?, entry);
    }
    let mut instances = BTreeMap::new();
    let mut seen = HashSet::new();
    for (_, document) in input["documents"].as_object()?.iter() {
        collect_instances(document, included.as_ref(), &mut seen, &mut instances, 0)?;
    }
    let mut ordered: Vec<_> = instances.into_iter().collect();
    ordered.sort_by_key(|(_, nodes)| Reverse(nodes.len()));
    let mut remaining: usize = 1024 * 1024;
    let mut rows = Vec::new();
    for (component_id, nodes) in ordered {
        let mut representative = nodes[0];
        let mut best = descendant_count(representative, included.as_ref())?;
        for &candidate in &nodes[1..] {
            let count = descendant_count(candidate, included.as_ref())?;
            if count > best {
                best = count;
                representative = candidate;
            }
        }
        let mut structure = Vec::new();
        if PythonJson::truthy(&representative["children"]) {
            for child in blueprint_children(&representative["children"])? {
                if child.is_object() {
                    emit_structure(
                        child,
                        1,
                        max_nodes,
                        included.as_ref(),
                        &dedup,
                        &mut structure,
                    )?;
                }
            }
        }
        if structure.is_empty() {
            continue;
        }
        let cat = catalog
            .get(component_id.as_str())
            .copied()
            .unwrap_or(&Value::Null);
        let name = if PythonJson::truthy(&cat["componentSetName"]) {
            cat["componentSetName"].clone()
        } else if PythonJson::truthy(&cat["name"]) {
            cat["name"].clone()
        } else {
            representative
                .get("name")
                .cloned()
                .unwrap_or_else(|| Value::String(String::new()))
        };
        let mut bp = Object::new();
        bp.insert("componentId".into(), Value::String(component_id));
        bp.insert("name".into(), name);
        bp.insert(
            "usageCount".into(),
            Value::Number(Number::Integer(nodes.len().to_string())),
        );
        let rep_id = Target::offline_id(
            &representative
                .get("id")
                .map(PythonJson::string)
                .unwrap_or_default(),
        )?;
        bp.insert("representativeInstanceId".into(), Value::String(rep_id));
        bp.insert("structure".into(), Value::Array(structure));
        let bounds = &representative["absoluteBoundingBox"];
        if PythonJson::truthy(bounds) {
            bounds.as_object()?;
            if let (Some(w), Some(h)) = (
                bounds.get("width").filter(|v| !matches!(v, Value::Null)),
                bounds.get("height").filter(|v| !matches!(v, Value::Null)),
            ) {
                let mut size = Object::new();
                size.insert("w".into(), Paint::rounded(w)?);
                size.insert("h".into(), Paint::rounded(h)?);
                bp.insert("size".into(), Value::Object(size));
            }
        }
        if PythonJson::truthy(&cat["componentSetName"]) {
            bp.insert("componentSetName".into(), cat["componentSetName"].clone());
        }
        if PythonJson::truthy(&cat["variantProperties"]) {
            bp.insert("variantProperties".into(), cat["variantProperties"].clone());
        }
        let row = PythonJson::render(&Value::Object(bp), false, false)?;
        remaining = remaining.checked_sub(row.len() + 1)?;
        rows.push(row);
    }
    Some(serde_json::json!({"rows_json": format!("[{}]", rows.join(","))}))
}

#[cfg(test)]
#[path = "figma_component_blueprints_tests.rs"]
mod tests;
