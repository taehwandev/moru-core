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

struct Representative<'a> {
    usage: usize,
    size: usize,
    node: &'a Value,
}

fn collect_instances<'a>(
    node: &'a Value,
    included: Option<&HashSet<&str>>,
    seen: &mut HashSet<String>,
    instances: &mut BTreeMap<String, Representative<'a>>,
    depth: usize,
) -> Option<usize> {
    if depth > 128 {
        return None;
    }
    if !node.is_object() {
        return Some(0);
    }
    let id = Target::offline_id(&node.get("id").map(PythonJson::string).unwrap_or_default())?;
    let duplicate = !id.is_empty() && !seen.insert(id.clone());
    if included.is_some_and(|ids| !ids.contains(id.as_str())) {
        return Some(0);
    }
    // Claim IDs in preorder but score each subtree only once, on return.
    // Duplicate instances still contribute to the enclosing subtree size.
    let mut size = 1usize;
    if PythonJson::truthy(&node["children"]) {
        for child in blueprint_children(&node["children"])? {
            size += collect_instances(child, included, seen, instances, depth + 1)?;
        }
    }
    if !duplicate && node["type"].as_str() == Some("INSTANCE") {
        if let Some(component) = node["componentId"].as_str().filter(|s| !s.is_empty()) {
            let best = instances
                .entry(Target::offline_id(component)?)
                .or_insert(Representative {
                    usage: 0,
                    size: 0,
                    node,
                });
            best.usage += 1;
            // Equal sizes cannot be ancestors. Their return order is input order.
            if size > best.size {
                best.size = size;
                best.node = node;
            }
        }
    }
    Some(size)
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

fn blueprint_roots(forest: &Value) -> Option<Vec<Value>> {
    use super::layout_nodes::forest::restore;
    let (templates, content) = match (
        forest.get("blueprintTemplates"),
        forest.get("contentTemplates"),
    ) {
        (Some(rows), None) => (rows.as_array()?, false),
        (None, Some(rows)) => (rows.as_array()?, true),
        (None, None) => return restore(forest),
        _ => return None,
    };
    let records = forest["preorder"].as_array()?;
    let width = if content { 6 } else { 4 };
    if forest.as_object()?.len() != 3
        || records.len() > 32000 / width
        || templates.len() >= records.len()
    {
        return None;
    }
    // Preserve the ordinary forest decoder's topology and depth checks.
    // Charge every occurrence before copying any shared fields into a node.
    let mut remaining = 1024 * 1024_usize;
    let mut costs = Vec::new();
    let mut expanded = Vec::new();
    for record in records {
        let [size, Value::Number(Number::Integer(slot)), id, fields @ ..] =
            record.as_array()?.as_slice()
        else {
            return None;
        };
        let index = slot.parse::<usize>().ok()?;
        let template = templates.get(index)?;
        if index == costs.len() {
            if template.get("id").is_some()
                || template.get("children").is_some()
                || (content
                    && (template.get("name").is_some() || template.get("characters").is_some()))
            {
                return None;
            }
            costs.push(PythonJson::render(template, false, false)?.len());
        }
        remaining = remaining.checked_sub(*costs.get(index)?)?;
        let mut node = template.as_object()?.clone();
        match (content, fields) {
            (false, []) => (),
            (true, [Value::String(name), Value::String(text)]) => {
                remaining = remaining.checked_sub(name.len())?.checked_sub(text.len())?;
                node.insert("name".into(), Value::String(name.clone()));
                if node.get("type").and_then(Value::as_str) == Some("TEXT") {
                    node.insert("characters".into(), Value::String(text.clone()));
                }
            }
            _ => return None,
        }
        node.insert("id".into(), id.clone());
        expanded.push(Value::Array(vec![size.clone(), Value::Object(node)]));
    }
    if costs.len() != templates.len() {
        return None;
    }
    let mut input = Object::new();
    input.insert("roots".into(), forest.get("roots")?.clone());
    input.insert("preorder".into(), Value::Array(expanded));
    restore(&Value::Object(input))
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
    let restored;
    let roots: Vec<_> = match (input.get("documents"), input.get("forest")) {
        (Some(documents), None) => documents
            .as_object()?
            .iter()
            .map(|(_, node)| node)
            .collect(),
        (None, Some(forest)) => {
            restored = blueprint_roots(forest)?;
            restored.iter().collect()
        }
        _ => return None,
    };
    let mut instances = BTreeMap::new();
    let mut seen = HashSet::new();
    for document in roots {
        collect_instances(document, included.as_ref(), &mut seen, &mut instances, 0)?;
    }
    let mut ordered: Vec<_> = instances.into_iter().collect();
    ordered.sort_by_key(|(_, best)| Reverse(best.usage));
    let mut remaining: usize = 1024 * 1024;
    let mut rows = Vec::new();
    for (component_id, best) in ordered {
        let representative = best.node;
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
            Value::Number(Number::Integer(best.usage.to_string())),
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
