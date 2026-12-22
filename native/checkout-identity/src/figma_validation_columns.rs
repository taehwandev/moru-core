//! owner: Figma validation column decoding; allowed imports: ordered JSON values;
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
            // Blueprint validation tests the list type, even for empty lists.
            let present = match *field {
                "structure" => Value::Array(Vec::new()),
                _ => Value::Bool(true),
            };
            row.insert((*field).into(), present);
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
        "screens" => (&["id"], &[]),
        "colors" => (&["hex"], &[]),
        "textStyles" => (&["fontSize"], &[]),
        "componentBlueprints" => {
            return dense(&["componentId"], &["structure"], column, remaining).map(Value::Array);
        }
        "gradients" => return gradients(column, remaining),
        "implementationInventory" => return visibility(column, remaining),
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
            if flags.is_empty() {
                items.push(row(fields, flags, cell.as_array()?, 0)?);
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
    dense(fields, flags, column, remaining).map(Value::Array)
}

fn dense(
    fields: &[&str],
    flags: &[&str],
    column: &Value,
    remaining: &mut usize,
) -> Option<Vec<Value>> {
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
    operands.is_empty().then_some(items)
}

fn visibility(column: &Value, remaining: &mut usize) -> Option<Value> {
    if column.as_object()?.len() != 3 {
        return None;
    }
    let rendered = column["rendered"].as_array()?;
    let markers = column["markers"].as_str()?;
    // A reason marker and a row terminator each cost one observation.
    *remaining = remaining
        .checked_sub(rendered.len())?
        .checked_sub(markers.len())?;
    let mut ids = column["ids"].as_array()?.iter();
    let mut excluded = Vec::new();
    let mut reasons = Vec::new();
    for marker in markers.bytes() {
        match marker {
            b'1' => reasons.push(Value::String("+".into())),
            b'0' => reasons.push(Value::String(String::new())),
            b'x' => reasons.push(Value::Null),
            b'-' if reasons.is_empty() => excluded.push(Value::Null),
            kind => {
                let value = match kind {
                    b'.' => Value::Array(std::mem::take(&mut reasons)),
                    b'n' if reasons.is_empty() => Value::Null,
                    b'f' if reasons.is_empty() => Value::Bool(false),
                    _ => return None,
                };
                let mut item = Object::new();
                item.insert("id".into(), ids.next()?.clone());
                item.insert("reasons".into(), value);
                excluded.push(Value::Object(item));
            }
        }
    }
    if ids.next().is_some() || !reasons.is_empty() {
        return None;
    }
    let mut inventory = Object::new();
    inventory.insert("renderedNodeIds".into(), Value::Array(rendered.clone()));
    inventory.insert("excludedNodes".into(), Value::Array(excluded));
    Some(Value::Object(inventory))
}

fn gradients(column: &Value, remaining: &mut usize) -> Option<Value> {
    if column.as_object()?.len() != 2 {
        return None;
    }
    let widths = column["widths"].as_array()?;
    *remaining = remaining.checked_sub(widths.len())?;
    let mut positions = dense(&["position"], &[], &column["positions"], remaining)?.into_iter();
    let mut groups = Vec::with_capacity(widths.len());
    for width in widths {
        let stops = match width {
            Value::Null => {
                groups.push(Value::Null);
                continue;
            }
            Value::Bool(false) => Value::Null,
            Value::Number(Number::Integer(size)) => {
                let count = size.parse::<usize>().ok()?;
                if count > positions.len() {
                    return None;
                }
                Value::Array(positions.by_ref().take(count).collect())
            }
            _ => return None,
        };
        let mut group = Object::new();
        group.insert("stops".into(), stops);
        groups.push(Value::Object(group));
    }
    positions.next().is_none().then_some(Value::Array(groups))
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
