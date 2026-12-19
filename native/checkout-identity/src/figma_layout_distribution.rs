//! owner: ordered metric distributions over borrowed original nodes; allowed imports: parent counters, ordered JSON and serde_json;
//! forbidden imports: I/O and providers; callers/tests: standalone metrics and combined layout fixtures;
//! verification: visible first occurrences, individual radii, order and single rounding.
use super::{Counter, Value, ENUMS, NUMERIC};
use serde_json::Map;

pub(in super::super) fn metrics(nodes: &[&Value]) -> Option<serde_json::Value> {
    let mut result = Map::new();
    for node in nodes {
        node.as_object()?;
    }
    for &key in NUMERIC.iter().chain(ENUMS) {
        let numeric = NUMERIC.contains(&key);
        let mut counter = Counter::default();
        for &node in nodes {
            if key == "cornerRadius" {
                if let Some(radii) = node["rectangleCornerRadii"]
                    .as_array()
                    .filter(|r| r.len() == 4)
                {
                    for radius in radii {
                        counter.number(radius)?;
                    }
                    continue;
                }
            }
            if numeric {
                counter.number(&node[key])?;
            } else if let Some(value) = node[key].as_str().filter(|v| !v.is_empty()) {
                counter.add(value.to_owned());
            }
        }
        if !counter.counts.is_empty() {
            result.insert(key.into(), counter.rows());
        }
    }
    Some(serde_json::Value::Object(result))
}
