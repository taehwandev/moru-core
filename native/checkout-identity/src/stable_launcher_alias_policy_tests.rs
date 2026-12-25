use super::StableLauncherAliasPolicy;
use serde_json::json;

#[test]
fn resolve_alias_guards_direct_finish_check_and_dispatches_hooks() {
    let blocked = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "resolve_alias",
            "argv": ["agent-finish-check"],
            "allow_direct_finish_check": false,
            "soft_fail": false,
        }),
    )
    .expect("direct finish check blocked");
    assert_eq!(blocked["kind"], json!("soft_fail"));
    assert_eq!(blocked["exit_code"], json!(1));
    assert!(blocked["message"]
        .as_str()
        .unwrap()
        .contains("MORU_ALLOW_DIRECT_FINISH_CHECK=1"));

    let allowed = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "resolve_alias",
            "argv": ["agent-finish-check", "--project", "."],
            "allow_direct_finish_check": true,
            "soft_fail": false,
        }),
    )
    .expect("direct finish check allowed with opt-in");
    assert_eq!(allowed["kind"], json!("dispatch"));
    assert_eq!(allowed["script_name"], json!("agent-finish-check.py"));

    let hook = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "resolve_alias",
            "argv": ["gate-batch"],
            "allow_direct_finish_check": false,
            "soft_fail": false,
        }),
    )
    .expect("hook alias");
    assert_eq!(hook["script_name"], json!("agent-hook.py"));
    assert_eq!(hook["prepend_alias"], json!(true));

    let path_check = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "resolve_alias",
            "argv": ["path-claims", "check"],
            "allow_direct_finish_check": false,
            "soft_fail": false,
        }),
    )
    .expect("path-claims check forces python");
    assert_eq!(path_check["force_python_backend"], json!(true));

    let codex_err = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "resolve_alias",
            "argv": ["codex-statusline-setup", "--bad"],
            "allow_direct_finish_check": false,
            "soft_fail": false,
        }),
    )
    .expect("codex usage error");
    assert_eq!(
        codex_err,
        json!({"kind": "codex_usage", "help_only": false, "exit_code": 2})
    );
}

#[test]
fn backend_select_enforces_auto_allowlist_worker_query_and_rust_errors() {
    let worker_ok = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "backend_select",
            "backend": "auto",
            "native_executable": true,
            "argv": ["worker", "wait", "--run=bgw-012345abcdef", "--timeout=30"],
        }),
    )
    .expect("valid worker wait");
    assert_eq!(worker_ok["target"], json!("native"));

    for bad in [
        vec!["worker", "status", "--run=bgw-012345abcdef", "--timeout=5"],
        vec!["worker", "wait", "--run=bgw-012345abcdeZ"],
        vec!["worker", "wait", "--run=bgw-012345abcdef", "--timeout=05"],
        vec![
            "worker",
            "wait",
            "--run=bgw-012345abcdef",
            "--timeout=10000",
        ],
        vec!["loop", "start"],
        vec!["path-claims", "unknown"],
        vec!["grok-hook", "pre-tool"],
        vec!["agy-hook", "stop"],
        vec!["workflow", "validate"],
    ] {
        let reply = StableLauncherAliasPolicy::probe(
            "stable-launcher-alias-policy",
            &json!({
                "mode": "backend_select",
                "backend": "auto",
                "native_executable": true,
                "argv": bad,
            }),
        )
        .expect("python fallback");
        assert_eq!(reply["target"], json!("python"));
    }

    let missing_rust = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "backend_select",
            "backend": "rust",
            "native_executable": false,
            "argv": ["next"],
        }),
    )
    .expect("rust missing error");
    assert_eq!(missing_rust["exit_code"], json!(127));

    let invalid = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({
            "mode": "backend_select",
            "backend": "wasm",
            "native_executable": true,
            "argv": ["next"],
        }),
    )
    .expect("invalid backend");
    assert_eq!(invalid["exit_code"], json!(2));

    let soft = StableLauncherAliasPolicy::probe(
        "stable-launcher-alias-policy",
        &json!({"mode": "exit_policy", "code": 3, "soft_fail": true}),
    )
    .expect("soft fail exit");
    assert_eq!(soft, json!({"exit_code": 0}));
}
