//! owner: PythonText; allowed imports: std, serde JSON and generated Unicode tables;
//! forbidden imports: runtime Python/process/network; callers/tests: manifest validators,
//! CLI adapters and subject tests; verification: exhaustive scalar golden digest.
use std::fmt::Write;
#[path = "python_utf8.rs"]
mod utf8;
pub(crate) use utf8::PythonUtf8;
include!(concat!(env!("OUT_DIR"), "/python_text_contract.rs"));
include!(concat!(env!("OUT_DIR"), "/lower_context.rs"));

pub(crate) struct PythonText;
impl PythonText {
    pub(crate) fn lowercase(text: &str) -> String {
        if text.is_ascii() {
            return text.to_ascii_lowercase();
        }
        // Greek capital sigma depends on surrounding cased characters.
        let mut lowered = String::with_capacity(text.len());
        for (offset, ch) in text.char_indices() {
            if ch == 'Σ' && Self::final_sigma(&text[..offset], &text[offset + ch.len_utf8()..]) {
                lowered.push('ς');
            } else {
                Self::push_lower_scalar(&mut lowered, ch);
            }
        }
        lowered
    }

    /// Evaluate the original string before token filtering or case expansion.
    pub(crate) fn final_sigma(before: &str, after: &str) -> bool {
        let visible = |c: &char| LOWER_IGNORED.binary_search(&(*c as u32)).is_err();
        let cased = |c: char| LOWER_CASED.binary_search(&(c as u32)).is_ok();
        before.chars().rev().find(visible).is_some_and(cased)
            && !after.chars().find(visible).is_some_and(cased)
    }

    /// A single scalar's mapping. Callers handle contextual final sigma.
    pub(crate) fn push_lower_scalar(output: &mut String, ch: char) {
        if ch.is_ascii() {
            output.push(ch.to_ascii_lowercase());
        } else if let Ok(index) = LOWERCASE.binary_search_by_key(&(ch as u32), |row| row.0) {
            output.push_str(LOWERCASE[index].1);
        } else {
            output.push(ch);
        }
    }

    /// Values accepted by both supported argparse negative-number grammars.
    pub(crate) fn ordinary_option_value(value: &str) -> bool {
        if !value.starts_with('-') || value == "-" {
            return true;
        }
        let number = &value[1..];
        let number = number.strip_suffix('\n').unwrap_or(number);
        let digits = |part: &str| !part.is_empty() && part.chars().all(Self::decimal);
        match number.split_once('.') {
            Some((whole, fraction)) => (whole.is_empty() || digits(whole)) && digits(fraction),
            None => digits(number),
        }
    }

    pub(crate) fn json_ascii(text: &str) -> Option<String> {
        let escaped = serde_json::to_string(text).ok()?;
        Some(Self::escape_json_unicode(&escaped))
    }

    pub(crate) fn escape_json_unicode(escaped: &str) -> String {
        let mut result = String::new();
        for character in escaped.chars() {
            if character >= '\u{7f}' {
                for unit in character.encode_utf16(&mut [0; 2]) {
                    write!(result, "\\u{unit:04x}").unwrap();
                }
            } else {
                result.push(character);
            }
        }
        result
    }

    pub(crate) fn matches_unicode_version(version: &str) -> bool {
        version == UNICODE_VERSION
    }

    pub(crate) fn repr(value: &str) -> String {
        Self::repr_codepoints(value.chars().map(u32::from), value.len())
    }

    pub(crate) fn repr_utf8_surrogateescape(value: &[u8]) -> String {
        let points = value.utf8_chunks().flat_map(|chunk| {
            chunk
                .valid()
                .chars()
                .map(u32::from)
                .chain(chunk.invalid().iter().map(|byte| 0xdc00 + u32::from(*byte)))
        });
        Self::repr_codepoints(points, value.len())
    }

    fn repr_codepoints(points: impl Iterator<Item = u32> + Clone, byte_len: usize) -> String {
        let quote = if points.clone().any(|point| point == u32::from('\''))
            && !points.clone().any(|point| point == u32::from('"'))
        {
            '"'
        } else {
            '\''
        };
        let mut output = String::with_capacity(byte_len + 2);
        output.push(quote);
        for point in points {
            match char::from_u32(point) {
                Some('\\') => output.push_str("\\\\"),
                Some('\t') => output.push_str("\\t"),
                Some('\n') => output.push_str("\\n"),
                Some('\r') => output.push_str("\\r"),
                Some(c) if c == quote => {
                    output.push('\\');
                    output.push(c);
                }
                Some(c) if Self::printable(c) => output.push(c),
                _ => {
                    if point <= 0xff {
                        write!(output, "\\x{point:02x}").unwrap();
                    } else if point <= 0xffff {
                        write!(output, "\\u{point:04x}").unwrap();
                    } else {
                        write!(output, "\\U{point:08x}").unwrap();
                    }
                }
            }
        }
        output.push(quote);
        output
    }
    pub(crate) fn decimal(character: char) -> bool {
        Self::contains(DECIMAL, character)
    }
    pub(crate) fn decimal_value(character: char) -> Option<u8> {
        let cp = character as u32;
        let index = DECIMAL.partition_point(|(_, end)| *end < cp);
        let (start, _) = DECIMAL.get(index)?;
        (cp >= *start).then(|| ((cp - start) % 10) as u8)
    }
    pub(crate) fn splitlines(text: &str) -> Vec<&str> {
        let mut lines = Vec::new();
        let mut chars = text.char_indices().peekable();
        let mut start = 0;
        while let Some((index, ch)) = chars.next() {
            if matches!(
                ch,
                '\n' | '\r'
                    | '\u{b}'
                    | '\u{c}'
                    | '\u{1c}'
                    | '\u{1d}'
                    | '\u{1e}'
                    | '\u{85}'
                    | '\u{2028}'
                    | '\u{2029}'
            ) {
                lines.push(&text[start..index]);
                start = index + ch.len_utf8();
                if ch == '\r' && chars.next_if(|&(_, next)| next == '\n').is_some() {
                    start += 1;
                }
            }
        }
        if start < text.len() {
            lines.push(&text[start..]);
        }
        lines
    }

    pub(crate) fn whitespace(character: char) -> bool {
        Self::contains(WHITESPACE, character)
    }
    pub(crate) fn word(character: char) -> bool {
        if character.is_ascii() {
            character.is_ascii_alphanumeric() || character == '_'
        } else {
            Self::contains(WORD, character)
        }
    }
    pub(crate) fn identifier_char(character: char, first: bool) -> bool {
        Self::contains(if first { IDENT_START } else { IDENT_CONTINUE }, character)
    }

    pub(crate) fn printable(character: char) -> bool {
        Self::contains(PRINTABLE, character)
    }
    fn contains(ranges: &[(u32, u32)], character: char) -> bool {
        let codepoint = character as u32;
        let index = ranges.partition_point(|(_, end)| *end < codepoint);
        ranges
            .get(index)
            .is_some_and(|(start, _)| *start <= codepoint)
    }
}
#[cfg(test)]
#[path = "python_text_tests.rs"]
mod tests;
