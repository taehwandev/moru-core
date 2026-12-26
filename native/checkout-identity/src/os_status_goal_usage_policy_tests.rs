use super::*;
use serde_json::json;

#[test]
fn aggregate_rollout_counts_goal_only_and_coverage() {
    let lines = vec![
        json!({"type": "event_msg", "ordinal": 1, "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 2}, "total_token_usage": {"total_tokens": 12}}}}).to_string(),
        json!({"type": "event_msg", "ordinal": 2, "payload": {"type": "task_started", "turn_id": "t1", "turn_attribution": {"turn_id": "t1", "turn_trigger": "goal"}}}).to_string(),
        json!({"type": "event_msg", "ordinal": 3, "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 10, "cached_input_tokens": 8, "cache_write_input_tokens": 1, "output_tokens": 2}, "total_token_usage": {"total_tokens": 24}}}}).to_string(),
        json!({"type": "event_msg", "ordinal": 3, "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 2}, "total_token_usage": {"total_tokens": 24}}}}).to_string(),
        json!({"type": "event_msg", "ordinal": 4, "payload": {"type": "task_complete", "turn_id": "t1"}}).to_string(),
        "{broken".to_owned(),
    ];
    let res = OsStatusGoalUsagePolicy::probe(
        "os-status-goal-usage-policy",
        &json!({"kind": "aggregate_rollout", "lines": lines, "work_type": "fix"}),
    )
    .unwrap();
    assert_eq!(res["workType"], "fix");
    assert_eq!(res["goal"]["turns"], 1);
    assert_eq!(res["goal"]["freshInput"], 2);
    assert_eq!(res["goal"]["cachedInput"], 8);
    assert_eq!(res["goal"]["cacheWriteInput"], 1);
    assert_eq!(res["goal"]["output"], 2);
    assert_eq!(res["goal"]["freshInputPlusOutputMedian"], 4);
    assert_eq!(res["coverage"]["orphanUsageRecords"], 1);
    assert_eq!(res["coverage"]["duplicateRecords"], 1);
    assert_eq!(res["coverage"]["invalidLines"], 1);
}

#[test]
fn aggregate_rollout_declines_nonfinite_or_precision_boundary() {
    assert!(OsStatusGoalUsagePolicy::probe(
        "os-status-goal-usage-policy",
        &json!({"kind": "aggregate_rollout", "lines": ["{\"extra\":NaN}"], "work_type": "fix"}),
    )
    .is_none());

    let huge = (1u64 << 53) + 1;
    let res = OsStatusGoalUsagePolicy::probe(
        "os-status-goal-usage-policy",
        &json!({
            "kind": "summarize_cohort",
            "turns": [
                {"usageRecords": 1, "freshInput": huge, "cachedInput": 0, "cacheWriteInput": 0, "output": 0},
                {"usageRecords": 1, "freshInput": 0, "cachedInput": 0, "cacheWriteInput": 0, "output": 1},
            ],
        }),
    );
    assert!(res.is_none());
}
