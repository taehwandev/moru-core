use super::*;

#[test]
fn resume_command_quotes_conversation_ids_and_selects_launcher_prefix() {
    let quoted = BgWorkerPolicy::probe(
        "bg-worker-resume-command",
        &json!({
            "runtime": "claude",
            "conversation_id": "abc '123'",
            "has_launcher": true,
        }),
    )
    .unwrap();
    assert_eq!(
        quoted["command"],
        json!("moru claude -- --resume 'abc '\"'\"'123'\"'\"''")
    );

    let codex_raw = BgWorkerPolicy::probe(
        "bg-worker-resume-command",
        &json!({
            "runtime": "codex",
            "conversation_id": "c-1",
            "has_launcher": false,
        }),
    )
    .unwrap();
    assert_eq!(codex_raw["command"], json!("codex resume c-1"));
}

#[test]
fn parse_stream_handles_claude_codex_agy_and_grok_plain_lines() {
    let claude = BgWorkerPolicy::probe(
        "bg-worker-parse-stream",
        &json!({
            "runtime": "claude",
            "line": r#"{"type":"result","session_id":"s1","result":"done","permission_denials":[{"tool_name":"Bash"}]}"#,
            "prev_last_text": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(claude["conversation_id"], json!("s1"));
    assert_eq!(claude["result"], json!("done"));
    assert_eq!(claude["denials"], json!([{"tool_name": "Bash"}]));

    let agy = BgWorkerPolicy::probe(
        "bg-worker-parse-stream",
        &json!({
            "runtime": "agy",
            "line": r#"{"event":"step_update","step_update":{"conversation_id":"c9","step_type":"agent_response","text_delta":" world"}}"#,
            "prev_last_text": "hello",
        }),
    )
    .unwrap();
    assert_eq!(agy["conversation_id"], json!("c9"));
    assert_eq!(agy["last_text"], json!("hello world"));
    assert_eq!(agy["step"], json!("hello world"));

    let grok = BgWorkerPolicy::probe(
        "bg-worker-parse-stream",
        &json!({
            "runtime": "grok",
            "line": "plain answer",
            "prev_last_text": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(grok["append_plain"], json!("plain answer"));
    assert_eq!(grok["step"], json!("plain answer"));
}

#[test]
fn child_env_and_turn_summary_enforce_isolation_denials_and_guards() {
    let env = BgWorkerPolicy::probe(
        "bg-worker-child-env",
        &json!({
            "keys": ["PATH", "CLAUDE_CODE_SESSION_ID", "MORU_SESSION_TOKEN", "HOME"],
        }),
    )
    .unwrap();
    assert_eq!(
        env["strip"],
        json!(["CLAUDE_CODE_SESSION_ID", "MORU_SESSION_TOKEN"])
    );
    assert_eq!(env["clear"], json!(CLEARED_CHILD_ENV));

    let denied = BgWorkerPolicy::probe(
        "bg-worker-turn-summary",
        &json!({
            "kind": "with_denials",
            "answer": "partial",
            "denial_tools": ["Write", "Bash", "Bash"],
        }),
    )
    .unwrap();
    assert!(denied["text"]
        .as_str()
        .unwrap()
        .contains("Permission was refused in the background for: Bash, Write."));

    let finalized = BgWorkerPolicy::probe(
        "bg-worker-turn-summary",
        &json!({
            "kind": "finalize_turn",
            "exit_code": 1,
            "result": Value::Null,
            "last_text": Value::Null,
            "plain": [],
            "stderr_tail": "fatal crash",
        }),
    )
    .unwrap();
    assert_eq!(finalized["state"], json!("failed"));
    assert_eq!(finalized["summary"], json!("fatal crash"));

    let guard = BgWorkerPolicy::probe(
        "bg-worker-turn-summary",
        &json!({
            "kind": "send_guard",
            "prompt": "follow up",
            "found": true,
            "state": "running",
            "has_conversation_id": true,
        }),
    )
    .unwrap();
    assert_eq!(guard["allowed"], json!(false));
    assert!(guard["error"].as_str().unwrap().contains("still running"));
}
