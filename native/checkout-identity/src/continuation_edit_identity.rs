//! owner: Claude continuation edit checkpoint identity; allowed imports: PythonJson, serde_json and sha2;
//! forbidden imports: filesystem, environment, process execution and session mutation;
//! callers/tests: completion_process, claude_continuation_hook and test_claude_continuation_hook_policy_native;
//! verification: Python identity parity, sibling edit separation and malformed reply fallback.
use crate::python_json::{PythonJson, Value as PyValue};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub(super) fn identity(payload: &Value) -> Option<Value> {
    let obj = payload.as_object().filter(|obj| obj.len() == 3)?;
    let id = obj.get("tool_use_id")?.as_str()?;
    let tool = obj.get("tool_name")?.as_str()?;
    let path = obj.get("relative")?.as_str()?;
    if id.is_empty() || !matches!(tool, "Edit" | "Write" | "MultiEdit" | "NotebookEdit") {
        return None;
    }
    // The persisted identity includes Python's comma spacing and ASCII escapes.
    let parts = [id, tool, path]
        .into_iter()
        .map(|s| PyValue::String(s.to_owned()))
        .collect();
    let key = PythonJson::render(&PyValue::Array(parts), false, true)?;
    Some(json!({"tool_use_id": format!("{:x}", Sha256::digest(key.as_bytes()))}))
}

#[test]
fn edit_identity_matches_python_and_declines_incomplete_events() {
    let mut event = json!({"tool_use_id":"id","tool_name":"Edit","relative":"한/😀.txt"});
    let expected =
        json!({"tool_use_id":"486daa054bd524691c34aa7f8c06f60ec2fd074db327b521fde46b46d4a770e4"});
    assert_eq!(identity(&event), Some(expected.clone()));
    event["relative"] = json!("sibling");
    assert_ne!(identity(&event), Some(expected));
    event["tool_use_id"] = json!("");
    assert!(identity(&event).is_none());
    event["tool_use_id"] = json!("id");
    event["tool_name"] = json!("Bash");
    assert!(identity(&event).is_none());
}
