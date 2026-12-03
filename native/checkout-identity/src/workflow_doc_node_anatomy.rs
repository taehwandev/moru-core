//! owner: guidance-node anatomy from prepared text.
//! allowed imports: bounded JSON and in-memory text.
//! forbidden imports: filesystem, Git, network.
//! callers/tests: workflow_doc_node_rules and guidance node validation tests.
//! verification: Python ASCII whitespace, headings and body line counts.
use serde_json::{json, Value};

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let header = input.get("header")?.as_str()?;
    let body = input.get("body")?.as_str()?;
    if input.as_object()?.len() != 2
        || header.len().checked_add(body.len())? > 65536
        || !header.is_ascii()
        || !body.is_ascii()
    {
        return None;
    }
    let normalized = body.replace("\r\n", "\n");
    let line_breaks = ['\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e'];
    Some(json!({
        "use_when": has_trigger(header, "use_when:"),
        "skip_when": has_trigger(header, "skip_when:"),
        "body_lines": normalized.split_terminator(line_breaks).count(),
        "verification": body.split('\n').any(|line| line.trim_end_matches(whitespace) == "## Verification"),
    }))
}

fn whitespace(ch: char) -> bool {
    matches!(ch, '\t'..='\r' | '\x1c'..='\x1f' | ' ')
}

fn has_trigger(header: &str, token: &str) -> bool {
    header.match_indices(token).any(|(start, _)| {
        (start == 0 || header.as_bytes()[start - 1] == b'\n')
            && !header[start + token.len()..]
                .trim_start_matches(whitespace)
                .is_empty()
    })
}
