use super::*;
use serde_json::json;

#[test]
fn extract_route_name_honors_priority_and_ignores_non_strings() {
    let res = OsStatusTrendHelpers::probe(
        "os-status-trend-helpers",
        &json!({
            "kind": "extract_route_name",
            "reg_command": ["ignored"],
            "route_command": {"ignored": true},
            "workflow_command": "review",
            "route_argv": ["py", "workflow.py", "route", "test"],
        }),
    )
    .unwrap();
    assert_eq!(res, json!({"route": "review"}));

    let argv_fallback = OsStatusTrendHelpers::probe(
        "os-status-trend-helpers",
        &json!({
            "kind": "extract_route_name",
            "reg_command": null,
            "route_command": 123,
            "workflow_command": "BAD",
            "route_argv": ["py", "workflow.py", "route", "small-change"],
        }),
    )
    .unwrap();
    assert_eq!(argv_fallback, json!({"route": "small-change"}));
}

#[test]
fn count_reused_gates_and_period_bucket_match_python() {
    let reused = OsStatusTrendHelpers::probe(
        "os-status-trend-helpers",
        &json!({
            "kind": "count_reused_gates",
            "entries": [
                {"reused": true},
                {"source": " REUSE "},
                {"reuse_provenance": {"run_id": "r1"}},
                {"source": "hook"},
                "not-a-dict",
            ],
        }),
    )
    .unwrap();
    assert_eq!(reused, json!({"count": 3}));

    assert_eq!(
        OsStatusTrendHelpers::probe(
            "os-status-trend-helpers",
            &json!({"kind": "period_bucket", "timestamp": "2026-10-00", "single_month": true}),
        )
        .unwrap(),
        json!({"bucket": "2026-10-W0"})
    );
    assert_eq!(
        OsStatusTrendHelpers::probe(
            "os-status-trend-helpers",
            &json!({"kind": "period_bucket", "timestamp": "한2026", "single_month": true}),
        )
        .unwrap(),
        json!({"bucket": "unknown"})
    );
    // Non-ASCII day digits decline cleanly to Python.
    assert!(OsStatusTrendHelpers::probe(
        "os-status-trend-helpers",
        &json!({"kind": "period_bucket", "timestamp": "2026-10-٣١", "single_month": true}),
    )
    .is_none());
}

#[test]
fn summarize_runs_computes_exact_stats_and_declines_huge_totals() {
    let summary = OsStatusTrendHelpers::probe(
        "os-status-trend-helpers",
        &json!({
            "kind": "summarize_runs",
            "items": [
                {"turns": 2, "weighted_tokens": 1_000_000.0, "reasoning_tokens": 4, "state": "completed", "required_docs_count": 1, "reused_gate_count": 0},
                {"turns": 4, "weighted_tokens": 3_000_000.0, "reasoning_tokens": 8, "state": "paused", "required_docs_count": 4, "reused_gate_count": 2},
            ],
        }),
    )
    .unwrap();
    assert_eq!(summary["run_count"], 2);
    assert_eq!(summary["completed_runs"], 1);
    assert_eq!(summary["turns_p50"], 3.0);
    assert_eq!(summary["avg_required_docs"], 2.5);
    assert_eq!(summary["avg_reused_gates"], 1);
    assert_eq!(summary["reasoning_tokens_per_turn"], 2.0);
}
