//! owner: Figma visibility partition of parsed layout rows; allowed imports: Python JSON and serde_json;
//! forbidden imports: providers and I/O; callers/tests: standalone inventory and combined layout;
//! verification: ordered visible IDs, anonymous row exclusion and hidden reasons.
use crate::python_json::{Object, PythonJson, Value};
use serde_json::json;

fn excluded(node: &Value, id: &Value, details: Option<&[Value]>) -> Value {
    let mut row = Object::new();
    row.insert("id".into(), id.clone());
    for (index, key) in ["name", "type"].into_iter().enumerate() {
        row.insert(
            key.into(),
            details
                .map(|fields| &fields[index])
                .or_else(|| node.get(key))
                .cloned()
                .unwrap_or_else(|| Value::String(String::new())),
        );
    }
    row.insert(
        "reasons".into(),
        details
            .map(|fields| &fields[2])
            .or_else(|| node.get("visibilityReasons"))
            .cloned()
            .unwrap_or_else(|| Value::Array(Vec::new())),
    );
    Value::Object(row)
}

pub(in super::super) fn from_rows(nodes: &Value) -> Option<serde_json::Value> {
    let (nodes, compact) = match nodes {
        Value::Array(rows) => (rows, false),
        Value::Object(packet) if packet.len() == 1 => {
            let rows = packet.get("visibility_rows")?.as_array()?;
            if rows.is_empty() {
                return None;
            }
            (rows, true)
        }
        _ => return None,
    };
    let mut remaining = 32000_usize - 3;
    let mut rendered = Vec::new();
    let mut hidden = Vec::new();
    for node in nodes {
        let (id, visible, details) = if compact {
            let cells = node.as_array()?;
            remaining = remaining.checked_sub(1 + cells.len())?;
            let [id, visible, details @ ..] = cells.as_slice() else {
                return None;
            };
            // An excluded row always carries all three fields, including
            // explicit nulls. Never accept a truncated row as empty metadata.
            match visible {
                Value::Bool(false) if details.len() == 3 => (id, visible, Some(details)),
                Value::Bool(false) => return None,
                _ if details.is_empty() => (id, visible, None),
                _ => return None,
            }
        } else {
            node.as_object()?;
            (&node["id"], &node["effectiveVisible"], None)
        };
        if !PythonJson::truthy(id) {
            continue;
        }
        match visible {
            Value::Bool(true) => rendered.push(id.clone()),
            Value::Bool(false) => hidden.push(excluded(node, id, details)),
            _ => {}
        }
    }
    let mut inventory = Object::new();
    inventory.insert("renderedNodeIds".into(), Value::Array(rendered));
    inventory.insert("excludedNodes".into(), Value::Array(hidden));
    Some(json!({"inventory_json": PythonJson::render(&Value::Object(inventory), false, false)?}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compact_rows_preserve_duplicates_boolean_identity_and_null_metadata() {
        let source = json!([
            {"id":"z","effectiveVisible":true},{"id":"z","effectiveVisible":true},
            {"id":"a","effectiveVisible":1},{"id":"b","effectiveVisible":0},
            {"id":"","effectiveVisible":false},{"id":"h","effectiveVisible":false},
            {"id":"z","effectiveVisible":false,"name":"숨김","type":null,"visibilityReasons":["self"]},
            {"id":"z","effectiveVisible":false,"name":null,"visibilityReasons":null}
        ]);
        let compact = json!({"visibility_rows":[["z",true],["z",true],["a",1],["b",0],
            ["",false,"","",[]],["h",false,"","",[]],["z",false,"숨김",null,["self"]],
            ["z",false,null,"",null]]});
        assert_eq!(
            from_rows(&Value::from(compact)).unwrap(),
            from_rows(&Value::from(source)).unwrap()
        );
    }

    #[test]
    fn rejects_incomplete_mixed_or_unbounded_visibility_rows() {
        for row in [
            json!([]),
            json!({}),
            json!(["x"]),
            json!(["x", false]),
            json!(["x", false, "", ""]),
            json!(["x", true, "", "", []]),
            json!([null, false]),
        ] {
            let packet = json!({"visibility_rows":[["ok",true],row]});
            assert!(from_rows(&Value::from(packet)).is_none());
        }
        let wide = json!({"visibility_rows":vec![json!(["a",true]);10666]});
        assert!(from_rows(&Value::from(wide)).is_none());
    }
}
