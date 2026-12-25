use super::*;

#[test]
fn cli_policy_validates_start_config_and_exit_code() {
    let base = |direction: Value, min_delta: Value| {
        json!({
            "kind": "start_config",
            "objective": "reduce latency",
            "owned": ["src/app.py"],
            "verifiers": ["tests/test_app.py"],
            "directory": "tests",
            "goal_pattern": "test_goal.py",
            "regression_pattern": "test_reg.py",
            "max_iterations": 3,
            "max_seconds": 60,
            "max_model_calls": 5,
            "direction": direction,
            "min_delta": min_delta,
        })
    };

    let paired =
        LoopLifecyclePolicy::probe("loop-cli-policy", &base(json!("min"), json!(0.5))).unwrap();
    assert_eq!(paired["ok"], json!(true));
    assert_eq!(
        paired["config"]["metric"],
        json!({"direction": "min", "min_delta": 0.5})
    );

    let unpaired =
        LoopLifecyclePolicy::probe("loop-cli-policy", &base(json!("min"), json!(null))).unwrap();
    assert_eq!(unpaired["ok"], json!(false));
    assert_eq!(
        unpaired["error"],
        json!("direction and min-delta must be declared together")
    );

    let no_metric =
        LoopLifecyclePolicy::probe("loop-cli-policy", &base(json!(null), json!(null))).unwrap();
    assert_eq!(no_metric["ok"], json!(true));
    assert_eq!(no_metric["config"]["metric"], json!(null));

    let ex = LoopLifecyclePolicy::probe(
        "loop-cli-policy",
        &json!({"kind": "exit_code", "status": "exhausted"}),
    )
    .unwrap();
    assert_eq!(ex["exit_code"], json!(4));

    let ok = LoopLifecyclePolicy::probe(
        "loop-cli-policy",
        &json!({"kind": "exit_code", "status": "succeeded"}),
    )
    .unwrap();
    assert_eq!(ok["exit_code"], json!(0));
}

#[test]
fn state_transition_enforces_all_loop_run_guards() {
    let begin_ok = LoopLifecyclePolicy::probe(
        "loop-state-transition",
        &json!({
            "action": "begin",
            "status": "ready",
            "has_baseline_result": true,
            "hypothesis": "try caching",
            "calls": 1,
        }),
    )
    .unwrap();
    assert_eq!(begin_ok["ok"], json!(true));
    assert_eq!(begin_ok["next_status"], json!("attempting"));

    let begin_no_base = LoopLifecyclePolicy::probe(
        "loop-state-transition",
        &json!({
            "action": "begin",
            "status": "ready",
            "has_baseline_result": false,
            "hypothesis": "try caching",
            "calls": 1,
        }),
    )
    .unwrap();
    assert_eq!(begin_no_base["ok"], json!(false));

    let pause_terminal = LoopLifecyclePolicy::probe(
        "loop-state-transition",
        &json!({"action": "pause", "status": "exhausted"}),
    )
    .unwrap();
    assert_eq!(pause_terminal["ok"], json!(false));

    let resume_attempt = LoopLifecyclePolicy::probe(
        "loop-state-transition",
        &json!({"action": "resume", "status": "paused", "has_attempt": true}),
    )
    .unwrap();
    assert_eq!(resume_attempt["ok"], json!(true));
    assert_eq!(resume_attempt["next_status"], json!("attempting"));
    assert_eq!(resume_attempt["clear_attempt_result"], json!(true));

    let cancel_succeeded = LoopLifecyclePolicy::probe(
        "loop-state-transition",
        &json!({"action": "cancel", "status": "succeeded"}),
    )
    .unwrap();
    assert_eq!(cancel_succeeded["ok"], json!(false));
}

#[test]
fn binding_admission_enforces_writable_owner_and_clock_monotonicity() {
    let bad_run = LoopLifecyclePolicy::probe(
        "loop-binding-admission",
        &json!({
            "kind": "init",
            "explicit_run_id": "../escape",
            "has_evidence": false,
            "evidence_name": "",
            "evidence_dir_name": "",
            "evidence_is_canonical": false,
            "loop_path_is_canonical": false,
        }),
    )
    .unwrap();
    assert_eq!(bad_run["ok"], json!(false));
    assert_eq!(bad_run["error"], json!("invalid loop run id"));

    let tx_base = |overrides: &[(&str, Value)]| {
        let mut obj = json!({
            "kind": "transaction",
            "owned": true,
            "run_state": "running",
            "run_command": "refactor",
            "route_command": "refactor",
            "run_route_fingerprint": "fp-1",
            "expected_route_fingerprint": "fp-1",
            "preflight_project": "/repo",
            "expected_project": "/repo",
            "read_only": false,
            "same_session": true,
        });
        for (k, v) in overrides {
            obj[*k] = v.clone();
        }
        obj
    };
    assert_eq!(
        LoopLifecyclePolicy::probe("loop-binding-admission", &tx_base(&[])).unwrap()["ok"],
        json!(true)
    );
    assert_eq!(
        LoopLifecyclePolicy::probe(
            "loop-binding-admission",
            &tx_base(&[
                ("run_command", json!("analysis")),
                ("route_command", json!("analysis"))
            ])
        )
        .unwrap()["ok"],
        json!(false)
    );
    assert_eq!(
        LoopLifecyclePolicy::probe(
            "loop-binding-admission",
            &tx_base(&[("read_only", json!(true))])
        )
        .unwrap()["ok"],
        json!(false)
    );

    let clock_back = LoopLifecyclePolicy::probe(
        "loop-binding-admission",
        &json!({"kind": "clock", "now": 99.0, "updated_at": 100.0}),
    )
    .unwrap();
    assert_eq!(clock_back["ok"], json!(false));
}
