use super::*;
use serde_json::json;

#[test]
fn plans_native_discovery_args_and_gates_python_backend() {
    let disabled = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "plan_native_discovery_args",
        "launcher_backend": "python",
        "native_declined": Value::Null,
        "binary_exists": true,
        "request": "fix",
        "cwd": "/ws",
        "max_depth": 2,
        "search_roots": [],
        "include_default_search_roots": false,
        "entry_runtime": "codex",
    }))
    .unwrap();
    assert_eq!(disabled, json!({"eligible": false, "argv_tail": []}));

    let ready = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "plan_native_discovery_args",
        "launcher_backend": "auto",
        "native_declined": Value::Null,
        "binary_exists": true,
        "request": "fix",
        "cwd": "/ws",
        "max_depth": 3,
        "search_roots": ["/s1"],
        "include_default_search_roots": true,
        "entry_runtime": "codex",
    }))
    .unwrap();
    assert_eq!(ready["eligible"], json!(true));
    assert_eq!(
        ready["argv_tail"],
        json!([
            "project-discover",
            "--native-probe",
            "--registry-stdin",
            "--request",
            "fix",
            "--cwd",
            "/ws",
            "--max-depth",
            "3",
            "--format",
            "json",
            "--search-root",
            "/s1",
            "--include-default-search-roots",
            "--entry-runtime",
            "codex"
        ])
    );
}

#[test]
fn validates_native_discovery_reply_and_rejects_mismatches() {
    let cand = json!({
        "path": "/ws/app", "confidence": 120, "reasons": ["registry"],
        "instruction_files": ["AGENTS.md"], "markers": [".git"],
        "sources": ["registry"], "aliases": ["app"],
    });
    let ok = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "validate_native_discovery_reply",
        "returncode": 0,
        "has_stderr": false,
        "entry_runtime_requested": true,
        "payload": {
            "status": "selected",
            "candidates": [cand],
            "selected_project": cand,
            "entry": {"moru": {}, "runtime_launch": {}},
        },
    }))
    .unwrap();
    assert_eq!(ok, json!({"valid": true}));

    let bad = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "validate_native_discovery_reply",
        "returncode": 0,
        "has_stderr": false,
        "entry_runtime_requested": true,
        "payload": {
            "status": "ambiguous",
            "candidates": [],
            "selected_project": Value::Null,
            "entry": {"moru": {}, "runtime_launch": Value::Null},
        },
    }))
    .unwrap();
    assert_eq!(bad, json!({"valid": false}));
}

#[test]
fn scores_merges_candidates_and_plans_scan_roots() {
    let scored = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "score_and_merge_candidate",
        "submode": "score",
        "base_score": 120,
        "instruction_files": ["AGENTS.md"],
        "markers": [".git", "Cargo.toml"],
    }))
    .unwrap();
    assert_eq!(scored, json!({"confidence": 155}));

    let merged = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "score_and_merge_candidate",
        "submode": "merge",
        "left": {
            "confidence": 65, "reasons": ["cwd"], "instruction_files": ["AGENTS.md"],
            "markers": [".git"], "sources": ["cwd"], "aliases": ["a"],
        },
        "right": {
            "confidence": 120, "reasons": ["registry", "cwd"], "instruction_files": ["CLAUDE.md"],
            "markers": [".git", "Cargo.toml"], "sources": ["registry"], "aliases": ["b", "a"],
        },
    }))
    .unwrap();
    assert_eq!(merged["confidence"], json!(120));
    assert_eq!(merged["reasons"], json!(["cwd", "registry"]));
    assert_eq!(merged["aliases"], json!(["a", "b"]));

    let roots = AgentEntryDiscoveryPolicy::probe(&json!({
        "mode": "plan_scan_roots",
        "registry_roots": ["/r1", "/r2"],
        "env_roots": ["/r2", "/e1"],
        "explicit_roots": ["/x1"],
        "default_roots": ["/d1", "/r1"],
        "include_defaults": true,
    }))
    .unwrap();
    assert_eq!(
        roots["scan_roots"],
        json!(["/r1", "/r2", "/e1", "/x1", "/d1"])
    );
}
