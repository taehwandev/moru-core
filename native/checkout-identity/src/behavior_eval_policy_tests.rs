use super::BehaviorEvalPolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_required_flags_providers_help_and_errors() {
    let ok = BehaviorEvalPolicy::probe(
        "behavior-eval-cli-parse",
        &json!({"argv": ["--cas", "c.json", "--tr=t.json", "--art", "/tmp/r", "--pro", "codex, claude", "agy"]}),
    )
    .expect("ok");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["cases"], "c.json");
    assert_eq!(ok["traces"], "t.json");
    assert_eq!(ok["artifact_root"], "/tmp/r");
    assert_eq!(ok["providers"], json!(["codex", "claude", "agy"]));

    let help = BehaviorEvalPolicy::probe(
        "behavior-eval-cli-parse",
        &json!({"argv": ["--unknown", "--he"]}),
    )
    .expect("help");
    assert_eq!(help["status"], "help");

    let arity = BehaviorEvalPolicy::probe(
        "behavior-eval-cli-parse",
        &json!({"argv": ["--cases", "--help"]}),
    )
    .expect("arity");
    assert_eq!(arity["error_kind"], "expected_argument");

    let empty_tok = BehaviorEvalPolicy::probe(
        "behavior-eval-cli-parse",
        &json!({"argv": ["--cases", "c", "--traces", "t", "--artifact-root", "r", "--providers", "codex,"]}),
    )
    .expect("empty token");
    assert_eq!(empty_tok["error_kind"], "empty_provider_token");
}

#[test]
fn validate_rubric_enforces_cases_traces_and_artifact_path_escapes() {
    let bad_case = BehaviorEvalPolicy::probe(
        "behavior-eval-validate-rubric",
        &json!({"mode": "cases", "doc": {"schema_version": 1, "cases": [{"id": "../x", "expected_status": "ok", "max_prompts": 1}]}}),
    )
    .expect("bad case");
    assert_eq!(bad_case["valid"], false);

    let bad_trace = BehaviorEvalPolicy::probe(
        "behavior-eval-validate-rubric",
        &json!({
            "mode": "traces",
            "case_ids": ["c1"],
            "doc": {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "c1", "events": [{"kind": "step", "status": "ok"}]}]}
        }),
    )
    .expect("bad trace");
    assert_eq!(bad_trace["valid"], false);
    assert_eq!(bad_trace["error"], "status is only valid on final events");

    let esc = BehaviorEvalPolicy::probe(
        "behavior-eval-validate-rubric",
        &json!({"mode": "artifact_path", "rel_path": "../secret.txt"}),
    )
    .expect("escape");
    assert_eq!(esc["safe"], false);
    assert_eq!(esc["error"], "artifact_path_escape:../secret.txt");
}

#[test]
fn grade_trace_and_project_report_reuse_behavior_eval_and_reject_inconsistent_results() {
    let graded = BehaviorEvalPolicy::probe(
        "behavior-eval-grade-trace",
        &json!({
            "provider": "codex",
            "case": {
                "id": "c1",
                "expected_status": "ok",
                "max_prompts": 1,
                "required_events": ["prompt_submitted"],
                "forbidden_events": ["paid_fallback"],
                "ordered_pairs": [["a", "b"]]
            },
            "events": [
                {"kind": "b"},
                {"kind": "a"},
                {"kind": "prompt_submitted"},
                {"kind": "paid_fallback"},
                {"kind": "final", "status": "ok"}
            ],
            "artifact_failures": ["artifact_missing:result.txt"]
        }),
    )
    .expect("graded");
    assert_eq!(graded["passed"], false);
    assert_eq!(
        graded["failures"],
        json!([
            "forbidden_event:paid_fallback",
            "ordered_pair_out_of_order:a->b",
            "artifact_missing:result.txt"
        ])
    );

    let report = BehaviorEvalPolicy::probe(
        "behavior-eval-project-report",
        &json!({
            "results": [
                {"provider": "codex", "case_id": "c1", "passed": true, "failures": []},
                {"provider": "agy", "case_id": "c1", "passed": false, "failures": ["missing_run"]}
            ]
        }),
    )
    .expect("report");
    assert_eq!(report["total"], 2);
    assert_eq!(report["passed"], 1);
    assert_eq!(report["failed"], 1);
    assert_eq!(report["exit_code"], 1);

    assert!(BehaviorEvalPolicy::probe(
        "behavior-eval-project-report",
        &json!({"results": [{"provider": "codex", "case_id": "c1", "passed": true, "failures": ["forged"]}]})
    )
    .is_none());
}
