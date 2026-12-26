use super::*;

#[test]
fn worker_env_enforces_parent_readonly_and_isolated_bindings() {
    let ok = PreflightPolicy::probe(
        "preflight-worker-env",
        &json!({
            "enforcement": "",
            "parent_readonly": "",
            "expected_evidence": "",
            "actual_evidence": null,
            "expected_token": "",
            "actual_token": "",
        }),
    )
    .unwrap();
    assert_eq!(ok, json!({"ok": true, "error": ""}));

    let parent_ro = PreflightPolicy::probe(
        "preflight-worker-env",
        &json!({
            "enforcement": "parent-evidence-readonly",
            "parent_readonly": "1",
            "expected_evidence": "",
            "actual_evidence": null,
            "expected_token": "",
            "actual_token": "",
        }),
    )
    .unwrap();
    assert_eq!(parent_ro["ok"], json!(false));
    assert!(parent_ro["error"]
        .as_str()
        .unwrap()
        .contains("reusable parent capsule"));

    let missing_scope = PreflightPolicy::probe(
        "preflight-worker-env",
        &json!({
            "enforcement": "wrong-scope",
            "parent_readonly": "",
            "expected_evidence": "/repo/.moru/workers/w1/preflight.json",
            "actual_evidence": "/repo/.moru/workers/w1/preflight.json",
            "expected_token": "tok-1",
            "actual_token": "tok-1",
        }),
    )
    .unwrap();
    assert_eq!(missing_scope["ok"], json!(false));
    assert!(missing_scope["error"]
        .as_str()
        .unwrap()
        .contains("worker-evidence-and-state"));

    let mismatch_tok = PreflightPolicy::probe(
        "preflight-worker-env",
        &json!({
            "enforcement": "worker-evidence-and-state",
            "parent_readonly": "",
            "expected_evidence": "/repo/.moru/workers/w1/preflight.json",
            "actual_evidence": "/repo/.moru/workers/w1/preflight.json",
            "expected_token": "tok-1",
            "actual_token": "tok-2",
        }),
    )
    .unwrap();
    assert_eq!(mismatch_tok["ok"], json!(false));
    assert!(mismatch_tok["error"]
        .as_str()
        .unwrap()
        .contains("single-use reservation token"));
}

#[test]
fn worker_evidence_guards_symlinks_layout_and_tokens() {
    let outside_with_tok = PreflightPolicy::probe(
        "preflight-worker-evidence",
        &json!({
            "under_worker_root": false,
            "relative_parts_len": 0,
            "filename": "custom.json",
            "root_is_symlink": false,
            "parent_is_dir": true,
            "parent_is_symlink": false,
            "has_token": true,
            "token_matches": false,
        }),
    )
    .unwrap();
    assert_eq!(outside_with_tok["ok"], json!(false));
    assert!(outside_with_tok["error"]
        .as_str()
        .unwrap()
        .contains("only under the project worker evidence root"));

    let symlink_root = PreflightPolicy::probe(
        "preflight-worker-evidence",
        &json!({
            "under_worker_root": true,
            "relative_parts_len": 2,
            "filename": "preflight.json",
            "root_is_symlink": true,
            "parent_is_dir": true,
            "parent_is_symlink": false,
            "has_token": true,
            "token_matches": true,
        }),
    )
    .unwrap();
    assert_eq!(symlink_root["ok"], json!(false));
    assert!(symlink_root["error"].as_str().unwrap().contains("symlink"));

    let valid = PreflightPolicy::probe(
        "preflight-worker-evidence",
        &json!({
            "under_worker_root": true,
            "relative_parts_len": 2,
            "filename": "preflight.json",
            "root_is_symlink": false,
            "parent_is_dir": true,
            "parent_is_symlink": false,
            "has_token": true,
            "token_matches": true,
        }),
    )
    .unwrap();
    assert_eq!(valid, json!({"ok": true, "error": ""}));
}

