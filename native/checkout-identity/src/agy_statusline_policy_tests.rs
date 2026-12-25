use super::AgyStatuslinePolicy;
use serde_json::json;

#[test]
fn render_policy_composes_model_location_quota_and_chain_via_shared_renderer() {
    let rendered = AgyStatuslinePolicy::probe(
        "agy-statusline-render-policy",
        &json!({
            "payload_text": r#"{"cwd":"/nowhere","rate_limits":{"five_hour":{"used_percentage":65}}}"#,
            "home": "/home/someone",
            "color": false,
            "chained_output": "theirs",
        }),
    )
    .expect("rendered");
    assert_eq!(rendered["mine"], "/nowhere · 5h ██▊░░░░░  35%");
    assert_eq!(rendered["line"], "/nowhere · 5h ██▊░░░░░  35%  theirs");

    let empty = AgyStatuslinePolicy::probe(
        "agy-statusline-render-policy",
        &json!({
            "payload_text": "not json",
            "home": "/home/someone",
            "color": false,
            "chained_output": "",
        }),
    )
    .expect("empty");
    assert_eq!(empty["mine"], "");
    assert_eq!(empty["line"], "");
}

#[test]
fn merge_policy_chains_preserves_unwraps_and_uses_installer_vocabulary() {
    let managed = "MORU_STATUSLINE=1 '/moru/bin/moru-hook' agy-statusline";

    let empty = AgyStatuslinePolicy::probe(
        "agy-statusline-merge-policy",
        &json!({
            "existing_statusline": null,
            "command": managed,
            "dry_run": false,
        }),
    )
    .expect("empty");
    assert_eq!(empty["status"], "installed");
    assert_eq!(empty["should_write"], true);
    assert_eq!(empty["desired_command"], managed);

    let dry = AgyStatuslinePolicy::probe(
        "agy-statusline-merge-policy",
        &json!({
            "existing_statusline": null,
            "command": managed,
            "dry_run": true,
        }),
    )
    .expect("dry");
    assert_eq!(dry["status"], "would_update");
    assert_eq!(dry["should_write"], false);

    let chained = AgyStatuslinePolicy::probe(
        "agy-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": "node spill.mjs --chain 'orca.sh'",
            },
            "command": "moru statusline",
            "dry_run": false,
        }),
    )
    .expect("chained");
    assert_eq!(chained["status"], "installed");
    assert_eq!(
        chained["desired_command"],
        "moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''"
    );

    let moved = AgyStatuslinePolicy::probe(
        "agy-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": "MORU_STATUSLINE=1 '/old/moru' agy-statusline --chain 'node spill.mjs'",
            },
            "command": managed,
            "dry_run": false,
        }),
    )
    .expect("moved");
    assert_eq!(moved["status"], "installed");
    assert_eq!(
        moved["desired_command"],
        format!("{managed} --chain 'node spill.mjs'")
    );

    let same = AgyStatuslinePolicy::probe(
        "agy-statusline-merge-policy",
        &json!({
            "existing_statusline": {
                "type": "command",
                "command": format!("{managed} --chain 'node spill.mjs'"),
            },
            "command": managed,
            "dry_run": false,
        }),
    )
    .expect("same");
    assert_eq!(same["status"], "ok");
    assert_eq!(same["should_write"], false);
}

#[test]
fn cli_policy_parses_chain_abbreviations_no_color_and_output_plan() {
    for val in ["-", "-1", "-.25", "-٣.٤", "", "printf unused"] {
        let ok = AgyStatuslinePolicy::probe(
            "agy-statusline-cli-policy",
            &json!({
                "mode": "parse_chain",
                "argv": ["--ch", val, "--c=printf final=value"],
            }),
        )
        .expect("ok");
        assert_eq!(ok["parsed"], true, "val={val}");
        assert_eq!(ok["chain"], "printf final=value", "val={val}");
    }

    for bad in [
        json!(["--help"]),
        json!(["--unknown"]),
        json!(["--chain"]),
        json!(["--chain", "--help"]),
    ] {
        let denied = AgyStatuslinePolicy::probe(
            "agy-statusline-cli-policy",
            &json!({"mode": "parse_chain", "argv": bad}),
        )
        .expect("denied");
        assert_eq!(denied["parsed"], false, "bad={bad}");
    }

    let no_color = AgyStatuslinePolicy::probe(
        "agy-statusline-cli-policy",
        &json!({"mode": "color_enabled", "no_color": "1"}),
    )
    .expect("no color");
    assert_eq!(no_color["color"], false);

    let blank_no_color = AgyStatuslinePolicy::probe(
        "agy-statusline-cli-policy",
        &json!({"mode": "color_enabled", "no_color": "  \u{00a0} "}),
    )
    .expect("blank no color");
    assert_eq!(blank_no_color["color"], true);

    let out = AgyStatuslinePolicy::probe(
        "agy-statusline-cli-policy",
        &json!({"mode": "output_plan", "line": ""}),
    )
    .expect("out");
    assert_eq!(out, json!({"write_stdout": false, "exit_code": 0}));
}
