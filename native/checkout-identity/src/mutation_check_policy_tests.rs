use super::MutationCheckPolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_required_options_abbreviations_help_and_errors() {
    let ok = MutationCheckPolicy::probe(
        "mutation-check-cli-parse",
        &json!({"argv": ["--sp=spec.json", "--te", "test_subject", "--r", ""]}),
    )
    .expect("ok");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["spec"], "spec.json");
    assert_eq!(ok["test"], "test_subject");
    assert_eq!(ok["root"], ".");

    let help = MutationCheckPolicy::probe("mutation-check-cli-parse", &json!({"argv": ["-hhh"]}))
        .expect("help");
    assert_eq!(help["status"], "help");

    let missing = MutationCheckPolicy::probe(
        "mutation-check-cli-parse",
        &json!({"argv": ["--spec", "s"]}),
    )
    .expect("missing");
    assert_eq!(missing["error_kind"], "missing_required");
    assert_eq!(missing["error_detail"], "--test");

    let ignored = MutationCheckPolicy::probe(
        "mutation-check-cli-parse",
        &json!({"argv": ["--he=explicit"]}),
    )
    .expect("ignored");
    assert_eq!(ignored["error_kind"], "ignored_argument");
}

#[test]
fn validate_spec_and_plan_apply_enforce_schema_containment_and_unique_match() {
    let non_list = MutationCheckPolicy::probe(
        "mutation-check-validate-spec",
        &json!({"mode": "schema", "spec": 5}),
    )
    .expect("non list");
    assert_eq!(non_list["valid"], false);
    assert_eq!(non_list["error"], "spec must be a list of mutants");

    let safety = MutationCheckPolicy::probe(
        "mutation-check-validate-spec",
        &json!({
            "mode": "target_safety",
            "root": "/repo",
            "mutants": [
                {"label": "a", "file": "./subject.py", "old": "1", "new": "2"},
                {"label": "a", "file": "../escape.py", "old": "x", "new": "x"},
                {"label": "b", "file": "/outside/subject.py", "old": "1", "new": "2"}
            ]
        }),
    )
    .expect("safety");
    assert_eq!(safety["valid"], false);
    assert_eq!(
        safety["unsafe_paths"],
        json!(["../escape.py", "/outside/subject.py"])
    );
    assert_eq!(safety["noop_indices"], json!([1]));
    assert_eq!(safety["duplicate_labels"], json!(["a"]));

    let applied = MutationCheckPolicy::probe(
        "mutation-check-plan-apply",
        &json!({"source": "VALUE = 1\r\nOTHER = 2\r\n", "old": "VALUE = 1\nOTHER", "new": "VALUE = 2\nOTHER"}),
    )
    .expect("applied");
    assert_eq!(applied["applied"], true);
    assert_eq!(applied["mutated"], "VALUE = 2\nOTHER = 2\n");

    let dup = MutationCheckPolicy::probe(
        "mutation-check-plan-apply",
        &json!({"source": "a = 1\nb = 1\n", "old": "= 1", "new": "= 2"}),
    )
    .expect("dup");
    assert_eq!(dup["applied"], false);
    assert_eq!(dup["match_count"], 2);
    assert_eq!(dup["reason"], "ambiguous_multiple");
}

#[test]
fn classify_report_computes_verdicts_summary_and_exit_code() {
    let report = MutationCheckPolicy::probe(
        "mutation-check-classify-report",
        &json!({
            "display_command": ["python3", "-m", "unittest", "test_subject"],
            "results": [
                {"label": "caught", "applied": true, "returncode": 1},
                {"label": "ignored", "applied": true, "returncode": 0},
                {"label": "absent", "applied": false, "returncode": null}
            ]
        }),
    )
    .expect("report");
    assert_eq!(report["exit_code"], 1);
    assert_eq!(report["killed"], 1);
    assert_eq!(report["survived"], 1);
    assert_eq!(report["unapplied"], 1);
    assert_eq!(
        report["lines"],
        json!([
            "check: python3 -m unittest test_subject",
            "     KILLED  caught",
            "   SURVIVED  ignored",
            "NOT APPLIED  absent",
            "1/3 killed",
            "1 mutant(s) never applied: the `old` text was not found exactly once"
        ])
    );
}
