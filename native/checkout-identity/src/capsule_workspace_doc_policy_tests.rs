use super::*;
use serde_json::json;

#[test]
fn workspace_policy_classifies_writing_diff_and_non_git() {
    let ok = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "workspace_policy",
        "submode": "writing_diff",
        "returncode": 2,
        "stdout": "drafts/post.md:1: trailing whitespace.\n+hello  \n",
        "stderr": "",
        "is_writing": true,
    }))
    .unwrap();
    assert_eq!(ok["accept_hard_breaks"], json!(true));
    assert_eq!(ok["returncode"], json!(0));
    assert_eq!(ok["git_returncode"], json!(2));

    let bad_single_space = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "workspace_policy",
        "submode": "writing_diff",
        "returncode": 2,
        "stdout": "drafts/post.md:1: trailing whitespace.\n+hello \n",
        "stderr": "",
        "is_writing": true,
    }))
    .unwrap();
    assert_eq!(bad_single_space["accept_hard_breaks"], json!(false));
    assert_eq!(bad_single_space["returncode"], json!(2));

    let non_git = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "workspace_policy",
        "submode": "non_git_probe",
        "has_git_env": false,
        "has_dot_git": false,
        "probe_returncode": 128,
        "stderr_has_not_a_git_repo": true,
        "git_status_returncode": 128,
    }))
    .unwrap();
    assert_eq!(non_git, json!({"is_non_git": true, "review_only": true}));
}

#[test]
fn doc_drift_classify_evaluates_receipts_and_baseline_source() {
    let sha1 = "1".repeat(64);
    let sha2 = "2".repeat(64);
    let ok = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "doc_drift_classify",
        "submode": "evaluate_docs",
        "expected_paths": ["AGENTS.md"],
        "recorded": [{"path": "AGENTS.md", "size_bytes": 10, "sha256": sha1}],
        "observed": [{"path": "AGENTS.md", "available": true, "size_bytes": 12, "sha256": sha2}],
        "receipts": {
            "AGENTS.md": {
                "baseline_sha256": sha1,
                "final_sha256": sha2,
                "final_size_bytes": "12",
            }
        },
    }))
    .unwrap();
    assert_eq!(ok["failures"], json!([]));

    let mismatch = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "doc_drift_classify",
        "submode": "evaluate_docs",
        "expected_paths": ["AGENTS.md"],
        "recorded": [{"path": "OTHER.md", "size_bytes": 10, "sha256": sha1}],
        "observed": [],
        "receipts": {},
    }))
    .unwrap();
    assert_eq!(
        mismatch["failures"],
        json!(["execution capsule required-doc manifest does not match"])
    );

    let src = CapsuleWorkspaceDocPolicy::probe(&json!({
        "mode": "doc_drift_classify",
        "submode": "baseline_source",
        "snapshot_valid": false,
        "snapshot_route_matches": true,
        "snapshot_has_target": true,
        "capsule_valid": true,
        "capsule_route_matches": true,
        "capsule_preflight_sha_matches": true,
        "capsule_has_target": true,
    }))
    .unwrap();
    assert_eq!(src, json!({"source": "capsule"}));
}
