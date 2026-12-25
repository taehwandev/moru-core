use super::HqReportPolicy;
use serde_json::json;

#[test]
fn cli_validate_handles_abbreviations_missing_fields_and_help() {
    let ok = HqReportPolicy::probe(
        "hq-report-cli-validate",
        &json!({
            "argv": [
                "decision", "--p", "/tmp/proj", "--q", "-", "--e", "-17",
                "--r=-literal", "--o", "-.5", "--option=second",
            ]
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/proj");
    assert_eq!(ok["question"], "-");
    assert_eq!(ok["evidence"], "-17");
    assert_eq!(ok["result"], "-literal");
    assert_eq!(ok["options"], json!(["-.5", "second"]));

    let root_help =
        HqReportPolicy::probe("hq-report-cli-validate", &json!({"argv": ["--help"]})).unwrap();
    assert_eq!(root_help["status"], "help");
    assert_eq!(root_help["exit_code"], 0);

    let missing = HqReportPolicy::probe(
        "hq-report-cli-validate",
        &json!({"argv": ["decision", "--project", "/tmp/proj"]}),
    )
    .unwrap();
    assert_eq!(missing["status"], "error");
    assert_eq!(missing["error_kind"], "missing_required");
    assert_eq!(missing["error_detail"], "--question");

    let bad_action =
        HqReportPolicy::probe("hq-report-cli-validate", &json!({"argv": ["unknown"]})).unwrap();
    assert_eq!(bad_action["error_kind"], "invalid_action");
}

#[test]
fn normalize_fields_enforces_precedence_dedupe_and_option_caps() {
    let finish = HqReportPolicy::probe(
        "hq-report-normalize-fields",
        &json!({
            "mode": "finish_fields",
            "env_result": "  ",
            "preflight_result": null,
            "target_summary": "  checked\nscope  ",
            "route_command": "implement",
            "env_evidence": null,
            "gate_signals": [
                {"gate": "lint", "signal": "SUCCESS"},
                {"gate": "build", "signal": "FAIL"},
                {"gate": "lint", "signal": "SUCCESS"},
                {"gate": "QA", "signal": "SUCCESS"},
            ],
            "env_decision": null,
            "preflight_decision": "  approve\tnow ",
        }),
    )
    .unwrap();
    assert_eq!(finish["result"], "checked scope");
    assert_eq!(finish["evidence"], "lint, QA");
    assert_eq!(finish["decision_needed"], "approve now");

    let long_opt = "가".repeat(70);
    let dec = HqReportPolicy::probe(
        "hq-report-normalize-fields",
        &json!({
            "mode": "decision_options",
            "question": "  어느\n쪽? ",
            "evidence": "  ",
            "result": "",
            "options": ["  ", " 첫째 ", "second", long_opt, "fourth"],
        }),
    )
    .unwrap();
    assert_eq!(dec["question"], "어느 쪽?");
    assert_eq!(dec["question_valid"], true);
    assert_eq!(dec["result"], "stopped before building on a contradiction");
    assert_eq!(dec["evidence"], "contradiction found");
    let expected_third = "가".repeat(60);
    assert_eq!(dec["options"], json!(["첫째", "second", expected_third]));
}

#[test]
fn overwrite_guard_and_envelope_validation_enforce_safety_invariants() {
    let keep_dec = HqReportPolicy::probe(
        "hq-report-overwrite-guard",
        &json!({
            "run_id": "hq-run-1", "encoded_bytes": 200, "max_bytes": 500,
            "failure_present": true, "previous_status": "decision_needed",
            "target_parent_matches": true, "target_name_matches": true,
        }),
    )
    .unwrap();
    assert_eq!(keep_dec["allow_write"], false);
    assert_eq!(keep_dec["reason"], "preserve_decision_needed");

    let bad_run = HqReportPolicy::probe(
        "hq-report-overwrite-guard",
        &json!({
            "run_id": "../escape", "encoded_bytes": 100, "max_bytes": 500,
            "failure_present": false, "previous_status": null,
            "target_parent_matches": true, "target_name_matches": true,
        }),
    )
    .unwrap();
    assert_eq!(bad_run["allow_write"], false);
    assert_eq!(bad_run["reason"], "unsafe_run_id");

    let env_ok = HqReportPolicy::probe(
        "hq-report-validate-envelope",
        &json!({
            "encoded_bytes": 250, "max_bytes": 500,
            "payload": {
                "schema": 1, "runId": "hq-run-1", "projectId": "p", "taskId": "t",
                "operatorLabel": "moru-core", "status": "decision_needed",
                "result": "stopped", "evidence": "ev", "decisionNeeded": "Which?",
                "decisionOptions": ["A"], "finishedAt": 1700000000000i64,
            }
        }),
    )
    .unwrap();
    assert_eq!(env_ok["valid"], true);

    let env_bad = HqReportPolicy::probe(
        "hq-report-validate-envelope",
        &json!({
            "encoded_bytes": 250, "max_bytes": 500,
            "payload": {
                "schema": true, "runId": "hq-run-1", "projectId": "p", "taskId": "t",
                "operatorLabel": "moru-core", "status": "finished",
                "result": "ok", "evidence": "ev", "decisionNeeded": "",
                "finishedAt": 1700000000000i64,
            }
        }),
    )
    .unwrap();
    assert_eq!(env_bad["valid"], false);
    assert_eq!(env_bad["reason"], "invalid_schema");
}
