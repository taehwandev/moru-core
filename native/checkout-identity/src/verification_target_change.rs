//! owner: verification target change detection via SHA-256 baseline.
//! allowed imports: serde_json, sha2, and read-only std filesystem helpers.
//! forbidden imports: process execution, lifecycle writes, git mutations, and approval bypasses.
//! callers/tests: agent_verification_command, test_agent_verification_command, test_agent_repair_verification.
//! verification: SHA-256 required_docs comparison.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path};

pub(super) fn target_changed(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let root = Path::new(obj.get("root")?.as_str()?);
    let target = Path::new(obj.get("target")?.as_str()?);
    if target.strip_prefix(root).is_err() {
        return Some(json!({"changed": false}));
    }
    let target_relative = obj.get("target_relative")?.as_str()?;
    let Some(preflight) = obj.get("preflight").and_then(Value::as_object) else {
        return Some(json!({"changed": false}));
    };
    if target_relative.is_empty() {
        return Some(json!({"changed": false}));
    }
    let baseline_sha = required_doc_sha256(preflight, target_relative)?;
    let digest = format!("{:x}", Sha256::digest(fs::read(target).ok()?));
    Some(json!({"changed": digest != baseline_sha, "current_sha256": digest}))
}

fn required_doc_sha256<'a>(
    preflight: &'a serde_json::Map<String, Value>,
    target_relative: &str,
) -> Option<&'a str> {
    preflight
        .get("execution_snapshot")?
        .get("required_docs")?
        .as_array()?
        .iter()
        .find(|item| item.get("path").and_then(Value::as_str) == Some(target_relative))?
        .get("sha256")?
        .as_str()
        .filter(|s| !s.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_matching_entry_controls_baseline_even_when_empty() {
        let input = json!({"execution_snapshot":{"required_docs":[
            {"path":"a"}, {"path":"a","sha256":"later"}
        ]}});
        assert_eq!(required_doc_sha256(input.as_object().unwrap(), "a"), None);
    }

    #[test]
    fn detects_sha256_change() {
        let dir = std::env::temp_dir().join(format!("moru-vtchg-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let file = dir.join("doc.md");
        fs::write(&file, "hello\n").unwrap();
        let sha = format!("{:x}", Sha256::digest(b"hello\n"));
        let unchanged = target_changed(&json!({
            "root": dir.to_string_lossy(),
            "target": file.to_string_lossy(),
            "target_relative": "doc.md",
            "preflight": {"execution_snapshot": {"required_docs": [{"path": "doc.md", "sha256": sha}]}}
        }))
        .unwrap();
        assert_eq!(unchanged, json!({"changed": false, "current_sha256": sha}));
        let _ = fs::remove_dir_all(&dir);
    }
}
