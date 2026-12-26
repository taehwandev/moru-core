//! owner: launch worker output path projection; allowed imports: serde_json and std;
//! forbidden imports: filesystem, environment, subprocesses and credentials;
//! callers/tests: completion_process, workflow_dispatch_launch and test_workflow_dispatch_launch_policy_native;
//! verification: path parity, malformed projection rejection and isolated environment tests.
use serde_json::{json, Value};

// Only the slot crosses the boundary. Python binds the run directory and
// retains Unicode isalnum semantics for non-ASCII worker names.
pub(super) fn project(payload: &Value) -> Option<Value> {
    let obj = payload.as_object().filter(|obj| obj.len() == 1)?;
    let raw = obj.get("slot")?.as_str()?;
    if !raw.is_ascii() || raw.len() > 4096 {
        return None;
    }
    let cleaned: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(*c, '-' | '_'))
        .collect();
    let slot = if cleaned.is_empty() {
        "default"
    } else {
        &cleaned
    };
    let dir = format!("worker-outputs/{slot}");
    Some(json!({
        "last_message_path": format!("{dir}/worker-last-message.txt"),
        "result_path": format!("{dir}/worker-result.json"),
        "stream_log_path": format!("{dir}/worker-stream.log"),
        "details_path": format!("{dir}/worker-details.md"),
    }))
}

#[test]
fn slot_is_one_literal_component_or_default() {
    for (raw, slot) in [("../A:1-_", "A1-_"), ("..", "default"), ("", "default")] {
        let paths = project(&json!({"slot": raw})).unwrap();
        assert_eq!(
            paths["result_path"],
            format!("worker-outputs/{slot}/worker-result.json")
        );
        assert_eq!(paths.as_object().unwrap().len(), 4);
    }
    for bad in [
        json!({"slot": "한글"}),
        json!({"slot": false}),
        json!({"slot": "a", "root": "/"}),
    ] {
        assert!(project(&bad).is_none());
    }
}
