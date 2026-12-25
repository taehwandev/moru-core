use super::*;

#[test]
fn tool_map_translates_shell_write_edit_and_ungoverned_tools() {
    let bash = GrokHookPolicy::probe(
        "grok-hook-tool-map",
        &json!({"name": "run_terminal_command", "tool_input": {"command": "ls -la", "description": "x"}}),
    )
    .unwrap();
    assert_eq!(
        bash,
        json!({"governed": true, "tool_name": "Bash", "tool_input": {"command": "ls -la"}})
    );

    let create = GrokHookPolicy::probe(
        "grok-hook-tool-map",
        &json!({"name": "search_replace", "tool_input": {"file_path": "/w/n.py", "old_string": "", "new_string": "x"}}),
    )
    .unwrap();
    assert_eq!(
        create,
        json!({"governed": true, "tool_name": "Write", "tool_input": {"file_path": "/w/n.py", "content": "x"}})
    );

    let edit = GrokHookPolicy::probe(
        "grok-hook-tool-map",
        &json!({"name": "search_replace", "tool_input": {"file_path": "/w/a.py", "old_string": "a", "new_string": "b", "replace_all": true}}),
    )
    .unwrap();
    assert_eq!(
        edit,
        json!({"governed": true, "tool_name": "Edit", "tool_input": {"file_path": "/w/a.py", "old_string": "a", "new_string": "b", "replace_all": true}})
    );

    let read = GrokHookPolicy::probe(
        "grok-hook-tool-map",
        &json!({"name": "read_file", "tool_input": {"target_file": "/w/a"}}),
    )
    .unwrap();
    assert_eq!(
        read,
        json!({"governed": false, "tool_name": null, "tool_input": null})
    );
}

#[test]
fn event_classify_handles_stop_rate_limit_gate_output_and_prompt() {
    let stop_bg = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({
            "kind": "stop_gate",
            "reason": "end_turn",
            "subagent_type": null,
            "has_background_tasks": true,
            "now": 1000.0,
            "grace_seconds": 60.0,
        }),
    )
    .unwrap();
    assert_eq!(stop_bg["action"], json!("clear_only"));
    assert_eq!(stop_bg["clear_older_than"], json!(940.0));

    let stop_sub = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({
            "kind": "stop_gate",
            "reason": "end_turn",
            "subagent_type": "explore",
            "has_background_tasks": false,
            "now": 1000.0,
            "grace_seconds": 60.0,
        }),
    )
    .unwrap();
    assert_eq!(stop_sub["action"], json!("noop"));

    let rl_keep = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({"kind": "limit_clear", "older_than": 950.0, "marker_at": 1000.0, "max_age": 86400.0}),
    )
    .unwrap();
    assert_eq!(rl_keep["unlink"], json!(false));

    let rl_drop = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({"kind": "limit_clear", "older_than": 1140.0, "marker_at": 1000.0, "max_age": 86400.0}),
    )
    .unwrap();
    assert_eq!(rl_drop["unlink"], json!(true));

    let gate = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({
            "kind": "gate_output",
            "event": "pre_tool",
            "output": {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "start first"}},
        }),
    )
    .unwrap();
    assert_eq!(gate, json!({"decision": "deny", "reason": "start first"}));

    let prompt = GrokHookPolicy::probe(
        "grok-hook-event-classify",
        &json!({
            "kind": "prompt_assemble",
            "route": "read-only answer_first",
            "prompt": "what is x?",
            "lead_text": "",
            "mailbox_text": "",
        }),
    )
    .unwrap();
    assert_eq!(prompt["skip"], json!(false));
    assert_eq!(prompt["need_entry"], json!(false));
}

#[test]
fn verdict_policy_enforces_headless_ask_denial_and_advisory_opt_out() {
    let headless = GrokHookPolicy::probe(
        "grok-hook-verdict-policy",
        &json!({
            "runtime": "grok",
            "advisory": false,
            "decision": "ask",
            "reason": "deletes main",
            "argv": ["grok", "agent", "stdio"],
        }),
    )
    .unwrap();
    assert_eq!(headless["someone_can_answer"], json!(false));
    assert_eq!(headless["decision"], json!("deny"));
    assert!(headless["reason"].as_str().unwrap().contains("approval"));

    let interactive = GrokHookPolicy::probe(
        "grok-hook-verdict-policy",
        &json!({
            "runtime": "grok",
            "advisory": false,
            "decision": "ask",
            "reason": "deletes main",
            "argv": ["grok", "--always-approve"],
        }),
    )
    .unwrap();
    assert_eq!(interactive["someone_can_answer"], json!(true));
    assert_eq!(interactive["decision"], json!("ask"));

    let advisory = GrokHookPolicy::probe(
        "grok-hook-verdict-policy",
        &json!({
            "runtime": "grok",
            "advisory": true,
            "decision": "deny",
            "reason": "start first",
            "argv": [],
        }),
    )
    .unwrap();
    assert_eq!(advisory["decision"], json!("allow"));
    assert!(advisory["reason"]
        .as_str()
        .unwrap()
        .contains("not enforced"));
}
