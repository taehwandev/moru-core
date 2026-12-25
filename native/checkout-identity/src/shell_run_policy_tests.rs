use super::ShellRunPolicy;
use serde_json::json;

#[test]
fn validates_public_labels_with_unicode_word_and_length_limits() {
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-label-validate",
            &json!({"value": "build-1.2 ok"})
        ),
        Some(json!({"valid": true, "error": null}))
    );
    assert_eq!(
        ShellRunPolicy::probe("shell-run-label-validate", &json!({"value": "빌드_1"})),
        Some(json!({"valid": true, "error": null}))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-label-validate",
            &json!({"value": "a".repeat(48)})
        ),
        Some(json!({"valid": true, "error": null}))
    );
    let too_long = "a".repeat(49);
    for invalid in ["", " leading", ".dot", "bad/slash", too_long.as_str()] {
        assert_eq!(
            ShellRunPolicy::probe("shell-run-label-validate", &json!({"value": invalid})),
            Some(json!({
                "valid": false,
                "error": "use a short public label (letters, digits, spaces, dot, dash, underscore)",
            }))
        );
    }
}

#[test]
fn plans_admission_slots_memory_limits_and_wait_phases() {
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-admission-plan",
            &json!({"kind": "plan", "workload": "single", "detected_lane": "check", "heavy": true})
        ),
        Some(json!({
            "slot_kind": null,
            "needs_memory_limit": true,
            "memory_test_mode": true,
            "ticket_env": null,
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-admission-plan",
            &json!({"kind": "plan", "workload": "suite", "detected_lane": "check", "heavy": false})
        ),
        Some(json!({
            "slot_kind": "build",
            "needs_memory_limit": true,
            "memory_test_mode": true,
            "ticket_env": "MORU_BUILD_TICKET",
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-admission-plan",
            &json!({"kind": "plan", "workload": null, "detected_lane": "check", "heavy": true})
        ),
        Some(json!({
            "slot_kind": "check",
            "needs_memory_limit": true,
            "memory_test_mode": false,
            "ticket_env": "MORU_CHECK_TICKET",
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-admission-plan",
            &json!({
                "kind": "wait_phase",
                "slot_kind": "build",
                "position": 4,
                "limit": 2,
                "reason": "queue",
                "disk_free_bytes": null,
                "disk_status": null,
            })
        ),
        Some(json!({
            "phase": "Waiting for build slot (queue #2)",
            "log_on_change": false,
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-admission-plan",
            &json!({
                "kind": "wait_phase",
                "slot_kind": "check",
                "position": 1,
                "limit": 1,
                "reason": "disk_low",
                "disk_free_bytes": 1024,
                "disk_status": "disk_emergency",
            })
        ),
        Some(json!({
            "phase": "Waiting for check slot (disk_low, 1024 bytes free, disk_emergency)",
            "log_on_change": true,
        }))
    );
}

#[test]
fn classifies_child_exits_and_memory_samples() {
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-exit-classify",
            &json!({"kind": "child_exit", "code": 77, "quota_exit_code": 77})
        ),
        Some(json!({"state": "quota_limited", "exit_code": 77}))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-exit-classify",
            &json!({"kind": "child_exit", "code": -15, "quota_exit_code": null})
        ),
        Some(json!({"state": "failed", "exit_code": 143}))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-exit-classify",
            &json!({
                "kind": "memory_sample",
                "footprint_bytes": 2048,
                "limit_bytes": 1024,
                "largest_pid": 99,
                "largest_bytes": 1500,
            })
        ),
        Some(json!({
            "exceeded": true,
            "message": "memory limit exceeded: 2048 / 1024 bytes, largest PID 99 (1500 bytes)",
            "exit_code": 137,
        }))
    );
}

#[test]
fn validates_cli_arguments_and_step_environment() {
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-cli-validate",
            &json!({
                "kind": "run_args",
                "action": "start",
                "passthrough": true,
                "heavy": false,
                "command": ["--", "true"],
                "timeout": null,
                "quota_exit_code": null,
                "detected_lane": null,
                "workload": null,
                "project_is_dir": true,
                "has_hq_run_id": false,
            })
        ),
        Some(json!({
            "valid": false,
            "error": "--passthrough requires a foreground run",
            "command": ["true"],
            "can_exec_native": false,
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-cli-validate",
            &json!({
                "kind": "run_args",
                "action": "run",
                "passthrough": false,
                "heavy": false,
                "command": ["--", "echo", "hi"],
                "timeout": 30,
                "quota_exit_code": 77,
                "detected_lane": null,
                "workload": null,
                "project_is_dir": true,
                "has_hq_run_id": false,
            })
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "command": ["echo", "hi"],
            "can_exec_native": true,
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-cli-validate",
            &json!({
                "kind": "stop_wait_args",
                "action": "wait",
                "value": null,
                "classification": "pos_inf",
            })
        ),
        Some(json!({
            "valid": false,
            "error": "timeout must be finite and non-negative",
        }))
    );
    assert_eq!(
        ShellRunPolicy::probe(
            "shell-run-cli-validate",
            &json!({
                "kind": "step_env",
                "name": "a".repeat(32),
                "parent_parts_tail": [".moru", "shell-runs"],
                "is_resolved_same": true,
            })
        ),
        Some(json!({"valid": true, "error": null}))
    );
}
