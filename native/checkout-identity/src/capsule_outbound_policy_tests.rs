use super::*;
use serde_json::json;

#[test]
fn rejects_unknown_boundary_and_allows_safe_strings() {
    let denied = CapsuleOutboundPolicy::probe(&json!({
        "mode": "evaluate_strings",
        "boundary": "network",
        "strings": ["safe"],
    }))
    .unwrap();
    assert_eq!(denied["allowed"], json!(false));
    assert_eq!(denied["error_kind"], json!("unknown_boundary"));

    let ok = CapsuleOutboundPolicy::probe(&json!({
        "mode": "evaluate_strings",
        "boundary": "execution_capsule",
        "strings": ["schema_version", "ready", ".moru/runs/not-hex/continuation.json"],
    }))
    .unwrap();
    assert_eq!(ok["allowed"], json!(true));
    assert_eq!(ok["error_kind"], json!("ok"));
    assert_eq!(ok["failures"], json!([]));
}

#[test]
fn detects_schema_marker_and_packet_paths_without_echoing() {
    let run_id = "a".repeat(32);
    let win_path = format!(r"C:\ws\.moru\runs\{run_id}\continuation.json?v=1");
    let res = CapsuleOutboundPolicy::probe(&json!({
        "mode": "evaluate_strings",
        "boundary": "export",
        "strings": [win_path, "project_local_never_sync"],
    }))
    .unwrap();
    assert_eq!(res["allowed"], json!(false));
    assert_eq!(res["error_kind"], json!("denied"));
    assert_eq!(
        res["failures"],
        json!(["continuation_packet_path", "continuation_schema_marker"])
    );
    let msg = res["message"].as_str().unwrap();
    assert!(msg.starts_with("continuation outbound denied at export: "));
    assert!(!msg.contains(&run_id));
}

#[test]
fn inspect_json_walks_nested_keys_and_values() {
    let run_id = "0123456789abcdef0123456789abcdef";
    let res = CapsuleOutboundPolicy::probe(&json!({
        "mode": "inspect_json",
        "boundary": "artifact",
        "value": {
            "nested": [
                { format!("/proj/.moru/runs/{run_id}/continuation.json#frag"): 1 }
            ]
        },
    }))
    .unwrap();
    assert_eq!(res["allowed"], json!(false));
    assert_eq!(res["failures"], json!(["continuation_packet_path"]));

    let safe = CapsuleOutboundPolicy::probe(&json!({
        "mode": "inspect_json",
        "boundary": "artifact",
        "value": { "path": format!("/proj/.moru/runs/{run_id}/continuation.json.bak") },
    }))
    .unwrap();
    assert_eq!(safe["allowed"], json!(true));
}
