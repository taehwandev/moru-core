use super::ReviewAcpPolicy;
use serde_json::json;

#[test]
fn cli_validate_enforces_executable_and_finite_positive_limits() {
    let ok = ReviewAcpPolicy::probe(
        "review-acp-cli-validate",
        &json!({
            "executable_present": true,
            "idle_timeout_finite": true, "idle_timeout": 120.0,
            "max_seconds_finite": true, "max_seconds": 900.0,
            "cancel_timeout_finite": true, "cancel_timeout": 15.0,
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], true);

    let missing_exec = ReviewAcpPolicy::probe(
        "review-acp-cli-validate",
        &json!({
            "executable_present": false,
            "idle_timeout_finite": true, "idle_timeout": 120.0,
            "max_seconds_finite": true, "max_seconds": 900.0,
            "cancel_timeout_finite": true, "cancel_timeout": 15.0,
        }),
    )
    .unwrap();
    assert_eq!(missing_exec["valid"], false);
    assert_eq!(missing_exec["error_kind"], "missing_executable");

    let non_finite = ReviewAcpPolicy::probe(
        "review-acp-cli-validate",
        &json!({
            "executable_present": true,
            "idle_timeout_finite": false, "idle_timeout": 0.0,
            "max_seconds_finite": true, "max_seconds": 900.0,
            "cancel_timeout_finite": true, "cancel_timeout": 15.0,
        }),
    )
    .unwrap();
    assert_eq!(non_finite["valid"], false);
    assert_eq!(non_finite["error_kind"], "invalid_time_limits");
}

#[test]
fn frame_policy_handles_updates_size_cap_permission_denial_and_rpc_errors() {
    let thought = ReviewAcpPolicy::probe(
        "review-acp-frame-policy",
        &json!({
            "session_id": "owned", "expected_request_id": 4,
            "response_len": 0, "max_response_chars": 65536,
            "message": {
                "method": "session/update",
                "params": {"sessionId": "owned", "update": {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "private"}
                }}
            }
        }),
    )
    .unwrap();
    assert_eq!(thought["kind"], "progress");
    assert_eq!(thought["activity_delta"], 1);
    assert_eq!(thought["append_text"], "");

    let foreign = ReviewAcpPolicy::probe(
        "review-acp-frame-policy",
        &json!({
            "session_id": "owned", "expected_request_id": 4,
            "response_len": 0, "max_response_chars": 65536,
            "message": {
                "method": "session/update",
                "params": {"sessionId": "other", "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "hi"}
                }}
            }
        }),
    )
    .unwrap();
    assert_eq!(foreign["kind"], "ignore");

    let too_large = ReviewAcpPolicy::probe(
        "review-acp-frame-policy",
        &json!({
            "session_id": "owned", "expected_request_id": 4,
            "response_len": 65535, "max_response_chars": 65536,
            "message": {
                "method": "session/update",
                "params": {"sessionId": "owned", "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "한글"}
                }}
            }
        }),
    )
    .unwrap();
    assert_eq!(too_large["kind"], "error");
    assert_eq!(too_large["error"], "review_response_too_large");

    let perm = ReviewAcpPolicy::probe(
        "review-acp-frame-policy",
        &json!({
            "session_id": "owned", "expected_request_id": 4,
            "response_len": 0, "max_response_chars": 65536,
            "message": {"id": 90, "method": "session/request_permission", "params": {}}
        }),
    )
    .unwrap();
    assert_eq!(perm["kind"], "permission_denied");
    assert_eq!(
        perm["reply_frame"]["result"]["outcome"]["outcome"],
        "cancelled"
    );

    let rpc_err = ReviewAcpPolicy::probe(
        "review-acp-frame-policy",
        &json!({
            "session_id": "owned", "expected_request_id": 1,
            "response_len": 0, "max_response_chars": 65536,
            "message": {"id": 1, "error": {"code": -32000, "message": "provider error"}}
        }),
    )
    .unwrap();
    assert_eq!(rpc_err["kind"], "protocol_error");
    assert_eq!(rpc_err["error_code"], -32000);
}

#[test]
fn retry_cleanup_and_cli_output_preserve_no_replay_and_response_redaction() {
    let no_retry = ReviewAcpPolicy::probe(
        "review-acp-retry-cleanup",
        &json!({
            "mode": "startup_retry", "transport_error": true, "client_created": true,
            "prompt_sent": true, "resume_session": "", "attempt": 0, "cleanup_error": "",
        }),
    )
    .unwrap();
    assert_eq!(no_retry["retry"], false);

    let cleanup = ReviewAcpPolicy::probe(
        "review-acp-retry-cleanup",
        &json!({
            "mode": "cleanup_failure", "cleanup_error": "permission_denied",
            "existing_failure_code": "", "stop_reason": "end_turn",
        }),
    )
    .unwrap();
    assert_eq!(cleanup["status"], "needs_inspection");
    assert_eq!(cleanup["failure_code"], "cleanup_permission_denied");
    assert_eq!(cleanup["end_turn_observed"], true);

    let out = ReviewAcpPolicy::probe(
        "review-acp-cli-output",
        &json!({
            "mode": "project_output",
            "result": {"status": "ok", "response": "secret body", "session_id": "owned"},
        }),
    )
    .unwrap();
    assert_eq!(out["exit_code"], 0);
    assert!(out["stdout_payload"].get("response").is_none());
    assert_eq!(out["stdout_payload"]["session_id"], "owned");
}
