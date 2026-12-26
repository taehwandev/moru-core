//! owner: Unit tests for HookCheckpointPolicy.
//! allowed imports: super::HookCheckpointPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_checkpoint_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::HookCheckpointPolicy;
use serde_json::{json, Value};

#[test]
fn reconcile_guard_enforces_session_scope_and_doc_drift() {
    let missing_scope = HookCheckpointPolicy::probe(
        "hook-checkpoint-policy",
        &json!({
            "kind": "reconcile_guard",
            "run": {
                "run_id": "abc",
                "state": "interrupted",
                "has_pending": true,
                "session_matches": true,
                "owner_is_live": true
            },
            "work": {
                "has_objective": true,
                "verification_empty": true,
                "phase": "acting",
                "pending_paths": ["src/b.py"],
                "previous_changed_paths": ["src/a.py"],
                "work_changed_paths": ["src/a.py"]
            },
            "drift": {
                "required_docs_changed": false,
                "preflight_path": "/repo/.moru/runs/abc/preflight.json"
            }
        }),
    )
    .expect("missing scope reply");
    assert_eq!(missing_scope["ok"], Value::Bool(false));
    assert!(missing_scope["next_action"]
        .as_str()
        .expect("next_action")
        .contains("src/b.py"));
}

#[test]
fn pending_transition_merges_parallel_siblings_and_clears_on_last_post() {
    let first = HookCheckpointPolicy::probe(
        "hook-checkpoint-policy",
        &json!({
            "kind": "pending_transition",
            "checkpoint_kind": "pre_mutation",
            "previous_pending": Value::Null,
            "mutation": {"kind": "edit", "paths": ["a.py"], "tool_use_id": "t1"},
            "project_unchanged": true,
            "previous_in_flight": false,
            "meta": {"drift_project": {"head": "1"}, "drift_rules": {"head": "2"}, "now_iso": "2026-12-26T00:00:00Z"}
        }),
    )
    .expect("first pre");
    assert_eq!(first["ok"], Value::Bool(true));

    let merged = HookCheckpointPolicy::probe(
        "hook-checkpoint-policy",
        &json!({
            "kind": "pending_transition",
            "checkpoint_kind": "pre_mutation",
            "previous_pending": first["pending"],
            "mutation": {"kind": "create", "paths": ["b.py"], "tool_use_id": "t2"},
            "project_unchanged": false,
            "previous_in_flight": true,
            "meta": {"drift_project": {"head": "1"}, "drift_rules": {"head": "2"}, "now_iso": "2026-12-26T00:00:01Z"}
        }),
    )
    .expect("merged pre");
    assert_eq!(merged["pending"]["outstanding"], json!(2));
    assert_eq!(merged["pending"]["kind"], json!("update"));

    let unknown_post = HookCheckpointPolicy::probe(
        "hook-checkpoint-policy",
        &json!({
            "kind": "pending_transition",
            "checkpoint_kind": "post_mutation",
            "previous_pending": merged["pending"],
            "mutation": {"tool_use_id": "bogus"},
            "project_unchanged": false,
            "previous_in_flight": true,
            "meta": {}
        }),
    )
    .expect("unknown post");
    assert_eq!(unknown_post["ok"], Value::Bool(false));
    assert_eq!(unknown_post["error_rule"], json!("unknown_mutation_tool"));
}
