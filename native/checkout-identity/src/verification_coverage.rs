//! owner: selector coverage over validated verification history.
//! allowed imports: JSON and standard-library collections.
//! forbidden imports: filesystem, authority checks and process execution.
//! callers/tests: completion probe and verification receipt selection fixtures.
//! verification: ordered coverage, interrupted runs and later failure overlap.
use serde_json::{json, Value};

pub(super) struct VerificationCoverage;

impl VerificationCoverage {
    pub(super) fn collect(payload: &Value) -> Option<Value> {
        let selectors = strings(&payload["selectors"])?;
        let directory = payload["test_directory"].as_str()?;
        let mut covered: Vec<(&str, &str)> = Vec::new();
        for fact in payload["facts"].as_array()? {
            if fact.is_null() {
                covered.clear();
            } else if fact["test_directory"].as_str()? == directory {
                let requested = strings(&fact["selectors"])?;
                if fact["successful"].as_bool()? {
                    let passed = strings(&fact["passed_ids"])?;
                    let labels = strings(&fact["passed_selectors"])?;
                    let id = fact["id"].as_str()?;
                    for selector in selectors.iter().copied().filter(|selector| {
                        (requested.is_empty()
                            || requested.iter().any(|item| descendant(selector, item)))
                            && passed
                                .iter()
                                .chain(&labels)
                                .any(|item| covers(item, selector))
                    }) {
                        if let Some(entry) = covered.iter_mut().find(|entry| entry.0 == selector) {
                            entry.1 = id;
                        } else {
                            covered.push((selector, id));
                        }
                    }
                } else {
                    let affected = affected_selectors(fact, requested)?;
                    covered.retain(|(selector, _)| {
                        !affected.is_empty()
                            && !affected
                                .iter()
                                .any(|item| covers(item, selector) || descendant(selector, item))
                    });
                }
            }
        }
        Some(json!({"coverage": covered}))
    }
}

fn affected_selectors<'a>(fact: &'a Value, requested: Vec<&'a str>) -> Option<Vec<&'a str>> {
    let failed: Vec<_> = strings(&fact["failed_ids"])?
        .into_iter()
        .map(|item| {
            item.strip_prefix("unittest.loader._FailedTest.")
                .unwrap_or(item)
        })
        .collect();
    if fact["ids_complete"].as_bool()? && !failed.is_empty() {
        // Python remains the reference for Unicode identifiers.
        if failed.iter().any(|item| !item.is_ascii()) {
            return None;
        }
        if failed.iter().all(|item| item.split('.').all(identifier)) {
            return Some(failed);
        }
    }
    Some(requested)
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn descendant(value: &str, prefix: &str) -> bool {
    value == prefix
        || value
            .strip_prefix(prefix)
            .is_some_and(|tail| tail.starts_with('.'))
}

fn covers(value: &str, selector: &str) -> bool {
    descendant(value, selector)
        || value
            .strip_suffix(selector)
            .is_some_and(|prefix| prefix.ends_with("_FailedTest."))
}

fn identifier(value: &str) -> bool {
    let mut bytes = value.bytes();
    bytes
        .next()
        .is_some_and(|byte| byte == b'_' || byte.is_ascii_alphabetic())
        && bytes.all(|byte| byte == b'_' || byte.is_ascii_alphanumeric())
}
