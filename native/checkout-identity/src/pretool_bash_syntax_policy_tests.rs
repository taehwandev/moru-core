//! owner: Unit tests for PretoolBashSyntaxPolicy.
//! allowed imports: super::PretoolBashSyntaxPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_bash_syntax_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolBashSyntaxPolicy;
use serde_json::{json, Value};

#[test]
fn text_scan_masks_single_quotes_and_detects_expansions() {
    let single = PretoolBashSyntaxPolicy::probe(
        "pretool-bash-syntax-policy",
        &json!({"kind": "text_scan", "command": "echo '$(rm -rf x)' '${VAR%/}'"}),
    )
    .expect("single-quoted scan");
    assert_eq!(single["computes_text"], Value::Bool(false));
    assert_eq!(single["has_unresolvable_expansion"], Value::Bool(false));

    let double = PretoolBashSyntaxPolicy::probe(
        "pretool-bash-syntax-policy",
        &json!({"kind": "text_scan", "command": "echo \"it's $(date)\" ${!REF}"}),
    )
    .expect("double-quoted scan");
    assert_eq!(double["computes_text"], Value::Bool(true));
    assert_eq!(double["has_unresolvable_expansion"], Value::Bool(true));

    let plain_param = PretoolBashSyntaxPolicy::probe(
        "pretool-bash-syntax-policy",
        &json!({"kind": "text_scan", "command": "echo ${HOME}"}),
    )
    .expect("plain param scan");
    assert_eq!(
        plain_param["has_unresolvable_expansion"],
        Value::Bool(false)
    );
}

#[test]
fn operators_segments_and_wrappers_fail_closed_on_writes_and_opaques() {
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "unmodelled_operator", "tokens": ["cmd", "2", ">&", "1"]})
        ),
        Some(json!({"unmodelled": false}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "unmodelled_operator", "tokens": ["cmd", ">|", "out.txt"]})
        ),
        Some(json!({"unmodelled": true}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "command_segments", "tokens": ["rg", "foo", ">", "/dev/null", "|", "head"]})
        ),
        Some(json!({"segments": [["rg", "foo"], ["head"]]}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "command_segments", "tokens": ["echo", "hi", ">", "file.txt"]})
        ),
        Some(json!({"segments": Value::Null}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "command_behind_wrappers", "tokens": ["FOO=1", "env", "-u", "BAR", "time", "-o", "t.log", "git", "push"]})
        ),
        Some(json!({"command": ["git", "push"]}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "command_behind_wrappers", "tokens": ["env", "-S", "git push"]})
        ),
        Some(json!({"command": Value::Null}))
    );
    assert_eq!(
        PretoolBashSyntaxPolicy::probe(
            "pretool-bash-syntax-policy",
            &json!({"kind": "shell_c_payload", "tokens": ["bash", "-lc", "git push"], "index": 1})
        ),
        Some(json!({"payload": "git push", "readable": true}))
    );
}
