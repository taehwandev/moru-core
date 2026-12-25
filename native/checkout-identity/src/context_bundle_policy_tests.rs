use super::ContextBundlePolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_abbreviations_ambiguity_repeats_and_diagnostics() {
    let ok = ContextBundlePolicy::probe(
        "context-bundle-cli-parse",
        &json!({
            "argv": [
                "--p", ".", "--re=a", "--req", "a", "--ro", "feature", "--q", "-.5", "--w", "-",
            ]
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], ".");
    assert_eq!(ok["route"], "feature");
    assert_eq!(ok["required_docs"], json!(["a", "a"]));
    assert_eq!(ok["query"], "-.5");
    assert_eq!(ok["worker_id"], "-");
    assert_eq!(ok["exit_code"], 0);

    let ambig = ContextBundlePolicy::probe(
        "context-bundle-cli-parse",
        &json!({"argv": ["--project=.", "--r=ambiguous"]}),
    )
    .unwrap();
    assert_eq!(ambig["status"], "error");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--r");
    assert_eq!(ambig["exit_code"], 2);

    let help = ContextBundlePolicy::probe(
        "context-bundle-cli-parse",
        &json!({"argv": ["--unknown", "--help"]}),
    )
    .unwrap();
    assert_eq!(help["status"], "help");
    assert_eq!(help["exit_code"], 0);

    let missing_val = ContextBundlePolicy::probe(
        "context-bundle-cli-parse",
        &json!({"argv": ["--project", "--help"]}),
    )
    .unwrap();
    assert_eq!(missing_val["error_kind"], "expected_argument");
    assert_eq!(missing_val["error_detail"], "--project");

    let dd_help = ContextBundlePolicy::probe(
        "context-bundle-cli-parse",
        &json!({"argv": ["--project=.", "--", "--help"]}),
    )
    .unwrap();
    assert_eq!(dd_help["error_kind"], "unrecognized_arguments");
    assert_eq!(dd_help["error_detail"], "-- --help");
}

#[test]
fn terms_and_budget_policies_preserve_unicode_boundaries_and_stable_order() {
    let q = ContextBundlePolicy::probe(
        "context-bundle-terms-policy",
        &json!({"query": "a 한글\u{3000}ok", "worker_scope_terms": ["src/a.py"]}),
    )
    .unwrap();
    assert_eq!(q["terms"], json!(["한글", "ok"]));
    assert_eq!(q["source"], "query");

    let w = ContextBundlePolicy::probe(
        "context-bundle-terms-policy",
        &json!({"query": "x", "worker_scope_terms": ["a", "b", "c", "d", "e"]}),
    )
    .unwrap();
    assert_eq!(w["terms"], json!(["a", "b", "c", "d"]));
    assert_eq!(w["source"], "worker_scope");

    let first = "한".repeat(1160);
    let second = "🧪".repeat(41);
    let budget = ContextBundlePolicy::probe(
        "context-bundle-budget-policy",
        &json!({
            "max_items": 3,
            "max_chars": 1200,
            "min_truncated_chars": 40,
            "candidates": [
                {"index": 0, "score": 1, "summary": first},
                {"index": 1, "score": 1, "summary": second},
                {"index": 2, "score": 1, "summary": "ignored"},
            ]
        }),
    )
    .unwrap();
    let expected_second = format!("{}...", "🧪".repeat(37));
    assert_eq!(budget["used_chars"], 1200);
    assert_eq!(budget["selected"].as_array().unwrap().len(), 2);
    assert_eq!(budget["selected"][1]["summary"], expected_second);
    assert_eq!(budget["selected"][1]["truncated"], true);
}

#[test]
fn validate_bundle_accepts_valid_and_rejects_expired_or_mismatched_bundles() {
    let valid_bundle = json!({
        "schema_version": 1,
        "stage": "subagent_slice",
        "project": "/repo",
        "route": "feature",
        "required_docs": ["AGENTS.md"],
        "project_memory": [
            {"id": "m1", "review_on": "2026-12-26", "source_path": "a.py", "summary": "한글"}
        ],
        "memory_limits": {"max_items": 3, "max_chars": 1200},
        "worker_slice": {
            "id": "w1", "role": "builder", "isolation": "worktree", "contract": "scope",
            "owned_scope": ["a.py"], "forbidden_scope": [], "acceptance": [], "verification": []
        }
    });
    let ok = ContextBundlePolicy::probe(
        "context-bundle-validate-bundle",
        &json!({
            "bundle": valid_bundle,
            "expected_project": "/repo",
            "expected_route": "feature",
            "expected_required_docs": ["AGENTS.md"],
            "expected_worker_id": "w1",
            "today": "2026-12-26",
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], true);

    let mut expired = valid_bundle.clone();
    expired["project_memory"][0]["review_on"] = json!("2026-12-25");
    let bad_mem = ContextBundlePolicy::probe(
        "context-bundle-validate-bundle",
        &json!({
            "bundle": expired,
            "expected_project": "/repo",
            "expected_route": "feature",
            "expected_required_docs": ["AGENTS.md"],
            "expected_worker_id": "w1",
            "today": "2026-12-26",
        }),
    )
    .unwrap();
    assert_eq!(bad_mem["valid"], false);
    assert_eq!(bad_mem["reason"], "memory_invalid");

    let mut wrong_worker = valid_bundle;
    wrong_worker["worker_slice"]["id"] = json!("other");
    let bad_worker = ContextBundlePolicy::probe(
        "context-bundle-validate-bundle",
        &json!({
            "bundle": wrong_worker,
            "expected_project": "/repo",
            "expected_route": "feature",
            "expected_required_docs": ["AGENTS.md"],
            "expected_worker_id": "w1",
            "today": "2026-12-26",
        }),
    )
    .unwrap();
    assert_eq!(bad_worker["valid"], false);
    assert_eq!(bad_worker["reason"], "worker_slice_invalid");
}
