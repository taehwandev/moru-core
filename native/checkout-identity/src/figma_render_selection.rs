//! owner: prepared Figma render and style selection; allowed imports: serde_json;
//! forbidden imports: network, filesystem and process APIs;
//! callers/tests: extraction rows and offline render selection tests;
//! verification: Python fallback fixtures and Rust source checks.
use serde_json::{json, Value};

pub(super) fn compute(operation: &str, input: &Value) -> Option<Value> {
    match operation {
        "figma-render-response" => response_winners(input),
        "figma-render-warnings" | "figma-style-missing" => select(input, Value::as_bool),
        "figma-frame-eligibility" => eligible_frames(input),
        _ => None,
    }
}

fn response_winners(input: &Value) -> Option<Value> {
    let mut winners = Vec::new();
    for (index, slot) in input.as_array()?.iter().enumerate() {
        let slot = usize::try_from(slot.as_u64()?).ok()?;
        match slot.cmp(&winners.len()) {
            std::cmp::Ordering::Less => winners[slot] = index,
            std::cmp::Ordering::Equal => winners.push(index),
            std::cmp::Ordering::Greater => return None,
        }
    }
    Some(json!(winners))
}

fn eligible_frames(input: &Value) -> Option<Value> {
    select(input, |value| {
        if value.is_null() {
            return Some(false);
        }
        Some(matches!(
            value.as_str()?,
            "FRAME"
                | "COMPONENT"
                | "COMPONENT_SET"
                | "INSTANCE"
                | "GROUP"
                | "SECTION"
                | "RECTANGLE"
        ))
    })
}

fn select(input: &Value, predicate: impl Fn(&Value) -> Option<bool>) -> Option<Value> {
    let mut indices = Vec::new();
    for (index, row) in input.as_array()?.iter().enumerate() {
        if predicate(row)? {
            indices.push(index);
        }
    }
    Some(json!(indices))
}