#[test]
fn route_command_preserves_exact_flag_order_for_direct_and_classified_calls() {
    let direct = PreflightPolicy::probe(
        "preflight-route-command",
        &json!({
            "script": "/rules/scripts/workflow.py",
            "command": "refactor",
            "project": "/repo/app",
            "request": "Refactor parser",
            "request_classified": false,
            "classification_evidence": "",
            "continuation_scope": "prior scope",
            "intent_envelope": "{\"mode\":\"work\"}",
            "approval_record": "",
            "runtime_session_id": "sess-1",
            "parent_evidence": "",
            "platforms": ["web"],
            "concerns": ["testing", "security"],
            "surface_paths": ["scripts/agent-preflight.py"],
        }),
    )
    .unwrap();
    assert_eq!(
        direct["argv"],
        json!([
            "python3",
            "/rules/scripts/workflow.py",
            "route",
            "refactor",
            "--format",
            "json",
            "--project",
            "/repo/app",
            "--request",
            "Refactor parser",
            "--continuation-scope",
            "prior scope",
            "--intent-envelope",
            "{\"mode\":\"work\"}",
            "--runtime-session-id",
            "sess-1",
            "--platform",
            "web",
            "--concern",
            "testing",
            "--concern",
            "security",
            "--surface-path",
            "scripts/agent-preflight.py",
        ])
    );

    let classified = PreflightPolicy::probe(
        "preflight-route-command",
        &json!({
            "script": "/rules/scripts/workflow.py",
            "command": "task",
            "project": "/repo/app",
            "request": "Scoped work",
            "request_classified": true,
            "classification_evidence": "resolved",
            "continuation_scope": "",
            "intent_envelope": "",
            "approval_record": "",
            "runtime_session_id": "",
            "parent_evidence": "/repo/.moru/preflight.json",
            "platforms": [],
            "concerns": [],
            "surface_paths": [],
        }),
    )
    .unwrap();
    assert_eq!(
        classified["argv"],
        json!([
            "python3",
            "/rules/scripts/workflow.py",
            "route",
            "task",
            "--format",
            "json",
            "--project",
            "/repo/app",
            "--request-classified",
            "--classification-evidence",
            "resolved",
            "--request",
            "Scoped work",
            "--parent-evidence",
            "/repo/.moru/preflight.json",
        ])
    );
}

#[test]
fn read_only_mode_enforces_route_floors_and_unknown_fail_closed() {
    let review = PreflightPolicy::probe(
        "preflight-read-only-mode",
        &json!({"command": "review", "requested_read_only": false}),
    )
    .unwrap();
    assert_eq!(
        review,
        json!({"route_minimum_effect": "read", "read_only": true, "skip_vibeguard": true})
    );

    let retro = PreflightPolicy::probe(
        "preflight-read-only-mode",
        &json!({"command": "retrospective", "requested_read_only": false}),
    )
    .unwrap();
    assert_eq!(
        retro,
        json!({"route_minimum_effect": "local_write", "read_only": false, "skip_vibeguard": false})
    );

    let unknown = PreflightPolicy::probe(
        "preflight-read-only-mode",
        &json!({"command": "no-such-route", "requested_read_only": false}),
    )
    .unwrap();
    assert_eq!(
        unknown,
        json!({"route_minimum_effect": "external_write", "read_only": false, "skip_vibeguard": false})
    );

    let explicit = PreflightPolicy::probe(
        "preflight-read-only-mode",
        &json!({"command": "product", "requested_read_only": true}),
    )
    .unwrap();
    assert_eq!(
        explicit,
        json!({"route_minimum_effect": "local_write", "read_only": true, "skip_vibeguard": true})
    );
}

#[test]
fn evidence_keeps_diagnostics_and_requires_an_accepted_nonempty_route() {
    for (status, route, failed, snapshot) in [
        (2, "absent", true, false),
        (0, "absent", true, false),
        (0, "empty", false, false),
        (0, "present", true, false),
        (0, "present", false, true),
    ] {
        let payload = json!({
            "status": status, "route": route, "failed": failed,
            "fields": ["stderr", "stdout", "returncode"]
        });
        let expected = if route == "absent" {
            payload["fields"].clone()
        } else {
            json!(["stderr", "returncode"])
        };
        assert_eq!(
            PreflightPolicy::probe("preflight-evidence-plan", &payload),
            Some(json!({"fields": expected, "snapshot": snapshot}))
        );
    }
    assert!(PreflightPolicy::probe(
        "preflight-evidence-plan",
        &json!({"status": 2, "route": "present", "failed": false, "fields": []})
    )
    .is_none());
}
