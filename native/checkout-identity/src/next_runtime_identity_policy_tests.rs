use super::NextRuntimeIdentityPolicy;
use serde_json::json;

#[test]
fn detect_runtime_enforces_explicit_ancestor_and_child_precedence() {
    let explicit = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "detect_runtime",
        "ids": {"claude": "parent", "codex": "", "antigravity": "child-agy", "grok": "", "muse": ""},
        "muse_thread_id": "", "moru_ai_tool": " AGY ",
        "agy_marker": false, "codex_marker": false, "gemini_cli": false,
        "spill_tool_labels": [], "has_ancestor_context": true,
        "ancestor": "claude", "process_id": "pid-11-100",
        "grok_process_session": "", "agy_process_session": "",
    }))
    .unwrap();
    assert_eq!(explicit["runtime"], "antigravity");
    assert_eq!(explicit["session_id"], "child-agy");

    let anc_fallback = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "detect_runtime",
        "ids": {"claude": "parent", "codex": "", "antigravity": "", "grok": "", "muse": ""},
        "muse_thread_id": "", "moru_ai_tool": "agy",
        "agy_marker": false, "codex_marker": false, "gemini_cli": false,
        "spill_tool_labels": [], "has_ancestor_context": true,
        "ancestor": "antigravity", "process_id": "pid-22-200",
        "grok_process_session": "", "agy_process_session": "conv-1",
    }))
    .unwrap();
    assert_eq!(anc_fallback["runtime"], "antigravity");
    assert_eq!(anc_fallback["session_id"], "conv-1");

    let muse_thread = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "detect_runtime",
        "ids": {"claude": "parent", "codex": "", "antigravity": "", "grok": "", "muse": "m-sess"},
        "muse_thread_id": "m-thread", "moru_ai_tool": "",
        "agy_marker": false, "codex_marker": false, "gemini_cli": false,
        "spill_tool_labels": [], "has_ancestor_context": false,
        "ancestor": "", "process_id": "",
        "grok_process_session": "", "agy_process_session": "",
    }))
    .unwrap();
    assert_eq!(muse_thread["runtime"], "muse");
    assert_eq!(muse_thread["session_id"], "m-thread");
}

#[test]
fn sanitize_process_id_and_agy_active_selection_fail_closed() {
    let safe_grok = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "sanitize_process_id", "process_id": "../pid-1.2/x", "allow_dot": true,
    }))
    .unwrap();
    assert_eq!(safe_grok["safe"], "..pid-1.2x");

    let safe_agy = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "sanitize_process_id", "process_id": "../pid-1_2", "allow_dot": false,
    }))
    .unwrap();
    assert_eq!(safe_agy["safe"], "pid-1_2");

    let single = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "select_agy_active_session", "active_names": ["conv-1"],
    }))
    .unwrap();
    assert_eq!(single["session_id"], "conv-1");

    let ambig = NextRuntimeIdentityPolicy::probe(&json!({
        "kind": "select_agy_active_session", "active_names": ["conv-1", "conv-2"],
    }))
    .unwrap();
    assert_eq!(ambig["session_id"], "");
}
