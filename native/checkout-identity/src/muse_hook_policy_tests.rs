use super::*;

#[test]
fn pretool_plan_maps_mutating_tools_and_normalizes_inputs() {
    let bash_in = MuseHookPolicy::probe(
        "muse-hook-pretool-plan",
        &json!({
            "tool_name": "BASH_INPUT",
            "has_session_id": true,
            "tool_input": {"input": "git push\n"},
        }),
    )
    .unwrap();
    assert_eq!(bash_in["action"], json!("gate"));
    assert_eq!(bash_in["tool"], json!("Bash"));
    assert_eq!(bash_in["tool_input"]["command"], json!("git push\n"));

    let patch = MuseHookPolicy::probe(
        "muse-hook-pretool-plan",
        &json!({
            "tool_name": "apply_patch",
            "has_session_id": true,
            "tool_input": "*** Begin Patch",
        }),
    )
    .unwrap();
    assert_eq!(patch["action"], json!("gate"));
    assert_eq!(patch["tool"], json!("ApplyPatch"));
    assert_eq!(patch["tool_input"], json!({"patch": "*** Begin Patch"}));

    let artifact = MuseHookPolicy::probe(
        "muse-hook-pretool-plan",
        &json!({
            "tool_name": "artifact",
            "has_session_id": true,
            "tool_input": {"path": "report.md"},
        }),
    )
    .unwrap();
    assert_eq!(artifact["action"], json!("gate"));
    assert_eq!(artifact["tool"], json!("Write"));
    assert_eq!(artifact["tool_input"]["file_path"], json!("report.md"));
}

#[test]
fn pretool_plan_denies_code_exec_unknown_mutators_and_missing_session() {
    for (tool_name, has_session, tool_input) in [
        ("code_exec", true, json!({"code": "write()"})),
        ("image_generation", true, json!({"prompt": "cat"})),
        ("mcp__github__create_issue", true, json!({})),
        ("bash_input", true, json!({"session": "t1"})),
        ("shell", false, json!({"command": "ls"})),
        ("shell", true, json!(123)),
    ] {
        let reply = MuseHookPolicy::probe(
            "muse-hook-pretool-plan",
            &json!({
                "tool_name": tool_name,
                "has_session_id": has_session,
                "tool_input": tool_input,
            }),
        )
        .unwrap();
        assert_eq!(reply["action"], json!("deny"), "{tool_name}");
        assert_eq!(
            reply["verdict"]["hookSpecificOutput"]["permissionDecision"],
            json!("deny")
        );
    }

    for pass_tool in [
        "read_file",
        "Subagent_Wait",
        "add_memory",
        "mcp__github__get_issue",
    ] {
        let reply = MuseHookPolicy::probe(
            "muse-hook-pretool-plan",
            &json!({
                "tool_name": pass_tool,
                "has_session_id": false,
                "tool_input": {"query": "x"},
            }),
        )
        .unwrap();
        assert_eq!(reply["action"], json!("pass"), "{pass_tool}");
        assert_eq!(reply["verdict"], json!({}));
    }
}

#[test]
fn pretool_verdict_and_stop_verdict_strip_allow_and_preserve_block() {
    let stripped = MuseHookPolicy::probe(
        "muse-hook-pretool-verdict",
        &json!({
            "output": {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "ok",
                }
            }
        }),
    )
    .unwrap();
    assert_eq!(
        stripped["output"]["hookSpecificOutput"],
        json!({"hookEventName": "PreToolUse"})
    );

    let denied = MuseHookPolicy::probe(
        "muse-hook-pretool-verdict",
        &json!({
            "output": {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "blocked",
                }
            }
        }),
    )
    .unwrap();
    assert_eq!(
        denied["output"]["hookSpecificOutput"]["permissionDecision"],
        json!("deny")
    );

    let blocked = MuseHookPolicy::probe(
        "muse-hook-stop-verdict",
        &json!({
            "kind": "stop_output",
            "output": {"decision": "block", "reason": "finish required"},
        }),
    )
    .unwrap();
    assert_eq!(
        blocked["verdict"],
        json!({"decision": "block", "reason": "finish required"})
    );

    let event_mismatch = MuseHookPolicy::probe(
        "muse-hook-stop-verdict",
        &json!({
            "kind": "event_check",
            "command": "stop",
            "hook_event_name": "PreToolUse",
        }),
    )
    .unwrap();
    assert_eq!(event_mismatch, json!({"matched": false, "exit_code": 2}));
}
