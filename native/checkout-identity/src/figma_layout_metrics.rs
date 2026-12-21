//! owner: ordered Figma layout metric distributions; allowed imports: Python
//! JSON, shared Figma rounding and counters; forbidden imports: filesystem
//! and network; callers/tests: guarded layout metrics probe and offline fixtures.
use super::number::round_number;
use crate::python_json::{Number, PythonJson, Value};
use serde_json::{json, Map};
use std::{cmp::Reverse, collections::HashMap};

const NUMERIC: &[&str] = &[
    "itemSpacing",
    "counterAxisSpacing",
    "paddingTop",
    "paddingRight",
    "paddingBottom",
    "paddingLeft",
    "cornerRadius",
    "minWidth",
    "maxWidth",
    "minHeight",
    "maxHeight",
];
const ENUMS: &[&str] = &[
    "layoutMode",
    "primaryAxisAlignItems",
    "counterAxisAlignItems",
    "counterAxisAlignContent",
    "layoutWrap",
    "primaryAxisSizingMode",
    "counterAxisSizingMode",
    "layoutPositioning",
];

#[derive(Default)]
struct Counter {
    // Equal counts retain the order of the first observation.
    counts: HashMap<String, (usize, usize)>,
}
impl Counter {
    fn add(&mut self, key: String, weight: usize) {
        let position = self.counts.len();
        self.counts.entry(key).or_insert((0, position)).0 += weight;
    }
    fn number(&mut self, v: &Value, weight: usize) -> Option<()> {
        if let Value::Number(value) = v {
            self.add(round_number(value)?.text(), weight);
        }
        Some(())
    }
    fn rows(self) -> serde_json::Value {
        let mut counts = self.counts.into_iter().collect::<Vec<_>>();
        counts.sort_unstable_by_key(|(_, (count, position))| (Reverse(*count), *position));
        serde_json::Value::Array(
            counts
                .into_iter()
                .map(|(value, (count, _))| json!({"value":value,"count":count}))
                .collect(),
        )
    }
}
pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    if input.is_object() {
        return batch(&input);
    }
    let nodes = input.as_array()?.iter().map(|node| (node, 1));
    Some(json!({"metrics":distribution::metrics(nodes)?}))
}

fn batch(input: &Value) -> Option<serde_json::Value> {
    if input.as_object()?.len() != 2 {
        return None;
    }
    if let Some(columns) = input.get("columns") {
        let Value::Number(Number::Integer(count)) = &input["observations"] else {
            return None;
        };
        let count = count.parse::<usize>().ok()?;
        return receipt(column_metrics(columns, count)?, count);
    }
    let templates = input["templates"].as_array()?;
    let order = input["order"].as_array()?;
    if order.len() > 32000 || templates.len() >= order.len() {
        return None;
    }
    // Only earlier templates may recur. First observation order breaks ties
    // even when several templates round into the same metric value.
    let mut counts = Vec::new();
    for index in order {
        let Value::Number(Number::Integer(text)) = index else {
            return None;
        };
        let position = text.parse::<usize>().ok()?;
        if position == counts.len() && position < templates.len() {
            counts.push(0);
        }
        *counts.get_mut(position)? += 1;
    }
    if counts.len() != templates.len() {
        return None;
    }
    let result = distribution::metrics(templates.iter().zip(counts.iter().copied()))?;
    receipt(result, order.len())
}

fn record<'a>(
    result: &mut Map<String, serde_json::Value>,
    key: &str,
    samples: impl Iterator<Item = (&'a Value, Option<&'a Value>, usize)>,
) -> Option<()> {
    let numeric = NUMERIC.contains(&key);
    let mut counter = Counter::default();
    for (value, radii, weight) in samples {
        if let Some(radii) = radii.and_then(Value::as_array).filter(|r| r.len() == 4) {
            for radius in radii {
                counter.number(radius, weight)?;
            }
        } else if numeric {
            counter.number(value, weight)?;
        } else if let Some(value) = value.as_str().filter(|v| !v.is_empty()) {
            counter.add(value.to_owned(), weight);
        }
    }
    if !counter.counts.is_empty() {
        result.insert(key.into(), counter.rows());
    }
    Some(())
}

fn column_metrics(input: &Value, count: usize) -> Option<serde_json::Value> {
    let columns = input.as_object()?;
    if count == 0 || columns.is_empty() {
        return None;
    }
    let mut remaining = 32000_usize - 5;
    for (name, column) in columns.iter() {
        let values = column.as_array()?;
        let radii = name == "rectangleCornerRadii";
        if values.len() != count
            || !(radii || NUMERIC.contains(&name.as_str()) || ENUMS.contains(&name.as_str()))
        {
            return None;
        }
        remaining = remaining.checked_sub(2)?.checked_sub(count)?;
        for value in values {
            if let Some(items) = value.as_array() {
                if !radii || items.len() != 4 || items.iter().any(|v| v.is_array() || v.is_object())
                {
                    return None;
                }
                remaining = remaining.checked_sub(4)?;
            } else if value.is_object() {
                return None;
            }
        }
    }
    // Borrow each column directly. Scan in schema order and preserve first
    // occurrence ties without constructing another array of node objects.
    let mut result = Map::new();
    for &key in NUMERIC.iter().chain(ENUMS) {
        let values = input[key].as_array();
        let corners = (key == "cornerRadius")
            .then(|| input["rectangleCornerRadii"].as_array())
            .flatten();
        if values.is_none() && corners.is_none() {
            continue;
        }
        let samples = (0..count).map(|i| {
            let value = values.map_or(&Value::Null, |v| &v[i]);
            (value, corners.map(|v| &v[i]), 1)
        });
        record(&mut result, key, samples)?;
    }
    Some(serde_json::Value::Object(result))
}

fn receipt(result: serde_json::Value, count: usize) -> Option<serde_json::Value> {
    Some(json!({"metrics_json":serde_json::to_string(&result).ok()?,
                "observations":count}))
}

#[path = "figma_layout_distribution.rs"]
pub(super) mod distribution;
