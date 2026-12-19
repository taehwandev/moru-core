//! owner: detection of removed CLI options in workflow documentation.
//! allowed imports: bounded JSON and in-memory UTF-8 text.
//! forbidden imports: filesystem, Git, network, and workflow mutation.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ASCII token boundaries and Python-compatible line numbers.
use serde_json::{json, Value};

#[path = "workflow_doc_option_lines.rs"]
pub(super) mod option_lines;

pub(crate) fn removed_cli_option(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 1 {
        return None;
    }
    let mut result = json!({});
    result["lines"] = option_lines::scan(input.get("text")?.as_str()?)?;
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_ambiguous_suffixes_oversized_and_unexpected_inputs() {
        for input in [
            json!({"text": "--gateé"}),
            json!({"text": "a".repeat(65537)}),
            json!({"text": false}),
            json!({"text": "--gate", "extra": 0}),
        ] {
            assert!(removed_cli_option(&input).is_none());
        }
    }
}
