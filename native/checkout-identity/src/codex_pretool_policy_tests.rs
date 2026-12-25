use super::*;

#[test]
fn verdict_shape_keeps_codex_free_of_claude_only_fields_and_readonly_strict() {
    let codex_emit = CodexPretoolPolicy::probe(
        "codex-pretool-verdict-shape",
        &json!({
            "kind": "emit_shape",
            "runtime": "codex",
            "decision": {"permissionDecision": "deny", "permissionDecisionReason": "blocked"},
            "warnings": ["warn one", "warn one"],
            "notes": ["note"],
            "context": ["doc hint"],
            "pending_build": null,
        }),
    )
    .unwrap();
    assert_eq!(codex_emit["stderr_warning"], json!("warn one"));
    assert!(codex_emit["output"].get("systemMessage").is_none());
    assert_eq!(
        codex_emit["output"]["hookSpecificOutput"]["permissionDecisionReason"],
        json!("blocked note")
    );
    assert_eq!(
        codex_emit["output"]["hookSpecificOutput"]["additionalContext"],
        json!("doc hint")
    );

    let codex_approve = CodexPretoolPolicy::probe(
        "codex-pretool-verdict-shape",
        &json!({
            "kind": "runtime_action",
            "runtime": "codex",
            "action": "approve",
            "code": "",
            "has_unknown_reason": false,
            "is_git_deletion": false,
            "noted_this_session": false,
        }),
    )
    .unwrap();
    assert_eq!(codex_approve["mode"], json!("allow_defer"));

    let codex_ro = CodexPretoolPolicy::probe(
        "codex-pretool-verdict-shape",
        &json!({
            "kind": "runtime_action",
            "runtime": "codex",
            "action": "read_only_verdict",
            "code": "",
            "has_unknown_reason": true,
            "is_git_deletion": false,
            "noted_this_session": false,
        }),
    )
    .unwrap();
    assert_eq!(codex_ro["mode"], json!("deny"));
}

#[test]
fn git_hazards_classify_protected_branches_and_worktree_discards() {
    let prot = CodexPretoolPolicy::probe(
        "codex-pretool-git-hazard",
        &json!({"kind": "protected_branch", "words": ["origin", ":refs/heads/main"], "protected": ["main"]}),
    )
    .unwrap();
    assert_eq!(prot["matches"], json!(true));

    let push_del = CodexPretoolPolicy::probe(
        "codex-pretool-git-hazard",
        &json!({
            "kind": "hazard",
            "subcommand": "push",
            "global_names": [],
            "has_unsafe_opt": false,
            "arguments": ["origin", ":main"],
            "protected": ["main"],
        }),
    )
    .unwrap();
    assert_eq!(
        push_del["reason"],
        json!("deletes a published branch this repository protects")
    );

    let discard = CodexPretoolPolicy::probe(
        "codex-pretool-git-hazard",
        &json!({
            "kind": "worktree_only_discard",
            "subcommand": "checkout",
            "token_minus_arg_len": 2,
            "has_unsafe_opt": false,
            "arguments": ["--", "src/a.py"],
        }),
    )
    .unwrap();
    assert_eq!(discard["worktree_only"], json!(true));
}

#[test]
fn scope_firewall_blocks_secret_env_and_enforces_owned_and_forbidden_scopes() {
    let secret_bash = CodexPretoolPolicy::probe(
        "codex-pretool-scope-firewall",
        &json!({
            "tool_name": "Bash",
            "target_path": "cat .env.production",
            "rel_posix": null,
            "rules_rel_posix": null,
            "owned_scope": [],
            "forbidden_scope": [],
        }),
    )
    .unwrap();
    assert_eq!(secret_bash["allowed"], json!(false));
    assert_eq!(secret_bash["code"], json!("secret_env_blocked"));

    let template_bash = CodexPretoolPolicy::probe(
        "codex-pretool-scope-firewall",
        &json!({
            "tool_name": "Bash",
            "target_path": "cat .env.example",
            "rel_posix": null,
            "rules_rel_posix": null,
            "owned_scope": [],
            "forbidden_scope": [],
        }),
    )
    .unwrap();
    assert_eq!(template_bash["allowed"], json!(true));

    let outside = CodexPretoolPolicy::probe(
        "codex-pretool-scope-firewall",
        &json!({
            "tool_name": "Write",
            "target_path": "docs/other.md",
            "rel_posix": "docs/other.md",
            "rules_rel_posix": null,
            "owned_scope": ["src/"],
            "forbidden_scope": [],
        }),
    )
    .unwrap();
    assert_eq!(outside["allowed"], json!(false));
    assert_eq!(outside["code"], json!("outside_owned_scope"));
}
