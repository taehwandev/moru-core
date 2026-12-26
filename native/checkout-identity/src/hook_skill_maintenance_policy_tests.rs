use super::*;

#[test]
fn validates_maintenance_input_binding_scope_and_reseal() {
    let bad = HookSkillMaintenancePolicy::probe(
        "hook-skill-maintenance-policy",
        &json!({
            "kind": "validate_maintenance_input",
            "candidate_id": "not-hex",
            "outcome": "applied",
        }),
    )
    .unwrap();
    assert_eq!(bad["reason"], json!("invalid_candidate_id"));

    let stale = HookSkillMaintenancePolicy::probe(
        "hook-skill-maintenance-policy",
        &json!({
            "kind": "validate_staged_binding",
            "staged_exists": true,
            "completed_exists": false,
            "valid_staged": true,
            "current_binding": {"draft_id": "aaaa", "draft_sha256": "1111"},
            "reviewed_binding": {"draft_id": "aaaa", "draft_sha256": "2222"},
        }),
    )
    .unwrap();
    assert_eq!(stale["reason"], json!("skill_draft_stale"));

    let scope = HookSkillMaintenancePolicy::probe(
        "hook-skill-maintenance-policy",
        &json!({
            "kind": "target_scope_rules",
            "target_scope": "project",
            "target_relative": ".agents/local/skills/my-skill/SKILL.md",
            "promotion_target": "my_skill",
            "canonical_rules_worktree": false,
        }),
    )
    .unwrap();
    assert_eq!(scope["matches_promotion"], json!(true));
    assert_eq!(
        scope["project_bundle_prefix"],
        json!([".agents", "local", "skills", "my-skill"])
    );

    let reseal = HookSkillMaintenancePolicy::probe(
        "hook-skill-maintenance-policy",
        &json!({
            "kind": "reseal_eligibility",
            "record_status": "SUCCESS",
            "schema_version": 3,
            "review_scope": "pathspec: a.py",
            "review_paths": ["a.py"],
            "target_scope": "project",
            "target_relative": "common/skills/testing/SKILL.md",
            "no_unrelated_drift": true,
        }),
    )
    .unwrap();
    assert_eq!(reseal["eligible"], json!(false));
    assert!(reseal["note"]
        .as_str()
        .unwrap()
        .contains("outside review_paths"));
}
