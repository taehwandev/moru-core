//! owner: Unit tests for PretoolBashReadonlyPolicy.
//! allowed imports: super::PretoolBashReadonlyPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_readonly_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolBashReadonlyPolicy;
use serde_json::{json, Value};

#[test]
fn strip_env_allows_inert_vars_and_rejects_executors() {
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({"kind": "strip_env", "mode": "assignments", "tokens": ["LANG=C", "LC_ALL=C", "cat", "a.txt"]})
        ),
        Some(json!({"command": ["cat", "a.txt"]}))
    );
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({"kind": "strip_env", "mode": "assignments", "tokens": ["LD_PRELOAD=evil.so", "cat", "a.txt"]})
        ),
        Some(json!({"command": Value::Null}))
    );
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({"kind": "strip_env", "mode": "wrapper", "tokens": ["env", "--", "NO_COLOR=1", "git", "status"]})
        ),
        Some(json!({"command": ["git", "status"]}))
    );
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({"kind": "strip_env", "mode": "wrapper", "tokens": ["env", "-i", "cat", "a.txt"]})
        ),
        Some(json!({"command": Value::Null}))
    );
}

#[test]
fn builtin_classifiers_block_write_flags_and_allow_safe_queries() {
    let cases = [
        ("rg", vec!["foo", "src"], "read_only"),
        ("rg", vec!["--pre=evil", "foo"], "mutating"),
        ("find", vec![".", "-name", "*.rs"], "read_only"),
        ("find", vec![".", "-execdir", "rm", "{}", "+"], "mutating"),
        ("sort", vec!["-u", "a.txt"], "read_only"),
        ("sort", vec!["-uo", "out.txt", "a.txt"], "mutating"),
        ("sort", vec!["--outp", "out.txt"], "mutating"),
        ("xargs", vec!["-0", "rg", "foo", "--"], "read_only"),
        ("xargs", vec!["-n"], "mutating"),
        ("xargs", vec!["-I{}", "cat", "{}"], "mutating"),
        ("gh", vec!["pr", "view", "12"], "read_only"),
        ("gh", vec!["api", "-X", "POST", "repos/a/b"], "mutating"),
        ("gh", vec!["api", "graphql"], "mutating"),
        (
            "gh",
            vec!["api", "-X", "GET", "repos/a/b/pulls"],
            "read_only",
        ),
        ("vibeguard", vec!["audit", "."], "read_only"),
        ("vibeguard", vec!["audit", ".", "--fix"], "mutating"),
        (
            "npx",
            vec!["--yes", "@taehwandev/vibeguard@latest", "audit", "."],
            "read_only",
        ),
    ];
    for (exe, args, expected) in cases {
        assert_eq!(
            PretoolBashReadonlyPolicy::probe(
                "pretool-bash-readonly-policy",
                &json!({"kind": "classify_builtin_command", "executable": exe, "args": args})
            ),
            Some(json!({"kind": expected})),
            "exe={exe} args={args:?}"
        );
    }
}

#[test]
fn pending_publication_and_message_indices_match_python_contract() {
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({
                "kind": "pending_publication_kind",
                "arguments": ["status", "--project", "/repo", "--evidence", "/repo/p.json"]
            })
        ),
        Some(json!({"kind": "read_only"}))
    );
    assert_eq!(
        PretoolBashReadonlyPolicy::probe(
            "pretool-bash-readonly-policy",
            &json!({
                "kind": "message_value_indices",
                "tokens": ["git", "commit", "-qam", "hello", "-F", "-m", "--", "-m", "file.py"],
                "offset": 10,
                "start": 2,
                "subcommand": "commit"
            })
        ),
        Some(json!({"indices": [13]}))
    );
}
