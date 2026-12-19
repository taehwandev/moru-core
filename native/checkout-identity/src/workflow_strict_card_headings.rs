//! owner: required strict-card heading checks.
//! allowed imports: bounded JSON and prepared Markdown.
//! forbidden imports: filesystem, Git, network and diagnostics.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ordered missing headings and Python whitespace boundaries.
use serde_json::{json, Value};

const HEADINGS: [&str; 7] = [
    "## Use When",
    "## Decision Rule",
    "## Common Rationalizations",
    "## Red Flags",
    "## Do Not",
    "## Stop If",
    "## Verification",
];

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let (texts, limit) = if let Some(values) = input.get("long_texts") {
        (values.as_array()?, 65_536)
    } else {
        (input.get("texts")?.as_array()?, 8192)
    };
    if input.as_object()?.len() != 1 || texts.len() > 16 {
        return None;
    }
    let rows = texts
        .iter()
        .map(|text| {
            let text = text.as_str()?;
            (text.chars().take(limit + 1).count() <= limit).then(|| missing_headings(text))
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

fn missing_headings(text: &str) -> u8 {
    let mut missing = (1 << HEADINGS.len()) - 1;
    for line in text.split('\n') {
        for (i, heading) in HEADINGS.iter().enumerate() {
            if line.strip_prefix(*heading).is_some_and(|suffix| {
                suffix
                    .chars()
                    .next()
                    .is_none_or(|ch| ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f'))
            }) {
                missing &= !(1 << i);
            }
        }
    }
    missing
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_unicode_whitespace_and_rejects_heading_prefixes() {
        let result = validate(&json!({"texts": [
            "## Use When\u{a0}more\n## VerificationExtra\n ## Decision Rule"
        ]}));
        assert_eq!(result, Some(json!({"rows": [126]})));
        assert!(validate(&json!({"texts": ["a".repeat(8193)]})).is_none());
    }
}
