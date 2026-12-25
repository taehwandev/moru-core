use super::AppWorkerPolicy;
use serde_json::json;

#[test]
fn validates_start_inputs_in_priority_order() {
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-validate-start",
            &json!({"runtime": "codex", "prompt": "Ship slice", "project_is_dir": true})
        ),
        Some(json!({"valid": true, "error": null}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-validate-start",
            &json!({"runtime": "bad", "prompt": "", "project_is_dir": false})
        ),
        Some(json!({"valid": false, "error": "--project must be an existing directory"}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-validate-start",
            &json!({"runtime": "unknown", "prompt": "hi", "project_is_dir": null})
        ),
        Some(
            json!({"valid": false, "error": "runtime must be one of claude, codex, agy, terminal"})
        )
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-validate-start",
            &json!({"runtime": "claude", "prompt": " \t\n\u{00a0} ", "project_is_dir": null})
        ),
        Some(json!({"valid": false, "error": "worker brief is empty"}))
    );
}

#[test]
fn plans_moru_ade_commands_and_rejects_unsafe_ids() {
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-plan-command",
            &json!({
                "step": "task_run",
                "project_id": "proj-1",
                "task_id": "task_2:a.b",
                "runtime": "codex",
            })
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "argv": [
                "task", "run", "--project", "proj-1", "--task", "task_2:a.b",
                "--runtime", "codex", "--prompt-file", "-", "--submit",
            ],
        }))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-plan-command",
            &json!({
                "step": "stop_run",
                "project_id": "proj 1;rm",
                "task_id": "t",
                "run_id": "r",
            })
        ),
        Some(json!({
            "valid": false,
            "error": "project, task and run ids must be the ids start printed",
            "argv": [],
        }))
    );
    let too_long = "a".repeat(201);
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-plan-command",
            &json!({"step": "task_create", "project_id": too_long})
        ),
        Some(json!({
            "valid": false,
            "error": "moru-ade open returned no project id",
            "argv": [],
        }))
    );
}

#[test]
fn parses_moru_ade_outputs_and_truncates_errors() {
    let long_err = format!("  {}  \t {}", "x".repeat(250), "y".repeat(100));
    let failed = AppWorkerPolicy::probe(
        "app-worker-parse-output",
        &json!({
            "args": ["task", "stop-run", "--project", "p1"],
            "returncode": 4,
            "stdout": "ignored",
            "stderr": long_err,
        }),
    )
    .expect("error payload");
    assert_eq!(failed["ok"], json!(false));
    let msg = failed["error"].as_str().expect("error string");
    assert!(msg.starts_with("moru-ade task stop-run failed (exit 4): "));
    let detail = msg.split_once(": ").expect("colon").1;
    assert_eq!(detail.chars().count(), 300);

    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-parse-output",
            &json!({"args": ["open", "/repo"], "returncode": 0, "stdout": "  {\"a\":1}\n", "stderr": ""})
        ),
        Some(json!({"ok": true, "error": null, "parsed": {"a": 1}}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-parse-output",
            &json!({"args": ["open", "/repo"], "returncode": 0, "stdout": "[1,2]", "stderr": ""})
        ),
        Some(json!({"ok": true, "error": null, "parsed": {"raw": [1, 2]}}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-parse-output",
            &json!({"args": ["open", "/repo"], "returncode": 0, "stdout": " plain ", "stderr": ""})
        ),
        Some(json!({"ok": true, "error": null, "parsed": {"raw": "plain"}}))
    );
}

#[test]
fn picks_ids_matching_python_truthiness_and_projects_results() {
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-pick-id",
            &json!({
                "kind": "pick",
                "parsed": {"resolved": {"runId": ""}, "runId": " run-2 "},
                "keys": ["runId", "id"],
            })
        ),
        Some(json!({"id": "run-2"}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-pick-id",
            &json!({
                "kind": "pick",
                "parsed": {"resolved": {"runId": "bad id!"}, "runId": "run-2"},
                "keys": ["runId"],
            })
        ),
        Some(json!({"id": ""}))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-pick-id",
            &json!({
                "kind": "start_result",
                "project_id": "proj-1",
                "task_id": "task-1",
                "run_id": "run-1",
                "runtime": "codex",
            })
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "result": {
                "projectId": "proj-1",
                "taskId": "task-1",
                "runId": "run-1",
                "runtime": "codex",
            },
        }))
    );
    assert_eq!(
        AppWorkerPolicy::probe(
            "app-worker-pick-id",
            &json!({"kind": "stop_result", "run_id": "run-1"})
        ),
        Some(json!({"valid": true, "error": null, "result": {"stopped": "run-1"}}))
    );
}
