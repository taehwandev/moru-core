use super::DispatchGuardianPolicy;
use serde_json::json;

#[test]
fn profile_validate_enforces_bootstrap_env_backend_and_admitted_state() {
    let base_env = json!({
        "LC_ALL": null, "LC_CTYPE": null, "LANG": "en_US.UTF-8",
        "__CF_USER_TEXT_ENCODING": "0x1F5:0:0", "HOME": "/Users/test",
        "PYTHONUTF8": null, "PYTHONCOERCECLOCALE": null,
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
    });
    let state = json!({
        "run_id": "run-1", "task_id": "task-1", "attempt": 1,
        "execution_id": "e1", "state": "admitted",
    });
    let ok = DispatchGuardianPolicy::probe(
        "dispatch-guardian-profile-validate",
        &json!({
            "guardian_is_absolute": true, "fs_encoding_utf8": true,
            "has_sitecustomize": false, "platform": "darwin", "backend": "auto",
            "inherited_env": base_env, "requested_env": base_env,
            "has_disallowed_python_env": false, "state": state, "command_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(ok["eligible"], true);

    let bad_attempt = DispatchGuardianPolicy::probe(
        "dispatch-guardian-profile-validate",
        &json!({
            "guardian_is_absolute": true, "fs_encoding_utf8": true,
            "has_sitecustomize": false, "platform": "darwin", "backend": "auto",
            "inherited_env": base_env, "requested_env": base_env,
            "has_disallowed_python_env": false,
            "state": {
                "run_id": "run-1", "task_id": "task-1", "attempt": true,
                "execution_id": "e1", "state": "admitted",
            },
            "command_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(bad_attempt["eligible"], false);
    assert_eq!(bad_attempt["reason"], "invalid_state_profile");

    let backend_py = DispatchGuardianPolicy::probe(
        "dispatch-guardian-profile-validate",
        &json!({
            "guardian_is_absolute": true, "fs_encoding_utf8": true,
            "has_sitecustomize": false, "platform": "darwin", "backend": "python",
            "inherited_env": base_env, "requested_env": base_env,
            "has_disallowed_python_env": false, "state": state, "command_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(backend_py["eligible"], false);
    assert_eq!(backend_py["reason"], "backend_python");
}

#[test]
fn ownership_and_outcome_classify_handle_running_attempt_and_signals() {
    let owned = DispatchGuardianPolicy::probe(
        "dispatch-guardian-ownership-check",
        &json!({
            "task_id": "t1", "attempt": 2,
            "tasks": [
                {"task_id": "t1", "state": "failed", "attempt": 1},
                {"task_id": "t1", "state": "running", "attempt": 2},
            ],
        }),
    )
    .unwrap();
    assert_eq!(owned["owned"], true);

    let cancelled = DispatchGuardianPolicy::probe(
        "dispatch-guardian-ownership-check",
        &json!({
            "task_id": "t1", "attempt": 2,
            "tasks": [{"task_id": "t1", "state": "cancelled", "attempt": 2}],
        }),
    )
    .unwrap();
    assert_eq!(cancelled["owned"], false);

    let sigterm = DispatchGuardianPolicy::probe(
        "dispatch-guardian-outcome-classify",
        &json!({"mode": "guardian_exit", "guardian_error": false, "stopped": false, "raw_returncode": -15}),
    )
    .unwrap();
    assert_eq!(sigterm["state"], "finished");
    assert_eq!(sigterm["returncode"], 143);
    assert_eq!(sigterm["replay_safe"], true);

    let stopped = DispatchGuardianPolicy::probe(
        "dispatch-guardian-outcome-classify",
        &json!({"mode": "guardian_exit", "guardian_error": false, "stopped": true, "raw_returncode": 0}),
    )
    .unwrap();
    assert_eq!(stopped["state"], "interrupted");
    assert_eq!(stopped["returncode"], 130);
    assert_eq!(stopped["replay_safe"], false);

    let too_big = DispatchGuardianPolicy::probe(
        "dispatch-guardian-outcome-classify",
        &json!({"mode": "payload_check", "payload_bytes": 2097153, "payload_limit": 2097152, "ends_with_newline": true}),
    )
    .unwrap();
    assert_eq!(too_big["valid"], false);
    assert_eq!(too_big["error"], "worker_launch_payload_too_large");
}

#[test]
fn replay_check_allows_only_finished_nonzero_predecessor_without_foreign_fields() {
    let ok = DispatchGuardianPolicy::probe(
        "dispatch-guardian-replay-check",
        &json!({
            "prior_present": true, "prior_within_limit": true,
            "expected_run_id": "r1", "expected_task_id": "t1", "expected_attempt": 2,
            "prior": {
                "run_id": "r1", "task_id": "t1", "attempt": 1,
                "execution_id": "e1", "state": "finished", "returncode": 1,
            },
        }),
    )
    .unwrap();
    assert_eq!(ok["allowed"], true);

    for bad_prior in [
        json!({"run_id": "r1", "task_id": "t1", "attempt": 1, "execution_id": "e1", "state": "finished", "returncode": 0}),
        json!({"run_id": "r1", "task_id": "t1", "attempt": 1, "execution_id": "e1", "state": "running", "pid": 42}),
        json!({"run_id": "r1", "task_id": "t1", "attempt": 1, "execution_id": "e1", "state": "interrupted", "returncode": 130}),
        json!({"run_id": "r1", "task_id": "t1", "attempt": true, "execution_id": "e1", "state": "finished", "returncode": 1}),
    ] {
        let res = DispatchGuardianPolicy::probe(
            "dispatch-guardian-replay-check",
            &json!({
                "prior_present": true, "prior_within_limit": true,
                "expected_run_id": "r1", "expected_task_id": "t1", "expected_attempt": 2,
                "prior": bad_prior,
            }),
        )
        .unwrap();
        assert_eq!(res["allowed"], false);
        assert_eq!(res["error"], "worker_execution_needs_inspection");
    }
}
