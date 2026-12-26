//! owner: Grok refresh line composition; allowed imports: std, serde_json;
//! forbidden imports: filesystem, environment, process, cache access;
//! callers/tests: completion_process, test_grok_statusline_policy_native;
//! verification: rustfmt and sparse segment fixtures.

use serde_json::{json, Value};

pub(super) fn compose(payload: &Value) -> Option<Value> {
    let segments = payload.get("segments")?.as_array()?;
    if payload.as_object()?.len() != 1 || segments.len() != 6 {
        return None;
    }
    let mut parts = Vec::new();
    for segment in segments {
        let text = segment.as_str()?;
        if !text.is_empty() {
            parts.push(text);
        }
    }
    Some(json!({"line": parts.join(" · ")}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_nonempty_segments_verbatim() {
        let input = json!({"segments": ["한", "", " ", "", "", "한"]});
        assert_eq!(compose(&input), Some(json!({"line": "한 ·   · 한"})));
        assert!(compose(&json!({"segments": ["", "", "", "", "", false]})).is_none());
        assert!(compose(&json!({"segments": []})).is_none());
    }
}
