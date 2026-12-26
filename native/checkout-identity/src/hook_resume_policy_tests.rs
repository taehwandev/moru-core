//! owner: Unit tests for HookResumePolicy.
//! allowed imports: super::HookResumePolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_resume_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::HookResumePolicy;
use serde_json::json;

#[test]
fn refusal_prefers_reason_guidance_and_caps_affected_paths() {
    let reply = HookResumePolicy::probe(
        "hook-resume-policy",
        &json!({
            "kind": "format_refusal",
            "result": "not_found",
            "reason": "run_id_not_unfinished",
            "run_id": "abc",
            "holder_state": "",
            "changed_signals": [],
            "affected_paths": ["p1", "p2", "p3", "p4", "p5", "p6", "p7", "p8", "p9"]
        }),
    )
    .expect("refusal lines");
    let lines = reply["lines"].as_array().expect("lines array");
    assert_eq!(lines[0], json!("refusal reason: run_id_not_unfinished"));
    assert!(lines
        .iter()
        .any(|l| l.as_str().unwrap_or("").contains("resume --list")));
    assert!(!lines
        .iter()
        .any(|l| l.as_str().unwrap_or("").contains("p9")));
}

#[test]
fn review_checkpoint_gate_checks_only_past_review_hook() {
    assert_eq!(
        HookResumePolicy::probe(
            "hook-resume-policy",
            &json!({
                "kind": "review_checkpoint_gate",
                "gates": ["tests", "review hook", "retrospective check"],
                "checkpoint": "finish",
                "review_gate": "review hook"
            })
        ),
        Some(json!({"action": "check_attestation"}))
    );
    assert_eq!(
        HookResumePolicy::probe(
            "hook-resume-policy",
            &json!({
                "kind": "review_checkpoint_gate",
                "gates": ["tests", "review hook", "retrospective check"],
                "checkpoint": "tests",
                "review_gate": "review hook"
            })
        ),
        Some(json!({"action": "skip"}))
    );
}
