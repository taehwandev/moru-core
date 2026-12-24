//! owner: repeated judge archive row layout; allowed imports: serde_json;
//! forbidden imports: filesystem, network, providers and session state;
//! callers/tests: page_verify_output, judge_service and RemoteJudgeTests;
//! verification: two-space JSON indentation, empty arrays and shape bounds.

use serde_json::{json, Value};

/// A null shape entry denotes a string, an integer a list of that many strings.
/// Every key and string stays in the judge process and occupies one NUL slot.
pub(super) fn render(shape: &[Value]) -> Option<Value> {
    if !(1..=16).contains(&shape.len()) {
        return None;
    }
    let mut row = String::from("  {\n");
    for (index, field) in shape.iter().enumerate() {
        if index != 0 {
            row.push_str(",\n");
        }
        row.push_str("    \0: ");
        if field.is_null() {
            row.push('\0');
            continue;
        }
        match field.as_u64()? {
            0 => row.push_str("[]"),
            count @ 1..=16 => {
                row.push_str("[\n      \0");
                for _ in 1..count {
                    row.push_str(",\n      \0");
                }
                row.push_str("\n    ]");
            }
            _ => return None,
        }
    }
    row.push_str("\n  }");
    Some(json!({"row": row}))
}

#[cfg(test)]
mod tests {
    use super::super::probe;
    use serde_json::{json, Value};

    #[test]
    fn archive_layout_keeps_only_ordered_key_and_string_slots() {
        assert_eq!(
            probe(&json!({"mode":"archive_row","shape":[null, 2, 0]})),
            Some(
                json!({"row": "  {\n    \0: \0,\n    \0: [\n      \0,\n      \0\n    ],\n    \0: []\n  }"})
            )
        );
        let largest = vec![16; 16];
        let row = probe(&json!({"mode":"archive_row","shape":largest})).unwrap();
        assert_eq!(row["row"].as_str().unwrap().matches('\0').count(), 16 * 17);
    }

    #[test]
    fn archive_layout_rejects_unknown_or_unbounded_shapes() {
        for shape in [
            json!([]),
            json!([false]),
            json!([-1]),
            json!([1.5]),
            json!([17]),
            json!([null, "text"]),
            Value::Array(vec![Value::Null; 17]),
        ] {
            assert!(probe(&json!({"mode":"archive_row","shape":shape})).is_none());
        }
        assert!(probe(&json!({"mode":"archive_row","shape":[null],"keys":[]})).is_none());
    }
}
