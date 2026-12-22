//! owner: Figma validation layout and worklist input; allowed imports: bound probe and ordered JSON;
//! forbidden imports: file reads, providers; callers/tests: schema and loaded CLI;
//! verification: ordered diagnostics and coverage parity, malformed mask refusal.
use super::FigmaProcess;
use crate::python_json::{Number, Object, PythonJson, Value};
use std::borrow::Cow;
use std::path::Path;

#[path = "figma_validation_columns.rs"]
mod columns;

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
    let [Value::Object(rest), layout, extra @ ..] = input.as_array()?.as_slice() else {
        return None;
    };
    if rest.contains_key("layoutNodes") {
        return None;
    }
    let mut remaining = 32000usize;
    let sections = match extra {
        [] => None,
        [Value::Object(columns)] if !columns.is_empty() => Some(columns),
        _ => return None,
    };
    let nodes = match layout {
        Value::Object(_) => shaped_layout(layout, &mut remaining)?,
        Value::Array(rows) if !rows.is_empty() || sections.is_some() => {
            let compact = sections.is_some_and(|s| s.contains_key("implementationInventory"));
            masked_layout(rows, compact, &mut remaining)?
        }
        _ => return None,
    };
    let mut summary = rest.clone();
    summary.insert("layoutNodes".into(), Value::Array(nodes));
    if let Some(columns) = sections {
        for (key, column) in columns.iter() {
            if summary.contains_key(key) {
                return None;
            }
            summary.insert(key.clone(), worklist(key, column, &mut remaining)?);
        }
    }
    Some(Value::Object(summary))
}

fn masked_layout(
    rows: &[Value],
    compact_reasons: bool,
    remaining: &mut usize,
) -> Option<Vec<Value>> {
    *remaining = remaining.checked_sub(rows.len())?;
    let mut nodes = Vec::with_capacity(rows.len());
    for row in rows {
        if matches!(row, Value::Null) {
            nodes.push(Value::Null);
            continue;
        }
        let cells = row.as_array()?;
        *remaining = remaining.checked_sub(cells.len())?;
        let [Value::Number(Number::Integer(bits)), values @ ..] = cells.as_slice() else {
            return None;
        };
        let bits = bits.parse::<usize>().ok()?;
        nodes.push(layout_node(bits, values, compact_reasons, remaining)?);
    }
    Some(nodes)
}

fn shaped_layout(batch: &Value, remaining: &mut usize) -> Option<Vec<Value>> {
    if batch.as_object()?.len() != 3 {
        return None;
    }
    let mixed = batch.get("idCells").is_some();
    let ids = batch[if mixed { "idCells" } else { "ids" }].as_array()?;
    let order = batch["order"].as_array()?;
    let compact = batch.get("observations").is_some();
    let shapes = batch[if compact { "observations" } else { "shapes" }].as_array()?;
    *remaining = remaining.checked_sub(ids.len() + order.len() + shapes.len())?;
    if ids.len() != order.len() || shapes.len() >= ids.len() {
        return None;
    }
    // Charge repeated JSON before cloning, even for a tiny packet referencing
    // a single large paint stack many times.
    let mut templates = Vec::with_capacity(shapes.len());
    for shape in shapes {
        let mut budget = *remaining;
        let decoded = decode_shape(shape, compact, &mut budget)?;
        let width = PythonJson::render(&decoded, false, true)?.len();
        templates.push((decoded, width, *remaining - budget));
    }
    let mut bytes = 1024usize * 1024;
    let mut nodes = Vec::with_capacity(ids.len());
    let mut next = 0;
    for (id, slot) in ids.iter().zip(order) {
        let Value::Number(Number::Integer(index)) = slot else {
            return None;
        };
        let index = index.parse::<usize>().ok()?;
        if mixed || compact {
            if index > next {
                return None;
            }
            next += usize::from(index == next);
        }
        let (shape, width, nested) = templates.get(index)?;
        bytes = bytes.checked_sub(*width)?;
        *remaining = remaining.checked_sub(*nested)?;
        nodes.push(restore_shape(shape, id, mixed, remaining)?);
    }
    (!(mixed || compact) || next == shapes.len()).then_some(nodes)
}

