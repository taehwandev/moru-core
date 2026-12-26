//! owner: visible Lab worker task run argument construction.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, process execution and state writes.
//! callers/tests: completion_process, agent_lab_worker, test_agent_lab_worker_policy_native.
//! verification: focused Lab worker policy tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 5 {
        return None;
    }
    let mut argv = vec![
        "task",
        "run",
        "--project",
        fields.get("project")?.as_str()?,
        "--task",
        fields.get("task")?.as_str()?,
        "--runtime",
        fields.get("runtime")?.as_str()?,
        "--prompt-file",
        "-",
        "--submit",
    ];
    for (key, option) in [("folder", "--folder"), ("model", "--model")] {
        let value = fields.get(key)?.as_str()?;
        if !value.is_empty() {
            argv.extend([option, value]);
        }
    }
    Some(json!({"argv": argv}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_values_intact_and_declines_invalid_fields() {
        let mut input = json!({
            "project":"p", "task":"t", "runtime":"codex", "folder":"a b", "model":""
        });
        assert_eq!(
            plan(&input),
            Some(
                json!({"argv":["task","run","--project","p","--task","t","--runtime","codex",
                "--prompt-file","-","--submit","--folder","a b"]})
            )
        );
        input["model"] = json!(false);
        assert_eq!(plan(&input), None);
        input["model"] = json!("m");
        input["prompt"] = json!("unexpected");
        assert_eq!(plan(&input), None);
    }
}
