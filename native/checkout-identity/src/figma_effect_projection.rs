//! owner: Figma effect entry projection; allowed imports: offline paint and
//! ordered JSON; forbidden: provider and I/O; callers/tests: effect candidates,
//! named styles and Figma extraction reference tests.
use super::paint::Paint;
use crate::python_json::{Object, Value};

/// Mirrors `_parse_effect_entry`; `None` declines inputs Python would reject.
pub(super) fn project(effect: &Value) -> Option<Object> {
    let kind = match effect.get("type") {
        None => Value::String(String::new()),
        // Python raises on an unhashable set membership test.
        Some(Value::Array(_) | Value::Object(_)) => return None,
        Some(value) => value.clone(),
    };
    let shadow = matches!(kind.as_str(), Some("DROP_SHADOW" | "INNER_SHADOW"));
    let blur = matches!(kind.as_str(), Some("LAYER_BLUR" | "BACKGROUND_BLUR"));
    let mut entry = Object::new();
    entry.insert("type".into(), kind);
    if shadow {
        let color = &effect["color"];
        let hex = if color.is_object() {
            Paint::solid(color, &Value::Null)?
        } else {
            None
        };
        entry.insert(
            "color".into(),
            hex.map(Value::String).unwrap_or(Value::Null),
        );
        let offset = match effect.get("offset") {
            None => &Value::Null,
            // Python calls `.get` on the present offset value.
            Some(value) if value.is_object() => value,
            Some(_) => return None,
        };
        entry.insert("offsetX".into(), Paint::rounded(&offset["x"])?);
        entry.insert("offsetY".into(), Paint::rounded(&offset["y"])?);
        entry.insert("radius".into(), Paint::rounded(&effect["radius"])?);
        entry.insert("spread".into(), Paint::rounded(&effect["spread"])?);
    } else if blur {
        entry.insert("radius".into(), Paint::rounded(&effect["radius"])?);
    }
    Some(entry)
}
