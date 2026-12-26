//! owner: Unit tests for PretoolPublicationPolicy.
//! allowed imports: super::PretoolPublicationPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_publication_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::PretoolPublicationPolicy;
use serde_json::{json, Value};

#[test]
fn shell_run_unwrap_parses_options_and_rejects_unknown_flags() {
    let wrapped = PretoolPublicationPolicy::probe(
        "pretool-publication-policy",
        &json!({
            "kind": "shell_run_unwrap",
            "command": [
                "python3", "-u", "/repo/scripts/agent_shell_run.py",
                "start", "--heavy", "--project", "/repo", "--name=push",
                "--", "git", "push"
            ]
        }),
    );
    assert_eq!(
        wrapped,
        Some(json!({
            "is_shell_run": true,
            "wrapped": ["git", "push"],
            "readable": true
        }))
    );

    let unknown_flag = PretoolPublicationPolicy::probe(
        "pretool-publication-policy",
        &json!({
            "kind": "shell_run_unwrap",
            "command": ["agent_shell_run.py", "start", "--unknown", "git", "push"]
        }),
    );
    assert_eq!(
        unknown_flag,
        Some(json!({
            "is_shell_run": true,
            "wrapped": Value::Null,
            "readable": false
        }))
    );

    let non_runner = PretoolPublicationPolicy::probe(
        "pretool-publication-policy",
        &json!({
            "kind": "shell_run_unwrap",
            "command": ["git", "status"]
        }),
    );
    assert_eq!(
        non_runner,
        Some(json!({
            "is_shell_run": false,
            "wrapped": Value::Null,
            "readable": true
        }))
    );
}

#[test]
fn apple_upload_distinguishes_packaging_from_notarization() {
    assert_eq!(
        PretoolPublicationPolicy::probe(
            "pretool-publication-policy",
            &json!({"kind": "apple_upload", "argv": ["python3", "package-release.py", "--notarize"]})
        ),
        Some(json!({"is_apple_upload": true}))
    );
    assert_eq!(
        PretoolPublicationPolicy::probe(
            "pretool-publication-policy",
            &json!({"kind": "apple_upload", "argv": ["python3", "package-release.py", "--sign"]})
        ),
        Some(json!({"is_apple_upload": false}))
    );
    assert_eq!(
        PretoolPublicationPolicy::probe(
            "pretool-publication-policy",
            &json!({"kind": "apple_upload", "argv": ["xcrun", "notarytool", "submit", "app.zip"]})
        ),
        Some(json!({"is_apple_upload": true}))
    );
}

#[test]
fn finished_publication_effect_and_denial_match_python_contract() {
    assert_eq!(
        PretoolPublicationPolicy::probe(
            "pretool-publication-policy",
            &json!({
                "kind": "finished_publication_effect",
                "program": "git",
                "git_subcommand": "push",
                "is_github_publication": false,
                "is_vercel_deployment": false,
                "is_apple_notarization": false,
                "project_publication_kind": ""
            })
        ),
        Some(json!({"effect": "external_write"}))
    );
    assert_eq!(
        PretoolPublicationPolicy::probe(
            "pretool-publication-policy",
            &json!({
                "kind": "finished_publication_effect",
                "program": "python3",
                "git_subcommand": "",
                "is_github_publication": false,
                "is_vercel_deployment": false,
                "is_apple_notarization": false,
                "project_publication_kind": "not_publication"
            })
        ),
        Some(json!({"effect": "git_write"}))
    );

    let changed = PretoolPublicationPolicy::probe(
        "pretool-publication-policy",
        &json!({
            "kind": "finished_publication_denial",
            "refusal": "project_changed",
            "unadmitted_pr_merge": false,
            "gh_pr_merge_reason": ""
        }),
    )
    .expect("project_changed reply");
    assert!(changed["reason"]
        .as_str()
        .expect("reason")
        .contains("The completed run is immutable."));

    let effect_err = PretoolPublicationPolicy::probe(
        "pretool-publication-policy",
        &json!({
            "kind": "finished_publication_denial",
            "refusal": "effect:git_write<external_write",
            "unadmitted_pr_merge": false,
            "gh_pr_merge_reason": ""
        }),
    )
    .expect("effect reply");
    assert!(effect_err["reason"]
        .as_str()
        .expect("reason")
        .contains("admitted for git_write and this publication needs external_write"));
}
