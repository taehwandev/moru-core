use super::CodexStatuslinePolicy;
use serde_json::json;

#[test]
fn setup_plan_guards_home_delegation_and_ambiguous_apply_replies() {
    let plan = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "delegate_home",
            "home": "/tmp/home",
            "target": "/tmp/home/.codex/config.toml",
            "dry_run": true,
        }),
    )
    .expect("plan");
    assert_eq!(plan["delegate"], true);
    assert_eq!(plan["operation"], "codex-status-line-plan");

    let apply = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "delegate_home",
            "home": "/tmp/home",
            "target": "/tmp/home/.codex/config.toml",
            "dry_run": false,
        }),
    )
    .expect("apply");
    assert_eq!(apply["operation"], "codex-status-line-apply");

    let other_target = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "delegate_home",
            "home": "/tmp/home",
            "target": "/tmp/elsewhere/config.toml",
            "dry_run": false,
        }),
    )
    .expect("other target");
    assert_eq!(other_target["delegate"], false);
    assert_eq!(other_target["operation"], json!(null));

    let rel_home = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "delegate_home",
            "home": "relative/home",
            "target": "relative/home/.codex/config.toml",
            "dry_run": false,
        }),
    )
    .expect("rel home");
    assert_eq!(rel_home["delegate"], false);

    let ok_reply = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "validate_setup_reply",
            "dry_run": false,
            "reply": {"status": "installed"},
        }),
    )
    .expect("ok reply");
    assert_eq!(ok_reply["action"], "return");
    assert_eq!(ok_reply["status"], "installed");

    let wrong_apply = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "validate_setup_reply",
            "dry_run": false,
            "reply": {"status": "would_update"},
        }),
    )
    .expect("wrong apply");
    assert_eq!(wrong_apply["action"], "raise_os_error");
    assert_eq!(
        wrong_apply["error"],
        "native Codex statusline apply outcome could not be determined"
    );

    let bad_dry = CodexStatuslinePolicy::probe(
        "codex-statusline-setup-plan",
        &json!({
            "mode": "validate_setup_reply",
            "dry_run": true,
            "reply": {"status": "installed"},
        }),
    )
    .expect("bad dry");
    assert_eq!(bad_dry["action"], "fallback");
}

#[test]
fn merge_policy_validates_merge_replies_and_write_transitions() {
    let ok_merge = CodexStatuslinePolicy::probe(
        "codex-statusline-merge-policy",
        &json!({
            "mode": "validate_merge_reply",
            "original_text": "[tui]\n",
            "reply": {"status": "changed", "text": "[tui]\nstatus_line = []\n"},
        }),
    )
    .expect("ok merge");
    assert_eq!(ok_merge["valid"], true);
    assert_eq!(ok_merge["status"], "changed");

    for bad_reply in [
        json!({}),
        json!({"status": "ok", "text": "different"}),
        json!({"status": "changed", "text": "[tui]\n"}),
        json!({"status": "installed", "text": "[tui]\n"}),
        json!({"status": "missing", "text": "[tui]\n", "extra": 1}),
    ] {
        let checked = CodexStatuslinePolicy::probe(
            "codex-statusline-merge-policy",
            &json!({
                "mode": "validate_merge_reply",
                "original_text": "[tui]\n",
                "reply": bad_reply,
            }),
        )
        .expect("checked");
        assert_eq!(checked["valid"], false, "reply={bad_reply}");
    }

    let dry_changed = CodexStatuslinePolicy::probe(
        "codex-statusline-merge-policy",
        &json!({"mode": "write_transition", "merge_status": "changed", "dry_run": true}),
    )
    .expect("dry changed");
    assert_eq!(
        dry_changed,
        json!({"should_write": false, "final_status": "would_update"})
    );

    let apply_changed = CodexStatuslinePolicy::probe(
        "codex-statusline-merge-policy",
        &json!({"mode": "write_transition", "merge_status": "changed", "dry_run": false}),
    )
    .expect("apply changed");
    assert_eq!(
        apply_changed,
        json!({"should_write": true, "final_status": "installed"})
    );

    let missing = CodexStatuslinePolicy::probe(
        "codex-statusline-merge-policy",
        &json!({"mode": "write_transition", "merge_status": "missing", "dry_run": false}),
    )
    .expect("missing");
    assert_eq!(
        missing,
        json!({"should_write": false, "final_status": "missing"})
    );
}

#[test]
fn cli_report_projects_args_and_status_output() {
    let help = CodexStatuslinePolicy::probe(
        "codex-statusline-cli-report",
        &json!({"mode": "cli_args", "args": ["--help"]}),
    )
    .expect("help");
    assert_eq!(help["action"], "help");
    assert_eq!(help["exit_code"], 0);
    assert_eq!(help["stdout"], "usage: moru-hook codex-statusline-setup\n");

    let bad = CodexStatuslinePolicy::probe(
        "codex-statusline-cli-report",
        &json!({"mode": "cli_args", "args": ["--unknown"]}),
    )
    .expect("bad");
    assert_eq!(bad["action"], "usage_error");
    assert_eq!(bad["exit_code"], 2);

    let ok_res = CodexStatuslinePolicy::probe(
        "codex-statusline-cli-report",
        &json!({"mode": "format_result", "status": "installed", "target": "/tmp/config.toml"}),
    )
    .expect("ok res");
    assert_eq!(ok_res["exit_code"], 0);
    assert_eq!(
        ok_res["stdout_line"],
        "Codex quota status line: installed (/tmp/config.toml)"
    );

    let miss_res = CodexStatuslinePolicy::probe(
        "codex-statusline-cli-report",
        &json!({"mode": "format_result", "status": "missing", "target": "/tmp/config.toml"}),
    )
    .expect("miss res");
    assert_eq!(miss_res["exit_code"], 1);
}
