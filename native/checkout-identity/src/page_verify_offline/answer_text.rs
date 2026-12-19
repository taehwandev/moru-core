//! owner: bounded Python answer spelling; allowed imports: PythonText, serde_json, std;
//! forbidden imports: browser, provider, network and filesystem;
//! callers/tests: checklist cleaner and answer batches with scalar and nested fixtures;
//! verification: direct and combined parity, unsupported depth and map order decline.

use crate::python_text::PythonText;
use serde_json::Value;
use std::borrow::Cow;

// Inside a container Python retains falsey values and quotes strings.
// Multi-key objects need the original insertion order, which may be lost.
fn nested_repr(value: &Value, depth: usize, out: &mut String) -> Option<()> {
    if depth > 8 {
        return None;
    }
    match value {
        Value::Null => out.push_str("None"),
        Value::Bool(flag) => out.push_str(if *flag { "True" } else { "False" }),
        Value::String(s) => out.push_str(&PythonText::repr(s)),
        Value::Number(n) if !n.is_f64() => out.push_str(&n.to_string()),
        Value::Array(items) if items.len() <= 128 => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index != 0 {
                    out.push_str(", ");
                }
                nested_repr(item, depth + 1, out)?;
            }
            out.push(']');
        }
        Value::Object(fields) if fields.len() <= 1 => {
            out.push('{');
            if let Some((name, item)) = fields.iter().next() {
                out.push_str(&PythonText::repr(name));
                out.push_str(": ");
                nested_repr(item, depth + 1, out)?;
            }
            out.push('}');
        }
        _ => return None,
    }
    Some(())
}

// Top-level answer fields use str(value or "").
pub(crate) fn answer_text<'a>(answer: &'a Value, key: &str) -> Option<Cow<'a, str>> {
    let empty = Cow::Borrowed("");
    match answer.get(key) {
        None | Some(Value::Null | Value::Bool(false)) => Some(empty),
        Some(Value::String(value)) => Some(Cow::Borrowed(value)),
        Some(Value::Bool(true)) => Some(Cow::Borrowed("True")),
        Some(Value::Number(n)) if n.as_f64() == Some(0.0) => Some(empty),
        Some(Value::Number(n)) if !n.is_f64() => Some(Cow::Owned(n.to_string())),
        Some(Value::Array(values)) if values.is_empty() => Some(empty),
        Some(Value::Object(values)) if values.is_empty() => Some(empty),
        Some(value @ (Value::Array(_) | Value::Object(_))) => {
            let mut rendered = String::new();
            nested_repr(value, 0, &mut rendered)?;
            Some(Cow::Owned(rendered))
        }
        _ => None,
    }
}
