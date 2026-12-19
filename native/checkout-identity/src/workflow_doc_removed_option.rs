//! owner: detection of removed CLI options in workflow documentation.
//! allowed imports: bounded JSON and in-memory UTF-8 text.
//! forbidden imports: filesystem, Git, network, and workflow mutation.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ASCII token boundaries and Python-compatible line numbers.
use serde_json::{json, Value};

pub(crate) fn removed_cli_option(input: &Value) -> Option<Value> {
    let text = input.get("text")?.as_str()?;
    if input.as_object()?.len() != 1 || text.len() > 65536 {
        return None;
    }
    // Only the character immediately following the option can require Python's Unicode word table.
    if text.match_indices("--gate").any(|(start, token)| {
        text[start + token.len()..]
            .chars()
            .next()
            .is_some_and(|c| !c.is_ascii() && !matches!(c, '\u{85}' | '\u{2028}' | '\u{2029}'))
    }) {
        return None;
    }
    let normalized = text.replace("\r\n", "\n");
    let lines: Vec<_> = normalized
        .split([
            '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ])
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
