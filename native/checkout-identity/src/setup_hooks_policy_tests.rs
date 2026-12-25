use super::*;

#[test]
fn cli_plan_validates_conflicts_muse_opt_in_and_incomplete_check() {
    let base = |overrides: &[(&str, Value)]| {
        let mut obj = json!({
            "kind": "validate_args",
            "codex_auto_review": false,
            "reset_codex_permission_default": false,
            "cleanup_runtime_bridges": false,
            "has_target": false,
            "github_projects": false,
            "selected_runtimes": [],
            "check": false,
            "has_profile": false,
            "dry_run": false,
            "installed": {"claude": true, "codex": true, "agy": false, "grok": false, "muse": true},
        });
        for (k, v) in overrides {
            obj[*k] = v.clone();
        }
        obj
    };

    let def = SetupHooksPolicy::probe("setup-cli-plan", &base(&[])).unwrap();
    assert_eq!(def["ok"], json!(true));
    assert_eq!(def["runtimes"], json!(["claude", "codex"])); // muse is opt-in only
    assert_eq!(def["configure_scheduler"], json!(true));

    let muse = SetupHooksPolicy::probe(
        "setup-cli-plan",
        &base(&[("selected_runtimes", json!(["muse"]))]),
    )
    .unwrap();
    assert_eq!(muse["runtimes"], json!(["muse"]));
    assert_eq!(muse["configure_scheduler"], json!(false));

    let bad_cleanup = SetupHooksPolicy::probe(
        "setup-cli-plan",
        &base(&[
            ("cleanup_runtime_bridges", json!(true)),
            ("check", json!(true)),
        ]),
    )
    .unwrap();
    assert_eq!(bad_cleanup["ok"], json!(false));

    let inc = SetupHooksPolicy::probe(
        "setup-cli-plan",
        &json!({
            "kind": "check_incomplete",
            "check": true,
            "results": [{"tool": "codex", "hook": "approvalsReviewer", "status": "would_update"}],
        }),
    )
    .unwrap();
    assert_eq!(inc["should_fail"], json!(true));
    assert!(inc["message"]
        .as_str()
        .unwrap()
        .contains("--codex-auto-review"));
}

#[test]
fn permissions_allow_and_codex_rules_preserve_foreign_entries() {
    let perm = SetupHooksPolicy::probe(
        "setup-permissions-allow-plan",
        &json!({
            "allow": ["Bash(spill)", "Bash(stale)", "Bash(spill)"],
            "entries": ["Bash(moru)"],
            "cleanup_entries": ["Bash(stale)"],
            "dry_run": false,
        }),
    )
    .unwrap();
    assert_eq!(perm["status"], json!("installed"));
    assert_eq!(perm["updated_allow"], json!(["Bash(spill)", "Bash(moru)"]));

    let rules = SetupHooksPolicy::probe(
        "setup-codex-rules-plan",
        &json!({
            "original": "user_rule()\n# moru-hooks:begin\nold\n# moru-hooks:end\nafter_rule()\n",
            "entries": ["prefix_rule(a)"],
            "cleanup_entries": ["old"],
            "dry_run": false,
        }),
    )
    .unwrap();
    assert_eq!(rules["status"], json!("installed"));
    let updated = rules["updated"].as_str().unwrap();
    assert!(updated.starts_with("user_rule()\n# moru-hooks:begin\n"));
    assert!(updated.ends_with("# moru-hooks:end\nafter_rule()\n"));
}

#[test]
fn bridge_cleanup_preserves_spill_blocks_and_crlf_line_endings() {
    let text = "<!-- spill-token-metering-instruction:begin -->\r\nkeep\r\n<!-- spill-token-metering-instruction:end -->\r\n<!-- moru-runtime-bridge:start -->\r\nold\r\n<!-- moru-runtime-bridge:end -->\r\ntail\r\n";
    let res = SetupHooksPolicy::probe(
        "setup-bridge-cleanup-plan",
        &json!({"text": text, "is_moru_owned": false, "dry_run": false}),
    )
    .unwrap();
    assert_eq!(res["status"], json!("removed"));
    assert_eq!(res["delete_file"], json!(false));
    assert_eq!(res["removed"].as_array().unwrap().len(), 1);
    assert_eq!(
        res["remaining"],
        json!("<!-- spill-token-metering-instruction:begin -->\r\nkeep\r\n<!-- spill-token-metering-instruction:end -->\r\ntail\r\n")
    );
}
