use super::LiveDevicePolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_subcommands_ambiguity_required_link_and_wait() {
    let start = LiveDevicePolicy::probe(
        "live-device-cli-parse",
        &json!({"argv": ["start", "--pr", "/tmp/p", "--pl", "ios", "--wait", "12.5", "--link", "moru://home"]}),
    )
    .expect("start ok");
    assert_eq!(start["status"], "ok");
    assert_eq!(start["command"], "start");
    assert_eq!(start["project"], "/tmp/p");
    assert_eq!(start["platform"], "ios");
    assert_eq!(start["wait"], 12.5);
    assert_eq!(start["link"], "moru://home");

    let ambig = LiveDevicePolicy::probe(
        "live-device-cli-parse",
        &json!({"argv": ["start", "--p", "/tmp/p"]}),
    )
    .expect("ambiguous --p");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--p");

    let open_missing = LiveDevicePolicy::probe(
        "live-device-cli-parse",
        &json!({"argv": ["open", "--project", "/tmp/p"]}),
    )
    .expect("open missing link");
    assert_eq!(open_missing["error_kind"], "missing_required");
    assert_eq!(open_missing["error_detail"], "--link");

    let bad_plat = LiveDevicePolicy::probe(
        "live-device-cli-parse",
        &json!({"argv": ["start", "--platform", "web"]}),
    )
    .expect("bad platform");
    assert_eq!(bad_plat["error_kind"], "invalid_choice");
}

#[test]
fn outcome_and_describe_policies_cover_rebuilds_verdicts_and_formatting() {
    let rebuilt = LiveDevicePolicy::probe(
        "live-device-outcome-policy",
        &json!({
            "mode": "save_result",
            "kind": "needs_rebuild",
            "later_events": [{"event": "preparing"}, {"event": "ready"}]
        }),
    )
    .expect("rebuilt");
    assert_eq!(rebuilt["state"], "ok");
    assert_eq!(rebuilt["rebuild_outcome"], "ready");

    let failed_rebuild = LiveDevicePolicy::probe(
        "live-device-outcome-policy",
        &json!({
            "mode": "save_result",
            "kind": "needs_rebuild",
            "later_events": [{"event": "failed", "reason": "prepare"}]
        }),
    )
    .expect("failed rebuild");
    assert_eq!(failed_rebuild["state"], "problem");
    assert_eq!(failed_rebuild["rebuild_outcome"], "failed");

    let verdict = LiveDevicePolicy::probe(
        "live-device-outcome-policy",
        &json!({"mode": "check_verdict", "states": ["ok", "pending", "problem"]}),
    )
    .expect("verdict");
    assert_eq!(verdict["exit_code"], 4);
    assert_eq!(verdict["status"], "problems");

    let desc = LiveDevicePolicy::probe(
        "live-device-describe-policy",
        &json!({
            "mode": "describe",
            "name": "ios SIM-1",
            "entry": {
                "event": "failed",
                "time": "t4",
                "files": ["View.swift"],
                "ms": 1250,
                "reason": "compile",
                "detail": "line1\nline2"
            },
            "rebuild_outcome": null
        }),
    )
    .expect("describe");
    assert_eq!(
        desc["line"],
        "ios SIM-1: failed t4 View.swift in 1.2s; reason: compile; detail: line1"
    );
}

#[test]
fn arm_policy_handles_ownership_start_wait_and_send_plans() {
    let start_plan = LiveDevicePolicy::probe(
        "live-device-arm-policy",
        &json!({"mode": "start_plan", "owned_flags": [true, false], "has_link": false}),
    )
    .expect("start plan");
    assert_eq!(start_plan["action"], "request_start");
    assert_eq!(start_plan["fresh"], true);

    let wait_fail = LiveDevicePolicy::probe(
        "live-device-arm-policy",
        &json!({
            "mode": "wait_verdict",
            "results": [
                {"name": "android emu", "result": "ready for app"},
                {"name": "ios sim", "result": "failed t1 (no files); reason: prepare"}
            ]
        }),
    )
    .expect("wait fail");
    assert_eq!(wait_fail["exit_code"], 4);

    let send_blocked = LiveDevicePolicy::probe(
        "live-device-arm-policy",
        &json!({"mode": "send_plan", "action": "stop", "link": null, "owned_names": []}),
    )
    .expect("send blocked");
    assert_eq!(send_blocked["allowed"], false);
    assert_eq!(send_blocked["exit_code"], 5);
}
