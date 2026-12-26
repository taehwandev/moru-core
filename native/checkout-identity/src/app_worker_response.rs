//! owner: app worker start and stop CLI response projection.
//! allowed imports: serde_json.
//! forbidden imports: environment, filesystem, process execution and app sessions.
//! callers/tests: completion_process, agent_app_worker, test_agent_app_worker_policy_native.
//! verification: focused app worker CLI tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn project(input: &Value) -> Option<Value> {
    if input.as_object()?.len() != 2 {
        return None;
    }
    let action = input.get("action")?.as_str()?;
    let keys: &[&str] = match action {
        "start" => &["projectId", "taskId", "runId", "runtime"],
        "stop" => &["stopped"],
        _ => return None,
    };
    let result = input.get("result")?;
    if result.is_null() {
        return Some(json!({
            "stream":"stderr", "exit_code":1, "text":format!("app worker {action} failed: ")
        }));
    }
    if result.as_object()?.len() != keys.len() {
        return None;
    }
    // Match json.dumps(ensure_ascii=False), including key order and separators.
    let mut fields = Vec::with_capacity(keys.len());
    for &key in keys {
        let value = serde_json::to_string(result.get(key)?.as_str()?).ok()?;
        fields.push(format!(r#""{key}": {value}"#));
    }
    let text = format!("{{{}}}", fields.join(", "));
    Some(json!({"stream":"stdout", "exit_code":0, "text":text}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_cross_action_results_and_preserves_spacing() {
        let mut input = json!({"action":"stop","result":{"stopped":"한"}});
        assert_eq!(project(&input).unwrap()["text"], r#"{"stopped": "한"}"#);
        input["action"] = json!("start");
        assert_eq!(project(&input), None);
        input["result"] = Value::Null;
        assert_eq!(project(&input).unwrap()["exit_code"], 1);
    }
}
