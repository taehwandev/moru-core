use super::SmokeChecksPolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_run_help_and_usage_error() {
    let run =
        SmokeChecksPolicy::probe("smoke-checks-cli-parse", &json!({"argv": []})).expect("run");
    assert_eq!(run["action"], "run");
    assert_eq!(run["exit_code"], 0);

    let help = SmokeChecksPolicy::probe("smoke-checks-cli-parse", &json!({"argv": ["--help"]}))
        .expect("help");
    assert_eq!(help["action"], "help");
    assert_eq!(help["stdout"], "usage: moru-hook smoke-checks");

    let err = SmokeChecksPolicy::probe("smoke-checks-cli-parse", &json!({"argv": ["--unknown"]}))
        .expect("err");
    assert_eq!(err["exit_code"], 2);
    assert_eq!(err["stderr"], "usage: moru-hook smoke-checks");
}

#[test]
fn eval_assertion_covers_alignment_rejection_gate_batch_and_query_hits() {
    let valid_rejection = concat!(
        "FAIL gate\n",
        "- gate evidence ledger update failed: alignment brief evidence must state shared understanding, ",
        "possible differences, unsupported assumptions/unknowns or minimal blocker questions, and the ",
        "user-visible checkpoint. Missing: possible differences; unsupported assumptions/unknowns or ",
        "minimal blocker questions; user-visible checkpoint\n",
        "STATUS: BLOCK"
    );
    let ok = SmokeChecksPolicy::probe(
        "smoke-checks-eval-assertion",
        &json!({"stage": "alignment_rejection", "returncode": 1, "stdout": valid_rejection}),
    )
    .expect("ok");
    assert_eq!(ok["passed"], true);

    let accepted = SmokeChecksPolicy::probe(
        "smoke-checks-eval-assertion",
        &json!({"stage": "alignment_rejection", "returncode": 0, "stdout": valid_rejection}),
    )
    .expect("accepted");
    assert_eq!(accepted["passed"], false);
    assert!(accepted["error"]
        .as_str()
        .unwrap()
        .contains("Gate should have failed"));

    let trailing = SmokeChecksPolicy::probe(
        "smoke-checks-eval-assertion",
        &json!({"stage": "alignment_rejection", "returncode": 1, "stdout": format!("{valid_rejection}\nSUCCESS gate")}),
    )
    .expect("trailing");
    assert_eq!(trailing["passed"], false);

    let query_hit = SmokeChecksPolicy::probe(
        "smoke-checks-eval-assertion",
        &json!({
            "stage": "workflow_query",
            "returncode": 0,
            "stdout": "{\"query\":\"triage\",\"results\":[{\"path\":\"triage.md\"}]}",
            "stderr": ""
        }),
    )
    .expect("query hit");
    assert_eq!(query_hit["passed"], true);

    let query_miss = SmokeChecksPolicy::probe(
        "smoke-checks-eval-assertion",
        &json!({
            "stage": "workflow_query",
            "returncode": 0,
            "stdout": "{\"query\":\"triage\",\"results\":[{\"path\":\"other.md\"}]}",
            "stderr": ""
        }),
    )
    .expect("query miss");
    assert_eq!(query_miss["passed"], false);
}

#[test]
fn validate_fixture_and_project_report_enforce_env_and_verdict_invariants() {
    let env_blocked = SmokeChecksPolicy::probe(
        "smoke-checks-validate-fixture",
        &json!({"mode": "scratch_env", "env_keys": ["GIT_CONFIG_GLOBAL", "GIT_DIR", "GIT_WORK_TREE"]}),
    )
    .expect("env");
    assert_eq!(env_blocked["eligible"], false);
    assert_eq!(
        env_blocked["blocking_env_keys"],
        json!(["GIT_DIR", "GIT_WORK_TREE"])
    );

    let fixture = SmokeChecksPolicy::probe(
        "smoke-checks-validate-fixture",
        &json!({"mode": "gate_fixture", "records": [{"gate": "source docs", "status": "SUCCESS"}]}),
    )
    .expect("fixture");
    assert_eq!(fixture["valid"], true);
    assert_eq!(fixture["gates"], json!(["source docs"]));

    let missing_records = SmokeChecksPolicy::probe(
        "smoke-checks-validate-fixture",
        &json!({"mode": "gate_fixture"}),
    )
    .expect("missing records");
    assert_eq!(missing_records["valid"], false);
    assert_eq!(missing_records["error"], "gate_fixture_not_a_list");

    let verdict = SmokeChecksPolicy::probe(
        "smoke-checks-project-report",
        &json!({
            "mode": "verdict",
            "steps": [
                {"name": "start", "passed": true, "error": null},
                {"name": "alignment_rejection", "passed": false, "error": "Expected gate exit 1"}
            ]
        }),
    )
    .expect("verdict");
    assert_eq!(verdict["exit_code"], 1);
    assert_eq!(verdict["first_failure"], "Expected gate exit 1");

    let empty_err_verdict = SmokeChecksPolicy::probe(
        "smoke-checks-project-report",
        &json!({
            "mode": "verdict",
            "steps": [{"name": "start", "passed": false, "error": ""}]
        }),
    )
    .expect("empty err verdict");
    assert_eq!(empty_err_verdict["first_failure"], "unknown failure");
}
