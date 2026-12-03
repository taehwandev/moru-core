//! owner: detection of removed CLI options in workflow documentation.
//! allowed imports: bounded JSON and in-memory ASCII text.
//! forbidden imports: filesystem, Git, network, and workflow mutation.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ASCII token boundaries and Python-compatible line numbers.
use serde_json::{json, Value};

pub(crate) fn removed_cli_option(input: &Value) -> Option<Value> {
    let text = input.get("text")?.as_str()?;
    if input.as_object()?.len() != 1 || !text.is_ascii() || text.len() > 65536 {
        return None;
    }
    let normalized = text.replace("\r\n", "\n");
    let lines: Vec<_> = normalized
        .split(['\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e'])
        .enumerate()
        .filter_map(|(index, line)| {
            line.match_indices("--gate")
                .any(|(start, token)| {
                    !line
                        .as_bytes()
                        .get(start + token.len())
                        .is_some_and(|next| {
                            next.is_ascii_alphanumeric() || matches!(*next, b'-' | b'_')
                        })
                })
                .then_some(index + 1)
        })
        .collect();
    Some(json!({"lines": lines}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_non_ascii_oversized_and_unexpected_inputs() {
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
