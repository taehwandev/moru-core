use super::DeviceMcpPolicy;
use serde_json::json;

#[test]
fn cli_parse_validates_actions_runtimes_prefixes_and_ambiguity() {
    let ok = DeviceMcpPolicy::probe(
        "device-mcp-cli-parse",
        &json!({"argv": ["ensure", "--ru", "codex", "--re=/tmp/device-mcp.json"]}),
    )
    .expect("valid cli");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["action"], "ensure");
    assert_eq!(ok["runtime"], "codex");
    assert_eq!(ok["registry"], "/tmp/device-mcp.json");

    let ambig = DeviceMcpPolicy::probe(
        "device-mcp-cli-parse",
        &json!({"argv": ["status", "--r", "codex"]}),
    )
    .expect("ambiguous --r");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--r");

    let bad_rt = DeviceMcpPolicy::probe(
        "device-mcp-cli-parse",
        &json!({"argv": ["status", "--runtime", "other"]}),
    )
    .expect("bad runtime");
    assert_eq!(bad_rt["error_kind"], "invalid_choice");
    assert_eq!(bad_rt["error_detail"], "--runtime");
}

#[test]
fn spec_validate_blocks_credentials_invalid_names_and_bad_modules() {
    let base = json!({
        "runtime": "codex",
        "checkout_is_absolute": true,
        "entrypoint_within_checkout": true,
        "spec": {
            "schema_version": 1,
            "name": "device-tool",
            "env": {"MODE": "local"},
            "health_imports": ["mcp.server"]
        }
    });
    let ok = DeviceMcpPolicy::probe("device-mcp-spec-validate", &base).expect("valid spec");
    assert_eq!(ok["valid"], true);
    assert_eq!(ok["modules"], json!(["mcp.server"]));

    let cred = DeviceMcpPolicy::probe(
        "device-mcp-spec-validate",
        &json!({
            "runtime": "codex",
            "checkout_is_absolute": true,
            "entrypoint_within_checkout": true,
            "spec": {"schema_version": 1, "name": "device-tool", "env": {"API_KEY": "x"}}
        }),
    )
    .expect("cred rejected");
    assert_eq!(cred["valid"], false);
    assert!(cred["error"].as_str().unwrap().contains("credentials"));

    let escape = DeviceMcpPolicy::probe(
        "device-mcp-spec-validate",
        &json!({
            "runtime": "claude",
            "checkout_is_absolute": true,
            "entrypoint_within_checkout": false,
            "spec": {"schema_version": 1, "name": "device-tool"}
        }),
    )
    .expect("escape rejected");
    assert_eq!(escape["valid"], false);
}

#[test]
fn install_plan_and_status_policy_enforce_pinning_and_stdio_contract() {
    let bad_url = DeviceMcpPolicy::probe(
        "device-mcp-install-plan",
        &json!({
            "mode": "clone",
            "repository": "http://example.org/repo.git",
            "revision": "a".repeat(40),
            "checkout": "/tmp/tool"
        }),
    )
    .expect("bad url");
    assert_eq!(bad_url["valid"], false);

    let ok_clone = DeviceMcpPolicy::probe(
        "device-mcp-install-plan",
        &json!({
            "mode": "clone",
            "repository": "https://example.org/repo.git",
            "revision": "a".repeat(40),
            "checkout": "/tmp/tool"
        }),
    )
    .expect("ok clone");
    assert_eq!(ok_clone["valid"], true);
    assert_eq!(ok_clone["commands"].as_array().unwrap().len(), 2);

    let reg = DeviceMcpPolicy::probe(
        "device-mcp-install-plan",
        &json!({
            "mode": "register",
            "runtime": "claude",
            "name": "device-tool",
            "python": "/tmp/tool/.venv/bin/python",
            "entrypoint": "/tmp/tool/host.py",
            "env": {"MODE": "test"}
        }),
    )
    .expect("register");
    assert_eq!(
        reg["command"],
        json!([
            "claude",
            "mcp",
            "add",
            "--scope",
            "user",
            "--transport",
            "stdio",
            "device-tool",
            "--env",
            "MODE=test",
            "--",
            "/tmp/tool/.venv/bin/python",
            "-B",
            "/tmp/tool/host.py"
        ])
    );

    let codex_disabled = DeviceMcpPolicy::probe(
        "device-mcp-status-policy",
        &json!({
            "mode": "host_record",
            "runtime": "codex",
            "returncode": 0,
            "stderr": "",
            "record": {"enabled": false, "transport": {"type": "stdio", "command": "/p", "args": ["-B", "/e"], "env": {}}},
            "expected": {"command": "/p", "args": ["-B", "/e"], "env": {}}
        }),
    )
    .expect("disabled codex");
    assert_eq!(codex_disabled["state"], "registration_conflict");

    let codex_err = DeviceMcpPolicy::probe(
        "device-mcp-status-policy",
        &json!({
            "mode": "host_record",
            "runtime": "codex",
            "returncode": 1,
            "stderr": "invalid configuration",
            "record": null,
            "expected": {"command": "/p", "args": ["-B", "/e"], "env": {}}
        }),
    )
    .expect("lookup failed");
    assert_eq!(codex_err["error"], "Codex registration lookup failed");
}
