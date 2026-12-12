//! owner: decoded workflow document surface-map envelope validation.
//! allowed imports: bounded JSON, collections and the sibling document-set checker.
//! forbidden imports: file reads, Git, processes, network and workflow mutation.
//! callers/tests: workflow_doc_surfaces.py and workflow surface schema tests.
//! verification: object shape, version and Python numeric equality.
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let requested = input.get("inventory");
    let groups = input.get("groups");
    if (requested.is_some() && groups.is_some())
        || input.as_object()?.len() != 1 + usize::from(requested.is_some() || groups.is_some())
    {
        return None;
    }
    let rules = input.get("payload")?;
    let state = match rules.as_object() {
        None => "not_object",
        Some(payload) => match payload.get("schema_version") {
            Some(Value::Bool(true)) => "valid",
            Some(Value::Number(version)) if version.as_f64() == Some(1.0) => "valid",
            _ => "unsupported",
        },
    };
    let mut result = json!({"state": state});
    if state == "valid" {
        if let Some(rows) = requested.and_then(|order| inventory(rules, order)) {
            result["inventory"] = rows;
        }
        if let Some(groups) = groups {
            result["groups"] = expand_groups(rules, groups)?;
        }
    }
    Some(result)
}

// Each admitted rule references its named sets in order, then its direct docs.
// Only referenced sets are sent. Cache filtered positions within this batch.
fn expand_groups(rules: &Value, groups: &Value) -> Option<Value> {
    let sets = rules.get("doc_sets")?.as_object()?;
    let groups = groups.as_array()?;
    if !(2..=1024).contains(&groups.len()) || sets.len() > 1024 {
        return None;
    }
    let mut cached = HashMap::new();
    let mut result = Vec::new();
    let mut budget = 16_384usize;
    let mut bytes = 4 * 1024 * 1024usize;
    for group in groups {
        let [names, direct] = group.as_array()?.as_slice() else {
            return None;
        };
        let names = names.as_array()?;
        budget = budget.checked_sub(names.len())?;
        let mut seen = HashSet::new();
        let mut ordered = Vec::new();
        for (source, name) in names.iter().enumerate() {
            let key = name.as_str()?;
            let Some(items) = sets.get(key) else { continue };
            budget = budget.checked_sub(items.as_array().map_or(0, Vec::len))?;
            let positions = cached
                .entry(key)
                .or_insert_with(|| strings(items).collect::<Vec<_>>());
            for &(i, doc) in positions.iter() {
                bytes = bytes.checked_sub(doc.len())?;
                if seen.insert(doc) {
                    ordered.push([source, i]);
                }
            }
        }
        budget = budget.checked_sub(direct.as_array().map_or(0, Vec::len))?;
        for (i, doc) in strings(direct) {
            if seen.insert(doc) {
                ordered.push([names.len(), i]);
            }
        }
        result.push(ordered);
    }
    Some(json!(result))
}

fn strings(value: &Value) -> impl Iterator<Item = (usize, &str)> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .enumerate()
        .filter_map(|(i, item)| {
            let text = item.as_str()?;
            text.chars()
                .any(|c| !c.is_whitespace() && !matches!(c, '\x1c'..='\x1f'))
                .then_some((i, text))
        })
}

// Coordinates identify the original arrays, before dropping non-rules or
// empty entries. Python retains all path access and label formatting.
fn inventory(rules: &Value, order: &Value) -> Option<Value> {
    let sets = rules["doc_sets"].as_object();
    let names: Vec<_> = sets.into_iter().flat_map(|s| s.keys()).collect();
    if names.len() > 1024 || &json!(names) != order {
        return None;
    }
    let mut docs = Vec::new();
    let mut seen = HashSet::new();
    let mut references = Vec::new();
    let mut positions = Vec::new();
    for (group, key) in [
        "doc_sets",
        "request_intents",
        "path_surfaces",
        "project_signals",
    ]
    .iter()
    .enumerate()
    {
        let rows = rules[*key]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        let count = if group == 0 { names.len() } else { rows.len() };
        if count > 4096 {
            return None;
        }
        for i in 0..count {
            let items = if group == 0 {
                sets?.get(names[i])?
            } else {
                for (j, name) in strings(&rows[i]["doc_sets"]) {
                    if references.len() == 2048 {
                        return None;
                    }
                    references.push(name);
                    positions.push([group, i, j]);
                }
                &rows[i]["docs"]
            };
            for (j, doc) in strings(items) {
                if seen.insert(doc) {
                    if docs.len() == 4096 {
                        return None;
                    }
                    docs.push([group, i, j]);
                }
            }
        }
    }
    let result =
        super::surface_doc_set_refs::validate(&json!({"defined":names,"references":references}))?;
    let unknown = result["unknown"]
        .as_array()?
        .iter()
        .map(|index| positions.get(index.as_u64()? as usize))
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"docs":docs,"unknown":unknown}))
}

#[cfg(test)]
#[path = "workflow_surface_groups_tests.rs"]
mod group_tests;
#[cfg(test)]
#[path = "workflow_surface_inventory_tests.rs"]
mod inventory_tests;
