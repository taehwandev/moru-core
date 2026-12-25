use super::PageVerifyPolicy;
use serde_json::json;

#[test]
fn cli_parse_validates_required_viewport_seconds_help_and_errors() {
    let ok = PageVerifyPolicy::probe(
        "page-verify-cli-parse",
        &json!({
            "argv": ["--url", "http://127.0.0.1:8080/", "--request=check nav", "--out", "/tmp/out",
                     "--viewport", "mobile", "--seconds", "45"]
        }),
    )
    .expect("ok");
    assert_eq!(ok["action"], "run");
    assert_eq!(ok["viewport"], "mobile");
    assert_eq!(ok["seconds"], 45);

    let missing = PageVerifyPolicy::probe(
        "page-verify-cli-parse",
        &json!({"argv": ["--url", "http://127.0.0.1/"]}),
    )
    .expect("missing");
    assert_eq!(missing["action"], "missing_required");
    assert_eq!(
        missing["error"],
        "the following arguments are required: --request, --out"
    );

    let bad_vp = PageVerifyPolicy::probe(
        "page-verify-cli-parse",
        &json!({"argv": ["--url", "u", "--request", "r", "--out", "o", "--viewport", "tablet"]}),
    )
    .expect("bad vp");
    assert_eq!(bad_vp["action"], "invalid_viewport");

    let help =
        PageVerifyPolicy::probe("page-verify-cli-parse", &json!({"argv": ["-h"]})).expect("help");
    assert_eq!(help["action"], "help");
}

#[test]
fn remote_url_guard_enforces_https_or_loopback_container_hosts() {
    for url in [
        "https://judge.example.com/",
        "http://127.0.0.1:8765/",
        "http://[::1]:8765",
        "http://host.docker.internal:1",
    ] {
        let res = PageVerifyPolicy::probe(
            "page-verify-remote-url-guard",
            &json!({"base_url": url, "path": "/derive"}),
        )
        .expect("allowed");
        assert_eq!(res["allowed"], true, "url={url}");
    }
    for url in [
        "http://judge.example.com:8765",
        "ftp://127.0.0.1/x",
        "http://evil.local",
    ] {
        let res = PageVerifyPolicy::probe(
            "page-verify-remote-url-guard",
            &json!({"base_url": url, "path": "/derive"}),
        )
        .expect("denied");
        assert_eq!(res["allowed"], false, "url={url}");
    }
}

#[test]
fn backend_policy_and_effect_record_enforce_paid_gate_and_stages() {
    let unpaid = PageVerifyPolicy::probe(
        "page-verify-backend-policy",
        &json!({
            "env_backend": "openrouter", "env_model": "", "env_effort": "",
            "saved_backend": "", "saved_model": "m1", "saved_effort": "low",
            "judge_url": "", "allow_paid": "0", "codex_available": false, "has_api_key": true,
        }),
    )
    .expect("unpaid");
    assert_eq!(unpaid["backend"], "openrouter");
    assert_eq!(unpaid["can_judge"], false);
    assert!(unpaid["require_error"]
        .as_str()
        .unwrap()
        .contains("MORU_VERIFY_ALLOW_PAID=1"));

    let unknown_backend = PageVerifyPolicy::probe(
        "page-verify-backend-policy",
        &json!({
            "env_backend": "bogus", "env_model": "", "env_effort": "",
            "saved_backend": "codex", "saved_model": "", "saved_effort": "",
            "judge_url": "", "allow_paid": "", "codex_available": true, "has_api_key": false,
        }),
    )
    .expect("unknown");
    assert_eq!(unknown_backend["backend"], "none");
    assert_eq!(unknown_backend["judge_configured"], false);

    let eff = PageVerifyPolicy::probe(
        "page-verify-effect-record",
        &json!({
            "at": "2026-12-26T06:45:00", "judged": false, "backend": "codex", "model": "m",
            "seconds": 12, "has_observer_error": false,
            "counts": {"pass": 1, "contradicted": 0, "unverified": 1, "unchecked": 0},
            "failing": ["item-1"],
        }),
    )
    .expect("eff");
    assert_eq!(eff["entry"]["backend"], "none");
    assert_eq!(eff["outcome_stage"], "unverified_only");
    assert_eq!(eff["exit_status"], 0);

    let all_unv = PageVerifyPolicy::probe(
        "page-verify-effect-record",
        &json!({
            "at": "2026-12-26T06:45:00", "judged": true, "backend": "codex", "model": "m",
            "seconds": 12, "has_observer_error": true,
            "counts": {"pass": 0, "contradicted": 0, "unverified": 2, "unchecked": 0},
            "failing": ["a", "b"],
        }),
    )
    .expect("all_unv");
    assert_eq!(all_unv["outcome_stage"], "observer_failed");
    assert_eq!(all_unv["exit_status"], 1);
}