fn decode_shape<'a>(
    shape: &'a Value,
    compact: bool,
    remaining: &mut usize,
) -> Option<Cow<'a, Value>> {
    let mut result = Object::new();
    for (field, cell) in shape.as_object()?.iter() {
        if !FIELDS[1..].contains(&field.as_str()) {
            return None;
        }
        if !compact {
            continue;
        }
        let value = match field.as_str() {
            "renderedPaints" if cell.is_object() => paint_stack(cell, remaining)?,
            "visibilityReasons" => reason_list(cell, remaining)?,
            _ => cell.clone(),
        };
        result.insert(field.clone(), value);
    }
    Some(if compact {
        Cow::Owned(Value::Object(result))
    } else {
        Cow::Borrowed(shape)
    })
}

fn restore_shape(shape: &Value, cell: &Value, mixed: bool, remaining: &mut usize) -> Option<Value> {
    // Null marks a non-object. An empty cell means an object without an ID,
    // while a one-element cell retains a literal non-string ID, including null.
    let mut node = shape.as_object()?.clone();
    let id = match cell {
        Value::String(_) => cell,
        Value::Null if mixed && node.is_empty() => return Some(Value::Null),
        Value::Array(values) if mixed && values.is_empty() => return Some(Value::Object(node)),
        Value::Array(values) if mixed => {
            let [id] = values.as_slice() else { return None };
            if matches!(id, Value::String(_)) {
                return None;
            }
            *remaining = remaining.checked_sub(1)?;
            id
        }
        _ => return None,
    };
    node.insert("id".into(), id.clone());
    Some(Value::Object(node))
}

fn layout_node(
    bits: usize,
    values: &[Value],
    compact_reasons: bool,
    remaining: &mut usize,
) -> Option<Value> {
    let compact_paints = bits & (1 << 12) != 0;
    let geometry = bits & (1 << 13) != 0;
    let mask = bits & !(3 << 12);
    if mask >> FIELDS.len() != 0
        || (compact_paints && mask & (1 << 6) == 0)
        || (geometry && mask & (15 << 8) == 0)
    {
        return None;
    }
    let mut node = Object::new();
    let mut values = values.iter();
    for (index, key) in FIELDS.iter().enumerate() {
        if mask & (1 << index) == 0 {
            continue;
        }
        let value = match *key {
            "renderedPaints" if compact_paints => paint_stack(values.next()?, remaining)?,
            "visibilityReasons" if compact_reasons => reason_list(values.next()?, remaining)?,
            "absoluteBoundingBox" if geometry => bounds(values.next()?, remaining)?,
            "rotation" | "absoluteRenderBounds" | "constraints" if geometry => {
                *remaining = remaining.checked_sub(1)?;
                Value::Bool(true)
            }
            _ => values.next()?.clone(),
        };
        node.insert((*key).into(), value);
    }
    values.next().is_none().then_some(Value::Object(node))
}

fn bounds(cell: &Value, remaining: &mut usize) -> Option<Value> {
    if matches!(cell, Value::Null | Value::Bool(false)) {
        return Some(cell.clone());
    }
    let coords = cell.as_array()?;
    let fields = ["x", "y", "width", "height"];
    if coords.len() != fields.len() {
        return None;
    }
    *remaining = remaining.checked_sub(fields.len())?;
    let mut result = Object::new();
    for (field, value) in fields.into_iter().zip(coords) {
        result.insert(field.into(), value.clone());
    }
    Some(Value::Object(result))
}

fn paint_stack(value: &Value, remaining: &mut usize) -> Option<Value> {
    let groups = value.as_object()?;
    *remaining = remaining.checked_sub(groups.len())?;
    let mut stack = Object::new();
    for (field, cells) in groups.iter() {
        if matches!(cells, Value::Null) {
            stack.insert(field.clone(), Value::Null);
            continue;
        }
        let cells = cells.as_array()?;
        *remaining = remaining.checked_sub(cells.len())?;
        let mut paints = Vec::with_capacity(cells.len());
        for cell in cells {
            if matches!(cell, Value::Null) {
                paints.push(Value::Null);
                continue;
            }
            let [kind, hex] = cell.as_array()?.as_slice() else {
                return None;
            };
            let mut paint = Object::new();
            paint.insert("type".into(), kind.clone());
            paint.insert("hex".into(), hex.clone());
            paints.push(Value::Object(paint));
        }
        stack.insert(field.clone(), Value::Array(paints));
    }
    Some(Value::Object(stack))
}

