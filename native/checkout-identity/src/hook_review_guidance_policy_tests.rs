use super::*;

#[test]
fn formats_review_shape_start_brief_and_compact_action_brief() {
    let shape = HookReviewGuidancePolicy::probe(
        "hook-review-guidance-policy",
        &json!({
            "kind": "review_shape_line",
            "required_flags": ["--code-review-evidence", "--docs-freshness-evidence"],
        }),
    )
    .unwrap();
    let line = shape["line"].as_str().unwrap();
    assert!(line.starts_with("Review shape: review --review-outcome pass|findings"));
    assert!(line.contains("[--structure-review-evidence "));
    assert!(line.contains("commit-range (+--review-base/--review-head)"));

    let brief = HookReviewGuidancePolicy::probe(
        "hook-review-guidance-policy",
        &json!({
            "kind": "start_brief",
            "lines": [
                "Global lessons: drop",
                "Work continuity: verbose",
                "Gates requiring named fields: tests Local evidence: path",
                "Custom notice",
            ],
            "repeated": false,
        }),
    )
    .unwrap();
    let out = brief["lines"].as_array().unwrap();
    assert_eq!(out.len(), 4);
    assert!(out[0].as_str().unwrap().starts_with("Optional start flag:"));
    assert!(out[1]
        .as_str()
        .unwrap()
        .contains("Completed runs require --continue-from"));
    assert!(out[2].as_str().unwrap().contains(" Local evidence: path"));
    assert_eq!(out[3], json!("Custom notice"));

    let fast = HookReviewGuidancePolicy::probe(
        "hook-review-guidance-policy",
        &json!({"kind": "compact_action_brief", "command": "small-change"}),
    )
    .unwrap();
    assert!(fast["lines"][0]
        .as_str()
        .unwrap()
        .starts_with("Small-change fast-track brief:"));
}
