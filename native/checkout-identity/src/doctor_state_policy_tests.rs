use super::*;
use serde_json::json;

#[test]
fn classifies_global_state_host_config_and_optin() {
    let global = DoctorStatePolicy::probe(&json!({
        "mode": "classify_global_state",
        "resolved_path": "/home/u/.moru",
        "resolved_home": "/home/u",
        "resolved_global_state": "/home/u/.moru",
        "has_global_marker": false,
        "path_is_dir": true,
        "target_state_dir": "/home/u/.moru",
    }))
    .unwrap();
    assert_eq!(global["is_global"], json!(true));
    assert_eq!(global["is_project_state"], json!(false));
    assert!(global["project_scoped_error"]
        .as_str()
        .unwrap()
        .contains("global Moru Core install directory"));

    let host = DoctorStatePolicy::probe(&json!({
        "mode": "classify_host_and_optin",
        "resolved_path": "/home/u/.claude",
        "resolved_home": "/home/u",
        "has_dot_git": false,
        "has_project_state_dir": false,
        "opt_in_file_heads": ["# Moru Core bridge"],
    }))
    .unwrap();
    assert_eq!(
        host,
        json!({"is_host_config": true, "marks_moru_project": false})
    );

    let git_hidden = DoctorStatePolicy::probe(&json!({
        "mode": "classify_host_and_optin",
        "resolved_path": "/home/u/.dotfiles",
        "resolved_home": "/home/u",
        "has_dot_git": true,
        "has_project_state_dir": false,
        "opt_in_file_heads": ["# Moru managed repo"],
    }))
    .unwrap();
    assert_eq!(
        git_hidden,
        json!({"is_host_config": false, "marks_moru_project": true})
    );
}

#[test]
fn selects_nearest_git_root_and_enforces_user_store_guard() {
    let picked = DoctorStatePolicy::probe(&json!({
        "mode": "prefer_git_root",
        "candidates": [
            {"path": "/ws/repo/sub", "has_dot_git": false},
            {"path": "/ws/repo", "has_dot_git": true},
        ],
    }))
    .unwrap();
    assert_eq!(
        picked,
        json!({"selected_index": 1, "selected_path": "/ws/repo"})
    );

    let blocked = DoctorStatePolicy::probe(&json!({
        "mode": "user_store_write_guard",
        "state_home_env": "  ",
        "under_test_env": "",
        "running_unittest": true,
    }))
    .unwrap();
    assert_eq!(blocked["allowed"], json!(false));
    assert!(blocked["error"]
        .as_str()
        .unwrap()
        .contains("MORU_STATE_HOME"));

    let ok = DoctorStatePolicy::probe(&json!({
        "mode": "user_store_write_guard",
        "state_home_env": "/tmp/state",
        "under_test_env": "1",
        "running_unittest": true,
    }))
    .unwrap();
    assert_eq!(ok, json!({"allowed": true, "error": ""}));
}
