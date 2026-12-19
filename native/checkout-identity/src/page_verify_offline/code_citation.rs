//! owner: offline code citation syntax validation; allowed imports: typed JSON and PythonText;
//! forbidden imports: source reads, path resolution, browser, provider and network I/O;
//! callers/tests: judge_code and offline page verifier fixtures;
//! verification: Python word and decimal boundaries for file-and-line citations.

use crate::python_text::PythonText;
use serde_json::Value;

pub(super) fn flags(citations: &[Value]) -> Option<Vec<bool>> {
    citations
        .iter()
        .map(|value| value.as_str().map(contains_citation))
        .collect()
}

fn contains_citation(text: &str) -> bool {
    // Match Python's \w[\w./-]*\.\w+:\d+ without treating superscripts as decimal digits.
    text.char_indices().any(|(index, ch)| {
        if ch != ':'
            || !text[index + 1..]
                .chars()
                .next()
                .is_some_and(PythonText::decimal)
        {
            return false;
        }
        let path = text[..index]
            .rsplit(|c| !PythonText::word(c) && !matches!(c, '.' | '/' | '-'))
            .next()
            .unwrap_or_default();
        let Some((stem, extension)) = path.rsplit_once('.') else {
            return false;
        };
        !extension.is_empty()
            && extension.chars().all(PythonText::word)
            && stem.chars().any(PythonText::word)
    })
}

#[test]
fn citation_boundaries_match_unicode_regex() {
    for (text, expected) in [
        ("화면.ts:٢", true),
        ("src/界.脚本:４", true),
        ("a.b:²", false),
        (".ts:1", false),
        ("a.b/c:2", false),
        ("🍀.ts:3", false),
        ("a.b:\u{301}2", false),
        ("invalid:2 and x.y:9", true),
    ] {
        assert_eq!(contains_citation(text), expected, "{text}");
    }
    assert!(flags(&[Value::Null]).is_none());
}
