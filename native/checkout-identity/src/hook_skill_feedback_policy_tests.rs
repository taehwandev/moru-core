use super::*;

#[test]
fn validates_feedback_declined_curation_and_review_decisions() {
    let no_change = HookSkillFeedbackPolicy::probe(
        "hook-skill-feedback-policy",
        &json!({
            "kind": "validate_feedback_input",
            "outcome": "no_change",
            "normalized_skill": "testing",
            "skill_is_canonical": true,
            "normalized_signal": "missing_rule",
            "retrospective": {"outcome": "reusable_gap", "observation": "recorded", "checked_skills": ["testing"]},
            "gap_type": "",
            "proposal": "",
        }),
    )
    .unwrap();
    assert_eq!(no_change["ok"], json!(false));
    assert_eq!(
        no_change["result"]["reason"],
        json!("retrospective_gate_required")
    );

    let proposal = "Document explicit pre-review gate field verification rules clearly.";
    let ok = HookSkillFeedbackPolicy::probe(
        "hook-skill-feedback-policy",
        &json!({
            "kind": "validate_feedback_input",
            "outcome": "observed",
            "normalized_skill": "testing",
            "skill_is_canonical": true,
            "normalized_signal": "missing_rule",
            "retrospective": {"outcome": "reusable_gap", "observation": "recorded", "checked_skills": ["testing"]},
            "gap_type": "",
            "proposal": proposal,
        }),
    )
    .unwrap();
    assert_eq!(ok["ok"], json!(true));
    assert!(ok["effective_gap"].as_str().unwrap().starts_with("gap_"));

    let declined = HookSkillFeedbackPolicy::probe(
        "hook-skill-feedback-policy",
        &json!({
            "kind": "declined_curation_details",
            "not_queued": [
                {"candidate_id": "1111111111111111", "reason": "already_awaiting_review"},
                {"candidate_id": "2222222222222222", "reason": "already_awaiting_review"},
            ],
            "focus_candidate_id": "2222222222222222",
        }),
    )
    .unwrap();
    let lines = declined["details"].as_array().unwrap();
    assert_eq!(lines.len(), 2);
    assert!(lines[1].as_str().unwrap().contains("2222222222222222"));
    assert!(lines[1].as_str().unwrap().contains("(2 candidates total)"));

    let rev = HookSkillFeedbackPolicy::probe(
        "hook-skill-feedback-policy",
        &json!({
            "kind": "review_decision_validate",
            "candidate_id": "a".repeat(16),
            "decision": "stage_patch",
            "promotion_target_canonical": true,
            "gap_type": "gap_new",
            "change_type": "clarify_rule",
            "promotion_target": "testing",
            "context": {
                "occurrences": 1,
                "min_occurrences": 1,
                "has_reviewed_draft": true,
                "staged_full": false,
                "restaging": false,
                "existing_gaps": ["gap_old", "gap_new"],
            },
        }),
    )
    .unwrap();
    assert_eq!(rev["ok"], json!(true));
    assert_eq!(rev["status"], json!("staged_patch"));
    assert_eq!(rev["merged_gaps"], json!(["gap_new", "gap_old"]));
}
