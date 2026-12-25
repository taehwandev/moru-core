use super::*;

#[test]
fn prepare_strips_shell_transport_only_for_shell_tools_and_binds_ids() {
    let digest = "a".repeat(64);
    let mk = |session: &str, yield_ms: i64, tool: &str| {
        json!({
            "payload": {
                "session_id": session,
                "cwd": "/p",
                "tool_name": tool,
                "tool_input": {"command": "git status", "yield_time_ms": yield_ms, "max_output_tokens": 500},
            },
            "reason": "Cause: use one literal command",
            "code": "unreadable_command_effect",
            "policy_entries": [["/p/AGENTS.md", digest.as_str()]],
        })
    };
    let a = CodexOperatorReview::prepare(&serde_json::to_vec(&mk("s1", 1, "Bash")).unwrap()).unwrap();
    let b = CodexOperatorReview::prepare(&serde_json::to_vec(&mk("s2", 9, "Bash")).unwrap()).unwrap();
    let c = CodexOperatorReview::prepare(&serde_json::to_vec(&mk("s1", 1, "mcp__x")).unwrap()).unwrap();
    let d = CodexOperatorReview::prepare(&serde_json::to_vec(&mk("s1", 9, "mcp__x")).unwrap()).unwrap();
    assert_eq!(a["eligible"], true);
    assert_eq!(a["approval_id"], b["approval_id"]);
    assert_ne!(a["request_id"], b["request_id"]);
    assert_ne!(c["request_id"], d["request_id"]);
    assert_eq!(a["lookup_recovery_eligible"], true);
    assert!(a["question"].as_str().unwrap().starts_with("Lookup composition:"));

    let bad_session = CodexOperatorReview::prepare(
        &serde_json::to_vec(&json!({
            "payload": {"session_id": "", "cwd": "/p", "tool_name": "Bash", "tool_input": {"command": "ls"}},
            "reason": "r", "code": "unreadable_command_effect", "policy_entries": Value::Null,
        }))
        .unwrap(),
    )
    .unwrap();
    assert_eq!(bad_session, json!({"eligible": false, "message": SESSION_REQUIRED}));

    let bad_input = CodexOperatorReview::prepare(
        &serde_json::to_vec(&json!({
            "payload": {"session_id": "s1", "cwd": "/p", "tool_name": "Bash", "tool_input": {}},
            "reason": "r", "code": "unreadable_command_effect", "policy_entries": Value::Null,
        }))
        .unwrap(),
    )
    .unwrap();
    assert_eq!(bad_input, json!({"eligible": false, "message": TOOL_INPUT_REQUIRED}));

    let bad_policy = CodexOperatorReview::prepare(
        &serde_json::to_vec(&json!({
            "payload": {"session_id": "s1", "cwd": "/p", "tool_name": "Bash", "tool_input": {"command": "ls"}},
            "reason": "r", "code": "paused_run_refused", "policy_entries": [["/p/AGENTS.md", "not-hex"]],
        }))
        .unwrap(),
    );
    assert!(bad_policy.is_none());
}

#[test]
fn evaluate_and_resolve_preserve_freshness_rejection_standing_and_revocation() {
    let req_id = "1".repeat(64);
    let app_id = "2".repeat(64);
    let standing = CodexOperatorReview::probe(
        "codex-operator-review-evaluate",
        &json!({
            "kind": "standing",
            "standing": {"status": "always", "code": "paused_run_refused", "approval_id": app_id.as_str()},
            "code": "paused_run_refused",
            "approval_id": app_id.as_str(),
        }),
    )
    .unwrap();
    assert_eq!(standing, json!({"approved": true}));

    let standing_mismatch = CodexOperatorReview::probe(
        "codex-operator-review-evaluate",
        &json!({
            "kind": "standing",
            "standing": {"status": "always", "code": "ticketed_product_branch", "approval_id": app_id.as_str()},
            "code": "paused_run_refused",
            "approval_id": app_id.as_str(),
        }),
    )
    .unwrap();
    assert_eq!(standing_mismatch, json!({"approved": false}));

    let rejected = CodexOperatorReview::probe(
        "codex-operator-review-evaluate",
        &json!({
            "kind": "request_record",
            "session_id": "s1",
            "code": "unreadable_command_effect",
            "reason": "Cause: use one literal command",
            "request_id": req_id.as_str(),
            "approval_id": app_id.as_str(),
            "now": 100.0,
            "record": {"session_id": "s1", "status": "rejected", "expires_at": 500.0},
        }),
    )
    .unwrap();
    assert_eq!(rejected["decision"], "rejected");
    assert_eq!(rejected["check_lookup_recovery"], false);

    let bool_expiry = CodexOperatorReview::probe(
        "codex-operator-review-evaluate",
        &json!({
            "kind": "request_record",
            "session_id": "s1",
            "code": "paused_run_refused",
            "reason": "paused",
            "request_id": req_id.as_str(),
            "approval_id": app_id.as_str(),
            "now": 0.0,
            "record": {"session_id": "s1", "status": "approved", "expires_at": true},
        }),
    );
    assert!(bool_expiry.is_none());

    let consumed = CodexOperatorReview::probe(
        "codex-operator-review-evaluate",
        &json!({
            "kind": "request_record",
            "session_id": "s1",
            "code": "paused_run_refused",
            "reason": "paused",
            "request_id": req_id.as_str(),
            "approval_id": app_id.as_str(),
            "now": 100.0,
            "record": {"session_id": "s1", "status": "approved", "expires_at": 500.0},
        }),
    )
    .unwrap();
    assert_eq!(consumed["decision"], "consume");
    assert_eq!(consumed["approved"], true);
    assert_eq!(consumed["write_record"]["status"], "consumed");

    let always = CodexOperatorReview::probe(
        "codex-operator-review-resolve",
        &json!({
            "request_id": req_id.as_str(),
            "decision": "always",
            "session_id": "s1",
            "record": {
                "session_id": "s1", "status": "pending", "code": "paused_run_refused",
                "approval_id": app_id.as_str(), "expires_at": 500.0,
            },
            "now": 100.0,
        }),
    )
    .unwrap();
    assert_eq!(always["ok"], true);
    assert_eq!(always["standing_record"]["status"], "always");

    let expired = CodexOperatorReview::probe(
        "codex-operator-review-resolve",
        &json!({
            "request_id": req_id.as_str(),
            "decision": "approve",
            "session_id": "s1",
            "record": {
                "session_id": "s1", "status": "pending", "code": "paused_run_refused",
                "approval_id": app_id.as_str(), "expires_at": 500.0,
            },
            "now": 500.0,
        }),
    )
    .unwrap();
    assert_eq!(expired, json!({"ok": false, "error": UNSETTLED_ERR}));

    let revoked = CodexOperatorReview::probe(
        "codex-operator-review-resolve",
        &json!({
            "request_id": req_id.as_str(),
            "decision": "revoke",
            "session_id": "other-session",
            "record": {"approval_id": app_id.as_str(), "status": "always"},
            "now": 9e9,
        }),
    )
    .unwrap();
    assert_eq!(revoked["ok"], true);
    assert_eq!(revoked["request_record"]["status"], "revoked");
}
