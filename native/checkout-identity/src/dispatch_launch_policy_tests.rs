use super::*;

#[test]
fn launch_admit_enforces_execution_mode_isolation_and_verification_bounds() {
    let base = |overrides: &[(&str, Value)]| {
        let mut obj = json!({
            "execution_mode": "child",
            "has_runner": false,
            "working_dir_kind": "workspace",
            "isolation_required": false,
            "has_handoff": true,
            "has_profile": true,
            "worker_owned_verification": false,
            "work_kind": "implementation",
            "command": "refactor",
        });
        for (k, v) in overrides {
            obj[*k] = v.clone();
        }
        obj
    };

    assert_eq!(
        DispatchLaunchPolicy::probe("dispatch-launch-admit", &base(&[])).unwrap()["ok"],
        json!(true)
    );
    assert_eq!(
        DispatchLaunchPolicy::probe(
            "dispatch-launch-admit",
            &base(&[("execution_mode", json!("native"))])
        )
        .unwrap()["ok"],
        json!(false)
    );
    assert_eq!(
        DispatchLaunchPolicy::probe(
            "dispatch-launch-admit",
            &base(&[("execution_mode", json!("inline"))])
        )
        .unwrap()["ok"],
        json!(false)
    );
    let runner_iso = DispatchLaunchPolicy::probe(
        "dispatch-launch-admit",
        &base(&[
            ("has_runner", json!(true)),
            ("working_dir_kind", json!("worktree")),
        ]),
    )
    .unwrap();
    assert_eq!(runner_iso["ok"], json!(false));
    assert_eq!(runner_iso["isolated"], json!(true));

    let verif_no_iso = DispatchLaunchPolicy::probe(
        "dispatch-launch-admit",
        &base(&[("worker_owned_verification", json!(true))]),
    )
    .unwrap();
    assert_eq!(verif_no_iso["ok"], json!(false));

    let review = DispatchLaunchPolicy::probe(
        "dispatch-launch-admit",
        &base(&[("work_kind", json!("review"))]),
    )
    .unwrap();
    assert_eq!(review["allow_findings"], json!(true));
}

#[test]
fn worker_env_separates_readonly_capsule_from_isolated_worker_evidence() {
    let readonly = DispatchLaunchPolicy::probe(
        "dispatch-worker-env",
        &json!({
            "worktree_path": "/wt/a",
            "capsule_reusable": true,
            "worker_preflight_evidence": null,
            "worker_reservation_token": null,
            "task_id": "t1",
            "partial_result_id": "p1",
        }),
    )
    .unwrap();
    assert_eq!(
        readonly["env"],
        json!({
            "MORU_WORKER_WORKTREE": "/wt/a",
            "MORU_PARENT_EVIDENCE_READONLY": "1",
            "MORU_CAPABILITY_ENFORCEMENT": "parent-evidence-readonly",
        })
    );

    let isolated = DispatchLaunchPolicy::probe(
        "dispatch-worker-env",
        &json!({
            "worktree_path": "",
            "capsule_reusable": false,
            "worker_preflight_evidence": "/w/preflight.json",
            "worker_reservation_token": "tok-1",
            "task_id": "t1",
            "partial_result_id": "p1",
        }),
    )
    .unwrap();
    assert_eq!(
        isolated["env"],
        json!({
            "MORU_WORKER_EVIDENCE": "/w/preflight.json",
            "MORU_WORKER_RESERVATION_TOKEN": "tok-1",
            "MORU_CAPABILITY_ENFORCEMENT": "worker-evidence-and-state",
            "MORU_TASK_ID": "t1",
            "MORU_RESUME_RESULT_ID": "p1",
        })
    );
}

#[test]
fn retry_decision_and_cli_isolation_preserve_exact_contracts() {
    let retry = DispatchLaunchPolicy::probe(
        "dispatch-retry-decision",
        &json!({"action": "retry_transient", "attempt": 1, "max_attempts": 3, "has_partial_result": true}),
    )
    .unwrap();
    assert_eq!(retry["retry"], json!(true));
    assert_eq!(retry["requeue_mode"], json!("resume"));
    assert_eq!(
        retry["log_line"],
        json!("Worker recovery: retry_transient; attempt=1; retry=yes")
    );

    let exhausted = DispatchLaunchPolicy::probe(
        "dispatch-retry-decision",
        &json!({"action": "retry_transient", "attempt": 3, "max_attempts": 3, "has_partial_result": false}),
    )
    .unwrap();
    assert_eq!(exhausted["retry"], json!(false));
    assert_eq!(exhausted["shown_action"], json!("retry_budget_exhausted"));

    let cancel = DispatchLaunchPolicy::probe(
        "dispatch-retry-decision",
        &json!({"action": "honor_cancellation", "attempt": 1, "max_attempts": 3, "has_partial_result": false}),
    )
    .unwrap();
    assert_eq!(cancel["terminal_state"], json!("cancelled"));
    assert_eq!(cancel["emit_failure_event"], json!(false));

    let missing_wid = DispatchLaunchPolicy::probe(
        "dispatch-cli-isolation",
        &json!({"has_plan": true, "require_isolation": false, "worker_id": "", "plan_failures": [], "worker_isolated": null}),
    )
    .unwrap();
    assert_eq!(missing_wid["ok"], json!(false));

    let plan_iso = DispatchLaunchPolicy::probe(
        "dispatch-cli-isolation",
        &json!({"has_plan": true, "require_isolation": false, "worker_id": "w1", "plan_failures": [], "worker_isolated": true}),
    )
    .unwrap();
    assert_eq!(plan_iso["ok"], json!(true));
    assert_eq!(plan_iso["isolated"], json!(true));
}
