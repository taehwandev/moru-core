//! owner: bounded ASCII start-input format normalization;
//! allowed imports: serde_json;
//! forbidden imports: files, clocks, environment, shells, providers and authority policy;
//! callers/tests: completion probe (`--completion-probe`) and `scripts/agent_input_normalizer.py`;
//! verification: inline Rust unit tests and `tests/test_agent_input_normalizer.py`.

use serde_json::{json, Value};

const MAX_INTENT_SLUG_LEN: usize = 40;
const MAX_SAFE_SLUG_LEN: usize = 41;
const MAX_NATIVE_SLUG_INPUT_LEN: usize = 128;
const MAX_NATIVE_ALIAS_LEN: usize = 32;

pub(crate) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "input-normalizer-intent-slug" => coerce_intent_slug_probe(payload),
        "input-normalizer-decision-source-alias" => decision_source_alias_probe(payload),
        _ => None,
    }
}

fn coerce_intent_slug_probe(payload: &Value) -> Option<Value> {
    let object = payload.as_object()?;
    if object.len() != 1 {
        return None;
    }
    let text = object.get("text")?.as_str()?;
    if text.is_empty()
        || text.len() > MAX_NATIVE_SLUG_INPUT_LEN
        || !text.bytes().all(is_allowed_slug_input_byte)
    {
        return None;
    }
    let (slug, normalized) = coerce_ascii_intent_slug(text);
    Some(json!({"slug": slug, "normalized": normalized}))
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

fn is_allowed_slug_input_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-' | b'/' | b'.')
}

fn is_allowed_alias_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-')
}

fn is_safe_slug(candidate: &str) -> bool {
    let bytes = candidate.as_bytes();
    if bytes.len() < 2 || bytes.len() > MAX_SAFE_SLUG_LEN {
        return false;
    }
    bytes[0].is_ascii_lowercase()
        && bytes[1..].iter().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'_' | b'-')
        })
}

fn coerce_ascii_intent_slug(text: &str) -> (String, bool) {
    let folded = text.replace('-', "_");
    if is_safe_slug(&folded) {
        return (folded, false);
    }

    let mut collapsed = String::with_capacity(text.len());
    let mut prev_underscore = false;
    for byte in text.bytes() {
        let lower = byte.to_ascii_lowercase();
        if lower.is_ascii_lowercase() || lower.is_ascii_digit() {
            collapsed.push(lower as char);
            prev_underscore = false;
        } else if !prev_underscore && !collapsed.is_empty() {
            collapsed.push('_');
            prev_underscore = true;
        }
    }
    while collapsed.ends_with('_') {
        collapsed.pop();
    }
    if collapsed.is_empty() {
        return (text.to_owned(), false);
    }

    let mut slug = if collapsed.as_bytes()[0].is_ascii_lowercase() {
        collapsed
    } else {
        format!("task_{collapsed}")
    };
    if slug.len() > MAX_INTENT_SLUG_LEN {
        slug.truncate(MAX_INTENT_SLUG_LEN);
        while slug.ends_with('_') {
            slug.pop();
        }
    }
    if slug.len() < 2 || !is_safe_slug(&slug) {
        return (text.to_owned(), false);
    }
    (slug, true)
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
    fn intent_slug_matches_python_coercion_and_already_safe_folding() {
        assert_eq!(
            probe(
                "input-normalizer-intent-slug",
                &json!({"text": "phase2-sidebar-grouping-and-hq-lab-autoclose"})
            ),
            Some(json!({
                "slug": "phase2_sidebar_grouping_and_hq_lab_autoc",
                "normalized": true
            }))
        );
        assert_eq!(
            probe(
                "input-normalizer-intent-slug",
                &json!({"text": "Fix/Auth.Token"})
            ),
            Some(json!({"slug": "fix_auth_token", "normalized": true}))
        );
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": "fix_auth"})),
            Some(json!({"slug": "fix_auth", "normalized": false}))
        );
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": "fix-auth"})),
            Some(json!({"slug": "fix_auth", "normalized": false}))
        );
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": "123-fix"})),
            Some(json!({"slug": "task_123_fix", "normalized": true}))
        );
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": "---"})),
            Some(json!({"slug": "---", "normalized": false}))
        );
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": "A"})),
            Some(json!({"slug": "A", "normalized": false}))
        );
        let safe_41 = "a".repeat(41);
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": safe_41})),
            Some(json!({"slug": "a".repeat(41), "normalized": false}))
        );
        let upper_41 = "A".repeat(41);
        assert_eq!(
            probe("input-normalizer-intent-slug", &json!({"text": upper_41})),
            Some(json!({"slug": "a".repeat(40), "normalized": true}))
        );
    }

    #[test]
    fn intent_slug_declines_prose_unicode_empty_and_overlong_payloads() {
        for bad in [
            json!({"text": ""}),
            json!({"text": "please fix every single bug"}),
            json!({"text": "fix auth"}),
            json!({"text": "버그-수정"}),
            json!({"text": "a".repeat(129)}),
            json!({"text": "fix_auth", "extra": true}),
            json!({"text": 123}),
        ] {
            assert_eq!(probe("input-normalizer-intent-slug", &bad), None);
        }
    }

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
