//! owner: ordered metric distributions over borrowed original nodes; allowed imports: parent counters, ordered JSON and serde_json;
//! forbidden imports: I/O and providers; callers/tests: standalone metrics and combined layout fixtures;
//! verification: visible first occurrences, individual radii, order and single rounding.
use super::{record, Value, ENUMS, NUMERIC};
use serde_json::Map;

pub(in super::super) fn metrics<'a>(
    nodes: impl Iterator<Item = (&'a Value, usize)> + Clone,
) -> Option<serde_json::Value> {
    let mut result = Map::new();
    for (node, _) in nodes.clone() {
        node.as_object()?;
    }
    for &key in NUMERIC.iter().chain(ENUMS) {
        let samples = nodes.clone().map(|(node, weight)| {
            let radii = (key == "cornerRadius").then(|| &node["rectangleCornerRadii"]);
            (&node[key], radii, weight)
        });
        record(&mut result, key, samples)?;
    }
    Some(serde_json::Value::Object(result))
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn aligned_columns_preserve_rounding_overrides_and_tie_order() {
        let input = json!({"observations":4, "columns":{
            "layoutMode":["Z","A","A","Z"],"itemSpacing":[true,2.675,2.67,4],
            "cornerRadius":[9,2,1,null], "rectangleCornerRadii":[[1,2,1,true],null,null,null]
        }});
        let expected = summarize(&json!([
            {"layoutMode":"Z","itemSpacing":true,"cornerRadius":9,"rectangleCornerRadii":[1,2,1,true]},
            {"layoutMode":"A","itemSpacing":2.675,"cornerRadius":2},
            {"layoutMode":"A","itemSpacing":2.67,"cornerRadius":1},{"layoutMode":"Z","itemSpacing":4}
        ]).to_string()).unwrap();
        let receipt = summarize(&input.to_string()).unwrap();
        assert_eq!(receipt["observations"], 4);
        let text = receipt["metrics_json"].as_str().unwrap();
        assert_eq!(text, expected["metrics"].to_string());
        let columns = json!({"observations":1,"columns":{"rectangleCornerRadii":[[2,2,2,2]]}});
        let receipt = summarize(&columns.to_string()).unwrap();
        let actual: serde_json::Value =
            serde_json::from_str(receipt["metrics_json"].as_str().unwrap()).unwrap();
        assert_eq!(actual["cornerRadius"], json!([{"value":"2","count":4}]));
    }

    #[test]
    fn malformed_columns_do_not_produce_partial_metrics() {
        for columns in [
            json!({}),
            json!({"layoutMode":["A"],"itemSpacing":[]}),
            json!({"unknown":[1]}),
            json!({"cornerRadius":[[0,0,0,0]]}),
            json!({"rectangleCornerRadii":[[1,2,3]]}),
            json!({"rectangleCornerRadii":[[1,2,3,{}]]}),
        ] {
            assert!(summarize(&json!({"observations":1,"columns":columns}).to_string()).is_none());
        }
        let wide = json!({"observations":16000,"columns":{
            "itemSpacing":vec![0;16000],"layoutMode":vec![0;16000]}});
        assert!(summarize(&wide.to_string()).is_none());
    }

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
