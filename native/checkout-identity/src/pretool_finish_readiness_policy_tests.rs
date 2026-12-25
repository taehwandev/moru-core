//! owner: Unit tests for PretoolFinishReadinessPolicy.
//! allowed imports: super::PretoolFinishReadinessPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_finish_readiness_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolFinishReadinessPolicy;
use serde_json::{json, Value};

#[test]
fn parse_finish_argv_handles_shebang_options_and_help() {
    let parsed = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "parse_finish_argv",
            "command": [
                "python3", "/repo/scripts/agent-hook.py", "finish",
                "--project=.", "--evidence", "/tmp/preflight.json",
                "--retrospective-record={}"
            ]
        }),
    );
    assert_eq!(
        parsed,
        Some(json!({
            "check": true,
            "project_arg": ".",
            "evidence_arg": "/tmp/preflight.json",
            "has_retrospective_record": true
        }))
    );

    let after_dashdash = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "parse_finish_argv",
            "command": ["moru-hook", "finish", "--", "--retrospective-record={}"]
        }),
    );
    assert_eq!(
        after_dashdash,
        Some(json!({
            "check": true,
            "project_arg": Value::Null,
            "evidence_arg": Value::Null,
            "has_retrospective_record": false
        }))
    );

    let help = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "parse_finish_argv",
            "command": ["moru-hook", "finish", "--help"]
        }),
    );
    assert_eq!(
        help,
        Some(json!({
            "check": false,
            "project_arg": Value::Null,
            "evidence_arg": Value::Null,
            "has_retrospective_record": false
        }))
    );
}

#[test]
fn evaluate_readiness_enforces_retrospective_contract_and_warnings() {
    let retro_only = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "evaluate_readiness",
            "gates": ["finish", "tests", "retrospective check"],
            "satisfied_gates": ["tests"],
            "has_retrospective_record": false,
            "has_retrospective_contract": true,
            "retrospective_left_to_finish": true,
            "has_warnings": false,
            "cancelled_or_superseded": false
        }),
    )
    .expect("retro_only reply");
    assert_eq!(retro_only["denied"], Value::Bool(true));
    assert_eq!(retro_only["remaining"], json!(["retrospective check"]));
    let reason = retro_only["reason"].as_str().expect("reason");
    assert!(reason.contains("['retrospective check']"));
    assert!(reason.contains("finish --retrospective-record"));

    let legacy_allowed = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "evaluate_readiness",
            "gates": ["finish", "commit readiness", "tests", "retrospective check"],
            "satisfied_gates": ["tests"],
            "has_retrospective_record": false,
            "has_retrospective_contract": false,
            "retrospective_left_to_finish": true,
            "has_warnings": false,
            "cancelled_or_superseded": false
        }),
    );
    assert_eq!(
        legacy_allowed,
        Some(json!({"denied": false, "remaining": [], "reason": ""}))
    );

    let warnings = PretoolFinishReadinessPolicy::probe(
        "pretool-finish-readiness-policy",
        &json!({
            "kind": "evaluate_readiness",
            "gates": ["tests"],
            "satisfied_gates": ["tests"],
            "has_retrospective_record": false,
            "has_retrospective_contract": false,
            "retrospective_left_to_finish": false,
            "has_warnings": true,
            "cancelled_or_superseded": false
        }),
    )
    .expect("warnings reply");
    assert_eq!(warnings["denied"], Value::Bool(true));
    assert!(warnings["reason"]
        .as_str()
        .expect("reason")
        .contains("finish prerequisites cannot be read"));
}
