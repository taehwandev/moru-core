//! owner: bounded guidance body and anatomy; allowed imports: JSON and sibling trigger parsing; forbidden imports: filesystem and process access; callers/tests: guidance validation and graph projection; verification: mixed breaks, character offsets and byte bounds
use super::{has_trigger, whitespace};
use serde_json::{json, Value};

pub(in super::super) struct NodeBody<'a> {
    pub(in super::super) body: &'a str,
    pub(in super::super) start: usize,
    pub(in super::super) facts: Value,
}

impl<'a> NodeBody<'a> {
    pub(in super::super) fn parse(text: &'a str, unicode: bool) -> Option<Self> {
        if (!unicode && !text.is_ascii()) || text.chars().take(8193).count() > 8192 {
            return None;
        }
        let (header, body) = text
            .strip_prefix("---\n")
            .and_then(|rest| rest.split_once("\n---"))
            .map_or(("", text), |(header, body)| {
                (header, body.trim_start_matches('\n'))
            });
        let start = text[..text.len() - body.len()].chars().count();
        Some(Self {
            body,
            start,
            facts: Self::facts(header, body)?,
        })
    }

    pub(super) fn facts(header: &str, body: &str) -> Option<Value> {
        if header.len().checked_add(body.len())? > 65536 {
            return None;
        }
        let breaks = [
            '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ];
        // split_terminator counts both bytes of a CRLF pair as separators.
        let lines = body.split_terminator(breaks).count() - body.matches("\r\n").count();
        Some(json!({
            "use_when": has_trigger(header, "use_when:"),
            "skip_when": has_trigger(header, "skip_when:"),
            "body_lines": lines,
            "verification": body.split('\n').any(|line| line.trim_end_matches(whitespace) == "## Verification"),
        }))
    }
}

#[test]
fn empty_trailing_and_adjacent_line_breaks() {
    for (body, count) in [("", 0), ("\r\n", 1), ("a\r\n\r\nb", 3), ("\r\r\n\u{85}", 3)] {
        assert_eq!(NodeBody::facts("", body).unwrap()["body_lines"], count);
    }
    assert!(NodeBody::facts("a", &"x".repeat(65536)).is_none());
    assert!(NodeBody::parse("한글", false).is_none());
}
