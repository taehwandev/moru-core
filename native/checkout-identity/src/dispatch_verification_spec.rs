//! Owner: worker verification declaration validation.
//! Allowed: serde_json, verification selectors. Forbidden: receipts, gate authority, execution and writes.
//! Callers/tests: guarded completion dispatch, workflow_dispatch_verification, stub tests.
//! Verification: strict request shape, supported Python identifiers and fallback.

use crate::next_verification::VerificationSelectors;
use serde_json::{json, Value};

pub(crate) fn spec(payload: &Value) -> Option<Value> {
    let declaration = payload.get("declaration")?.as_object()?;
    let invalid = || json!({"required": true, "spec": {"invalid": true}});
    if declaration
        .keys()
        .any(|key| !matches!(key.as_str(), "required" | "selectors" | "test_directory"))
    {
        return Some(invalid());
    }
    let required = match declaration.get("required") {
        Some(value) => value.as_bool()?,
        None => true,
    };
    let selectors: &[Value] = match declaration.get("selectors") {
        Some(value) => value.as_array()?,
        None => &[],
    };
    let directory = match declaration.get("test_directory") {
        Some(value) => value.as_str()?,
        None => "tests",
    };
    if selectors.len() > 64
        || directory.is_empty()
        || directory.starts_with('/')
        || directory.split('/').any(|part| part == "..")
    {
        return Some(invalid());
    }
    for selector in selectors {
        let name = selector.as_str()?;
        // Python counts the whole dotted selector in code points, not UTF-8 bytes.
        if name.chars().nth(240).is_some() {
            return Some(invalid());
        }
        for part in name.split('.') {
            if !VerificationSelectors::supported_identifier(part)? {
                return Some(invalid());
            }
        }
    }
    Some(
        json!({"required": required, "spec": {"selectors": selectors, "test_directory": directory}}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_selectors_keep_order_duplicates_and_character_limit() {
        let names = json!([
            "검증.방법2",
            "測試.テスト",
            "검증.방법2",
            "café.검증",
            "한".repeat(240)
        ]);
        let input = json!({"declaration":{"required":false, "selectors":names}});
        assert_eq!(
            spec(&input),
            Some(json!({"required":false,"spec":{"selectors":names,"test_directory":"tests"}}))
        );
    }

    #[test]
    fn malformed_optional_selector_still_requires_verification() {
        for name in ["검증..방법", "검증.1회", "검증-실패", &"한".repeat(241)] {
            let input = json!({"declaration":{"required":false,"selectors":[name]}});
            assert_eq!(
                spec(&input),
                Some(json!({"required":true,"spec":{"invalid":true}}))
            );
        }
        assert!(spec(&json!({"declaration":{"selectors":["\u{301}a.검증"]}})).is_none());
    }
}
