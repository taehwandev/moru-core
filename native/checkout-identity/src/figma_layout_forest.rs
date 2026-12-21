//! owner: deep Figma layout forest decoding; allowed imports: ordered Python JSON;
//! forbidden imports: IO, providers; callers/tests: layout_nodes and offline forest fixtures;
//! verification: complete preorder, bounded depth, sibling positions and overlap parity.
use crate::python_json::{Number, Value};

fn count(value: &Value) -> Option<usize> {
    let Value::Number(Number::Integer(text)) = value else {
        return None;
    };
    text.parse().ok()
}

fn subtree(records: &mut std::slice::Iter<'_, Value>, depth: usize) -> Option<Value> {
    if depth > super::MAX_DEPTH {
        return None;
    }
    let [size, node] = records.next()?.as_array()?.as_slice() else {
        return None;
    };
    let children = count(size)?;
    if children > records.len() || node.get("children").is_some() {
        return None;
    }
    if children == 0 && matches!(node, Value::Null) {
        return Some(Value::Null);
    }
    let mut row = node.as_object()?.clone();
    if children != 0 {
        // Never reserve the declared count at each nested level.
        let mut rows = Vec::new();
        for _ in 0..children {
            rows.push(subtree(records, depth + 1)?);
        }
        row.insert("children".into(), Value::Array(rows));
    }
    Some(Value::Object(row))
}

pub(in super::super) fn restore(input: &Value) -> Option<Vec<Value>> {
    let mut records = input["preorder"].as_array()?.iter();
    let roots = count(&input["roots"])?;
    if input.as_object()?.len() != 2 || roots == 0 || roots > records.len() || records.len() > 32000
    {
        return None;
    }
    let mut rows = Vec::new();
    for _ in 0..roots {
        rows.push(subtree(&mut records, 0)?);
    }
    records.next().is_none().then_some(rows)
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn preserves_indices_overlaps_and_metric_sources() {
        let child = json!({"id":"2-1","itemSpacing":5});
        let mut request = json!({"sourcePaths":true,"includeMetrics":true,
            "documents":[child,{"id":"1:1","visible":false,"children":[null,child]},
                         {"id":"3:1","itemSpacing":0.002}]});
        let expected = summarize(&request.to_string()).unwrap();
        request["documents"] = json!({"roots":3,"preorder":[
            [0,child],[2,{"id":"1:1","visible":false}],[0,null],[0,child],
            [0,{"id":"3:1","itemSpacing":0.002}]]});
        assert_eq!(summarize(&request.to_string()).unwrap(), expected);
    }

    #[test]
    fn rejects_ambiguous_or_incomplete_trees_and_limits_depth() {
        for records in [
            json!([[1, {}]]),
            json!([[0, {}], [0, {}]]),
            json!([[0,{"children":[]}]]),
            json!([[1, null], [0, {}]]),
            json!([[false, {}]]),
            json!([[-1, {}]]),
        ] {
            assert!(summarize(&json!({"roots":1,"preorder":records}).to_string()).is_none());
        }
        for depth in [128, 129] {
            let mut rows = vec![json!([1, {}]); depth];
            rows.push(json!([0,{"id":"2-1"}]));
            let packet = json!({"roots":1,"preorder":rows});
            let result = summarize(&packet.to_string());
            assert_eq!(result.is_some(), depth == 128);
        }
    }
}
