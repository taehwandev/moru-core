//! owner: app-worker input validation, moru-ade command planning, output/error normalization, and identifier/result projection policy.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_app_worker, app_worker_policy_tests, and test_agent_app_worker_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const RUNTIME_ERROR: &str = "runtime must be one of claude, codex, agy, terminal";
const ID_ERROR: &str = "project, task and run ids must be the ids start printed";

pub(super) struct AppWorkerPolicy;

impl AppWorkerPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "app-worker-validate-start" => Self::validate_start(payload),
            "app-worker-plan-command" => Self::plan_command(payload),
            "app-worker-parse-output" => Self::parse_output(payload),
            "app-worker-pick-id" => Self::pick_id(payload),
            _ => None,
        }
    }

    fn validate_start(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let runtime = obj.get("runtime")?.as_str()?;
        let prompt = opt_str(obj.get("prompt")?)?;
        let project_is_dir = opt_bool(obj.get("project_is_dir")?)?;
        let error = if project_is_dir == Some(false) {
            Some("--project must be an existing directory")
        } else if !valid_runtime(runtime) {
            Some(RUNTIME_ERROR)
        } else if prompt.is_some_and(|text| text.trim_matches(PythonText::whitespace).is_empty()) {
            Some("worker brief is empty")
        } else {
            None
        };
        Some(json!({"valid": error.is_none(), "error": error}))
    }

    fn plan_command(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("step")?.as_str()? {
            "open" if obj.len() == 2 => {
                let project = obj.get("project")?.as_str()?;
                if project.is_empty() {
                    return Some(json!({
                        "valid": false,
                        "error": "--project must be an existing directory",
                        "argv": [],
                    }));
                }
                Some(json!({"valid": true, "error": null, "argv": ["open", project]}))
            }
            "task_create" if obj.len() == 2 => {
                let project_id = obj.get("project_id")?.as_str()?;
                if !valid_id(project_id) {
                    return Some(json!({
                        "valid": false,
                        "error": "moru-ade open returned no project id",
                        "argv": [],
                    }));
                }
                Some(json!({
                    "valid": true,
                    "error": null,
                    "argv": ["task", "create", "--project", project_id],
                }))
            }
            "task_run" if obj.len() == 4 => {
                let project_id = obj.get("project_id")?.as_str()?;
                let task_id = obj.get("task_id")?.as_str()?;
                let runtime = obj.get("runtime")?.as_str()?;
                let error = if !valid_id(project_id) {
                    Some("moru-ade open returned no project id")
                } else if !valid_id(task_id) {
                    Some("moru-ade task create returned no task id")
                } else if !valid_runtime(runtime) {
                    Some(RUNTIME_ERROR)
                } else {
                    None
                };
                if let Some(err) = error {
                    return Some(json!({"valid": false, "error": err, "argv": []}));
                }
                Some(json!({
                    "valid": true,
                    "error": null,
                    "argv": [
                        "task", "run", "--project", project_id, "--task", task_id,
                        "--runtime", runtime, "--prompt-file", "-", "--submit",
                    ],
                }))
            }
            "stop_run" if obj.len() == 4 => {
                let project_id = obj.get("project_id")?.as_str()?;
                let task_id = obj.get("task_id")?.as_str()?;
                let run_id = obj.get("run_id")?.as_str()?;
                if !(valid_id(project_id) && valid_id(task_id) && valid_id(run_id)) {
                    return Some(json!({"valid": false, "error": ID_ERROR, "argv": []}));
                }
                Some(json!({
                    "valid": true,
                    "error": null,
                    "argv": [
                        "task", "stop-run", "--project", project_id,
                        "--task", task_id, "--run", run_id,
                    ],
                }))
            }
            _ => None,
        }
    }

    fn parse_output(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 4)?;
        let args = obj
            .get("args")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let returncode = obj.get("returncode")?.as_i64()?;
        let stdout = obj.get("stdout")?.as_str()?;
        let stderr = obj.get("stderr")?.as_str()?;
        if returncode != 0 {
            let source = if !stderr.is_empty() { stderr } else { stdout };
            let detail: String = source
                .split(PythonText::whitespace)
                .filter(|part| !part.is_empty())
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .take(300)
                .collect();
            let cmd = args.iter().take(2).copied().collect::<Vec<_>>().join(" ");
            return Some(json!({
                "ok": false,
                "error": format!("moru-ade {cmd} failed (exit {returncode}): {detail}"),
                "parsed": null,
            }));
        }
        let text = stdout.trim_matches(PythonText::whitespace);
        let parsed = if text.is_empty() {
            json!({})
        } else {
            match serde_json::from_str::<Value>(text) {
                Ok(Value::Object(map)) => Value::Object(map),
                Ok(other) => json!({"raw": other}),
                Err(_) => json!({"raw": text}),
            }
        };
        Some(json!({"ok": true, "error": null, "parsed": parsed}))
    }

    fn pick_id(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "pick" if obj.len() == 3 => {
                let parsed = obj.get("parsed")?.as_object()?;
                let keys = obj
                    .get("keys")?
                    .as_array()?
                    .iter()
                    .map(Value::as_str)
                    .collect::<Option<Vec<_>>>()?;
                let resolved = parsed.get("resolved").and_then(Value::as_object);
                for key in keys {
                    let candidate = resolved
                        .and_then(|map| map.get(key))
                        .filter(|v| is_python_truthy(v))
                        .or_else(|| parsed.get(key));
                    if let Some(Value::String(text)) = candidate {
                        let trimmed = text.trim_matches(PythonText::whitespace);
                        if valid_id(trimmed) {
                            return Some(json!({"id": trimmed}));
                        }
                    }
                }
                Some(json!({"id": ""}))
            }
            "start_result" if obj.len() == 5 => {
                let project_id = obj.get("project_id")?.as_str()?;
                let task_id = obj.get("task_id")?.as_str()?;
                let run_id = obj.get("run_id")?.as_str()?;
                let runtime = obj.get("runtime")?.as_str()?;
                let error = if !valid_id(project_id) {
                    Some("moru-ade open returned no project id")
                } else if !valid_id(task_id) {
                    Some("moru-ade task create returned no task id")
                } else if !valid_id(run_id) {
                    Some("moru-ade task run returned no run id")
                } else if !valid_runtime(runtime) {
                    Some(RUNTIME_ERROR)
                } else {
                    None
                };
                if let Some(err) = error {
                    return Some(json!({"valid": false, "error": err, "result": null}));
                }
                Some(json!({
                    "valid": true,
                    "error": null,
                    "result": {
                        "projectId": project_id,
                        "taskId": task_id,
                        "runId": run_id,
                        "runtime": runtime,
                    },
                }))
            }
            "stop_result" if obj.len() == 2 => {
                let run_id = obj.get("run_id")?.as_str()?;
                if !valid_id(run_id) {
                    return Some(json!({"valid": false, "error": ID_ERROR, "result": null}));
                }
                Some(json!({"valid": true, "error": null, "result": {"stopped": run_id}}))
            }
            _ => None,
        }
    }
}

fn valid_runtime(value: &str) -> bool {
    matches!(value, "claude" | "codex" | "agy" | "terminal")
}

fn valid_id(value: &str) -> bool {
    let bytes = value.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 200
        && (bytes[0].is_ascii_alphanumeric() || bytes[0] == b'_')
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b':' | b'-'))
}

fn is_python_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Number(num) => num.as_f64().is_some_and(|f| f != 0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn opt_bool(value: &Value) -> Option<Option<bool>> {
    match value {
        Value::Null => Some(None),
        Value::Bool(flag) => Some(Some(*flag)),
        _ => None,
    }
}

#[cfg(test)]
#[path = "app_worker_policy_tests.rs"]
mod tests;