fn gradient_stops(cell: &Value, remaining: &mut usize) -> Option<Value> {
    if matches!(cell, Value::Bool(false)) {
        // A malformed stops field must still trigger the non-list diagnostic.
        return Some(Value::Null);
    }
    let positions = cell.as_array()?;
    *remaining = remaining.checked_sub(positions.len())?;
    let mut stops = Vec::with_capacity(positions.len());
    for position in positions {
        if matches!(position, Value::Null) {
            stops.push(Value::Null);
            continue;
        }
        let [value] = position.as_array()?.as_slice() else {
            return None;
        };
        let mut stop = Object::new();
        stop.insert("position".into(), value.clone());
        stops.push(Value::Object(stop));
    }
    Some(Value::Array(stops))
}

fn reason_list(widths: &Value, remaining: &mut usize) -> Option<Value> {
    // Preserve absent, non-list and empty separately for rendered nodes.
    if matches!(widths, Value::Null | Value::Bool(false)) {
        return Some(widths.clone());
    }
    let widths = widths.as_array()?;
    *remaining = remaining.checked_sub(widths.len())?;
    let mut reasons = Vec::with_capacity(widths.len());
    for width in widths {
        reasons.push(match width {
            Value::Null => Value::Null,
            Value::Number(Number::Integer(n)) => {
                // Never allocate using the original string length.
                let marker = if n.parse::<usize>().ok()? == 0 {
                    ""
                } else {
                    "+"
                };
                Value::String(marker.into())
            }
            _ => return None,
        });
    }
    Some(Value::Array(reasons))
}

fn visibility_inventory(column: &Value, remaining: &mut usize) -> Option<Value> {
    let [Value::Array(rendered), Value::Array(cells)] = column.as_array()?.as_slice() else {
        return None;
    };
    *remaining = remaining
        .checked_sub(rendered.len())?
        .checked_sub(cells.len())?;
    let mut excluded = Vec::with_capacity(cells.len());
    for cell in cells {
        if matches!(cell, Value::Null) {
            excluded.push(Value::Null);
            continue;
        }
        let [id, widths] = cell.as_array()?.as_slice() else {
            return None;
        };
        let mut row = Object::new();
        row.insert("id".into(), id.clone());
        row.insert("reasons".into(), reason_list(widths, remaining)?);
        excluded.push(Value::Object(row));
    }
    let mut inventory = Object::new();
    inventory.insert("renderedNodeIds".into(), Value::Array(rendered.clone()));
    inventory.insert("excludedNodes".into(), Value::Array(excluded));
    Some(Value::Object(inventory))
}

