//! owner: Unit tests for PretoolWorktreePolicy.
//! allowed imports: super::PretoolWorktreePolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_worktree_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolWorktreePolicy;
use serde_json::{json, Value};

#[test]
fn validate_accepts_closed_schema_and_rejects_unknown_keys() {
    let valid = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main", "develop"],
            "publication_commands": [
                {"argv_prefix": ["python3", "scripts/create_pr.py"], "publishes": true},
                {"argv_prefix": ["python3", "scripts/create_pr.py", "--check"], "publishes": false}
            ],
            "route_docs": {"bugfix": ["docs/guide.md"]}
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &valid),
        Some(json!({"valid": true, "needs_regex_check": false}))
    );

    let unknown = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "unexpected": true
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &unknown),
        Some(json!({"valid": false, "needs_regex_check": false}))
    );
}

#[test]
fn validate_rejects_traversal_duplicates_and_orphan_ticket_keys() {
    let traversal = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "route_docs": {"bugfix": ["docs/../secret.md"]}
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &traversal),
        Some(json!({"valid": false, "needs_regex_check": false}))
    );

    let dup_pub = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "publication_commands": [
                {"argv_prefix": ["python3", "release.py"], "publishes": true},
                {"argv_prefix": ["python3", "release.py"], "publishes": false}
            ]
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &dup_pub),
        Some(json!({"valid": false, "needs_regex_check": false}))
    );

    let orphan_ticket = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "ticket_key_pattern": "ABC-[0-9]+"
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &orphan_ticket),
        Some(json!({"valid": false, "needs_regex_check": false}))
    );

    let valid_ticket = json!({
        "policy": {
            "schema_version": 1,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "require_ticketed_product_branch": true,
            "ticket_key_pattern": "ABC-[0-9]+",
            "product_path_prefixes": ["src"],
            "product_file_names": ["Makefile"],
            "product_suffixes": [".rs"]
        }
    });
    assert_eq!(
        PretoolWorktreePolicy::probe("pretool-worktree-policy-validate", &valid_ticket),
        Some(json!({"valid": true, "needs_regex_check": true}))
    );
}

#[test]
fn project_publication_kind_uses_longest_prefix_and_requires_root_cwd() {
    let rules = json!([
        {"argv_prefix": ["python3", "scripts/create_pr.py"], "publishes": true},
        {"argv_prefix": ["python3", "scripts/create_pr.py", "--check"], "publishes": false}
    ]);
    let check_reply = PretoolWorktreePolicy::probe(
        "pretool-worktree-policy-eval",
        &json!({
            "kind": "project_publication_kind",
            "cwd_matches_root": true,
            "tokens": ["python3", "scripts/create_pr.py", "--check", "--json"],
            "rules": rules
        }),
    );
    assert_eq!(
        check_reply,
        Some(json!({"publication_kind": "not_publication"}))
    );

    let wrong_cwd = PretoolWorktreePolicy::probe(
        "pretool-worktree-policy-eval",
        &json!({
            "kind": "project_publication_kind",
            "cwd_matches_root": false,
            "tokens": ["python3", "scripts/create_pr.py"],
            "rules": rules
        }),
    );
    assert_eq!(wrong_cwd, Some(json!({"publication_kind": ""})));
}

#[test]
fn worktree_denial_and_ticket_product_path_match_python_contract() {
    let denied = PretoolWorktreePolicy::probe(
        "pretool-worktree-policy-eval",
        &json!({
            "kind": "worktree_denial",
            "root": "/repo",
            "branch": "main",
            "is_main_checkout": true,
            "require_linked_worktree": true,
            "protected_branches": ["main"],
            "override_enabled": false,
            "cause": "named_target",
            "named": "/repo/app.py",
            "remedy": "",
            "is_codex_runtime": false
        }),
    )
    .expect("denial reply");
    assert_eq!(denied["denied"], Value::Bool(true));
    let reason = denied["reason"].as_str().expect("reason string");
    assert!(reason.contains("write blocked in main checkout: /repo."));
    assert!(reason.contains("protected path named: `/repo/app.py`."));
    assert!(reason.contains("MORU_ALLOW_MAIN_CHECKOUT_EDIT=1"));

    let ticket = PretoolWorktreePolicy::probe(
        "pretool-worktree-policy-eval",
        &json!({
            "kind": "ticket_product_path",
            "relative_path": "src/main.rs",
            "file_name": "main.rs",
            "prefixes": ["src/"],
            "file_names": ["Makefile"],
            "suffixes": [".rs"],
            "branch": "",
            "branch_matches_ticket": false
        }),
    )
    .expect("ticket reply");
    assert_eq!(ticket["denied"], Value::Bool(true));
    assert!(ticket["reason"]
        .as_str()
        .expect("ticket reason")
        .contains("`<detached>` (src/main.rs)"));
}
