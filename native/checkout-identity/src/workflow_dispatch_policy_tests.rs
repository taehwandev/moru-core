use super::WorkflowDispatchPolicy;
use serde_json::json;

#[test]
fn select_work_kind_enforces_luna_and_complex_evidence_rules() {
    let models = json!({"frontier": "gpt-f", "balanced": "gpt-b", "fast": "gpt-l"});
    let luna_code = WorkflowDispatchPolicy::probe(
        "dispatch-select-work-kind",
        &json!({
            "command": "feature", "effort": "quick", "requested_kind": "repetitive",
            "complexity_evidence": "", "requires_code_authoring": true, "codex_models": &models,
        }),
    )
    .unwrap();
    assert_eq!(luna_code["ok"], false);
    assert!(luna_code["error"]
        .as_str()
        .unwrap()
        .contains("Luna cannot write or modify code"));

    let complex_no_ev = WorkflowDispatchPolicy::probe(
        "dispatch-select-work-kind",
        &json!({
            "command": "feature", "effort": "standard", "requested_kind": "complex_implementation",
            "complexity_evidence": "  ", "requires_code_authoring": true, "codex_models": &models,
        }),
    )
    .unwrap();
    assert_eq!(complex_no_ev["ok"], false);
    assert!(complex_no_ev["error"]
        .as_str()
        .unwrap()
        .contains("Complex implementation requires"));

    let auto_deep = WorkflowDispatchPolicy::probe(
        "dispatch-select-work-kind",
        &json!({
            "command": "refactor", "effort": "deep", "requested_kind": "auto",
            "complexity_evidence": "", "requires_code_authoring": true, "codex_models": &models,
        }),
    )
    .unwrap();
    assert_eq!(auto_deep["ok"], true);
    assert_eq!(auto_deep["work_kind"], "complex_implementation");
    assert_eq!(auto_deep["profile"]["codex_model"], "gpt-f");
}

#[test]
fn capability_validate_and_parent_route_reuse_enforce_isolation_and_anti_spoof() {
    let iso = WorkflowDispatchPolicy::probe(
        "dispatch-capability-validate",
        &json!({"mode": "build_profile", "work_kind": "implementation", "isolation_required": true}),
    )
    .unwrap();
    assert_eq!(iso["profile"]["working_dir_kind"], "worktree");
    assert_eq!(iso["profile"]["isolation_mode"], "isolated-write");

    let bad_cap = WorkflowDispatchPolicy::probe(
        "dispatch-capability-validate",
        &json!({
            "mode": "validate_profile",
            "profile": {
                "sandbox_mode": "read-only", "authoring_policy": "code authoring allowed",
                "enforcement": "runtime-workspace-write", "enforcement_scope": "project-workspace",
                "working_dir_kind": "worktree",
            }
        }),
    )
    .unwrap();
    assert_eq!(bad_cap["valid"], false);
    assert!(bad_cap["failures"].as_array().unwrap().len() >= 3);

    let spoofed_route = WorkflowDispatchPolicy::probe(
        "dispatch-parent-route-reuse",
        &json!({
            "identity_matches": true,
            "route": {"command": "feature", "platform": "web", "concerns": ["testing"]},
            "intake": {"request": "different", "request_classified": true,
                       "classification_evidence": "ok", "continuation_scope": ""},
            "command": "feature", "request": "current", "continuation_scope": "",
            "request_classified": true, "classification_evidence": "ok",
            "platform": "web", "concerns": ["testing"],
        }),
    )
    .unwrap();
    assert_eq!(spoofed_route["reusable"], false);
    assert_eq!(spoofed_route["reason"], "request_mismatch");
}

#[test]
fn manifest_validate_rejects_downgraded_isolated_dispatch() {
    let downgraded = WorkflowDispatchPolicy::probe(
        "dispatch-manifest-validate",
        &json!({
            "manifest": {
                "schema_version": 1, "execution_mode": "inline",
                "sandbox_mode": "workspace-write", "isolation_required": true,
                "worktree_path": null, "heartbeat_interval_seconds": 0.0,
                "max_retries": 1, "codex_exec_argv": ["codex"],
            }
        }),
    )
    .unwrap();
    assert_eq!(downgraded["valid"], false);
    assert_eq!(
        downgraded["failures"],
        json!([
            "isolated dispatch requires child execution_mode",
            "isolated writable dispatch requires a worktree_path",
        ])
    );
}
