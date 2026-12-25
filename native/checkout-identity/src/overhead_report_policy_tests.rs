use super::OverheadReportPolicy;
use serde_json::json;

#[test]
fn cli_plan_resolves_worktrees_roots_and_stdout_eligibility() {
    let plan = OverheadReportPolicy::probe(
        "overhead-report-cli-plan",
        &json!({
            "checkout_path": "/w/moru-core-worktrees/branch-1",
            "moru_root": null,
            "alias_roots": ["/old/moru/", ""],
            "isolated": true,
            "stdout_encoding": "utf-8",
            "launcher_backend": "auto",
            "has_loader": true,
            "out": null,
            "md": null,
        }),
    )
    .expect("plan");
    assert_eq!(plan["default_moru_root"], "/w/moru-core");
    assert_eq!(plan["effective_moru_root"], "/w/moru-core");
    assert_eq!(
        plan["normalized_roots"],
        json!(["/w/moru-core", "/old/moru"])
    );
    assert_eq!(plan["native_stdout_eligible"], true);
    assert_eq!(plan["output_mode"], "stdout_only");

    let file_plan = OverheadReportPolicy::probe(
        "overhead-report-cli-plan",
        &json!({
            "checkout_path": "/w/moru-core",
            "moru_root": "/custom/root/",
            "alias_roots": [],
            "isolated": true,
            "stdout_encoding": "utf-8",
            "launcher_backend": "rust",
            "has_loader": true,
            "out": "report.json",
            "md": "report.md",
        }),
    )
    .expect("file plan");
    assert_eq!(file_plan["native_stdout_eligible"], false);
    assert_eq!(file_plan["output_mode"], "both");
    assert_eq!(file_plan["normalized_roots"], json!(["/custom/root"]));
}

#[test]
fn filter_candidates_applies_window_exclusions_and_batching() {
    let res = OverheadReportPolicy::probe(
        "overhead-report-filter-candidates",
        &json!({
            "since_epoch": 1000.0,
            "exclude_sessions": ["skip"],
            "batch_size": 2,
            "candidates": [
                {"path": "/p/old.jsonl", "basename": "old.jsonl", "mtime_epoch": 900.0, "readable": true},
                {"path": "/p/skip-1.jsonl", "basename": "skip-1.jsonl", "mtime_epoch": 1200.0, "readable": true},
                {"path": "/p/bad.jsonl", "basename": "bad.jsonl", "mtime_epoch": 1200.0, "readable": false},
                {"path": "/p/a.jsonl", "basename": "a.jsonl", "mtime_epoch": 1200.0, "readable": true},
                {"path": "/p/b.jsonl", "basename": "b.jsonl", "mtime_epoch": 1300.0, "readable": true},
                {"path": "/p/c.jsonl", "basename": "c.jsonl", "mtime_epoch": 1400.0, "readable": true},
            ]
        }),
    )
    .expect("filtered");
    assert_eq!(res["eligible_count"], 3);
    assert_eq!(
        res["batches"],
        json!([["/p/a.jsonl", "/p/b.jsonl"], ["/p/c.jsonl"]])
    );
    assert_eq!(
        res["skipped_counts"],
        json!({"before_window": 1, "excluded_session": 1, "unreadable": 1})
    );
}

#[test]
fn budget_classify_and_project_summary_detect_over_budget_and_deltas() {
    let over = OverheadReportPolicy::probe(
        "overhead-report-budget-classify",
        &json!({
            "group": {
                "sessions": 4,
                "lifecycle_share_of_tool_calls_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 12.0,
                "moru_hook_denials": {"n": 4, "sum": 1},
                "stop_hook_blocks": {"n": 4, "sum": 0},
            },
            "hook_latency_ms": {
                "start": {"n": 4, "median": 40.0, "p90": 310.0},
                "finish": {"n": 4, "median": 20.0, "p90": 90.0},
            },
            "thresholds": {
                "max_lifecycle_share_pct": 25.0,
                "max_injected_tokens_pct": 20.0,
                "max_hook_p90_ms": 250.0,
            }
        }),
    )
    .expect("over");
    assert_eq!(over["status"], "over_budget");
    assert_eq!(over["slow_hooks"], json!(["start"]));
    assert_eq!(over["max_hook_p90_ms"], 310.0);
    assert_eq!(
        over["findings"],
        json!([
            "lifecycle_share_over_budget",
            "hook_p90_latency_over_budget",
            "moru_hook_denials_present"
        ])
    );

    let cmp = OverheadReportPolicy::probe(
        "overhead-report-project-summary",
        &json!({
            "mode": "compare",
            "before": {
                "lifecycle_share_of_tool_calls_pct": 20.0,
                "guidance_read_share_of_reads_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 15.0,
                "lifecycle_total": {"median": 4.0},
                "moru_injected_tokens_est": {"median": 500.0},
            },
            "after": {
                "lifecycle_share_of_tool_calls_pct": 12.5,
                "guidance_read_share_of_reads_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 18.25,
                "lifecycle_total": {"median": 2.0},
                "moru_injected_tokens_est": {"median": 350.0},
            }
        }),
    )
    .expect("cmp");
    assert_eq!(
        cmp["deltas"]["lifecycle_share_of_tool_calls_pct"]["delta"],
        -7.5
    );
    assert_eq!(
        cmp["deltas"]["lifecycle_share_of_tool_calls_pct"]["direction"],
        "improved"
    );
    assert_eq!(
        cmp["deltas"]["guidance_read_share_of_reads_pct"]["direction"],
        "unchanged"
    );
    assert_eq!(
        cmp["deltas"]["injected_tokens_vs_new_input_pct"]["direction"],
        "regressed"
    );
    assert_eq!(cmp["deltas"]["lifecycle_total_median"]["delta"], -2.0);
}
