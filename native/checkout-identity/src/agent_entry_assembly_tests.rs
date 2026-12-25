use super::*;

#[test]
fn target_scope_resolves_group_member_and_selected_path_precedence() {
    let groups = json!([
        {
            "group_aliases": ["suite", "모루"],
            "members": [
                {"aliases": ["core", "moru-core"], "resolved_path": "/ws/moru-core"},
                {"aliases": ["desktop", "moru"], "resolved_path": "/ws/moru"},
            ],
        },
        {
            "group_aliases": ["other"],
            "members": [
                {"aliases": ["web", "other-web"], "resolved_path": "/ws/other-web"},
            ],
        },
    ]);
    let by_group = AgentEntryAssembly::probe(
        "agent-entry-target-scope",
        &json!({
            "request_lc": "모루 수정해줘",
            "selected_path": "/ws/other-web",
            "groups": &groups,
        }),
    )
    .unwrap();
    assert_eq!(by_group["group_index"], 0);
    assert_eq!(by_group["matched_by"], "group_alias");
    assert_eq!(
        by_group["scope_checkpoint"]["required_before_secondary_write"],
        true
    );

    let by_generic_standalone = AgentEntryAssembly::probe(
        "agent-entry-target-scope",
        &json!({
            "request_lc": "web",
            "selected_path": Value::Null,
            "groups": &groups,
        }),
    )
    .unwrap();
    assert_eq!(by_generic_standalone["group_index"], 1);
    assert_eq!(by_generic_standalone["matched_by"], "member_alias");

    let generic_in_sentence = AgentEntryAssembly::probe(
        "agent-entry-target-scope",
        &json!({
            "request_lc": "fix web bug",
            "selected_path": "/ws/other-web",
            "groups": &groups,
        }),
    )
    .unwrap();
    assert_eq!(generic_in_sentence["group_index"], 1);
    assert_eq!(generic_in_sentence["matched_by"], "selected_member");

    let none = AgentEntryAssembly::probe(
        "agent-entry-target-scope",
        &json!({
            "request_lc": "unrelated",
            "selected_path": Value::Null,
            "groups": &groups,
        }),
    )
    .unwrap();
    assert_eq!(none["group_index"], Value::Null);
    assert_eq!(none["matched_by"], "");
}

#[test]
fn runtime_launch_handles_codex_quoting_same_root_and_non_codex() {
    let codex = AgentEntryAssembly::probe(
        "agent-entry-runtime-launch",
        &json!({
            "project_path": "/tmp/my app",
            "moru_root": "/opt/moru-core",
            "runtime": "codex",
        }),
    )
    .unwrap();
    let commands = codex["runtime_launch"]["commands"].as_array().unwrap();
    assert_eq!(commands.len(), 2);
    assert_eq!(commands[0]["command"], "cd '/tmp/my app' && moru codex");
    assert_eq!(
        commands[1]["command"],
        "cd '/tmp/my app' && moru codex -- --add-dir /opt/moru-core"
    );

    let same_root = AgentEntryAssembly::probe(
        "agent-entry-runtime-launch",
        &json!({
            "project_path": "/opt/moru-core",
            "moru_root": "/opt/moru-core",
            "runtime": "codex",
        }),
    )
    .unwrap();
    assert_eq!(
        same_root["runtime_launch"]["commands"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert!(same_root["runtime_launch"]["notes"]
        .as_array()
        .unwrap()
        .iter()
        .any(|n| n.as_str().unwrap().contains("unnecessary")));

    let claude = AgentEntryAssembly::probe(
        "agent-entry-runtime-launch",
        &json!({
            "project_path": "/tmp/app",
            "moru_root": "/opt/moru-core",
            "runtime": "claude",
        }),
    )
    .unwrap();
    assert!(claude["runtime_launch"].get("commands").is_none());
}

#[test]
fn assemble_manifest_handles_selected_ambiguous_and_not_found() {
    let selected = AgentEntryAssembly::probe(
        "agent-entry-manifest-assemble",
        &json!({
            "discovery": {
                "status": "selected",
                "selected_project": {"path": "/ws/app", "confidence": 120},
                "candidates": [{"path": "/ws/app", "confidence": 120}],
            },
            "runtime": "codex",
            "cwd": "/ws",
            "command": "refactor",
            "moru_root": "/opt/moru-core",
            "launcher_path": "/home/u/.moru/bin/moru-hook",
            "routed": {"required_docs": ["AGENTS.md"], "missing": []},
            "workspace_scope": {"scope_mode": "single_repo"},
            "precomputed_moru": Value::Null,
            "precomputed_launch": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(selected["exit_code"], 0);
    assert_eq!(
        selected["manifest"]["workflow_command"],
        "python3 /opt/moru-core/scripts/workflow.py route refactor --request \"<USER_REQUEST>\""
    );
    assert_eq!(
        selected["manifest"]["runtime_launch"]["primary_workspace"],
        "/ws/app"
    );

    let not_found = AgentEntryAssembly::probe(
        "agent-entry-manifest-assemble",
        &json!({
            "discovery": {"status": "not_found", "selected_project": Value::Null, "candidates": []},
            "runtime": "generic",
            "cwd": "/tmp",
            "command": "task",
            "moru_root": "/opt/moru-core",
            "launcher_path": "/home/u/.moru/bin/moru-hook",
            "routed": {"required_docs": [], "missing": []},
            "workspace_scope": Value::Null,
            "precomputed_moru": Value::Null,
            "precomputed_launch": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(not_found["exit_code"], 3);
    assert!(not_found["manifest"]["next_steps"][1]
        .as_str()
        .unwrap()
        .contains("/home/u/.moru/bin/moru-hook start --project <ABS_DIR> --rules /opt/moru-core"));
}
