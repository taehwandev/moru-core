use super::*;

#[test]
fn required_flags_and_budget_override_enforce_small_change_cap() {
    let flags = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "required_flags",
            "route_gates": ["tests", "boundary plan", "side-effect audit"],
        }),
    )
    .unwrap();
    assert_eq!(
        flags["flags"],
        json!([
            "--code-review-evidence",
            "--docs-freshness-evidence",
            "--boundary-plan-evidence",
            "--side-effect-audit-evidence",
        ])
    );

    let clamped = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "budget_override",
            "route_command": "small-change",
            "max_changed_paths": 25,
            "repo_max_paths": 80,
            "cached_limits": {"max_changed_paths": 60, "max_source_file_lines": 500, "max_function_lines": 120, "max_added_lines": 300},
            "current_limits": {"max_source_file_lines": 500, "max_function_lines": 120, "max_added_lines": 300},
            "structure_review_evidence": "",
            "cached_structure_evidence": "owner: x",
        }),
    )
    .unwrap();
    assert_eq!(clamped["max_changed_paths"], json!(4));
    assert_eq!(clamped["small_change_path_cap"], json!(true));
    assert_eq!(clamped["structure_review_evidence"], json!("owner: x"));

    let inherited = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "budget_override",
            "route_command": "feature",
            "max_changed_paths": 25,
            "repo_max_paths": 40,
            "cached_limits": {"max_changed_paths": 60, "max_source_file_lines": 500, "max_function_lines": 120, "max_added_lines": 300},
            "current_limits": {"max_source_file_lines": 500, "max_function_lines": 120, "max_added_lines": 300},
            "structure_review_evidence": "",
            "cached_structure_evidence": "  kept  ",
        }),
    )
    .unwrap();
    assert_eq!(inherited["max_changed_paths"], json!(60));
    assert_eq!(inherited["structure_review_evidence"], json!("kept"));
}

#[test]
fn scope_verdict_and_initial_import_reject_invalid_states() {
    let dirty = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "scope_verdict",
            "review_scope": "repo-hygiene",
            "raw_review_scope": "repo-hygiene",
            "no_change_verified": false,
            "status_before_rc": 0,
            "status_before_review_only": false,
            "full_status_before_rc": 0,
            "full_status_before_review_only": false,
            "status_line_count": 2,
            "empty_scope_expected": false,
            "countable_changed_path_count": 2,
            "max_changed_paths": 25,
            "small_change_path_cap": false,
        }),
    )
    .unwrap();
    assert_eq!(dirty["verdict"], json!("repo_hygiene_dirty"));

    let over = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "scope_verdict",
            "review_scope": "working-tree",
            "raw_review_scope": "working-tree",
            "no_change_verified": false,
            "status_before_rc": 0,
            "status_before_review_only": false,
            "full_status_before_rc": 0,
            "full_status_before_review_only": false,
            "status_line_count": 6,
            "empty_scope_expected": false,
            "countable_changed_path_count": 6,
            "max_changed_paths": 4,
            "small_change_path_cap": true,
        }),
    )
    .unwrap();
    assert_eq!(over["verdict"], json!("over_budget"));
    assert!(over["details"][2]
        .as_str()
        .unwrap()
        .contains("--max-changed-paths cannot raise it above 4"));

    let bad_sha = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "initial_import_validate",
            "base": "deadbeef",
            "review_paths": [],
            "review_scope": "working-tree",
            "porcelain_entries": null,
        }),
    )
    .unwrap();
    assert_eq!(bad_sha["ok"], json!(false));

    let good_import = HookReviewScopeRules::probe(
        "hook-review-scope-rules",
        &json!({
            "kind": "initial_import_validate",
            "base": "a".repeat(40),
            "review_paths": [],
            "review_scope": "working-tree",
            "porcelain_entries": ["A  README.md", "A  src/main.rs"],
        }),
    )
    .unwrap();
    assert_eq!(good_import["ok"], json!(true));
}