fn worklist(key: &str, column: &Value, remaining: &mut usize) -> Option<Value> {
    if matches!(
        key,
        "assetCandidates" | "assetInventory" | "components" | "screens" | "colors" | "textStyles"
    ) || (matches!(
        key,
        "gradients" | "componentBlueprints" | "implementationInventory"
    ) && column.is_object())
    {
        return columns::restore(key, column, remaining);
    }
    if key == "implementationInventory" {
        return visibility_inventory(column, remaining);
    }
    if key == "designTokens" && matches!(column, Value::Null) {
        return Some(Value::Object(Object::new()));
    }
    if matches!(key, "textRuns" | "effects" | "designTokens") {
        // These lists contribute only their length. Charge against the same
        // budget as layout cells before allocating any placeholders.
        let Value::Number(Number::Integer(size)) = column else {
            return None;
        };
        let size = size.parse::<usize>().ok()?;
        *remaining = remaining.checked_sub(size)?;
        let rows = Value::Array(vec![Value::Null; size]);
        if key == "designTokens" {
            let mut wrapper = Object::new();
            wrapper.insert("variables".into(), rows);
            let mut tokens = Object::new();
            tokens.insert("variables".into(), Value::Object(wrapper));
            return Some(Value::Object(tokens));
        }
        return Some(rows);
    }
    if !matches!(
        key,
        "flowEdges" | "flowInteractions" | "gradients" | "componentBlueprints"
    ) {
        return None;
    }
    let cells = column.as_array()?;
    *remaining = remaining.checked_sub(cells.len())?;
    let mut items = Vec::with_capacity(cells.len());
    for cell in cells {
        if matches!(cell, Value::Null) {
            items.push(Value::Null);
            continue;
        }
        let mut row = Object::new();
        match key {
            "flowEdges" | "flowInteractions" => row.insert("fromNodeId".into(), cell.clone()),
            "gradients" => row.insert("stops".into(), gradient_stops(cell, remaining)?),
            "componentBlueprints" => {
                let [id, Value::Bool(list)] = cell.as_array()?.as_slice() else {
                    return None;
                };
                row.insert("componentId".into(), id.clone());
                if *list {
                    row.insert("structure".into(), Value::Array(Vec::new()));
                }
            }
            _ => return None,
        }
        items.push(Value::Object(row));
    }
    Some(Value::Array(items))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::figma_validation::FigmaValidation;
    use serde_json::json;

    #[test]
    fn dense_visibility_restores_every_reason_and_declines_dangling_operands() {
        let mut packet = json!([{"schemaVersion":4},[],{
            "implementationInventory":{"rendered":["h"],"ids":["h",null,"bad","empty","last"],
                                       "markers":"1.-nf.10x."},
            "flowEdges":["last"]
        }]);
        let legacy = json!([{"schemaVersion":4},[],{
            "implementationInventory":[["h"],[["h",[8]],null,[null,null],["bad",false],
                                              ["empty",[]],["last",[8,0,null]]]],
            "flowEdges":["last"]
        }]);
        let actual = restore(&packet.to_string()).unwrap();
        let expected = restore(&legacy.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        packet[2]["effects"] = json!(31988);
        assert!(restore(&packet.to_string()).is_some());
        packet[2]["effects"] = json!(31989);
        assert!(restore(&packet.to_string()).is_none());
        packet[2]["effects"] = json!(0);
        for bad in [
            "1.-nf.10x",
            "1.-nf.10x..",
            "1.-nf.",
            "1-nf.10x.",
            "2.-nf.10x.",
        ] {
            packet[2]["implementationInventory"]["markers"] = json!(bad);
            assert!(restore(&packet.to_string()).is_none());
        }
    }

    #[test]
    fn blueprint_masks_retain_diagnostic_order_and_report_counts() {
        let column = json!({"masks":"1-010", "values":["c",null,false,"d"]});
        let mut packet = json!([{}, [], {"componentBlueprints":column}]);
        let legacy = json!([{}, [], {
            "componentBlueprints":[["c",true],null,[null,false],[false,true],["d",false]]
        }]);
        let actual = restore(&packet.to_string()).unwrap();
        let expected = restore(&legacy.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        packet[2]["effects"] = json!(31995);
        assert!(restore(&packet.to_string()).is_some());
        packet[2]["effects"] = json!(31996);
        assert!(restore(&packet.to_string()).is_none());
        for masks in ["1-012", "1-01", "1-0101", "1x010"] {
            let bad = json!({"masks":masks, "values":["c",null,false,"d"]});
            assert!(restore(&json!([{}, [], {"componentBlueprints":bad}]).to_string()).is_none());
        }
    }

    #[test]
    fn dense_diagnostics_keep_invalid_positions_and_gradient_boundaries() {
        let columns = json!({
            "screens":{"masks":"-00","values":[null,"s"]},
            "colors":{"masks":"00-","values":["#ABCDEF",false]},
            "textStyles":{"masks":"00","values":[null,-2]},
            "gradients":{"widths":[null,false,0,3,1],
                         "positions":{"masks":"-000","values":[null,0.5,true]}}
        });
        let actual = restore(&json!([{}, [], columns]).to_string()).unwrap();
        let legacy = json!([{},[],{
            "screens":[null,[null],["s"]], "colors":[["#ABCDEF"],[false],null],
            "textStyles":[[null],[-2]],"gradients":[null,false,[],[null,[null],[0.5]],[[true]]]
        }]);
        let expected = restore(&legacy.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        let mut packet = json!([{}, [], columns]);
        packet[2]["effects"] = json!(31983);
        assert!(restore(&packet.to_string()).is_some());
        packet[2]["effects"] = json!(31984);
        assert!(restore(&packet.to_string()).is_none());
        for widths in [
            json!([3]),
            json!([5]),
            json!([true, 4]),
            json!([-1, 4]),
            json!([4.0]),
        ] {
            let mut malformed = columns.clone();
            malformed["gradients"]["widths"] = widths;
            assert!(restore(&json!([{}, [], malformed]).to_string()).is_none());
        }
        for masks in ["-100", "-00", "-0000"] {
            let mut malformed = columns.clone();
            malformed["gradients"]["positions"]["masks"] = json!(masks);
            assert!(restore(&json!([{}, [], malformed]).to_string()).is_none());
        }
    }

    #[test]
    fn shared_observations_restore_order_and_charge_every_occurrence() {
        let shape = json!({"type":"TEXT","effectiveVisible":false,"visibilityReasons":[999999,0,null],
            "renderedPaints":{"fills":[["SOLID","#BAD"],null,[null,null]],"other":null}});
        let batch = json!({"ids":["a","b"],"order":[0,0],"observations":[shape]});
        let packet = json!([{"schemaVersion":4},batch]);
        let actual = restore(&packet.to_string()).unwrap();
        let mut node = json!({"type":"TEXT","effectiveVisible":false,"visibilityReasons":["hide","",false],
            "renderedPaints":{"fills":[{"type":"SOLID","hex":"#BAD"},false,{}],"other":false}});
        let mut expected = json!({"schemaVersion":4,"layoutNodes":[]});
        for key in ["a", "b"] {
            node["id"] = json!(key);
            expected["layoutNodes"]
                .as_array_mut()
                .unwrap()
                .push(node.clone());
        }
        let expected = PythonJson::parse(&expected.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        for bad in [
            json!({"visibilityReasons":[-1]}),
            json!({"visibilityReasons":["hidden"]}),
            json!({"renderedPaints":{"fills":[["SOLID"]]}}),
            json!({"renderedPaints":{"fills":[{}]}}),
        ] {
            let mut broken = packet.clone();
            broken[1]["observations"][0] = bad;
            assert!(restore(&broken.to_string()).is_none());
        }
        // Five layout cells and eight nested operands at each of two positions.
        assert!(restore(&json!([{},batch,{"effects":31979}]).to_string()).is_some());
        assert!(restore(&json!([{},batch,{"effects":31980}]).to_string()).is_none());
    }

    #[test]
    fn templates_and_sections_join_before_visibility_validation_and_coverage() {
        let hidden = json!({"type":"FRAME","effectiveVisible":false,"visibilityReasons":["hide"]});
        let batch = json!({"ids":["a","b"],"order":[0,0],"shapes":[hidden]});
        let original = json!({"schemaVersion":4,
            "layoutNodes":[{"id":"a","type":"FRAME","effectiveVisible":false,"visibilityReasons":["hide"]},
                           {"id":"b","type":"FRAME","effectiveVisible":false,"visibilityReasons":["hide"]}],
            "implementationInventory":{"renderedNodeIds":["b"],"excludedNodes":[
                {"id":"a","reasons":["hide"]},{"id":"b","reasons":[""]}]},
            "assetCandidates":[{"id":"b","imageRefs":["r"]}],"flowEdges":[{"fromNodeId":"a"}]});
        let columns = json!({"assetCandidates":[["b",2]],"flowEdges":["a"],
            "implementationInventory":[["b"],[["a",[4]],["b",[0]]]]});
        let packet = json!([{"schemaVersion":4},batch,columns]);
        let actual = restore(&packet.to_string()).unwrap();
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        for bad in [
            json!([{}, batch, {}]),
            json!([{}, batch, columns, {}]),
            json!([{"flowEdges":[]},batch,columns]),
            json!([{},batch,{"implementationInventory":[[],[["a",[-1]]]]}]),
            json!([{},batch,{"textRuns":31995,"screens":[null]}]),
        ] {
            assert!(restore(&bad.to_string()).is_none());
        }
    }

    #[test]
    fn mixed_templates_preserve_invalid_rows_and_distinguish_missing_from_null() {
        let shape = json!({"type":"TEXT","effectiveVisible":true});
        let rest = json!({"schemaVersion":4,"implementationInventory":{
            "renderedNodeIds":["None","False","a"],"excludedNodes":[]}});
        let batch = json!({"idCells":["a",null,[],[null],[false]],
                           "order":[0,1,0,0,0],"shapes":[shape,{}]});
        let mut original = rest.clone();
        original["layoutNodes"] = json!([shape, null, shape, shape, shape]);
        original["layoutNodes"][0]["id"] = json!("a");
        original["layoutNodes"][3]["id"] = json!(null);
        original["layoutNodes"][4]["id"] = json!(false);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&json!([rest, batch]).to_string()).unwrap();
        let nodes = actual["layoutNodes"].as_array().unwrap();
        assert!(nodes[2].get("id").is_none());
        assert!(matches!(nodes[3].get("id"), Some(Value::Null)));
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        for cell in [json!(null), json!(["a"]), json!([false, 1]), json!(false)] {
            let mut bad = batch.clone();
            bad["idCells"][2] = cell;
            assert!(restore(&json!([rest, bad]).to_string()).is_none());
        }
        for order in [
            json!([1, 0, 0, 0, 0]),
            json!([0, 0, 0, 0, 0]),
            json!([0, 1, 0, 2, 0]),
        ] {
            let mut bad = batch.clone();
            bad["order"] = order;
            assert!(restore(&json!([rest, bad]).to_string()).is_none());
        }
        assert!(restore(&json!([rest,batch,{"effects":31987}]).to_string()).is_none());
    }

    #[test]
    fn repeated_shapes_validate_each_position_and_reject_bad_references() {
        let shape = json!({"type":null,"opacity":true,"effectiveVisible":true,
            "absoluteBoundingBox":{"x":0,"y":0,"width":false,"height":0}});
        let rest = json!({"schemaVersion":4});
        let mut batch = json!({"ids":["a","b"],"order":[0,0],"shapes":[shape]});
        let actual = restore(&json!([rest, batch]).to_string()).unwrap();
        let errors = FigmaValidation::validate(&actual).unwrap();
        assert!(errors.contains(&"layoutNodes[1].opacity out of [0,1]: True".into()));
        assert!(errors.contains(&"layoutNodes[0].absoluteBoundingBox malformed".into()));
        for order in [json!([0]), json!([0, 1]), json!([false, 0]), json!([-1, 0])] {
            batch["order"] = order;
            assert!(restore(&json!([rest, batch]).to_string()).is_none());
        }
        batch["order"] = json!([0, 0]);
        batch["shapes"][0]["id"] = json!("forged");
        assert!(restore(&json!([rest, batch]).to_string()).is_none());
        batch["shapes"] = json!([{"type":"x".repeat(530000)}]);
        assert!(restore(&json!([rest, batch]).to_string()).is_none());
    }

    #[test]
    fn screen_diagnostics_and_coverage_keep_positions_and_python_truthiness() {
        let original = json!({"layoutNodes":[],"screens":[false,{},{"id":[]},
            {"id":"s","name":"screen"},{"id":1},{"id":null},{"id":"s"}]});
        let packet = json!([{},[],{"screens":[null,[null],[[]],["s"],[1],[null],["s"]]}]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        for bad in [json!([[]]), json!([false]), json!([["s", 0]])] {
            assert!(restore(&json!([{},[],{"screens":bad}]).to_string()).is_none());
        }
        assert!(restore(r#"[{},[],{"screens":[null],"effects":32000}]"#).is_none());
        assert!(restore(r#"[{"screens":[]},[],{"screens":[null]}]"#).is_none());
    }

    #[test]
    fn geometry_preserves_coordinate_errors_and_layout_coverage() {
        let original = json!({"layoutNodes":[
            {"absoluteBoundingBox":{"x":-2,"y":0,"width":1.5,"height":8},
                "rotation":0,"constraints":false,"absoluteRenderBounds":{}},
            {"absoluteBoundingBox":{"x":1,"y":false,"height":0},"rotation":null},
            {"absoluteBoundingBox":[]},{"absoluteBoundingBox":null},
            {"renderedPaints":{"fills":[{}]},"constraints":[]}
        ]});
        let packet = json!([{}, [
            [12032, [-2, 0, 1.5, 8]], [8448, [1, false, null, 0]],
            [8448, false], [8448, null], [14400, {"fills":[[null,null]]}]
        ]]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        let coverage = |value| crate::figma_coverage::FigmaCoverage::compute(value).unwrap();
        assert_eq!(
            PythonJson::render(&coverage(&actual), false, false),
            PythonJson::render(&coverage(&expected), false, false)
        );
        for row in [
            json!([8192]),
            json!([8448, true]),
            json!([8448, [0, 0, 1]]),
            json!([8448, [0, 0, 1, 2, 3]]),
            json!([8704, 0]),
            json!([16384]),
        ] {
            assert!(restore(&json!([{}, [row]]).to_string()).is_none());
        }
        assert!(restore(r#"[{},[[12032,[0,0,1,1]]],{"effects":31991}]"#).is_none());
    }

    #[test]
    fn compact_visibility_keeps_strict_partition_diagnostics_and_coverage() {
        let rest = json!({"schemaVersion":4,"flowEdges":[{"fromNodeId":"h"}],
            "components":[{"componentId":"x","usageCount":1,"instanceNodeIds":["x","h"]}]});
        let mut original = rest.clone();
        original["layoutNodes"] = json!([
            {"id":"h","effectiveVisible":false,"visibilityReasons":["long"]},
            {"id":"x","effectiveVisible":false,"visibilityReasons":[true]},
            {"id":"r","effectiveVisible":true,"visibilityReasons":["long"]}]);
        original["implementationInventory"] = json!({"renderedNodeIds":["r","r","h",""],
            "excludedNodes":[{"id":"h","reasons":["long"]},false,
                {"id":"","reasons":["long",""]},{"id":"x","reasons":{}}]});
        let packet = json!([rest,[[49,"h",false,[4]],[49,"x",false,[null]],[49,"r",true,[4]]],
            {"implementationInventory":[["r","r","h",""],[["h",[4]],null,["",[4,0]],["x",false]]]}]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        let coverage = |value| crate::figma_coverage::FigmaCoverage::compute(value).unwrap();
        assert_eq!(
            PythonJson::render(&coverage(&actual), false, false),
            PythonJson::render(&coverage(&expected), false, false)
        );
        for invalid in [
            json!([[], false]),
            json!([[], [["a"]]]),
            json!([[], [["a", [true]]]]),
            json!([[], [["a", [-1]]]]),
            json!([[], [["a", true]]]),
        ] {
            assert!(
                restore(&json!([{},[],{"implementationInventory":invalid}]).to_string()).is_none()
            );
        }
        assert!(restore(r#"[{},[[32,["raw"]]],{"implementationInventory":[[],[]]}]"#).is_none());
    }

    #[test]
    fn nested_paints_preserve_malformed_positions_and_order() {
        let expected = PythonJson::parse(
            r#"{"layoutNodes":[{"renderedPaints":{
            "z":[false,{"type":"","hex":0},{"type":"GRADIENT","stops":[1]}],
            "a":{},"fills":[],"strokes":[{"hex":"bad"}]}}]}"#,
        )
        .unwrap();
        let actual = restore(
            r#"[{},[[4160,{"z":[null,["",0],["GRADIENT",null]],
            "a":null,"fills":[],"strokes":[[null,"bad"]]}]]]"#,
        )
        .unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
        for row in [
            json!([4097, "id"]),
            json!([4160, []]),
            json!([4160,{"x":[[]]}]),
            json!([4160,{"x":false}]),
            json!([4160,{"x":[[1,2,3]]}]),
        ] {
            assert!(restore(&json!([{}, [row]]).to_string()).is_none());
        }
        assert!(restore(r#"[{},[[4160,{"x":[null]}]],{"effects":31996}]"#).is_none());
    }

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
    fn compact_sections_preserve_exclusion_errors_and_coverage_lengths() {
        let rest = json!({"schemaVersion":4,"implementationInventory":{
            "renderedNodeIds":[],"excludedNodes":[{"id":"h","reasons":["hidden"]}]}});
        let mut original = rest.clone();
        original["layoutNodes"] = json!([]);
        original["flowInteractions"] = json!([false,{"fromNodeId":{}},{"fromNodeId":"h"}]);
        original["flowEdges"] = json!([{"fromNodeId":"h"}]);
        original["componentBlueprints"] = json!([null,{"componentId":"c","structure":[{}]},{}]);
        original["textStyles"] = json!([true,{},{"fontSize":false},{"fontSize":-1.5}]);
        original["textRuns"] = json!([{}, null]);
        original["effects"] = json!([{}]);
        let packet = json!([rest,[],{
            "flowInteractions":[null,[],"h"],"flowEdges":["h"],
            "componentBlueprints":[null,["c",true],[null,false]],
            "textStyles":[null,[null],[false],[-1.5]],"textRuns":2,"effects":1
        }]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
    }

    #[test]
    fn inventory_masks_keep_first_asset_counts_and_excluded_ids() {
        let rest = json!({"schemaVersion":4,"implementationInventory":{
            "renderedNodeIds":[],"excludedNodes":[{"id":"h","reasons":["hidden"]}]}});
        let mut original = rest.clone();
        original["layoutNodes"] = json!([]);
        original["assetCandidates"] = json!([null,{"id":"h","imageRefs":["x"],"nearestComponentName":"X"},
            {"id":"h","assetPath":"later"},{"id":[],"renderFallbackIds":["a"]}]);
        original["assetInventory"] = json!([{"dedupKey":"","usageCount":false,"nameUnclear":true,
            "nearestComponentName":"X"}]);
        original["components"] = json!([{"componentId":"c","usageCount":2,
            "instanceNodeIds":["h"],"variantProperties":{"a":1}},null]);
        let packet = json!([rest,[],{
            "assetCandidates":[null,["h",10],["h",1],[[],4]],
            "assetInventory":[["",false,3]],"components":[["c",2,["h"],1],null]
        }]);
        let dense = json!([rest,[],{
            "assetCandidates":{"masks":"-a14","values":["h","h",[]]},
            "assetInventory":{"masks":"3","values":["",false]},
            "components":{"masks":"1-","values":["c",2,["h"]]}
        }]);
        let expected = PythonJson::parse(&original.to_string()).unwrap();
        let actual = restore(&packet.to_string()).unwrap();
        let decoded = restore(&dense.to_string()).unwrap();
        assert_eq!(
            PythonJson::render(&actual, false, false).unwrap(),
            PythonJson::render(&decoded, false, false).unwrap()
        );
        assert_eq!(
            FigmaValidation::validate(&actual).unwrap(),
            FigmaValidation::validate(&expected).unwrap()
        );
        assert_eq!(
            FigmaProcess::validation_report(&actual).unwrap(),
            FigmaProcess::validation_report(&expected).unwrap()
        );
    }

    #[test]
    fn token_diagnostics_preserve_gradient_indices_and_variable_counts() {
        let colors = json!([null, {}, {"hex":"#BAD"}, {"hex":"#ABCDEF"}]);
        let gradients = json!([null, {}, {"stops":null}, {"stops":[false,{},{"position":-0.002},
            {"position":true},{"position":1.001}]}]);
        for (tokens, count) in [
            (json!({}), json!(null)),
            (json!({"variables":false}), json!(0)),
            (json!({"variables":{"variables":[{},{}]}}), json!(2)),
        ] {
            let original = json!({"layoutNodes":[],"designTokens":tokens,
                "colors":colors,"gradients":gradients});
            let packet = json!([{},[],{"designTokens":count,
                "colors":[null,[null],["#BAD"],["#ABCDEF"]],
                "gradients":[null,[],false,[null,[null],[-0.002],[true],[1.001]]]}]);
            let expected = PythonJson::parse(&original.to_string()).unwrap();
            let actual = restore(&packet.to_string()).unwrap();
            assert_eq!(
                FigmaValidation::validate(&actual).unwrap(),
                FigmaValidation::validate(&expected).unwrap()
            );
            assert_eq!(
                FigmaProcess::validation_report(&actual).unwrap(),
                FigmaProcess::validation_report(&expected).unwrap()
            );
        }
    }

    #[test]
    fn sections_cannot_override_fields_or_exceed_the_shared_budget() {
        for bad in [
            json!({}),
            json!({"unknown":[]}),
            json!({"textStyles":[[]]}),
            json!({"componentBlueprints":[["c",0]]}),
            json!({"assetCandidates":[["x",16]]}),
            json!({"assetInventory":[["k",1,true]]}),
            json!({"components":[["x",1,0]]}),
            json!({"components":[["x",1,[],2]]}),
            json!({"designTokens":false}),
            json!({"colors":[["one","two"]]}),
            json!({"gradients":[true]}),
            json!({"gradients":[[[]]]}),
            json!({"gradients":[[[0]]],"designTokens":31997}),
            json!({"textRuns":true}),
            json!({"textRuns":31999,"effects":1}),
            json!({"effects":-1}),
        ] {
            assert!(restore(&json!([{}, [[0]], bad]).to_string()).is_none());
        }
        assert!(restore(r#"[{"textRuns":[]},[],{"textRuns":1}]"#).is_none());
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
