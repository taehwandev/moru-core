//! owner: guidance-node anatomy from prepared text.
//! allowed imports: bounded JSON and in-memory text.
//! forbidden imports: filesystem, Git, network.
//! callers/tests: workflow_doc_node_rules and guidance node validation tests.
//! verification: Python whitespace, headings and body line counts.
use serde_json::Value;
#[path = "workflow_node_body.rs"]
pub(super) mod node_body;

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let header = input.get("header")?.as_str()?;
    let body = input.get("body")?.as_str()?;
    if input.as_object()?.len() != 2 {
        return None;
    }
    node_body::NodeBody::facts(header, body)
}

fn whitespace(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f')
}

fn has_trigger(header: &str, token: &str) -> bool {
    header.match_indices(token).any(|(start, _)| {
        (start == 0 || header.as_bytes()[start - 1] == b'\n')
            && !header[start + token.len()..]
                .trim_start_matches(whitespace)
                .is_empty()
    })
}
