use super::*;

#[test]
fn hook_event_routes_pre_mutation_checkpoint_failure_and_resume_select() {
    assert_eq!(
        ContinuationHookPolicy::probe(
            "continuation-hook-event",
            &json!({
                "kind": "route_event",
                "hook_event_name": "SessionStart",
                "source": "compact",
                "tool_name": null,
                "session_id": "s1",
            }),
        ),
        Some(json!({"action": "noop"}))
    );

    assert_eq!(
        ContinuationHookPolicy::probe(
            "continuation-hook-event",
            &json!({
                "kind": "pre_mutation_policy",
                "has_evidence": true,
                "has_target": true,
                "inside_project": true,
                "relative_posix": ".moru/runs/x/preflight.json",
                "is_exempt_state_file": false,
                "tool_name": "Write",
                "target_exists": false,
            }),
        )
        .unwrap()["action"],
        json!("refuse")
    );

    assert_eq!(
        ContinuationHookPolicy::probe(
            "continuation-hook-event",
            &json!({
                "kind": "checkpoint_failure",
                "checkpoint_kind": "pre_mutation",
                "error_kind": "packet_error",
                "rules": ["not_git_ignored"],
                "bound": true,
                "error_type": "ContinuationPacketError",
            }),
        ),
        Some(json!({"refuse": false, "message": null}))
    );

    assert_eq!(
        ContinuationHookPolicy::probe(
            "continuation-hook-event",
            &json!({
                "kind": "resume_select",
                "bound_run_id": null,
                "summary_run_ids": ["r1", "r2"],
            }),
        ),
        Some(json!({"target_run_id": "", "mode": "ambiguous"}))
    );
}

#[test]
fn unresumed_context_counts_stale_and_announces_truncation() {
    let mut entries = Vec::new();
    for i in 0..10 {
        entries
            .push(json!({"run_id": format!("{i:032x}"), "route_command": "task", "stale": false}));
    }
    entries.push(json!({"run_id": "f".repeat(32), "route_command": "bugfix", "stale": true}));
    let text = ContinuationHookPolicy::probe(
        "continuation-unresumed-context",
        &json!({"entries": entries, "limit": 8, "stale_days": 7}),
    )
    .unwrap()["text"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(text.contains("found 11 unfinished runs"));
    assert!(text.contains("2 more that `--list` reports"));
    assert!(text.contains("; 1 older than 7 days"));
    assert!(!text.contains(&"f".repeat(32)));
}

#[test]
fn resume_brief_renders_reuse_block_and_omission_counts() {
    let text = ContinuationHookPolicy::probe(
        "continuation-resume-brief",
        &json!({
            "checkpoint": "review",
            "work": {
                "objective": "resume safe work",
                "decisions": [{"status": "accepted", "text": "Keep boundary."}],
                "remaining_work": [],
                "blockers": [],
                "inspected_scope": [{"role": "inspected", "path": "src/a.py"}],
            },
            "reuse": {
                "decision": "reuse_unchanged_evidence",
                "required_docs": "reuse",
                "inspected_scope_count": 1,
                "accepted_decisions": [{"id": "d1", "status": "accepted"}],
                "successful_verification": [{"id": "t1", "kind": "unit"}],
                "rerun_when": ["state_changed"],
            },
        }),
    )
    .unwrap()["text"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(text.contains("Objective: resume safe work"));
    assert!(text.contains("Unchanged required docs are reusable."));
    assert!(text.contains("Rerun evidence only when: state changed"));
    assert!(text.contains("Verified [unit]: t1"));
}
