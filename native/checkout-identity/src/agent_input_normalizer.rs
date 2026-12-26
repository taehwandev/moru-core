//! owner: bounded ASCII start-input format normalization;
//! allowed imports: serde_json;
//! forbidden imports: files, clocks, environment, shells, providers and authority policy;
//! callers/tests: completion probe (`--completion-probe`) and `scripts/agent_input_normalizer.py`;
//! verification: inline Rust unit tests and `tests/test_agent_input_normalizer.py`.

use serde_json::{json, Value};

const MAX_NATIVE_ALIAS_LEN: usize = 32;

pub(crate) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "input-normalizer-decision-source-alias" => decision_source_alias_probe(payload),
        _ => None,
    }
}

fn decision_source_alias_probe(payload: &Value) -> Option<Value> {
    let object = payload.as_object()?;
    if object.len() != 2 {
        return None;
    }
    let alias = object.get("alias")?.as_str()?;
    let has_rest = object.get("has_rest")?.as_bool()?;
    if alias.is_empty()
        || alias.len() > MAX_NATIVE_ALIAS_LEN
        || !alias.bytes().all(is_allowed_alias_byte)
    {
        return None;
    }
    let canonical = if has_rest {
        canonical_decision_source_alias(alias)
    } else {
        None
    };
    Some(json!({"canonical": canonical}))
}

fn is_allowed_alias_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-')
}

fn canonical_decision_source_alias(alias: &str) -> Option<&'static str> {
    match alias.to_ascii_lowercase().as_str() {
        "user" => Some("request"),
        "prompt" | "chat" => Some("conversation"),
        "file" | "code" | "git" => Some("repo"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decision_source_alias_maps_only_known_aliases_when_rest_present() {
        for (alias, canonical) in [
            ("user", Some("request")),
            ("USER", Some("request")),
            ("prompt", Some("conversation")),
            ("chat", Some("conversation")),
            ("file", Some("repo")),
            ("code", Some("repo")),
            ("git", Some("repo")),
            ("assumed", None),
            ("request", None),
            ("conversation", None),
            ("repo", None),
            ("unknown", None),
        ] {
            assert_eq!(
                probe(
                    "input-normalizer-decision-source-alias",
                    &json!({"alias": alias, "has_rest": true})
                ),
                Some(json!({"canonical": canonical}))
            );
        }
        assert_eq!(
            probe(
                "input-normalizer-decision-source-alias",
                &json!({"alias": "user", "has_rest": false})
            ),
            Some(json!({"canonical": Value::Null}))
        );
    }

    #[test]
    fn decision_source_alias_declines_prose_unicode_and_malformed_payloads() {
        for bad in [
            json!({"alias": "", "has_rest": true}),
            json!({"alias": "user prompt", "has_rest": true}),
            json!({"alias": "사용자", "has_rest": true}),
            json!({"alias": "a".repeat(33), "has_rest": true}),
            json!({"alias": "user", "has_rest": "yes"}),
            json!({"alias": "user", "has_rest": true, "rest": "never-allowed"}),
        ] {
            assert_eq!(probe("input-normalizer-decision-source-alias", &bad), None);
        }
    }
}
