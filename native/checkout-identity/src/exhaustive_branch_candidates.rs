//! owner: exhaustive merged-branch candidate policy;
//! allowed imports: exhaustive_scope and serde_json;
//! forbidden imports: git, filesystem, processes and cleanup execution;
//! callers/tests: completion_process and test_exhaustive_scope_native_callers;
//! verification: focused branch inventory tests and rustfmt.
use super::exhaustive_scope;
use serde_json::Value;

pub(super) fn select(payload: &Value) -> Option<Value> {
    let mut parsed = exhaustive_scope::decide("exhaustive-merged-branches", payload)?;
    parsed.get_mut("branches")?.as_array_mut()?.retain(
        |name| matches!(name.as_str(), Some(branch) if branch != "main" && branch != "master"),
    );
    Some(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn excludes_only_exact_protected_names_after_parsing() {
        let expected = json!({"branches":["+kept","Main","topic/main"]});
        for payload in [
            json!({"merged_z":"main\0\nMain\0\nmaster\0\n+kept\0\ntopic/main\0\nMain\0\n"}),
            json!({"branch_lines":"* busy\n+ active\n  master\n  main\n  +kept\n  Main\n  topic/main\n"}),
        ] {
            assert_eq!(select(&payload).as_ref(), Some(&expected));
        }
        assert_eq!(select(&json!({"merged_z":"partial"})), None);
    }
}
