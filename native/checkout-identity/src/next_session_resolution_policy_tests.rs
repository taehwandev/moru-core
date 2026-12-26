use super::NextSessionResolutionPolicy;
use serde_json::json;

#[test]
fn cli_scope_admit_protects_strict_native_ids_and_normalizes_agy() {
    let blocked = NextSessionResolutionPolicy::probe(&json!({
        "kind": "cli_scope_admit",
        "session_id": "cli-1", "requested_runtime": "claude",
        "detected_runtime": "codex", "native_session_id": "codex-1",
    }))
    .unwrap();
    assert_eq!(blocked["apply"], false);

    let allowed = NextSessionResolutionPolicy::probe(&json!({
        "kind": "cli_scope_admit",
        "session_id": "cli-1", "requested_runtime": " AGY ",
        "detected_runtime": "", "native_session_id": "",
    }))
    .unwrap();
    assert_eq!(allowed["apply"], true);
    assert_eq!(allowed["runtime"], "antigravity");
    assert_eq!(allowed["session_id"], "cli-1");
}

#[test]
fn select_followup_and_superseded_paused_preserve_tie_and_owner_rules() {
    let completed = NextSessionResolutionPolicy::probe(&json!({
        "kind": "select_followup",
        "paused_states": ["interrupted", "blocked"],
        "matches": [
            {"state": "completed", "owner_matches": false, "mtime": 100.0},
            {"state": "completed", "owner_matches": false, "mtime": 200.0},
        ],
    }))
    .unwrap();
    assert_eq!(completed["status"], "completed");
    assert_eq!(completed["selected_index"], 1);

    let blocked = NextSessionResolutionPolicy::probe(&json!({
        "kind": "select_followup",
        "paused_states": ["interrupted", "blocked"],
        "matches": [
            {"state": "running", "owner_matches": true, "mtime": 100.0},
            {"state": "running", "owner_matches": false, "mtime": 200.0},
            {"state": "completed", "owner_matches": false, "mtime": 300.0},
        ],
    }))
    .unwrap();
    assert_eq!(blocked["status"], "blocked");

    let superseded = NextSessionResolutionPolicy::probe(&json!({
        "kind": "select_superseded_paused",
        "finished": [
            {"run_id": "later_a", "started_at": "2026-01-03"},
            {"run_id": "later_b", "started_at": "2026-01-03"},
        ],
        "paused": [
            {"run_id": "old", "updated_at": "2026-01-02"},
            {"run_id": "newer", "updated_at": "2026-01-04"},
        ],
    }))
    .unwrap();
    assert_eq!(superseded["superseded_by"], "later_a");
    assert_eq!(superseded["paused_indexes"], json!([0]));
}

#[test]
fn continuation_path_and_marker_validate_hex_run_id_and_sanitize() {
    let ok = NextSessionResolutionPolicy::probe(&json!({
        "kind": "continuation_path_and_marker",
        "subkind": "continuation_rel_parts",
        "parts": ["0123456789abcdef0123456789abcdef", "preflight.json"],
    }))
    .unwrap();
    assert_eq!(ok["eligible"], true);

    let bad = NextSessionResolutionPolicy::probe(&json!({
        "kind": "continuation_path_and_marker",
        "subkind": "continuation_rel_parts",
        "parts": ["not-an-opaque-run", "preflight.json"],
    }))
    .unwrap();
    assert_eq!(bad["eligible"], false);

    let marker = NextSessionResolutionPolicy::probe(&json!({
        "kind": "continuation_path_and_marker",
        "subkind": "close_marker_name",
        "session_id": "../sess_1-a",
        "suffix": ".settled",
    }))
    .unwrap();
    assert_eq!(marker["marker_name"], "sess_1-a.settled");
}
