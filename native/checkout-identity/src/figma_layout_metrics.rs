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
    if let Some(columns) = input
        .get("columns")
        .or_else(|| input.get("samples"))
        .or_else(|| input.get("dictionaries"))
    {
        let Value::Number(Number::Integer(count)) = &input["observations"] else {
            return None;
        };
        let count = count.parse::<usize>().ok()?;
        if input.get("dictionaries").is_some() {
            return receipt(dictionary_metrics(columns, count)?, count);
        }
        let sparse = input.get("samples").is_some();
        return receipt(column_metrics(columns, count, sparse)?, count);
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

fn check_sample(value: &Value, radii: bool, remaining: &mut usize) -> Option<()> {
    if let Some(items) = value.as_array() {
        if !radii || items.len() != 4 || items.iter().any(|v| v.is_array() || v.is_object()) {
            return None;
        }
        *remaining = remaining.checked_sub(4)?;
    } else if value.is_object() {
        return None;
    }
    Some(())
}

fn column_metrics(input: &Value, count: usize, sparse: bool) -> Option<serde_json::Value> {
    let columns = input.as_object()?;
    if count == 0 || count > 32000 || columns.is_empty() {
        return None;
    }
    let mut remaining = 32000_usize - 5;
    for (name, column) in columns.iter() {
        let values = column.as_array()?;
        let radii = name == "rectangleCornerRadii";
        if values.is_empty()
            || values.len() > count
            || (!sparse && values.len() != count)
            || !(radii || NUMERIC.contains(&name.as_str()) || ENUMS.contains(&name.as_str()))
        {
            return None;
        }
        remaining = remaining.checked_sub(2)?.checked_sub(values.len())?;
        for value in values {
            check_sample(value, radii, &mut remaining)?;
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
        let Some(column) = values.or(corners) else {
            continue;
        };
        // Missing observations contribute nothing. Individual radii still
        // override a scalar on the same node, in original encounter order.
        if corners.is_some_and(|v| v.len() != column.len()) {
            return None;
        }
        let samples = (0..column.len()).map(|i| {
            let value = values.map_or(&Value::Null, |v| &v[i]);
            (value, corners.map(|v| &v[i]), 1)
        });
        record(&mut result, key, samples)?;
    }
    Some(serde_json::Value::Object(result))
}

fn dictionary_weights(order: &str, size: usize, count: usize) -> Option<Vec<usize>> {
    // A non-hex marker makes older decoders decline one-byte slot references.
    let (order, width) = match order.strip_prefix('!') {
        Some(slots) if size <= 256 => (slots, 2),
        Some(_) => return None,
        None => (order, 4),
    };
    if size == 0 || size > count || order.len() > width * count || order.len() % width != 0 {
        return None;
    }
    let mut weights = Vec::with_capacity(size);
    for chunk in order.as_bytes().chunks_exact(width) {
        if !chunk.iter().all(u8::is_ascii_hexdigit) {
            return None;
        }
        let index = usize::from_str_radix(std::str::from_utf8(chunk).ok()?, 16).ok()?;
        // Dictionary order must match first use, including values that later
        // round into one bin. No unused, skipped or forward slots are valid.
        if index == weights.len() && index < size {
            weights.push(0);
        }
        *weights.get_mut(index)? += 1;
    }
    (weights.len() == size).then_some(weights)
}

fn dictionary_metrics(input: &Value, count: usize) -> Option<serde_json::Value> {
    let columns = input.as_object()?;
    if count == 0
        || columns.is_empty()
        || columns
            .iter()
            .any(|(k, _)| !NUMERIC.contains(&k.as_str()) && !ENUMS.contains(&k.as_str()))
    {
        return None;
    }
    let mut remaining = (32000usize - 5).checked_sub(count)?;
    let mut result = Map::new();
    for &key in NUMERIC.iter().chain(ENUMS) {
        let Some(column) = columns.get(key) else {
            continue;
        };
        let [Value::Array(values), Value::String(order)] = column.as_array()?.as_slice() else {
            return None;
        };
        remaining = remaining.checked_sub(4 + values.len())?;
        let weights = dictionary_weights(order, values.len(), count)?;
        let mut samples = Vec::with_capacity(values.len());
        for (cell, weight) in values.iter().zip(weights) {
            let (value, radii) = if key == "cornerRadius" {
                let [scalar, radii] = cell.as_array()?.as_slice() else {
                    return None;
                };
                remaining = remaining.checked_sub(2)?;
                check_sample(radii, true, &mut remaining)?;
                (scalar, Some(radii))
            } else {
                (cell, None)
            };
            check_sample(value, false, &mut remaining)?;
            samples.push((value, radii, weight));
        }
        record(&mut result, key, samples.into_iter())?;
    }
    Some(serde_json::Value::Object(result))
}

fn receipt(result: serde_json::Value, count: usize) -> Option<serde_json::Value> {
    // The transport wraps the result once more. Leave room for its fixed
    // envelope and account for escaping the JSON string in legacy receipts.
    const LIMIT: usize = 1024 * 1024 - 128;
    let text = serde_json::to_string(&result).ok()?;
    if text.len() <= LIMIT / 2
        || (text.len() <= LIMIT && serde_json::to_vec(&text).ok()?.len() <= LIMIT)
    {
        return Some(json!({"metrics_json":text, "observations":count}));
    }
    // Counter already ordered equal-frequency values by first observation.
    // Encode each consecutive frequency once, without sorting the values again.
    let mut groups = Map::new();
    for (key, rows) in result.as_object()? {
        let mut runs: Vec<(u64, Vec<&str>)> = Vec::new();
        for row in rows.as_array()? {
            let frequency = row["count"].as_u64()?;
            let value = row["value"].as_str()?;
            if runs.last().map(|r| r.0) != Some(frequency) {
                runs.push((frequency, Vec::new()));
            }
            runs.last_mut()?.1.push(value);
        }
        groups.insert(key.clone(), json!(runs));
    }
    let reply = json!({"metric_groups":groups, "observations":count});
    (serde_json::to_vec(&reply).ok()?.len() <= LIMIT).then_some(reply)
}

#[test]
fn oversized_distribution_groups_ties_without_reordering_or_clipping_the_tail() {
    let mut values = vec![8, 9, 8, 9, 3];
    values.extend((0..31500).rev());
    let input = json!({"observations":values.len(),"columns":{"itemSpacing":values}});
    let result = summarize(&input.to_string()).unwrap();
    assert_eq!(result["observations"], 31505);
    let groups = result["metric_groups"]["itemSpacing"].as_array().unwrap();
    assert_eq!(groups.len(), 3);
    assert_eq!(groups[0], json!([3, ["8", "9"]]));
    assert_eq!(groups[1], json!([2, ["3"]]));
    assert_eq!(groups[2][0], 1);
    let singles = groups[2][1].as_array().unwrap();
    assert_eq!(singles.len(), 31497);
    assert_eq!(singles[0], "31499");
    assert_eq!(singles[31496], "0");
    assert!(
        json!({"schema_version":1,"result":result})
            .to_string()
            .len()
            < 1024 * 1024
    );
}

#[path = "figma_layout_distribution.rs"]
pub(super) mod distribution;

#[test]
fn sparse_samples_preserve_corner_precedence_and_first_seen_ties() {
    let samples = json!({"observations":5, "samples":{
        "layoutMode":["V","H"], "itemSpacing":[2.675,true,2.67],
        "cornerRadius":[1,null,9], "rectangleCornerRadii":[null,[2,3,1,true],[3,2,1,2]]
    }});
    let expanded = json!([
        {"layoutMode":"V","cornerRadius":1}, {"itemSpacing":2.675},
        {"layoutMode":"H","rectangleCornerRadii":[2,3,1,true]}, {"itemSpacing":true},
        {"itemSpacing":2.67,"cornerRadius":9,"rectangleCornerRadii":[3,2,1,2]}
    ]);
    let expected = summarize(&expanded.to_string()).unwrap();
    let result = summarize(&samples.to_string()).unwrap();
    assert_eq!(result["observations"], 5);
    assert_eq!(result["metrics_json"], expected["metrics"].to_string());
    for bad in [
        json!({"cornerRadius":[9], "rectangleCornerRadii":[null,null]}),
        json!({"cornerRadius":[1,2], "rectangleCornerRadii":[null]}),
        json!({"layoutMode":[]}),
        json!({"itemSpacing":[1,2,3]}),
        json!({"itemSpacing":[[1,2,3,4]]}),
    ] {
        let packet = json!({"observations":2, "samples":bad});
        assert!(summarize(&packet.to_string()).is_none());
    }
}

#[test]
fn dictionary_columns_match_expanded_counts_and_refuse_malformed_slots() {
    let expanded = json!([
        {"layoutMode":"V","itemSpacing":true,"cornerRadius":9,"rectangleCornerRadii":[2.675,true,1,2.67]},
        {"layoutMode":"H","itemSpacing":2.675,"cornerRadius":9},
        {"layoutMode":"H","itemSpacing":2.67},
        {"layoutMode":"V","cornerRadius":9}]);
    let packet = json!({"observations":4,"dictionaries":{
        "layoutMode":[["V","H"],"0000000100010000"],
        "itemSpacing":[[true,2.675,2.67],"000000010002"],
        "cornerRadius":[[[9,[2.675,true,1,2.67]],[9,null]],"000000010001"]}});
    let expected = summarize(&expanded.to_string()).unwrap();
    let actual = summarize(&packet.to_string()).unwrap();
    assert_eq!(actual["metrics_json"], expected["metrics"].to_string());
    let mut compact = packet.clone();
    compact["dictionaries"]["layoutMode"][1] = json!("!00010100");
    compact["dictionaries"]["cornerRadius"][1] = json!("!000101");
    assert_eq!(summarize(&compact.to_string()).unwrap(), actual);
    for order in [
        "!",
        "!001",
        "!00+1",
        "!000g",
        "!0100",
        "!0002",
        "!00",
        "!0001000100",
        "",
        "000",
        "0000000g",
        "0000+001",
        "00010000",
        "00000002",
        "0000",
        "00000001000000010000",
    ] {
        let mut bad = packet.clone();
        bad["dictionaries"]["layoutMode"][1] = json!(order);
        assert!(summarize(&bad.to_string()).is_none());
    }
    for cell in [
        json!([1, [1, 2, 3]]),
        json!([1, [1, 2, 3, {}]]),
        json!([1, {}]),
        json!([]),
    ] {
        let mut bad = packet.clone();
        bad["dictionaries"]["cornerRadius"][0][0] = cell;
        assert!(summarize(&bad.to_string()).is_none());
    }
    let mut bad = packet;
    bad["observations"] = json!(31990);
    assert!(summarize(&bad.to_string()).is_none());
}

#[test]
fn compact_dictionary_accepts_exactly_one_byte_of_slot_range() {
    let slots = (0..=255).map(|i| format!("{i:02x}")).collect::<String>();
    let encoded = format!("!{slots}");
    assert_eq!(dictionary_weights(&encoded, 256, 256), Some(vec![1; 256]));
    assert_eq!(dictionary_weights(&encoded, 257, 257), None);
}
