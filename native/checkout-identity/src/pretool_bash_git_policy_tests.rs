//! owner: Unit tests for PretoolBashGitPolicy.
//! allowed imports: super::PretoolBashGitPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_git_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolBashGitPolicy;
use serde_json::{json, Value};

#[test]
fn git_subcommand_extracts_known_globals_and_fails_closed_on_unknown() {
    assert_eq!(
        PretoolBashGitPolicy::probe(
            "pretool-bash-git-policy",
            &json!({"kind": "git_subcommand", "tokens": ["git", "--namespace", "ns", "branch", "-D", "main"]})
        ),
        Some(json!({"subcommand": "branch", "arguments": ["-D", "main"]}))
    );
    assert_eq!(
        PretoolBashGitPolicy::probe(
            "pretool-bash-git-policy",
            &json!({"kind": "git_subcommand", "tokens": ["git", "--mystery-opt", "status"]})
        ),
        Some(json!({"subcommand": Value::Null, "arguments": []}))
    );
    assert_eq!(
        PretoolBashGitPolicy::probe(
            "pretool-bash-git-policy",
            &json!({"kind": "git_subcommand", "tokens": ["git", "--version"]})
        ),
        Some(json!({"subcommand": "", "arguments": []}))
    );
}

#[test]
fn git_command_kind_enforces_unsafe_options_and_branch_worktree_boundaries() {
    let cases = [
        (vec!["git", "status", "-s"], "read_only"),
        (vec!["git", "--version"], "read_only"),
        (vec!["git", "-c", "core.pager=evil", "status"], "mutating"),
        (vec!["git", "diff", "--ext-dif"], "mutating"),
        (vec!["git", "grep", "-Oless", "foo"], "mutating"),
        (vec!["git", "branch", "-av", "main"], "read_only"),
        (vec!["git", "branch", "new-branch"], "mutating"),
        (vec!["git", "branch", "-d", "merged"], "bootstrap"),
        (vec!["git", "branch", "-D", "main"], "mutating"),
        (vec!["git", "tag", "--list", "v*"], "read_only"),
        (vec!["git", "tag", "v1"], "mutating"),
        (vec!["git", "config", "--global", "user.name"], "read_only"),
        (vec!["git", "config", "user.name", "Alice"], "mutating"),
        (
            vec!["git", "worktree", "add", "/tmp/wt", "-b", "t"],
            "bootstrap",
        ),
        (
            vec!["git", "worktree", "remove", "--force", "/tmp/wt"],
            "mutating",
        ),
        (
            vec!["git", "remote", "prune", "--dry-run", "origin"],
            "read_only",
        ),
        (vec!["git", "remote", "prune", "origin"], "needs_git_config"),
        (vec!["git", "fetch", "origin"], "needs_git_config"),
    ];
    for (tokens, expected) in cases {
        assert_eq!(
            PretoolBashGitPolicy::probe(
                "pretool-bash-git-policy",
                &json!({"kind": "git_command_kind", "tokens": tokens})
            ),
            Some(json!({"kind": expected})),
            "tokens={tokens:?}"
        );
    }
}
