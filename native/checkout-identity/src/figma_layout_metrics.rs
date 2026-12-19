//! owner: ordered Figma layout metric distributions; allowed imports: Python
//! JSON, shared Figma rounding and counters; forbidden imports: filesystem
//! and network; callers/tests: guarded layout metrics probe and offline fixtures.
use super::number::round_number;
use crate::python_json::{PythonJson, Value};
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
    fn add(&mut self, key: String) {
        let position = self.counts.len();
        self.counts.entry(key).or_insert((0, position)).0 += 1;
    }
    fn number(&mut self, v: &Value) -> Option<()> {
        if let Value::Number(value) = v {
            self.add(round_number(value)?.text());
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
    let nodes = input.as_array()?.iter().collect::<Vec<_>>();
    Some(json!({"metrics":distribution::metrics(&nodes)?}))
}

#[path = "figma_layout_distribution.rs"]
pub(super) mod distribution;
