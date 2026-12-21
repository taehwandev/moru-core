//! owner: Figma validation layout input; allowed imports: bound probe and ordered JSON;
//! forbidden imports: file reads, providers; callers/tests: schema and loaded CLI;
//! verification: ordered diagnostics and coverage parity, malformed mask refusal.
use super::FigmaProcess;
use crate::python_json::{Number, Object, PythonJson, Value};
use std::path::Path;

const FIELDS: &[&str] = &[
    "id",
    "type",
    "visible",
    "opacity",
    "effectiveVisible",
    "visibilityReasons",
    "renderedPaints",
    "strokeWeight",
    "absoluteBoundingBox",
    "rotation",
    "absoluteRenderBounds",
    "constraints",
];

pub(super) fn summary(request: &serde_json::Value, root: &Path) -> Option<Value> {
    if request.get("layout_text").is_none() {
        return PythonJson::parse(FigmaProcess::bound_input(request, root, "text")?);
    }
    restore(FigmaProcess::bound_input(request, root, "layout_text")?)
}

fn restore(text: &str) -> Option<Value> {
    if text.len() > 1024 * 1024 {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let [Value::Object(rest), Value::Array(rows)] = input.as_array()?.as_slice() else {
        return None;
    };
    if rest.contains_key("layoutNodes") || rows.is_empty() || rows.len() > 32000 {
        return None;
    }
    let mut remaining = 32000 - rows.len();
    let mut nodes = Vec::with_capacity(rows.len());
    for row in rows {
        if matches!(row, Value::Null) {
            nodes.push(Value::Null);
            continue;
        }
        let cells = row.as_array()?;
        remaining = remaining.checked_sub(cells.len())?;
        let [Value::Number(Number::Integer(bits)), values @ ..] = cells.as_slice() else {
            return None;
        };
        let mask = bits.parse::<usize>().ok()?;
        if mask >> FIELDS.len() != 0 || mask.count_ones() as usize != values.len() {
            return None;
        }
        let mut node = Object::new();
        let mut values = values.iter();
        for (index, key) in FIELDS.iter().enumerate() {
            if mask & (1 << index) != 0 {
                node.insert((*key).into(), values.next()?.clone());
            }
        }
        nodes.push(Value::Object(node));
    }
    let mut summary = rest.clone();
    summary.insert("layoutNodes".into(), Value::Array(nodes));
    Some(Value::Object(summary))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::figma_validation::FigmaValidation;
    use serde_json::json;

    #[test]
    fn strict_errors_and_coverage_keep_all_layout_observations() {
        let rest = json!({"schemaVersion":4,"implementationInventory":{
            "renderedNodeIds":["1:1"],"excludedNodes":[]}});
        let paints = json!({"fills":[{"type":"SOLID","hex":"bad"}]});
        let mut original = rest.clone();
        original["layoutNodes"] = json!([{"id":"1:1","type":null,"visible":false,
            "opacity":0,"effectiveVisible":false,"visibilityReasons":["hidden"],
            "renderedPaints":paints,"strokeWeight":-2,"absoluteBoundingBox":{},
            "rotation":0,"absoluteRenderBounds":{},"constraints":false},null,{"id":"2:1"}]);
        let packet = json!([
            rest,
            [
                [
                    4095,
                    "1:1",
                    null,
                    false,
                    0,
                    false,
                    ["hidden"],
                    paints,
                    -2,
                    {},
                    0,
                    {},
                    false
                ],
                null,
                [1, "2:1"]
            ]
        ]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual),
            FigmaValidation::validate(&expected)
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual),
            FigmaProcess::validation_report(&expected)
        );
    }

    #[test]
    fn malformed_rows_never_become_passing_layouts() {
        for row in [
            json!([]),
            json!([true]),
            json!([-1]),
            json!([4096, 0]),
            json!([3, "id"]),
            json!([0, 1]),
        ] {
            assert!(restore(&json!([{}, [row]]).to_string()).is_none());
        }
        assert!(restore(r#"[{"layoutNodes":[]},[[0]]]"#).is_none());
    }
}
