//! owner: Figma inventory column decoding; allowed imports: ordered JSON values;
//! forbidden imports: provider, network and filesystem; callers/tests: validation worklists and fixtures;
//! verification: row and column equivalence, malformed input and cumulative limits.
use super::{Number, Object, Value};

fn row(fields: &[&str], flags: &[&str], values: &[Value], mask: usize) -> Option<Value> {
    if values.len() != fields.len() || mask >> flags.len() != 0 {
        return None;
    }
    let mut row = Object::new();
    for (field, value) in fields.iter().zip(values) {
        row.insert((*field).into(), value.clone());
    }
    for (index, field) in flags.iter().enumerate() {
        if mask & (1 << index) != 0 {
            row.insert((*field).into(), Value::Bool(true));
        }
    }
    Some(Value::Object(row))
}

pub(super) fn restore(key: &str, column: &Value, remaining: &mut usize) -> Option<Value> {
    let (fields, flags): (&[&str], &[&str]) = match key {
        "assetCandidates" => (
            &["id"],
            &[
                "assetPath",
                "imageRefs",
                "renderFallbackIds",
                "nearestComponentName",
            ],
        ),
        "assetInventory" => (
            &["dedupKey", "usageCount"],
            &["nameUnclear", "nearestComponentName"],
        ),
        "components" => (
            &["componentId", "usageCount", "instanceNodeIds"],
            &["variantProperties"],
        ),
        _ => return None,
    };
    if let Some(cells) = column.as_array() {
        *remaining = remaining.checked_sub(cells.len())?;
        let mut items = Vec::with_capacity(cells.len());
        for cell in cells {
            if matches!(cell, Value::Null) {
                items.push(Value::Null);
                continue;
            }
            let [values @ .., Value::Number(Number::Integer(bits))] = cell.as_array()?.as_slice()
            else {
                return None;
            };
            items.push(row(fields, flags, values, bits.parse().ok()?)?);
        }
        return Some(Value::Array(items));
    }
    if column.as_object()?.len() != 2 {
        return None;
    }
    let masks = column["masks"].as_str()?;
    let mut operands = column["values"].as_array()?.as_slice();
    *remaining = remaining.checked_sub(masks.len())?;
    let mut items = Vec::with_capacity(masks.len());
    for marker in masks.bytes() {
        let mask = match marker {
            b'-' => {
                items.push(Value::Null);
                continue;
            }
            b'0'..=b'9' => marker - b'0',
            b'a'..=b'f' => marker - b'a' + 10,
            _ => return None,
        };
        let values = operands.get(..fields.len())?;
        operands = &operands[fields.len()..];
        items.push(row(fields, flags, values, mask.into())?);
    }
    operands.is_empty().then_some(Value::Array(items))
}

#[test]
fn dense_columns_reject_invalid_markers_and_unmatched_values() {
    use serde_json::json;
    for bad in [
        json!({"masks":"g", "values":["id",1]}),
        json!({"masks":"4", "values":["id",1]}),
        json!({"masks":"-", "values":["id",1]}),
        json!({"masks":"0", "values":["id"]}),
        json!({"masks":"0", "values":["id",1], "extra":true}),
        json!({"masks":"--", "values":[]}),
    ] {
        let mut budget = 1;
        assert!(restore("assetInventory", &Value::from(bad), &mut budget).is_none());
    }
}
