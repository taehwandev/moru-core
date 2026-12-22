//! owner: named Figma style projections by document and kind; allowed imports: extraction rows,
//! ordered JSON, offline IDs and collections; forbidden imports: files, network and providers;
//! callers/tests: named_style_groups and test_figma_named_styles;
//! verification: normalized references, mixed kinds, missing details and expansion bounds.
use super::super::target::Target;
use super::{shared_details, style_row, HashMap, Object, PythonJson, Value};
use crate::python_json::Number;

pub(super) fn project(columns: &Value, documents: &Value) -> Option<Vec<Value>> {
    let ids = columns.get("ids")?.as_array()?;
    let kinds = columns.get("kinds")?.as_str()?;
    let mut details = shared_details(documents)?;
    if let Some(raw) = documents.as_object() {
        for (i, (key, doc)) in raw.iter().enumerate() {
            doc.as_object()?;
            details.insert(key.as_str(), (i, doc));
        }
    }
    if columns.as_object()?.len() != 2
        || ids.len() != kinds.len()
        || ids.len() + details.len() > 32000
        || ids.is_empty()
    {
        return None;
    }
    let mut tables: [Vec<Value>; 3] = Default::default();
    let mut orders: [Vec<Value>; 3] = Default::default();
    let mut slots = HashMap::new();
    let empty = Value::Array(Vec::new());
    let empty_text = Value::Object(Object::new());
    let mut remaining = 1024usize * 1024;
    for (raw, code) in ids.iter().zip(kinds.bytes()) {
        let (group, field, kind) = match code {
            b'F' => (0, "fills", "figma-named-fill"),
            b'T' => (1, "style", "figma-named-text"),
            b'E' => (2, "effects", "figma-named-effect"),
            _ => return None,
        };
        let id = Target::offline_id(raw.as_str()?)?;
        let detail = details.get(id.as_str()).copied();
        let key = (group, detail.map(|(index, _)| index));
        let (slot, bytes) = match slots.get(&key) {
            Some(&pair) => pair,
            None => {
                let source = detail
                    .and_then(|(_, doc)| doc.get(field))
                    .filter(|value| PythonJson::truthy(value))
                    .unwrap_or(if group == 1 { &empty_text } else { &empty });
                let fields = style_row(Object::new(), source, kind)?;
                let pair = (
                    tables[group].len(),
                    PythonJson::render(&fields, false, false)?.len(),
                );
                tables[group].push(fields);
                slots.insert(key, pair);
                pair
            }
        };
        // Charge every expanded projection, even when its definition is shared.
        remaining = remaining.checked_sub(bytes + id.len())?;
        orders[group].push(Value::Array(vec![
            Value::String(id),
            Value::Number(Number::Integer(slot.to_string())),
        ]));
    }
    Some(
        tables
            .into_iter()
            .zip(orders)
            .map(|(table, refs)| {
                Value::Array(vec![
                    Value::String("named-slots".into()),
                    Value::Array(table),
                    Value::Array(refs),
                ])
            })
            .collect(),
    )
}

#[test]
fn named_slots_join_distinct_groups_and_reject_expansion_and_unknown_kinds() {
    use serde_json::json;
    let details = json!(["named-details",[[["1:2","1:3"],{
        "style":{"fontFamily":"Inter"}, "effects":[{"type":"LAYER_BLUR","radius":2.675}]}]]]);
    let mut data = json!({"ids":["1-2","1:3","1%3A2","missing"],"kinds":"TTET"});
    let run = |columns: &serde_json::Value, docs: &serde_json::Value| {
        let text = json!(["named-style-groups", [columns, docs]]).to_string();
        super::compute(&text, "figma-bundle-projection")
    };
    let result: serde_json::Value = serde_json::from_str(&run(&data, &details).unwrap()).unwrap();
    assert_eq!(result[0], json!(["named-slots", [], []]));
    assert_eq!(result[1][1][0]["fontFamily"], "Inter");
    assert_eq!(
        result[1][2],
        json!([["1:2", 0], ["1:3", 0], ["missing", 1]])
    );
    assert_eq!(result[2][1][0]["effects"][0]["radius"], 2.67);
    assert!(run(
        &data,
        &json!({"1:2":{"style":{"fontFamily":"x".repeat(530000)}}})
    )
    .is_some());
    data["ids"][1] = json!("1:2");
    assert!(run(
        &data,
        &json!({"1:2":{"style":{"fontFamily":"x".repeat(530000)}}})
    )
    .is_none());
    for bad in ["TT", "TTXT", "TTETF"] {
        data["kinds"] = json!(bad);
        assert!(run(&data, &details).is_none());
    }
}
