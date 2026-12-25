use super::*;

#[test]
fn worker_boundary_blocks_parent_readonly_and_mismatched_paths() {
    let parent = FinishAdmissionPolicy::probe(
        "finish-worker-boundary",
        &json!({
            "parent_readonly": "1",
            "expected_evidence": "",
            "actual_evidence": null,
        }),
    )
    .unwrap();
    assert_eq!(parent["ok"], json!(false));
    assert!(parent["error"]
        .as_str()
        .unwrap()
        .contains("reusable worker capsule"));

    let mismatch = FinishAdmissionPolicy::probe(
        "finish-worker-boundary",
        &json!({
            "parent_readonly": "",
            "expected_evidence": "/repo/.moru/workers/w1/preflight.json",
            "actual_evidence": "/repo/.moru/preflight.json",
        }),
    )
    .unwrap();
    assert_eq!(mismatch["ok"], json!(false));

    let bound = FinishAdmissionPolicy::probe(
        "finish-worker-boundary",
        &json!({
            "parent_readonly": "",
            "expected_evidence": "/repo/.moru/workers/w1/preflight.json",
            "actual_evidence": null,
        }),
    )
    .unwrap();
    assert_eq!(
        bound,
        json!({"ok": true, "error": "", "evidence": "/repo/.moru/workers/w1/preflight.json"})
    );
}

#[test]
fn retrospective_decision_handles_stale_review_analysis_drift_and_doc_drift() {
    let stale_only = FinishAdmissionPolicy::probe(
        "finish-retrospective-decision",
        &json!({
            "missed_gates": ["review hook"],
            "gate_policy_failures": [],
            "failures": [
                "review hook attestation project worktree binding is stale",
                "missing required gate evidence: review hook",
            ],
        }),
    )
    .unwrap();
    assert_eq!(
        stale_only,
        json!({
            "retrospective_required": false,
            "stale_review_only": true,
            "drifted_required_docs": [],
        })
    );

    let analysis_drift = FinishAdmissionPolicy::probe(
        "finish-retrospective-decision",
        &json!({
            "missed_gates": [],
            "gate_policy_failures": [],
            "failures": [
                "read-only execution was declared but the project root changed after start; the recorded worktree state no longer matches, so the analysis route is intrinsically read-only; wait for concurrent writers to settle, then rerun start and finish with refreshed workspace fingerprints",
            ],
        }),
    )
    .unwrap();
    assert_eq!(analysis_drift["retrospective_required"], json!(false));

    let doc_drift = FinishAdmissionPolicy::probe(
        "finish-retrospective-decision",
        &json!({
            "missed_gates": [],
            "gate_policy_failures": [],
            "failures": [
                "execution capsule required doc hash changed: z.md",
                "execution capsule required doc size changed: a.md",
                "execution capsule required doc hash changed: a.md",
            ],
        }),
    )
    .unwrap();
    assert_eq!(doc_drift["retrospective_required"], json!(true));
    assert_eq!(doc_drift["drifted_required_docs"], json!(["a.md", "z.md"]));
}

#[test]
fn read_only_mode_and_no_change_exemption_enforce_exact_guards() {
    let analysis = FinishAdmissionPolicy::probe(
        "finish-read-only-mode",
        &json!({"command": "analysis", "declared_read_only": false}),
    )
    .unwrap();
    assert_eq!(
        analysis,
        json!({"route_minimum_effect": "read", "read_only": true})
    );

    let empty_cmd = FinishAdmissionPolicy::probe(
        "finish-read-only-mode",
        &json!({"command": "", "declared_read_only": false}),
    )
    .unwrap();
    assert_eq!(
        empty_cmd,
        json!({"route_minimum_effect": "external_write", "read_only": false})
    );

    let eligible = FinishAdmissionPolicy::probe(
        "finish-no-change-exemption",
        &json!({
            "route_has_tests": true,
            "tests_in_evidence": false,
            "has_observed_test_attempt": false,
            "tests_has_ledger_errors": false,
            "review_hook_in_evidence": true,
            "review_attestation_valid": true,
            "review_scope": "no-change",
        }),
    )
    .unwrap();
    assert_eq!(eligible, json!({"eligible": true}));

    let invalid_attest = FinishAdmissionPolicy::probe(
        "finish-no-change-exemption",
        &json!({
            "route_has_tests": true,
            "tests_in_evidence": false,
            "has_observed_test_attempt": false,
            "tests_has_ledger_errors": false,
            "review_hook_in_evidence": true,
            "review_attestation_valid": false,
            "review_scope": "no-change",
        }),
    )
    .unwrap();
    assert_eq!(invalid_attest, json!({"eligible": false}));
}
