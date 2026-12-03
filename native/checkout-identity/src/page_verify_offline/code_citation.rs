//! owner: offline code citation syntax validation; allowed imports: typed JSON and ASCII scanning;
//! forbidden imports: source reads, path resolution, browser, provider and network I/O;
//! callers/tests: judge_code and offline page verifier fixtures;
//! verification: ASCII file-and-line parity, Unicode decline to the existing Python regex.

use serde_json::Value;

pub(super) fn flags(citations: &[Value]) -> Option<Vec<bool>> {
    citations
        .iter()
        .map(|value| {
            let evidence = value.as_str()?;
            evidence
                .is_ascii()
                .then(|| contains_citation(evidence.as_bytes()))
        })
        .collect()
}

fn contains_citation(text: &[u8]) -> bool {
    text.windows(2).enumerate().any(|(index, pair)| {
        if pair[0] != b':' || !pair[1].is_ascii_digit() {
            return false;
        }
        let path = text[..index]
            .rsplit(|byte| !word(*byte) && !matches!(*byte, b'.' | b'/' | b'-'))
            .next()
            .unwrap_or_default();
        let Some(dot) = path.iter().rposition(|byte| *byte == b'.') else {
            return false;
        };
        let extension = &path[dot + 1..];
        !extension.is_empty()
            && extension.iter().copied().all(word)
            && path[..dot].iter().copied().any(word)
    })
}

fn word(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_'
}
