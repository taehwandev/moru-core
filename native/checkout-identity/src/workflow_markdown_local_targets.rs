//! owner: classification of prepared Markdown links into local target strings.
//! allowed imports: bounded JSON and in-memory strings.
//! forbidden imports: path reads, path resolution, Git and network.
//! callers/tests: workflow_validate.py and workflow validator transport cases.
//! verification: fragments, title separators, Unicode trim and ASCII URI schemes.
use serde_json::{json, Value};

#[path = "workflow_markdown_link_group.rs"]
pub(super) mod group;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let groups = input.get("links")?.as_array()?;
    if input.as_object()?.len() != 1 || groups.len() > 16 {
        return None;
    }
    let rows = groups
        .iter()
        .map(|group| {
            let links = group.as_array()?;
            group::project(links.iter().map(Value::as_str), |_, target| target)
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"rows": rows}))
}

fn local_target(raw: &str) -> Option<&str> {
    let target = raw
        .trim_matches(|ch: char| ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f'))
        .split('#')
        .next()?
        .split(' ')
        .next()?
        .trim_matches(['<', '>']);
    if target.is_empty() || has_scheme(target) {
        return None;
    }
    Some(target)
}

fn has_scheme(target: &str) -> bool {
    let Some((prefix, _)) = target.split_once(':') else {
        return false;
    };
    let mut bytes = prefix.bytes();
    bytes
        .next()
        .is_some_and(|first| first.is_ascii_alphabetic())
        && bytes.all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, b'+' | b'.' | b'-'))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_budget_is_per_document_and_never_truncates() {
        let full = "한".repeat(8192);
        assert!(validate(&json!({"links":[[full],[full]]})).is_some());
        assert!(validate(&json!({"links":[[full,"a"]]})).is_none());
    }

    #[test]
    fn keeps_link_order_and_distinguishes_uri_schemes_from_paths() {
        assert_eq!(
            validate(&json!({"links": [[
                "\u{a0}<guide.md>#overview", "guide.md title", "#overview", "https://host", "a/b:c"
            ]]})),
            Some(json!({"rows": [["guide.md", "guide.md", null, null, "a/b:c"]]}))
        );
        assert!(validate(&json!({"links": [[true]]})).is_none());
    }
}
