use super::WatchdogOwnerPolicy;
use serde_json::json;

#[test]
fn runtime_name_and_proc_stat_parsing_handle_platform_variants_and_parens() {
    for (name, expected) in [
        ("agy-real", "antigravity"),
        ("grok-macos-aarch64", "grok"),
        ("muse-bin-darwin", "muse"),
        ("claude", "claude"),
        ("bash", ""),
    ] {
        let res =
            WatchdogOwnerPolicy::probe(&json!({"kind": "runtime_name", "name": name})).unwrap();
        assert_eq!(res["runtime"], expected);
    }

    let stat = "44001 (python (worker)) S 44002 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 987654 0";
    let parsed =
        WatchdogOwnerPolicy::probe(&json!({"kind": "parse_proc_stat", "stat": stat})).unwrap();
    assert_eq!(parsed["valid"], true);
    assert_eq!(parsed["name"], "python (worker)");
    assert_eq!(parsed["ppid"], 44002);
    assert_eq!(parsed["start_token"], "987654");
}

#[test]
fn select_anchor_prefers_runtime_leader_then_ancestor_then_launcher() {
    let detached = WatchdogOwnerPolicy::probe(&json!({
        "kind": "select_anchor",
        "session_leader": 200, "leader_name": "agy-real",
        "ancestors": [], "launcher_pid": 100,
    }))
    .unwrap();
    assert_eq!(detached["anchor_pid"], 200);
    assert_eq!(detached["reason"], "runtime_leader");

    let nested = WatchdogOwnerPolicy::probe(&json!({
        "kind": "select_anchor",
        "session_leader": 300, "leader_name": "zsh",
        "ancestors": [{"pid": 200, "name": "agy-real"}, {"pid": 100, "name": "node"}],
        "launcher_pid": 100,
    }))
    .unwrap();
    assert_eq!(nested["anchor_pid"], 200);
    assert_eq!(nested["reason"], "runtime_ancestor");

    let launcher = WatchdogOwnerPolicy::probe(&json!({
        "kind": "select_anchor",
        "session_leader": 200, "leader_name": "bash",
        "ancestors": [], "launcher_pid": 100,
    }))
    .unwrap();
    assert_eq!(launcher["anchor_pid"], 100);
    assert_eq!(launcher["reason"], "launcher");

    let unavailable = WatchdogOwnerPolicy::probe(&json!({
        "kind": "select_anchor",
        "session_leader": 200, "leader_name": "bash",
        "ancestors": [], "launcher_pid": 0,
    }))
    .unwrap();
    assert_eq!(unavailable["anchor_pid"], 0);
    assert_eq!(unavailable["reason"], "unavailable");
}

#[test]
fn evaluate_liveness_handles_dead_reused_unrecorded_and_non_posix() {
    let reused = WatchdogOwnerPolicy::probe(&json!({
        "kind": "evaluate_liveness", "is_posix": true,
        "owner": {"pid": 43001, "start_token": "recorded"},
        "pid_exists": true, "current_start_token": "reused",
    }))
    .unwrap();
    assert_eq!(reused["gone"], true);
    assert_eq!(reused["death_proven"], true);
    assert_eq!(reused["reason"], "pid_reused");

    let unverified = WatchdogOwnerPolicy::probe(&json!({
        "kind": "evaluate_liveness", "is_posix": true,
        "owner": {"pid": 43001, "start_token": "recorded"},
        "pid_exists": true, "current_start_token": "",
    }))
    .unwrap();
    assert_eq!(unverified["gone"], false);
    assert_eq!(unverified["death_proven"], false);

    let non_posix = WatchdogOwnerPolicy::probe(&json!({
        "kind": "evaluate_liveness", "is_posix": false,
        "owner": {"pid": 43001, "start_token": "recorded"},
        "pid_exists": false, "current_start_token": "",
    }))
    .unwrap();
    assert_eq!(non_posix["gone"], true);
    assert_eq!(non_posix["death_proven"], false);
}
