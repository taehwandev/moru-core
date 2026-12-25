use super::StableLauncherPolicy;
use serde_json::json;

#[test]
fn root_guard_blocks_only_durable_to_worktree_downgrades() {
    let blocked = StableLauncherPolicy::probe(
        "stable-launcher-root-guard",
        &json!({
            "target_root_parts": ["/", "repo", ".moru", "worktrees", "wt1"],
            "target_root": "/repo/.moru/worktrees/wt1",
            "current_pointer": "/repo\n",
            "current_norm": "/repo",
            "current_pointer_parts": ["/", "repo"],
            "current_exists_dir": true,
        }),
    )
    .expect("downgrade detected");
    assert_eq!(blocked["target_disposable"], json!(true));
    assert_eq!(blocked["current_disposable"], json!(false));
    assert_eq!(blocked["downgrades"], json!(true));
    assert!(blocked["detail"]
        .as_str()
        .unwrap()
        .contains("refusing to repoint the shared root from /repo"));

    let first_install = StableLauncherPolicy::probe(
        "stable-launcher-root-guard",
        &json!({
            "target_root_parts": ["/", "repo", ".moru", "worktrees", "wt1"],
            "target_root": "/repo/.moru/worktrees/wt1",
            "current_pointer": "",
            "current_norm": "",
            "current_pointer_parts": [],
            "current_exists_dir": false,
        }),
    )
    .expect("first install allowed");
    assert_eq!(first_install["downgrades"], json!(false));
    assert!(first_install["detail"].is_null());

    let wt_to_wt = StableLauncherPolicy::probe(
        "stable-launcher-root-guard",
        &json!({
            "target_root_parts": ["/", "repo", ".moru", "worktrees", "wt2"],
            "target_root": "/repo/.moru/worktrees/wt2",
            "current_pointer": "/repo/.moru/worktrees/wt1",
            "current_norm": "/repo/.moru/worktrees/wt1",
            "current_pointer_parts": ["/", "repo", ".moru", "worktrees", "wt1"],
            "current_exists_dir": true,
        }),
    )
    .expect("worktree replace allowed");
    assert_eq!(wt_to_wt["downgrades"], json!(false));
}

#[test]
fn install_plan_and_issue_classify_preserve_precedence_and_statuses() {
    let dry = StableLauncherPolicy::probe(
        "stable-launcher-install-plan",
        &json!({
            "mode": "install_plan",
            "downgrades": false,
            "detail": null,
            "dry_run": true,
            "launcher_ok": false,
            "pointer_ok": true,
            "has_native": true,
            "native_ok": false,
            "launcher_path": "/h/.moru/bin/moru-hook",
            "pointer_path": "/h/.moru/moru-root",
        }),
    )
    .expect("dry run");
    assert_eq!(dry["write_launcher"], json!(false));
    assert_eq!(dry["install_native"], json!(false));
    assert_eq!(dry["rows"][0]["status"], json!("missing"));
    assert_eq!(dry["rows"][1]["status"], json!("ok"));

    let issue = StableLauncherPolicy::probe(
        "stable-launcher-install-plan",
        &json!({
            "mode": "issue_classify",
            "launcher_ok": false,
            "pointer_ok": false,
            "setup_script_path": "/repo/scripts/setup-agent-hooks.py",
        }),
    )
    .expect("launcher issue takes precedence");
    assert_eq!(issue["issue"], json!("launcher"));
    assert!(issue["message"]
        .as_str()
        .unwrap()
        .starts_with("Moru Core stable launcher is missing or stale."));

    let pointer_only = StableLauncherPolicy::probe(
        "stable-launcher-install-plan",
        &json!({
            "mode": "issue_classify",
            "launcher_ok": true,
            "pointer_ok": false,
            "setup_script_path": "/repo/scripts/setup-agent-hooks.py",
        }),
    )
    .expect("pointer issue");
    assert_eq!(pointer_only["issue"], json!("pointer"));
}
