//! owner: masked brace balance and selector starts for structure review.
//! allowed imports: existing whitespace rules and in-memory JSON lines.
//! forbidden imports: filesystem, Git execution, approval and mutation.
//! callers/tests: block span batch and Python regex parity fixtures.
//! verification: escaped quotations, comments, at-rules and line preservation.
use super::structure_code_blocks::StructureCodeBlocks;
use crate::text::Text;
use serde_json::Value;

pub(super) struct StructureStyleBlocks;

impl StructureStyleBlocks {
    pub(super) fn prepare(
        lines: &[Value],
        styles: bool,
        unicode_matches: bool,
    ) -> Option<(Vec<i64>, Vec<(usize, String)>)> {
        let source = lines
            .iter()
            .map(|value| value.as_str().filter(|line| !line.contains('\n')))
            .collect::<Option<Vec<_>>>()?;
        let joined = source.join("\n");
        let masked = Self::mask(&joined)?;
        let mut deltas = Vec::with_capacity(lines.len());
        let mut starts = Vec::new();
        for (index, (line, original)) in masked.split('\n').zip(source).enumerate() {
            let mut delta = 0i64;
            for character in line.bytes() {
                delta += i64::from(character == b'{') - i64::from(character == b'}');
            }
            deltas.push(delta);
            let line = Text::py_strip(line);
            if line.contains('{') {
                let start = if styles {
                    line.strip_suffix('{').is_some_and(|selector| {
                        !selector.is_empty()
                            && !selector.starts_with('@')
                            && !selector.contains(['{', '}'])
                    })
                } else {
                    StructureCodeBlocks::starts(line, unicode_matches)?
                };
                if start {
                    let label: String = Text::py_strip(original)
                        .chars()
                        .take(80)
                        .map(|character| if character == '`' { '\'' } else { character })
                        .collect();
                    starts.push((index, label));
                }
            }
        }
        Some((deltas, starts))
    }

    fn mask(text: &str) -> Option<String> {
        let bytes = text.as_bytes();
        let mut masked = bytes.to_vec();
        let mut index = 0;
        let quotes = Self::quote_ends(bytes);
        let mut missing_comment_end = false;
        while index < bytes.len() {
            let tail = &bytes[index..];
            let end = if tail.starts_with(b"//") {
                Some(
                    index
                        + tail
                            .iter()
                            .position(|byte| *byte == b'\n')
                            .unwrap_or(tail.len()),
                )
            } else if !missing_comment_end && tail.starts_with(b"/*") {
                let length = tail[2..].windows(2).position(|pair| pair == b"*/");
                missing_comment_end = length.is_none();
                length.map(|length| index + length + 4)
            } else {
                quotes[index]
            };
            if let Some(end) = end {
                for byte in &mut masked[index..end] {
                    if *byte != b'\n' {
                        *byte = b' ';
                    }
                }
                index = end;
            } else {
                index += 1;
            }
        }
        String::from_utf8(masked).ok()
    }

    // Each suffix records where a quote of either kind would close. A
    // backslash consumes the next byte, including a newline. Only ASCII
    // syntax matters, so UTF-8 continuation bytes are ordinary text here.
    fn quote_ends(bytes: &[u8]) -> Vec<Option<usize>> {
        let mut ends = vec![None; bytes.len()];
        let mut next = [None; 2];
        let mut after_next = next;
        for (index, byte) in bytes.iter().enumerate().rev() {
            let current = match byte {
                b'\n' => [None; 2],
                b'\\' => after_next,
                b'\'' => {
                    ends[index] = next[0];
                    [Some(index + 1), next[1]]
                }
                b'"' => {
                    ends[index] = next[1];
                    [next[0], Some(index + 1)]
                }
                _ => next,
            };
            after_next = next;
            next = current;
        }
        ends
    }
}
