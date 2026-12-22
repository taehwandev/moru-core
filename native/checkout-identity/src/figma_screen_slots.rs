//! owner: repeated screen geometry and image association; allowed imports: ordered JSON,
//! Figma rounding and standard collections; forbidden imports: I/O, network and providers;
//! callers/tests: bundle projection and test_figma_screen_rows;
//! verification: first-use dimensions, image keys, canonical indices and shared visit limit.
use super::super::super::number::round_number;
use super::{index, string, Number, Value};
use std::collections::HashMap;

fn dimension(raw: &Value) -> Option<Value> {
    match raw {
        Value::Number(n) => round_number(n).map(Value::Number),
        Value::Null => Some(Value::Null),
        _ => None,
    }
}

pub(super) fn project(data: &[Value]) -> Option<Vec<Value>> {
    let [_, table, documents, paths] = data else {
        return None;
    };
    let table = table.as_array()?;
    let documents = documents.as_object()?;
    let paths = paths.as_array()?;
    // Match the Python writer: outer container, operation, packet, tag,
    // three collections, both members of each map entry, and all size cells.
    if table.is_empty()
        || table.len() >= documents.len()
        || 7 + 2 * documents.len() + 3 * table.len() + paths.len() > 32000
    {
        return None;
    }
    let mut images = HashMap::new();
    for (position, id) in paths.iter().enumerate() {
        if images.insert(id.as_str()?, position).is_some() {
            return None;
        }
    }
    let mut sizes = Vec::with_capacity(table.len());
    let mut ordered = Vec::with_capacity(documents.len());
    for (id, raw) in documents.iter() {
        let Value::Number(Number::Integer(raw)) = raw else {
            return None;
        };
        let slot = raw.parse::<usize>().ok()?;
        if slot == sizes.len() {
            let [width, height] = table.get(slot)?.as_array()?.as_slice() else {
                return None;
            };
            sizes.push(Value::Array(vec![dimension(width)?, dimension(height)?]));
        } else if slot > sizes.len() {
            return None;
        }
        let image = images.get(id.as_str()).copied().map_or(Value::Null, index);
        ordered.push(Value::Array(vec![index(slot), image]));
    }
    (sizes.len() == table.len()).then(|| {
        vec![
            string("screen-slots"),
            Value::Array(sizes),
            Value::Array(ordered),
        ]
    })
}

#[test]
fn dense_projection_preserves_dimensions_and_raw_screen_keys() {
    let run =
        |packet: &str| super::compute(&format!(r#"["screen-rows",["screen-slots",{packet}]]"#));
    let text = run(r#"[[2.675,7.9998],[null,-1.125]],{"1-2":0,"1:2":1,"x":0},["x","extra","1-2"]"#)
        .unwrap();
    let result: serde_json::Value = serde_json::from_str(&text).unwrap();
    assert_eq!(
        result,
        serde_json::json!([
            "screen-slots",
            [[2.67, 8], [null, -1.12]],
            [[0, 2], [1, null], [0, 0]]
        ])
    );
    for bad in [
        r#"[[1,2]],{"a":1,"b":0},[]"#,
        r#"[[1,2]],{"a":false,"b":0},[]"#,
        r#"[[1,2],[3,4]],{"a":0,"b":0,"c":0},[]"#,
        r#"[[true,2]],{"a":0,"b":0},[]"#,
        r#"[[1,2]],{"a":0,"b":0},["b","b"]"#,
    ] {
        assert!(run(bad).is_none());
    }
    let mut docs = (0..15995)
        .map(|i| format!(r#""{i}":0"#))
        .collect::<Vec<_>>();
    let packet = |docs: &[String]| format!("[[1,2]],{{{}}},[]", docs.join(","));
    assert!(run(&packet(&docs)).is_some());
    docs.push(r#""last":0"#.into());
    assert!(run(&packet(&docs)).is_none());
}
