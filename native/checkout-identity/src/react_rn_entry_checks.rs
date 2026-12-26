//! owner: React/RN entry checks; allowed imports: std, serde_json; forbidden imports: filesystem, process, network; callers/tests: completion_process and test_react_rn_external_skill_manifest_policy_native; verification: manifest tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 1 {
        return None;
    }
    let mut checks = Vec::new();
    for row in payload.get("rows")?.as_array()? {
        let [path, digest] = row.as_array()?.as_slice() else {
            return None;
        };
        let path = path.as_str()?;
        let digest = digest.as_str()?;
        let relative = path.ends_with("/SKILL.md")
            && !path.starts_with('/')
            && !path.split('/').any(|part| part == "..");
        let valid_hash = digest.len() == 64
            && digest
                .bytes()
                .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'));
        checks.push([relative, valid_hash]);
    }
    Some(json!({"checks": checks}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn independent_checks_in_input_order() {
        let rows = json!([
            ["한/../SKILL.md", "a".repeat(64)],
            ["a..b/SKILL.md", "A".repeat(64)]
        ]);
        assert_eq!(
            validate(&json!({"rows": rows})),
            Some(json!({"checks":[[false,true],[true,false]]}))
        );
        assert!(validate(&json!({"rows":[["x",false]]})).is_none());
    }
}
