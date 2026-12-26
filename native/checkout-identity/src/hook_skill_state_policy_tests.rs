use super::*;

#[test]
fn validates_identities_candidate_records_and_receipts() {
    let ids = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "identities",
            "skill_id": "testing",
            "signal": "missing_rule",
            "occurrence_id": "run-123",
        }),
    )
    .unwrap();
    let cand = ids["candidate_id"].as_str().unwrap();
    assert_eq!(cand.len(), 16);
    assert_eq!(ids["canonical_signal"], json!(true));

    let valid = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "validate_candidate",
            "candidate": cand,
            "expected_status": "review_ready",
            "payload": {
                "schema_version": 1,
                "candidate_id": cand,
                "skill_id": "testing",
                "signal": "missing_rule",
                "status": "review_ready",
                "privacy": "safe_slugs_and_opaque_ids_only",
                "distinct_occurrences": 2,
                "threshold": 2,
                "gap_types": ["gap_a", "bad slug!"],
            },
        }),
    )
    .unwrap();
    assert_eq!(valid["valid"], json!(true));
    assert_eq!(valid["gap_types"], json!(["gap_a"]));

    let seg = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "skill_name_segment",
            "target_relative": "common/skills/agent-operating-skill/SKILL.md",
        }),
    )
    .unwrap();
    assert_eq!(seg["segment"], json!("agent_operating_skill"));

    let receipt_ok = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "validate_maintenance_receipt",
            "candidate": cand,
            "verification_kind": "workflow_validate",
            "receipt": {
                "candidate_id": cand,
                "status": "SUCCESS",
                "returncode": 0,
                "target_scope": "rules",
                "verification_kind": "workflow_validate",
                "promotion_target": "testing",
                "target_relative": "common/skills/testing/SKILL.md",
                "target_sha256": "a".repeat(64),
            },
        }),
    )
    .unwrap();
    assert_eq!(receipt_ok["valid"], json!(true));
}

#[test]
fn normalizes_drafts_and_classifies_followup_candidates() {
    let proposal = "Add an explicit rule requiring verified test output before review.";
    let norm = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "draft_policy",
            "mode": "normalize",
            "data": {"proposal": format!("  {proposal}\r\n")},
        }),
    )
    .unwrap();
    assert_eq!(norm["usable"], json!(true));
    assert_eq!(norm["normalized"], json!(proposal));

    let cand = HookSkillStatePolicy::candidate_id("testing", "missing_rule").unwrap();
    let pending = HookSkillStatePolicy::probe(
        "hook-skill-state-policy",
        &json!({
            "kind": "followup_policy",
            "mode": "candidate_failures",
            "data": {
                "candidate": cand,
                "existing_states": [],
                "payload": {},
                "required_gap_types": ["gap_a"],
            },
        }),
    )
    .unwrap();
    assert_eq!(
        pending["failures"],
        json!([format!(
            "skill follow-up curation pending: candidate={cand}"
        )])
    );
}
