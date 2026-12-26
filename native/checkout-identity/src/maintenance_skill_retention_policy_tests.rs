use super::MaintenanceSkillRetentionPolicy;
use serde_json::json;

#[test]
fn prune_plan_bounds_completed_and_excludes_expired_observations() {
    let res = MaintenanceSkillRetentionPolicy::probe(&json!({
        "kind": "prune_plan",
        "max_observations": 1,
        "max_completed": 0,
        "default_review_threshold": 2,
        "completed_ids": ["c1", "c2", "c3"],
        "observation_ids": ["o1", "o2", "o3", "o4"],
        "expired_observation_ids": ["o2"],
    }))
    .unwrap();
    assert_eq!(res["observation_limit"], 2);
    assert_eq!(res["completed_limit"], 1);
    assert_eq!(res["expired_completed_ids"], json!(["c2", "c3"]));
    assert_eq!(res["keep_observation_ids"], json!(["o1", "o3"]));
    assert_eq!(res["remove_observation_ids"], json!(["o2", "o4"]));
    assert_eq!(res["kept_completed_count"], 1);
}

#[test]
fn spent_drafts_preserves_staged_and_live_drops_completed_and_orphaned() {
    let res = MaintenanceSkillRetentionPolicy::probe(&json!({
        "kind": "spent_drafts",
        "draft_names": ["done.json", "staged_only.json", "live.json", "orphaned.json"],
        "completed_names": ["done.json"],
        "staged_names": ["staged_only.json"],
        "live_candidates": ["live"],
    }))
    .unwrap();
    assert_eq!(res["spent_names"], json!(["done.json", "orphaned.json"]));
    assert_eq!(res["kept_names"], json!(["staged_only.json", "live.json"]));
}

#[test]
fn unreviewable_queue_applies_default_and_custom_thresholds() {
    let res = MaintenanceSkillRetentionPolicy::probe(&json!({
        "kind": "unreviewable_queue",
        "default_threshold": 2,
        "counts": {"keep_default": 2, "drop_custom": 2, "keep_invalid_thr": 2, "drop_zero": 0},
        "entries": [
            {"stem": "keep_default", "threshold": null},
            {"stem": "drop_custom", "threshold": 3},
            {"stem": "keep_invalid_thr", "threshold": 0},
            {"stem": "drop_zero", "threshold": "bad"},
        ],
    }))
    .unwrap();
    assert_eq!(res["drop_stems"], json!(["drop_custom", "drop_zero"]));
    assert_eq!(
        res["keep_stems"],
        json!(["keep_default", "keep_invalid_thr"])
    );
}
