//! owner: source validation precedence; allowed imports: serde_json;
//! forbidden imports: network, filesystem, process; callers/tests: completion_process,
//! test_research_triage_policy_native; verification: offline triage tests and rustfmt.
use serde_json::{json, Value};

const ERRORS: [&str; 5] = [
    "Each source must be an object",
    "Each source needs id, url, title, and text",
    "Source ids must be unique",
    "required must be a boolean",
    "published_at must be a string",
];

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let rows = payload.get("checks")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 16_384 {
        return None;
    }
    let mut error = None;
    for row in rows {
        let flags = row.as_array()?;
        if flags.len() != ERRORS.len() {
            return None;
        }
        for (flag, message) in flags.iter().zip(ERRORS) {
            if !flag.as_bool()? && error.is_none() {
                error = Some(message);
            }
        }
    }
    Some(json!({"error": error}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_row_then_first_field() {
        let rows = json!([
            [true, true, false, false, true],
            [false, false, false, false, false]
        ]);
        assert_eq!(
            validate(&json!({"checks":rows})),
            Some(json!({"error":ERRORS[2]}))
        );
        assert!(validate(&json!({"checks":[[1,true,true,true,true]]})).is_none());
    }
}
