//! owner: dispatch manifest Codex argument prefix; allowed imports: serde_json and std;
//! forbidden imports: process, filesystem, environment, trust configuration and prompt access;
//! callers/tests: completion_process, workflow_dispatch and test_workflow_dispatch_policy_native;
//! verification: rustfmt and focused manifest argv parity and rejection tests.
use serde_json::{json, Value};

// Launch rebuilds argv after verification. A preview cannot grant worktree trust.
pub(super) fn prefix(payload: &Value) -> Option<Value> {
    let obj = payload.as_object().filter(|obj| obj.len() == 6)?;
    let model = obj.get("model")?.as_str()?;
    let effort = obj.get("effort")?.as_str()?;
    let sandbox = obj.get("sandbox")?.as_str()?;
    let project = obj.get("project")?.as_str()?;
    let cd = match obj.get("worktree")? {
        Value::Null => project,
        path => path.as_str()?,
    };
    if !matches!(sandbox, "read-only" | "workspace-write")
        || model.is_empty()
        || effort.is_empty()
        || cd.is_empty()
    {
        return None;
    }
    let config = format!("model_reasoning_effort=\"{effort}\"");
    let mut argv = vec![
        "codex",
        "exec",
        "--model",
        model,
        "--config",
        config.as_str(),
        "--sandbox",
        sandbox,
        "--cd",
        cd,
    ];
    let output = obj.get("output")?;
    if !output.is_null() {
        argv.extend(["-o", output.as_str()?]);
    }
    Some(json!({"argv": argv}))
}

#[test]
fn preview_binds_worktree_and_declines_authority_extensions() {
    let mut packet = json!({
        "project": "/project", "worktree": null, "model": "model",
        "effort": "low", "sandbox": "read-only", "output": null
    });
    let shared = prefix(&packet).unwrap();
    assert_eq!(shared["argv"][9], "/project");
    assert_eq!(shared["argv"].as_array().unwrap().len(), 10);
    packet["worktree"] = json!("/isolated path");
    packet["output"] = json!("/result");
    assert_eq!(
        prefix(&packet).unwrap(),
        json!({"argv": [
            "codex", "exec", "--model", "model", "--config", "model_reasoning_effort=\"low\"",
            "--sandbox", "read-only", "--cd", "/isolated path", "-o", "/result"
        ]})
    );
    packet["sandbox"] = json!("unrestricted");
    assert!(prefix(&packet).is_none());
    packet["sandbox"] = json!("workspace-write");
    packet["trust"] = json!(true);
    assert!(prefix(&packet).is_none());
}
