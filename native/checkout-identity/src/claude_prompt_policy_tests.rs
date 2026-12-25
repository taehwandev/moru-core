use super::*;

#[test]
fn request_policy_filters_notices_and_short_confirmations() {
    let ok = ClaudePromptPolicy::probe(
        "claude-prompt-request-policy",
        &json!({
            "session_id": "s1",
            "prompt": "  사이드바 구현해줘  ",
            "has_current_request": true,
        }),
    )
    .unwrap();
    assert_eq!(ok, json!({"record": true, "prompt": "사이드바 구현해줘"}));

    let notice = ClaudePromptPolicy::probe(
        "claude-prompt-request-policy",
        &json!({
            "session_id": "s1",
            "prompt": "<task-notification>\ndone",
            "has_current_request": false,
        }),
    )
    .unwrap();
    assert_eq!(notice["record"], json!(false));

    let confirm_with_prior = ClaudePromptPolicy::probe(
        "claude-prompt-request-policy",
        &json!({
            "session_id": "s1",
            "prompt": "응",
            "has_current_request": true,
        }),
    )
    .unwrap();
    assert_eq!(confirm_with_prior["record"], json!(false));

    let confirm_without_prior = ClaudePromptPolicy::probe(
        "claude-prompt-request-policy",
        &json!({
            "session_id": "s1",
            "prompt": "YES",
            "has_current_request": false,
        }),
    )
    .unwrap();
    assert_eq!(
        confirm_without_prior,
        json!({"record": true, "prompt": "YES"})
    );
}

#[test]
fn quota_decision_handles_rate_limit_stop_and_expired_retry() {
    let base_now = 1_700_000_000.0f64;
    let rate = ClaudePromptPolicy::probe(
        "claude-prompt-quota-decision",
        &json!({
            "runtime": "claude",
            "is_subagent": false,
            "now": base_now,
            "resume_ms": 0,
            "event": "StopFailure",
            "payload_error": "rate_limit",
            "row_present": false,
            "row_api_error_flag": false,
            "row_api_error_truthy": false,
            "row_has_error": false,
            "row_is_rate_limit": false,
            "row_stamp": 0.0,
            "resets_at": base_now + 600.0,
        }),
    )
    .unwrap();
    assert_eq!(rate["should_publish"], json!(true));
    assert_eq!(rate["return_until"], json!(base_now + 600.0));

    let retry = ClaudePromptPolicy::probe(
        "claude-prompt-quota-decision",
        &json!({
            "runtime": "claude",
            "is_subagent": false,
            "now": base_now,
            "resume_ms": ((base_now - 10.0) * 1000.0) as i64,
            "event": "UserPromptSubmit",
            "payload_error": Value::Null,
            "row_present": false,
            "row_api_error_flag": false,
            "row_api_error_truthy": false,
            "row_has_error": false,
            "row_is_rate_limit": false,
            "row_stamp": 0.0,
            "resets_at": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(retry["should_publish"], json!(true));
    assert_eq!(retry["publish_resume_at_ms"], json!(0));
    assert_eq!(retry["return_until"], json!(base_now - 10.0));

    let subagent = ClaudePromptPolicy::probe(
        "claude-prompt-quota-decision",
        &json!({
            "runtime": "claude",
            "is_subagent": true,
            "now": base_now,
            "resume_ms": ((base_now + 600.0) * 1000.0) as i64,
            "event": "UserPromptSubmit",
            "payload_error": "rate_limit",
            "row_present": false,
            "row_api_error_flag": false,
            "row_api_error_truthy": false,
            "row_has_error": false,
            "row_is_rate_limit": false,
            "row_stamp": 0.0,
            "resets_at": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(subagent["should_publish"], json!(false));
    assert_eq!(subagent["return_until"], json!(0.0));
}

#[test]
fn continuity_and_packet_blocks_match_python_digests_and_truncation() {
    let source = "# Header\n\n## Live Session Continuity\n\nKeep checks.\n\n## Next\nIgnore.";
    let first = ClaudePromptPolicy::probe(
        "claude-prompt-continuity-policy",
        &json!({
            "kind": "continuity",
            "source": source,
            "runtime": "claude",
            "session_id": "s1",
            "seen_sha256": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(first["emit"], json!(true));
    assert!(first["context"].as_str().unwrap().ends_with("Keep checks."));

    let seen = ClaudePromptPolicy::probe(
        "claude-prompt-continuity-policy",
        &json!({
            "kind": "continuity",
            "source": source,
            "runtime": "claude",
            "session_id": "s1",
            "seen_sha256": first["digest"],
        }),
    )
    .unwrap();
    assert_eq!(seen["emit"], json!(false));

    let long_body = "x".repeat(260);
    let blocks = ClaudePromptPolicy::probe(
        "claude-prompt-continuity-policy",
        &json!({
            "kind": "packet_blocks",
            "packets": [{
                "message_id": "m1",
                "sender": "codex",
                "kind": "task",
                "body": format!("\n  {long_body}\nsecond line"),
                "dedupe_key": "hq:run:hqrun-abc123:dispatch_ready",
                "source_run_id": Value::Null,
            }],
        }),
    )
    .unwrap();
    let text = blocks["text"].as_str().unwrap();
    assert!(text.contains("runId=hqrun-abc123"));
    assert!(text.ends_with("…"));
}
