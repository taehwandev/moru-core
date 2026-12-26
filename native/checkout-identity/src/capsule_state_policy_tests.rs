use super::*;
use serde_json::json;

#[test]
fn git_state_epoch_classifies_reuse_and_capture() {
    let sha_a = "a".repeat(64);
    let sha_b = "b".repeat(64);
    let rec = json!({
        "head": "abc123",
        "worktree_fingerprint": sha_a,
        "worktree_signature": sha_b,
    });
    let reuse = CapsuleStatePolicy::probe(&json!({
        "mode": "git_state_epoch",
        "recorded": rec,
        "has_strong": false,
        "observed_head": "abc123",
        "observed_signature": sha_b,
    }))
    .unwrap();
    assert_eq!(
        reuse,
        json!({"recorded_reusable": true, "action": "reuse_recorded"})
    );

    let strong = CapsuleStatePolicy::probe(&json!({
        "mode": "git_state_epoch",
        "recorded": Value::Null,
        "has_strong": true,
        "observed_head": "abc123",
        "observed_signature": sha_b,
    }))
    .unwrap();
    assert_eq!(
        strong,
        json!({"recorded_reusable": false, "action": "reuse_strong"})
    );

    let cap = CapsuleStatePolicy::probe(&json!({
        "mode": "git_state_epoch",
        "recorded": {"head": "abc123", "worktree_fingerprint": "short", "worktree_signature": sha_b},
        "has_strong": false,
        "observed_head": Value::Null,
        "observed_signature": Value::Null,
    }))
    .unwrap();
    assert_eq!(
        cap,
        json!({"recorded_reusable": false, "action": "capture"})
    );
}

#[test]
fn root_capture_plan_dedupes_shared_roots_and_splits_mixed_roots() {
    let shared = CapsuleStatePolicy::probe(&json!({
        "mode": "root_capture_plan",
        "same_path": false,
        "project_is_git": true,
        "rules_is_git": true,
        "same_git_root": true,
        "records_equal": false,
        "project_paths": [" src/a.py ", "", "  ", "src/b.py"],
    }))
    .unwrap();
    assert_eq!(
        shared,
        json!({
            "normalized_paths": ["src/a.py", "src/b.py"],
            "strategy": "shared_git",
            "shared_record_mode": "none",
            "project_kind": "git",
            "rules_kind": "git",
        })
    );

    let split = CapsuleStatePolicy::probe(&json!({
        "mode": "root_capture_plan",
        "same_path": false,
        "project_is_git": false,
        "rules_is_git": true,
        "same_git_root": false,
        "records_equal": false,
        "project_paths": Value::Null,
    }))
    .unwrap();
    assert_eq!(split["strategy"], json!("split"));
    assert_eq!(split["project_kind"], json!("directory"));
    assert_eq!(split["rules_kind"], json!("git"));
}

#[test]
fn native_io_admit_and_directory_state_admit_fail_closed() {
    let err = CapsuleStatePolicy::probe(&json!({
        "mode": "native_io_admit",
        "submode": "write_reply",
        "operation": "capsule-replace",
        "reply": {"errno": 13},
    }))
    .unwrap();
    assert_eq!(err, json!({"outcome": "errno", "errno": 13}));

    let bad_extra = CapsuleStatePolicy::probe(&json!({
        "mode": "native_io_admit",
        "submode": "write_reply",
        "operation": "capsule-refresh",
        "reply": {"errno": Value::Null, "record": "not-dict"},
    }))
    .unwrap();
    assert_eq!(
        bad_extra,
        json!({"outcome": "indeterminate", "errno": Value::Null})
    );

    let check_bad = CapsuleStatePolicy::probe(&json!({
        "mode": "native_io_admit",
        "submode": "check_reply",
        "reply": {"capsule": "/c", "reasons": ["drift"], "reusable": true},
    }))
    .unwrap();
    assert_eq!(check_bad, json!({"accept": false}));

    let sha = "c".repeat(64);
    let dir_use = CapsuleStatePolicy::probe(&json!({
        "mode": "directory_state_admit",
        "recorded": Value::Null,
        "native_reply": {
            "state": {
                "head": DIRECTORY_STATE_HEAD,
                "worktree_fingerprint": sha,
                "worktree_signature": sha,
            }
        },
    }))
    .unwrap();
    assert_eq!(
        dir_use,
        json!({"recorded_reusable": false, "native_action": "use_native_state"})
    );
}
