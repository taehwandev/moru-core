//! owner: ordered metric distributions over borrowed original nodes; allowed imports: parent counters, ordered JSON and serde_json;
//! forbidden imports: I/O and providers; callers/tests: standalone metrics and combined layout fixtures;
//! verification: visible first occurrences, individual radii, order and single rounding.
use super::{Counter, Value, ENUMS, NUMERIC};
use serde_json::Map;

pub(in super::super) fn metrics<'a>(
    nodes: impl Iterator<Item = (&'a Value, usize)> + Clone,
) -> Option<serde_json::Value> {
    let mut result = Map::new();
    for (node, _) in nodes.clone() {
        node.as_object()?;
    }
    for &key in NUMERIC.iter().chain(ENUMS) {
        let numeric = NUMERIC.contains(&key);
        let mut counter = Counter::default();
        for (node, weight) in nodes.clone() {
            if key == "cornerRadius" {
                if let Some(radii) = node["rectangleCornerRadii"]
                    .as_array()
                    .filter(|r| r.len() == 4)
                {
                    for radius in radii {
                        counter.number(radius, weight)?;
                    }
                    continue;
                }
            }
            if numeric {
                counter.number(&node[key], weight)?;
            } else if let Some(value) = node[key].as_str().filter(|v| !v.is_empty()) {
                counter.add(value.to_owned(), weight);
            }
        }
        if !counter.counts.is_empty() {
            result.insert(key.into(), counter.rows());
        }
    }
    Some(serde_json::Value::Object(result))
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn repeated_templates_match_expansion_for_rounding_radii_and_ties() {
        let a = json!({"itemSpacing":2.675,"layoutMode":"Z","cornerRadius":9,
                       "rectangleCornerRadii":[1,2,1,true]});
        let b = json!({"itemSpacing":4,"layoutMode":"A","cornerRadius":2});
        let c = json!({"itemSpacing":2.67,"layoutMode":"Z","cornerRadius":1});
        let expanded = summarize(&json!([a, b, b, c, a, b]).to_string()).unwrap();
        let packet = json!({"templates":[a,b,c],"order":[0,1,1,2,0,1]});
        let receipt = summarize(&packet.to_string()).unwrap();
        let metrics: serde_json::Value =
            serde_json::from_str(receipt["metrics_json"].as_str().unwrap()).unwrap();
        assert_eq!(receipt["observations"], 6);
        assert_eq!(metrics, expanded["metrics"]);
        assert_eq!(metrics["cornerRadius"][0], json!({"value":"1","count":5}));
        assert_eq!(metrics["layoutMode"][0]["value"], "Z");
    }

    #[test]
    fn rejects_unused_forward_and_ill_typed_templates() {
        for order in [
            json!([0, 0, 0]),
            json!([1, 0, 1]),
            json!([0, 1, 2]),
            json!([0, 1, true]),
            json!([0, 1, -1]),
            json!([0, 1, 1.0]),
        ] {
            let packet = json!({"templates":[{},{}],"order":order});
            assert!(summarize(&packet.to_string()).is_none());
        }
    }
}
