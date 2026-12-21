//! Owner: Figma character-style override runs. Allowed imports: ordered JSON, target and text style.
//! Forbidden: filesystem and network. Verification: native text-run parity fixtures.
use super::{target::Target, text_style};
use crate::python_json::{Number, Object, PythonJson, Value};
use serde_json::json;

const LIMIT: usize = 1024 * 1024;

fn same(a: &Value, b: &Value) -> Option<bool> {
    match (a, b) {
        (Value::Number(Number::Integer(a)), Value::Number(Number::Integer(b))) => Some(a == b),
        (Value::Number(Number::Float(a)), Value::Number(Number::Float(b))) => Some(a == b),
        (Value::Bool(a), Value::Bool(b)) => Some(a == b),
        (Value::Bool(flag), Value::Number(number)) | (Value::Number(number), Value::Bool(flag)) => {
            Some(number.equals_u64(u64::from(*flag)))
        }
        (Value::Number(Number::Integer(integer)), Value::Number(Number::Float(float)))
        | (Value::Number(Number::Float(float)), Value::Number(Number::Integer(integer))) => {
            // Converting the integer to f64 would merge adjacent IDs above 2^53.
            Some(if *float == 0.0 {
                integer == "0"
            } else {
                float.fract() == 0.0 && integer == &format!("{float:.0}")
            })
        }
        (Value::Null, Value::Null) => Some(true),
        (Value::String(a), Value::String(b)) => Some(a == b),
        (Value::Array(_) | Value::Object(_), _) | (_, Value::Array(_) | Value::Object(_)) => None,
        _ => Some(false),
    }
}

struct Runs<'a> {
    node: &'a Value,
    text: String,
    boundaries: Vec<usize>,
    base: &'a Object,
    table: &'a Object,
}

impl Runs<'_> {
    fn append(&self, out: &mut String, start: usize, end: usize, id: &Value) -> Option<()> {
        if end <= start
            || matches!(id, Value::Null | Value::Bool(false))
            || id.as_str() == Some("0")
            || matches!(id,Value::Number(n) if !n.truthy())
        {
            return Some(());
        }
        if id.is_object() || id.is_array() {
            return None;
        }
        let key = PythonJson::string(id);
        let Some(style) = self.table.get(&key).and_then(Value::as_object) else {
            return Some(());
        };
        let node_id = self
            .node
            .get("id")
            .map(PythonJson::string)
            .unwrap_or_default();
        let mut row = Object::new();
        row.insert(
            "nodeId".into(),
            Value::String(Target::offline_id(&node_id)?),
        );
        row.insert(
            "nodeName".into(),
            self.node
                .get("name")
                .cloned()
                .unwrap_or_else(|| Value::String(String::new())),
        );
        let mut range = Object::new();
        for (name, index) in [("start", start), ("end", end)] {
            range.insert(
                name.into(),
                Value::Number(Number::Integer(index.to_string())),
            );
        }
        row.insert("range".into(), Value::Object(range));
        let byte = |index| {
            self.boundaries
                .get(index)
                .copied()
                .unwrap_or(self.text.len())
        };
        row.insert(
            "text".into(),
            Value::String(self.text[byte(start)..byte(end)].to_owned()),
        );
        row.insert("overrideId".into(), Value::String(key));
        row.insert(
            "resolvedStyle".into(),
            Value::Object(text_style::project(self.base, Some(style))?),
        );
        let encoded = PythonJson::render(&Value::Object(row), false, false)?;
        if out.len() + encoded.len() + 3 > LIMIT {
            return None;
        }
        if out.len() > 1 {
            out.push_str(", ");
        }
        out.push_str(&encoded);
        Some(())
    }
}

pub(super) fn summarize(text: &str) -> Option<serde_json::Value> {
    if text.len() > LIMIT {
        return None;
    }
    let input = PythonJson::parse(text)?;
    let blocked = input.get("blockedNodes");
    let nodes = blocked.unwrap_or(&input).as_array()?;
    Some(json!({"rows_json":projection::project(nodes, blocked.is_some())?}))
}

#[path = "figma_text_run_projection.rs"]
pub(super) mod projection;

#[test]
fn mixed_numeric_ids_preserve_exact_run_boundaries() {
    let input = PythonJson::parse(
        "[9007199254740993,9007199254740992.0,9007199254740992,-0.0,false,0,true,1,1.5]",
    )
    .unwrap();
    let ids = input.as_array().unwrap();
    let adjacent: Vec<_> = ids
        .windows(2)
        .map(|pair| same(&pair[0], &pair[1]).unwrap())
        .collect();
    assert_eq!(
        adjacent,
        vec![false, true, false, true, true, false, true, false]
    );
    assert_eq!(same(&ids[3], &ids[5]), Some(true));
}
