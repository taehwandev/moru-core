//! owner: ordered Figma layout metric distributions; allowed imports: Python
//! JSON, shared Figma rounding and counters; forbidden imports: filesystem
//! and network; callers/tests: guarded layout metrics probe and offline fixtures.
use super::number::round_number;
use crate::python_json::{Number, PythonJson, Value};
use serde_json::json;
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
    let templates = input["templates"].as_array()?;
    let order = input["order"].as_array()?;
    if input.as_object()?.len() != 2 || order.len() > 32000 || templates.len() >= order.len() {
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
    Some(json!({"metrics_json":serde_json::to_string(&result).ok()?,
                "observations":order.len()}))
}

#[path = "figma_layout_distribution.rs"]
pub(super) mod distribution;
