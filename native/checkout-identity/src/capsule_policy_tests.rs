use super::CapsulePolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_subcommands_abbreviations_and_missing_flags() {
    let ok = CapsulePolicy::probe(
        "capsule-policy-cli-parse",
        &json!({
            "argv": ["check", "--proj", "/tmp/p", "--rul=/tmp/r", "--ev", "/tmp/e.json", "--cap", "/tmp/c.json"]
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["action"], "check");
    assert_eq!(ok["project"], "/tmp/p");
    assert_eq!(ok["rules"], "/tmp/r");
    assert_eq!(ok["evidence"], "/tmp/e.json");
    assert_eq!(ok["capsule"], "/tmp/c.json");

    let wrong_flag = CapsulePolicy::probe(
        "capsule-policy-cli-parse",
        &json!({"argv": ["check", "--project", "/p", "--rules", "/r", "--evidence", "/e", "--output", "/o"]}),
    )
    .unwrap();
    assert_eq!(wrong_flag["error_kind"], "unrecognized_arguments");

    let missing = CapsulePolicy::probe(
        "capsule-policy-cli-parse",
        &json!({"argv": ["refresh", "--project", "/p"]}),
    )
    .unwrap();
    assert_eq!(missing["error_kind"], "missing_required");
    assert_eq!(missing["error_detail"], "--rules, --evidence");
}

#[test]
fn receipt_policy_guards_off_route_updates_while_allowing_unchanged() {
    let sha = "a".repeat(64);
    let unchanged = CapsulePolicy::probe(
        "capsule-doc-receipt-policy",
        &json!({
            "mode": "admit_bind", "gate": "documentation", "status": "SUCCESS",
            "decision": "unchanged", "target": "AGENTS.md", "preflight_valid": true,
            "route_required_docs": ["AGENTS.md"], "route_gates": ["tests"],
            "maintenance_candidate_id": "", "maintenance_proof_valid": false,
            "resume_checkpoint": "", "repair_evidence": "",
            "checkpoint_has_failure": false, "has_project_and_rules": true,
            "repair_failures": [], "baseline_sha256": &sha, "rules_non_empty": true,
        }),
    )
    .unwrap();
    assert_eq!(unchanged["action"], "bind");
    assert_eq!(unchanged["requires_off_route_proof"], false);

    let off_route_denied = CapsulePolicy::probe(
        "capsule-doc-receipt-policy",
        &json!({
            "mode": "admit_bind", "gate": "documentation", "status": "SUCCESS",
            "decision": "updated", "target": "AGENTS.md", "preflight_valid": true,
            "route_required_docs": ["AGENTS.md"], "route_gates": ["tests"],
            "maintenance_candidate_id": "", "maintenance_proof_valid": false,
            "resume_checkpoint": "", "repair_evidence": "",
            "checkpoint_has_failure": false, "has_project_and_rules": true,
            "repair_failures": [], "baseline_sha256": &sha, "rules_non_empty": true,
        }),
    )
    .unwrap();
    assert_eq!(off_route_denied["action"], "reject");
    assert_eq!(off_route_denied["requires_off_route_proof"], true);

    let bad_rcpt = CapsulePolicy::probe(
        "capsule-doc-receipt-policy",
        &json!({
            "mode": "validate_receipt",
            "fields": {"artifact_receipt_version": "1", "baseline_sha256": &sha,
                       "final_sha256": "short", "final_size_bytes": "12"},
        }),
    )
    .unwrap();
    assert_eq!(bad_rcpt["valid"], false);
}

#[test]
fn binding_checks_and_refresh_policy_preserve_exact_invariants() {
    let id_fail = CapsulePolicy::probe(
        "capsule-binding-checks",
        &json!({
            "mode": "preflight_identity", "preflight_available": true, "preflight_is_object": true,
            "project": "/p", "rules": "/r", "recorded_project": "/other", "recorded_rules": "/r",
            "state_is_symlink": true, "evidence_within_state": true,
        }),
    )
    .unwrap();
    assert_eq!(
        id_fail["failures"],
        json!([
            "execution capsule preflight project identity does not match",
            "execution capsule preflight evidence is outside the current project evidence root",
        ])
    );

    let phase = CapsulePolicy::probe(
        "capsule-refresh-policy",
        &json!({
            "mode": "phase_plan", "evidence_name": "custom.json",
            "output_matches_default": true, "docs_available": true, "ledger_valid": false,
        }),
    )
    .unwrap();
    assert_eq!(phase["capsule_filename"], "custom-execution-capsule.json");
    assert_eq!(phase["phase"], "preflight");
    assert_eq!(phase["native_refresh_eligible"], false);

    let sha = "b".repeat(64);
    let sel = CapsulePolicy::probe(
        "capsule-refresh-policy",
        &json!({
            "mode": "select_doc_record", "target": "doc.md",
            "records": [
                {"path": "doc.md", "size_bytes": true, "sha256": &sha},
                {"path": "doc.md", "size_bytes": 42, "sha256": &sha},
            ],
        }),
    )
    .unwrap();
    assert_eq!(sel["found"], true);
    assert_eq!(sel["record"]["size_bytes"], 42);
}
