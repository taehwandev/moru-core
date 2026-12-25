use super::ClaudeStatuslinePolicy;
use serde_json::json;

#[test]
fn render_policy_composes_claude_segments_with_chained_output() {
    let reply = ClaudeStatuslinePolicy::probe(
        "claude-statusline-render-policy",
        &json!({
            "payload_text": r#"{"model":{"display_name":"Claude Opus"},"cwd":"/nowhere","rate_limits":{"five_hour":{"used_percentage":65}}}"#,
            "home": "/home/someone",
            "color": false,
            "chained_output": "theirs",
        }),
    )
    .expect("valid payload renders");
    assert_eq!(
        reply["mine"],
        json!("Claude Opus · /nowhere · 5h ██▊░░░░░  35%")
    );
    assert_eq!(
        reply["line"],
        json!("Claude Opus · /nowhere · 5h ██▊░░░░░  35%  theirs")
    );
}

#[test]
fn render_policy_handles_empty_payload_and_chained_only() {
    let reply = ClaudeStatuslinePolicy::probe(
        "claude-statusline-render-policy",
        &json!({
            "payload_text": "not json",
            "home": "/home/someone",
            "color": false,
            "chained_output": "other",
        }),
    )
    .expect("invalid JSON yields empty mine");
    assert_eq!(reply["mine"], json!(""));
    assert_eq!(reply["line"], json!("other"));
}

#[test]
fn merge_policy_omits_enabled_key_and_preserves_existing_chain() {
    let reply = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": "node spill.mjs --chain 'orca.sh'",
            },
            "command": "moru statusline",
            "dry_run": false,
        }),
    )
    .expect("merge plan");
    assert_eq!(reply["status"], json!("installed"));
    assert_eq!(reply["should_write"], json!(true));
    assert_eq!(
        reply["desired_command"],
        json!("moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''")
    );
    assert_eq!(
        reply["entry"],
        json!({
            "type": "command",
            "command": "moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''",
        })
    );
    assert!(reply["entry"].get("enabled").is_none());
}

#[test]
fn merge_policy_unwraps_managed_install_and_uses_installer_vocabulary() {
    let managed = "MORU_STATUSLINE=1 '/new/moru-hook' claude-statusline";
    let moved = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": "MORU_STATUSLINE=1 '/old/moru-hook' claude-statusline --chain 'node spill.mjs'",
            },
            "command": managed,
            "dry_run": false,
        }),
    )
    .expect("moved install repairs launcher");
    assert_eq!(moved["status"], json!("installed"));
    assert_eq!(moved["chained_command"], json!("node spill.mjs"));
    assert_eq!(
        moved["desired_command"],
        json!(format!("{managed} --chain 'node spill.mjs'"))
    );

    let same = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": format!("{managed} --chain 'node spill.mjs'"),
            },
            "command": managed,
            "dry_run": false,
        }),
    )
    .expect("matching entry is ok");
    assert_eq!(same["status"], json!("ok"));
    assert_eq!(same["should_write"], json!(false));

    let dry = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": null,
            "command": managed,
            "dry_run": true,
        }),
    )
    .expect("dry run reports would_update");
    assert_eq!(dry["status"], json!("would_update"));
    assert_eq!(dry["should_write"], json!(false));
    assert_eq!(dry["entry"], json!({"type": "command", "command": managed}));
}

#[test]
fn merge_policy_declines_non_string_command_or_type() {
    let bad_cmd = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": {"type": "command", "command": 42},
            "command": "moru statusline",
            "dry_run": false,
        }),
    );
    assert!(bad_cmd.is_none());

    let bad_type = ClaudeStatuslinePolicy::probe(
        "claude-statusline-merge-policy",
        &json!({
            "existing_statusline": {"type": 42, "command": "other"},
            "command": "moru statusline",
            "dry_run": false,
        }),
    );
    assert!(bad_type.is_none());
}

#[test]
fn cli_policy_parses_valid_chain_values_and_defers_errors_and_ambiguity() {
    for val in ["-", "-1", "-.25", "-٣.٤", "-12\n", "", "printf unused"] {
        let reply = ClaudeStatuslinePolicy::probe(
            "claude-statusline-cli-policy",
            &json!({
                "mode": "parse_chain",
                "argv": ["--ch", val, "--c=printf final=value"],
            }),
        )
        .expect("parse_chain");
        assert_eq!(
            reply,
            json!({"parsed": true, "chain": "printf final=value"})
        );
    }

    let inline_dash = ClaudeStatuslinePolicy::probe(
        "claude-statusline-cli-policy",
        &json!({
            "mode": "parse_chain",
            "argv": ["--chain=--=first"],
        }),
    )
    .expect("inline ambiguous value");
    assert_eq!(inline_dash, json!({"parsed": true, "chain": "--=first"}));

    for bad in [
        vec!["--help"],
        vec!["-h"],
        vec!["--=first"],
        vec!["--chain=x", "--he", "--chain"],
        vec!["--unknown", "--chain=x", "-h"],
        vec!["--chain=x", "--c", "--help"],
        vec!["--chain", "--other"],
        vec!["--cha", "--c=printf ignored"],
        vec!["--cha"],
        vec!["--chain", "-1."],
        vec!["--chain", "-1e3"],
        vec!["--chain", "-x"],
        vec!["--chain", "--"],
    ] {
        let reply = ClaudeStatuslinePolicy::probe(
            "claude-statusline-cli-policy",
            &json!({"mode": "parse_chain", "argv": bad}),
        )
        .expect("defer to argparse");
        assert_eq!(reply, json!({"parsed": false, "chain": null}));
    }
}

#[test]
fn cli_policy_evaluates_color_and_output_plan() {
    let no_color = ClaudeStatuslinePolicy::probe(
        "claude-statusline-cli-policy",
        &json!({"mode": "color_enabled", "no_color": "1"}),
    )
    .expect("color");
    assert_eq!(no_color, json!({"color": false}));

    let blank_no_color = ClaudeStatuslinePolicy::probe(
        "claude-statusline-cli-policy",
        &json!({"mode": "color_enabled", "no_color": "  \t "}),
    )
    .expect("color");
    assert_eq!(blank_no_color, json!({"color": true}));

    let empty_line = ClaudeStatuslinePolicy::probe(
        "claude-statusline-cli-policy",
        &json!({"mode": "output_plan", "line": ""}),
    )
    .expect("output_plan");
    assert_eq!(empty_line, json!({"write_stdout": false, "exit_code": 0}));

    let non_empty = ClaudeStatuslinePolicy::probe(
        "claude-statusline-cli-policy",
        &json!({"mode": "output_plan", "line": "Claude · ~/repo"}),
    )
    .expect("output_plan");
    assert_eq!(non_empty, json!({"write_stdout": true, "exit_code": 0}));
}
