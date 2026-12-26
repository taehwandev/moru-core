//! owner: React/RN inventory diagnostics; allowed imports: std, serde_json;
//! forbidden imports: filesystem, network, process, environment;
//! callers/tests: completion_process, test_react_rn_external_skill_manifest_policy_native;
//! verification: rustfmt and inventory parity fixtures.

use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let total = payload.get("total")?.as_u64()?;
    let paths = payload.get("paths")?.as_array()?;
    let installed = payload.get("installable")?.as_u64()?;
    let counts = payload.get("provider_counts")?.as_object()?;
    let snapshot = payload.get("snapshot")?.as_array()?;
    if payload.as_object()?.len() != 5
        || snapshot.len() != 3
        || installed > paths.len() as u64
        || paths.len() as u64 > total
    {
        return None;
    }
    let mut unique = BTreeSet::new();
    let mut previous = None;
    let mut unordered = false;
    for path in paths {
        let name = path.as_str()?;
        unordered |= previous.is_some_and(|last: &str| last > name);
        previous = Some(name);
        unique.insert(name);
    }
    let mut failures = Vec::new();
    if total != 41 || unique.len() != paths.len() {
        failures.push("manifest must contain 41 unique SKILL.md paths");
    }
    if unordered {
        failures.push("manifest SKILL.md paths must stay sorted");
    }
    if installed != 32 {
        failures.push("manifest must identify exactly 32 installable skills");
    }
    let expected = [
        ("vercel", 4),
        ("expo", 20),
        ("callstack", 7),
        ("software_mansion", 1),
    ];
    if counts.len() != expected.len()
        || expected
            .iter()
            .any(|(provider, n)| counts.get(*provider).and_then(Value::as_u64) != Some(*n))
    {
        failures.push("installable provider counts must remain Vercel 4, Expo 20, Callstack 7, Software Mansion 1");
    }
    if snapshot
        .iter()
        .zip([32.0, 9.0, 41.0])
        .any(|(v, n)| v.as_f64() != Some(n))
    {
        failures.push("snapshot counts must declare 32 installable, 9 nested, and 41 total");
    }
    Some(json!({"failures": failures}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_diagnostic_order() {
        let mut facts = json!({"total": 3, "paths": ["b","a","a"], "installable": 0,
            "provider_counts": {}, "snapshot": [32.0,9,41]});
        let result = validate(&facts).unwrap();
        let errors = result["failures"].as_array().unwrap();
        assert_eq!(errors.len(), 4);
        assert_eq!(errors[1], "manifest SKILL.md paths must stay sorted");
        facts["total"] = json!(true);
        assert!(validate(&facts).is_none());
    }
}
