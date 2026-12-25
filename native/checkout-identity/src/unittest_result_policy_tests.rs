use super::UnittestResultPolicy;
use serde_json::json;

#[test]
fn cli_validate_covers_admission_discover_selectors_and_errors() {
    let adm = UnittestResultPolicy::probe(
        "unittest-result-cli-validate",
        &json!({"argv": ["/usr/bin/python3", "-m", "x"], "admission_env": "1"}),
    )
    .expect("admission ok");
    assert_eq!(adm["mode"], "admission");
    assert_eq!(adm["valid"], true);
    assert_eq!(adm["exec_program"], "/usr/bin/python3");

    let bad_adm = UnittestResultPolicy::probe(
        "unittest-result-cli-validate",
        &json!({"argv": [], "admission_env": "1"}),
    )
    .expect("bad admission");
    assert_eq!(bad_adm["valid"], false);
    assert_eq!(bad_adm["error"], "missing_exec_command");

    let sel = UnittestResultPolicy::probe(
        "unittest-result-cli-validate",
        &json!({
            "argv": ["/repo", "/repo/tests", "@selectors:[\"suite.Case\",\"끝.사례\"]", "/tmp/r.json"],
            "admission_env": null
        }),
    )
    .expect("selectors ok");
    assert_eq!(sel["valid"], true);
    assert_eq!(sel["selection_mode"], "selectors");
    assert_eq!(sel["selected_names"], json!(["suite.Case", "끝.사례"]));

    let bad_sel = UnittestResultPolicy::probe(
        "unittest-result-cli-validate",
        &json!({"argv": ["/repo", "/repo/tests", "@selectors:[]", "/tmp/r.json"], "admission_env": null}),
    )
    .expect("empty selectors");
    assert_eq!(bad_sel["valid"], false);
    assert_eq!(bad_sel["error"], "invalid_selector_count");
}

#[test]
fn sys_path_filter_and_request_plan_enforce_isolation_and_bounds() {
    let filtered = UnittestResultPolicy::probe(
        "unittest-result-sys-path-filter",
        &json!({
            "mode": "sys_path",
            "directory": "/repo/tests",
            "project": "/repo",
            "own_dirs": ["/moru/scripts", "/moru/scripts/support"],
            "entries": [
                {"raw": "/moru/scripts", "resolved": "/moru/scripts"},
                {"raw": "/usr/lib/python", "resolved": "/usr/lib/python"},
                {"raw": "/moru/scripts/support", "resolved": "/moru/scripts/support"}
            ]
        }),
    )
    .expect("sys_path");
    assert_eq!(
        filtered["sys_path"],
        json!(["/repo/tests", "/repo", "/usr/lib/python"])
    );
    assert_eq!(filtered["dropped_count"], 2);

    let direct = UnittestResultPolicy::probe(
        "unittest-result-sys-path-filter",
        &json!({
            "mode": "request_plan", "event_count": 10, "selectors": ["suite"],
            "raw_wire_bytes": 512, "max_events": 4096, "max_bytes": 262144
        }),
    )
    .expect("direct");
    assert_eq!(direct["decision"], "direct");

    let compress = UnittestResultPolicy::probe(
        "unittest-result-sys-path-filter",
        &json!({
            "mode": "request_plan", "event_count": 3000, "selectors": ["suite"],
            "raw_wire_bytes": 300000, "max_events": 4096, "max_bytes": 262144
        }),
    )
    .expect("compress");
    assert_eq!(compress["decision"], "prefix_compress");

    let decline = UnittestResultPolicy::probe(
        "unittest-result-sys-path-filter",
        &json!({
            "mode": "request_plan", "event_count": 4097, "selectors": ["suite"],
            "raw_wire_bytes": 100, "max_events": 4096, "max_bytes": 262144
        }),
    )
    .expect("decline");
    assert_eq!(decline["decision"], "decline");
    assert_eq!(decline["reason"], "excess_events");
}

#[test]
fn verdict_and_bound_report_enforce_zero_executed_truncation_and_selectors() {
    let all_skipped = UnittestResultPolicy::probe(
        "unittest-result-verdict",
        &json!({
            "tests_run": 2, "was_successful": true, "skipped_methods": 2,
            "skip_events": 2, "expected_failures": 0, "passed_count": 0,
            "selected_names": ["suite"], "events": []
        }),
    )
    .expect("all skipped");
    assert_eq!(all_skipped["executed"], 0);
    assert_eq!(all_skipped["exit_code"], 0);
    assert_eq!(all_skipped["receipt"]["successful"], false);

    let long_id = format!("case.{}", "문".repeat(200));
    let verdict = UnittestResultPolicy::probe(
        "unittest-result-verdict",
        &json!({
            "tests_run": 1, "was_successful": true, "skipped_methods": 0,
            "skip_events": 3, "expected_failures": 0, "passed_count": 1,
            "selected_names": ["case"], "events": [[true, long_id]]
        }),
    )
    .expect("truncated id");
    assert_eq!(verdict["receipt"]["successful"], true);
    assert_eq!(verdict["receipt"]["ids_complete"], false);
    assert_eq!(verdict["receipt"]["passed_ids"], json!([]));
    assert_eq!(verdict["receipt"]["passed_selectors"], json!(["case"]));

    let report = json!({
        "successful": true, "passed_ids": [], "failed_ids": [],
        "passed_selectors": ["case"], "failed_selectors": [],
        "ids_complete": false, "passed_count": 1, "skip_events": 3
    });
    let ok_bound = UnittestResultPolicy::probe(
        "unittest-result-bound-report",
        &json!({
            "report": report,
            "tests_run": 1, "was_successful": true, "skipped_methods": 0,
            "skip_events": 3, "expected_failures": 0, "passed_count": 1,
            "selected_names": ["case"], "events": [[true, format!("case.{}", "문".repeat(200))]]
        }),
    )
    .expect("bound ok");
    assert_eq!(ok_bound["bound"], true);

    let bad_bound = UnittestResultPolicy::probe(
        "unittest-result-bound-report",
        &json!({
            "report": {
                "successful": true, "passed_ids": [], "failed_ids": [],
                "passed_selectors": [], "failed_selectors": [],
                "ids_complete": false, "passed_count": 1, "skip_events": 3
            },
            "tests_run": 1, "was_successful": true, "skipped_methods": 0,
            "skip_events": 3, "expected_failures": 0, "passed_count": 1,
            "selected_names": ["case"], "events": [[true, format!("case.{}", "문".repeat(200))]]
        }),
    )
    .expect("bound mismatch");
    assert_eq!(bad_bound["bound"], false);
    assert_eq!(bad_bound["mismatch_reason"], "passed_selectors_mismatch");
}
