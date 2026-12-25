use super::*;

#[test]
fn validate_inputs_checks_bounds_uniqueness_and_context_identifiers() {
    let ok = ReviewPacketPolicy::probe(
        "review-packet-validate-inputs",
        &json!({
            "max_bytes": 32768,
            "paths": ["scripts/app.py"],
            "contexts": ["scripts/app.py:Service.run_한글"],
            "findings_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));
    assert_eq!(ok["specs"], json!([["scripts/app.py", "Service.run_한글"]]));

    let bad_budget = ReviewPacketPolicy::probe(
        "review-packet-validate-inputs",
        &json!({
            "max_bytes": 1024,
            "paths": ["a.py"],
            "contexts": [],
            "findings_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(bad_budget["valid"], json!(false));

    let bad_ctx = ReviewPacketPolicy::probe(
        "review-packet-validate-inputs",
        &json!({
            "max_bytes": 4096,
            "paths": ["a.py"],
            "contexts": ["a.py:1bad"],
            "findings_valid": true,
        }),
    )
    .unwrap();
    assert_eq!(bad_ctx["valid"], json!(false));
    assert_eq!(
        bad_ctx["error"],
        json!("contexts[0]: expected path.py:Qualified.Symbol")
    );
}

#[test]
fn path_guard_blocks_traversal_git_env_and_credential_paths() {
    for (rel, expected_fragment) in [
        (
            ".env",
            ".git, env-like and credential paths are not allowed",
        ),
        (
            "sub/.env.local",
            ".git, env-like and credential paths are not allowed",
        ),
        (
            "certs/server.pem",
            ".git, env-like and credential paths are not allowed",
        ),
        (
            "keys/id_ed25519",
            ".git, env-like and credential paths are not allowed",
        ),
        (
            ".git/config",
            ".git, env-like and credential paths are not allowed",
        ),
        ("../outside/secret.py", "free of '..'"),
        ("~/secret.py", "free of '..'"),
        ("a\\b.py", "free of '..'"),
        ("bad\x00.py", "printable repo-relative path"),
    ] {
        let reply = ReviewPacketPolicy::probe(
            "review-packet-path-guard",
            &json!({"label": "paths[0]", "rel": rel}),
        )
        .unwrap();
        assert_eq!(reply["allowed"], json!(false), "{rel}");
        assert!(
            reply["error"].as_str().unwrap().contains(expected_fragment),
            "{rel}: {}",
            reply["error"]
        );
    }

    let ok = ReviewPacketPolicy::probe(
        "review-packet-path-guard",
        &json!({"label": "paths[0]", "rel": "scripts/agent_review_packet.py"}),
    )
    .unwrap();
    assert_eq!(ok["allowed"], json!(true));
}

#[test]
fn validate_checks_and_cli_error_enforce_redaction_and_bounds() {
    let ok = ReviewPacketPolicy::probe(
        "review-packet-validate-checks",
        &json!({"checks": [{"check": "unittest", "result": "10 passed"}]}),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));

    let bad = ReviewPacketPolicy::probe(
        "review-packet-validate-checks",
        &json!({"checks": [{"check": "  ", "result": "ok"}]}),
    )
    .unwrap();
    assert_eq!(bad["valid"], json!(false));

    let redacted = ReviewPacketPolicy::probe(
        "review-packet-cli-error",
        &json!({"kind": "safe_error", "is_packet_error": false, "message": "/Users/secret/.env: Permission denied"}),
    )
    .unwrap();
    assert_eq!(
        redacted["stderr_line"],
        json!(format!("error: {REDACTED_CLI_ERROR}"))
    );
    assert_eq!(redacted["exit_code"], json!(2));

    let safe = ReviewPacketPolicy::probe(
        "review-packet-cli-error",
        &json!({"kind": "safe_error", "is_packet_error": true, "message": "paths[0]: path is ignored by Git"}),
    )
    .unwrap();
    assert_eq!(
        safe["stderr_line"],
        json!("error: paths[0]: path is ignored by Git")
    );
}
