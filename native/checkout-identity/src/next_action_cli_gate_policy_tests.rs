use super::NextActionCliGatePolicy;
use serde_json::json;

#[test]
fn validate_cli_handles_abbreviations_format_choices_and_errors() {
    let ok = NextActionCliGatePolicy::probe(&json!({
        "kind": "validate_cli",
        "argv": ["--pro", "/tmp/p", "--ev=/tmp/e.json", "--for", "json"],
        "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/p");
    assert_eq!(ok["evidence"], "/tmp/e.json");
    assert_eq!(ok["format"], "json");

    let bad_fmt = NextActionCliGatePolicy::probe(&json!({
        "kind": "validate_cli",
        "argv": ["--format", "yaml"],
        "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(bad_fmt["status"], "error");
    assert_eq!(bad_fmt["error_kind"], "invalid_choice");
}

#[test]
fn build_gate_batch_command_injects_loaded_skills_and_preserves_order() {
    let res = NextActionCliGatePolicy::probe(&json!({
        "kind": "build_gate_batch_command",
        "launcher": "/bin/moru hook",
        "project": "/tmp/my project",
        "evidence_path": "/tmp/preflight.json",
        "gates": ["retrospective check"],
        "loaded_skills": ["agent_operating_skill", "testing"],
        "gate_specs": [{
            "gate": "retrospective check",
            "fields": [
                ["skills_checked", "<canonical skill slugs>"],
                ["outcome", "<no_reusable_gap|no_skill_used|reusable_gap>"],
            ],
        }],
    }))
    .unwrap();
    let cmd = res["command"].as_str().unwrap();
    assert!(cmd.starts_with("'/bin/moru hook' gate-batch --project '/tmp/my project' "));
    assert!(cmd.contains("\"skills_checked\":\"agent_operating_skill, testing\""));
    assert!(cmd.contains("\"status\":\"<SUCCESS or FAIL>\""));
}

#[test]
fn assemble_active_info_reopens_tests_when_batch_incomplete_and_appends_status() {
    let res = NextActionCliGatePolicy::probe(&json!({
        "kind": "assemble_active_info",
        "route_gates": ["tests", "review hook", "retrospective check"],
        "recorded_gates": ["tests"],
        "reconciled": true,
        "observed_selection_complete": false,
        "batch_status": "bounded batch 1 (64 of 68 selectors)",
        "template_lines": ["Remaining route gates: ['tests']"],
        "agent_run_id": "",
        "evidence_parent_name": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    }))
    .unwrap();
    assert_eq!(
        res["remaining_gates"],
        json!(["tests", "review hook", "retrospective check"])
    );
    assert_eq!(res["run_id"], "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
    assert_eq!(res["ready_for_finish"], false);
    assert_eq!(
        res["template_lines"][1],
        "Bounded verification batch: bounded batch 1 (64 of 68 selectors)"
    );
}
