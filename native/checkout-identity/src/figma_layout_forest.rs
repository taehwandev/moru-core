//! owner: deep and wide Figma layout forest decoding; allowed imports: ordered Python JSON;
//! forbidden imports: IO, providers; callers/tests: layout_nodes and offline forest fixtures;
//! verification: complete preorder, bounded depth, sibling positions and overlap parity.
use crate::python_json::{Number, Object, Value};
use std::collections::HashSet;

fn count(value: &Value) -> Option<usize> {
    let Value::Number(Number::Integer(text)) = value else {
        return None;
    };
    text.parse().ok()
}

fn field_sets<'a>(input: &'a Value, records: &[Value]) -> Option<Vec<Vec<&'a str>>> {
    let shapes = input["shapes"].as_array()?;
    if shapes.is_empty() || shapes.len() > records.len() {
        return None;
    }
    // Bound both the number and length of keys expanded from shared names.
    // The three consumers project layout, blueprint and asset ancestry fields.
    let mut remaining = 32000_usize - 7;
    for record in records {
        remaining = remaining.checked_sub(1 + record.as_array()?.len())?;
    }
    let mut fields = Vec::new();
    for shape in shapes {
        let names = shape.as_array()?;
        remaining = remaining.checked_sub(1 + names.len())?;
        let mut seen = HashSet::new();
        let mut keys = Vec::new();
        for name in names {
            let key = name.as_str()?;
            if !seen.insert(key)
                || !(super::FIELDS.contains(&key)
                    || matches!(
                        key,
                        "id" | "name"
                            | "type"
                            | "absoluteBoundingBox"
                            | "absoluteRenderBounds"
                            | "componentId"
                            | "componentProperties"
                            | "background"
                            | "backgroundColor"
                            | "fills"
                            | "strokes"
                            | "characters"
                    ))
            {
                return None;
            }
            keys.push(key);
        }
        fields.push(keys);
    }
    Some(fields)
}

fn subtree(
    records: &mut std::slice::Iter<'_, Value>,
    depth: usize,
    shapes: &[Vec<&str>],
) -> Option<Value> {
    if depth > super::MAX_DEPTH {
        return None;
    }
    let [size, node, values @ ..] = records.next()?.as_array()?.as_slice() else {
        return None;
    };
    let children = count(size)?;
    if children > records.len() || node.get("children").is_some() {
        return None;
    }
    if children == 0 && matches!(node, Value::Null) && values.is_empty() {
        return Some(Value::Null);
    }
    let mut row = if shapes.is_empty() {
        if !values.is_empty() {
            return None;
        }
        node.as_object()?.clone()
    } else {
        let keys = shapes.get(count(node)?)?;
        if keys.len() != values.len() {
            return None;
        }
        let mut row = Object::new();
        for (&key, value) in keys.iter().zip(values) {
            row.insert(key.to_owned(), value.clone());
        }
        row
    };
    if children != 0 {
        // Never reserve the declared count at each nested level.
        let mut rows = Vec::new();
        for _ in 0..children {
            rows.push(subtree(records, depth + 1, shapes)?);
        }
        row.insert("children".into(), Value::Array(rows));
    }
    Some(Value::Object(row))
}

pub(in super::super) fn restore(input: &Value) -> Option<Vec<Value>> {
    let mut records = input["preorder"].as_array()?.iter();
    let roots = count(&input["roots"])?;
    if roots == 0 || roots > records.len() || records.len() > 32000 {
        return None;
    }
    let shapes = match input.as_object()?.len() {
        2 => Vec::new(),
        3 => field_sets(input, records.as_slice())?,
        _ => return None,
    };
    let mut rows = Vec::new();
    for _ in 0..roots {
        rows.push(subtree(&mut records, 0, &shapes)?);
    }
    records.next().is_none().then_some(rows)
}

#[cfg(test)]
mod tests {
    use super::super::summarize;
    use serde_json::json;

    #[test]
    fn shared_fields_preserve_nested_data_positions_and_hidden_overlaps() {
        let child = json!({"id":"2-1","itemSpacing":2.675,"constraints":{"horizontal":"LEFT"}});
        let mut request = json!({"sourcePaths":true,"includeMetrics":true,
            "documents":[{"id":"1:1","children":[null,child]},
                {"id":"1:2","visible":false,"children":[child]},
                {"id":"3:1","itemSpacing":0.002,"constraints":null}]});
        let expected = summarize(&request.to_string()).unwrap();
        request["documents"] = json!({"roots":3,
            "shapes":[["id"],["id","itemSpacing","constraints"],["id","visible"]],
            "preorder":[[2,0,"1:1"],[0,null],[0,1,"2-1",2.675,{"horizontal":"LEFT"}],
                [1,2,"1:2",false],[0,1,"2-1",2.675,{"horizontal":"LEFT"}],[0,1,"3:1",0.002,null]]});
        assert_eq!(summarize(&request.to_string()).unwrap(), expected);
    }

    #[test]
    fn rejects_unknown_duplicate_or_misaligned_fields() {
        for (shape, row) in [
            (json!(["id", "id"]), json!([0, 0, "a", "b"])),
            (json!(["children"]), json!([0, 0, []])),
            (json!(["unrecognized"]), json!([0, 0, "a"])),
            (json!(["id"]), json!([0, true, "a"])),
            (json!(["id"]), json!([0, 1, "a"])),
            (json!(["id"]), json!([0, 0])),
            (json!(["id"]), json!([0, 0, "a", null])),
            (json!(["id"]), json!([0, null, "a"])),
        ] {
            let packet = json!({"roots":1,"shapes":[shape],"preorder":[row]});
            assert!(summarize(&packet.to_string()).is_none());
        }
        let packet = json!({"roots":8000,"shapes":[["id"]],"preorder":vec![json!([0,0,"a"]);8000]});
        assert!(summarize(&packet.to_string()).is_none());
    }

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
