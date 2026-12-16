//! owner: batch owner-finding and package-role decisions for review purpose checks.
//! allowed imports: structure owner findings, structure package roles and JSON.
//! forbidden imports: filesystem reads, Git execution, writes and approval policy.
//! callers/tests: agent_review_purpose and purpose parity fixtures.
//! verification: exact failure wording, baseline counts and grab-bag package rules.
use super::{
    structure_owner_findings::StructureOwnerFindings,
    structure_package_roles::StructurePackageRoles,
};
use serde_json::{json, Value};

pub(super) struct ReviewPurposeBatch;

impl ReviewPurposeBatch {
    pub(super) fn owner_findings(payload: &Value) -> Option<Value> {
        let failures = StructureOwnerFindings::inspect(payload)?;
        Some(json!({"failures": failures}))
    }

    pub(super) fn package_roles(payload: &Value) -> Option<Value> {
        let paths = payload.get("paths")?.as_array()?;
        let generic = payload.get("generic")?;
        let failures = StructurePackageRoles::failures(paths, generic)?;
        Some(json!({"failures": failures}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delegates_package_role_and_owner_batches() {
        let pkg = ReviewPurposeBatch::package_roles(&json!({
            "paths": [["src/utils/foo.py", "A"]],
            "generic": ["utils"],
        }))
        .expect("package roles");
        assert_eq!(pkg["failures"].as_array().map(Vec::len), Some(1));

        let owners = ReviewPurposeBatch::owner_findings(&json!({
            "files": [{
                "path": "src/a.py",
                "public_count": 2,
                "previous_public_count": 0,
                "public_labels": "A@1, B@3",
                "visible_count": 2,
                "previous_visible_count": 0,
                "visible_labels": "A@1, B@3",
                "roles": [],
                "previous_roles": [],
                "role_labels": "A@1, B@3",
            }],
            "public_limit": 1,
            "visible_limit": 4,
            "role_pairs": [["ui", "data"]],
        }))
        .expect("owner findings");
        assert_eq!(owners["failures"].as_array().map(Vec::len), Some(1));
    }
}
