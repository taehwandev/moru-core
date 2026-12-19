//! owner: removed option line numbers; allowed imports: serde_json and standard text; forbidden imports: filesystem and command execution; callers/tests: standalone and Markdown document checks; verification: splitlines, duplicate options and ambiguous Unicode suffixes
use serde_json::Value;

pub(in super::super) fn scan(text: &str) -> Option<Value> {
    if text.len() > 65536 && text.chars().take(65537).count() > 65536 {
        return None;
    }
    let mut lines = Vec::new();
    let (mut cursor, mut number, mut last) = (0, 1usize, 0);
    for (start, token) in text.match_indices("--gate") {
        if let Some(next) = text[start + token.len()..].chars().next() {
            if !next.is_ascii() && !next.is_whitespace() {
                return None;
            }
            if next.is_ascii_alphanumeric() || matches!(next, '-' | '_') {
                continue;
            }
        }
        // Each interval ends at a literal option, so it cannot split a CRLF pair.
        let mut chars = text[cursor..start].chars().peekable();
        while let Some(ch) = chars.next() {
            match ch {
                '\r' => {
                    chars.next_if_eq(&'\n');
                }
                '\n' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}'
                | '\u{2029}' => {}
                _ => continue,
            }
            number += 1;
        }
        cursor = start + token.len();
        if last != number {
            lines.push(Value::from(number));
            last = number;
        }
    }
    Some(Value::Array(lines))
}

#[test]
fn repeated_matches_and_multibyte_bounds() {
    use serde_json::json;
    assert_eq!(
        scan("--gate --gate\r\n--gate_\u{85}--gate\r--gate"),
        Some(json!([1, 3, 4]))
    );
    assert!(scan("--gate --gate명").is_none());
    assert_eq!(
        scan("--gate\u{a0}x --gate\u{3000}\r\n--gate\u{2003}"),
        Some(json!([1, 2]))
    );
    assert!(scan("--gate\u{200b}").is_none());
    assert_eq!(scan(&"한".repeat(65536)), Some(json!([])));
    assert!(scan(&"한".repeat(65537)).is_none());
}
