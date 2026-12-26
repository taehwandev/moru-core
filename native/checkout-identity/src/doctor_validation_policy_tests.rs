use super::*;
use serde_json::json;

#[test]
fn checks_agents_routing_block_and_resolves_markers() {
    let ok = DoctorValidationPolicy::probe(&json!({
        "mode": "check_agents_routing_block",
        "agents_md_present": true,
        "content": format!("head\n{MANAGED_BEGIN}\nbody\n{MANAGED_END}\n"),
    }))
    .unwrap();
    assert_eq!(
        ok,
        json!({"agents_md_present": true, "managed_routing_block": true})
    );

    let missing_end = DoctorValidationPolicy::probe(&json!({
        "mode": "check_agents_routing_block",
        "agents_md_present": true,
        "content": MANAGED_BEGIN,
    }))
    .unwrap();
    assert_eq!(missing_end["managed_routing_block"], json!(false));

    let resolved = DoctorValidationPolicy::probe(&json!({
        "mode": "resolve_markers",
        "partial_markers": {"python_packaged": true},
        "detected_markers": {
            "swift": false, "gradle": false, "rust": true, "go": false,
            "python_packaged": false, "python_scripts": true,
        },
    }))
    .unwrap();
    assert_eq!(resolved["markers"]["rust"], json!(true));
    assert_eq!(resolved["markers"]["python_packaged"], json!(true));
    assert_eq!(resolved["markers"]["python_scripts"], json!(false));
}

#[test]
fn validates_preview_batch_bounds_and_duplicate_scripts() {
    let markers = json!({
        "swift": false, "gradle": false, "rust": true, "go": false,
        "python_packaged": false, "python_scripts": false,
    });
    let valid = DoctorValidationPolicy::probe(&json!({
        "mode": "validate_preview_batch",
        "projects": ["/p1", "/p2"],
        "include_scripts": true,
        "reply": {
            "rows": [
                {"project": "/p1", "markers": markers, "scripts": [["test", "lint"]]},
                {"project": "/p2", "markers": markers, "scripts": [["dup", "dup"]]},
            ]
        },
    }))
    .unwrap();
    assert_eq!(
        valid,
        json!({"eligible": true, "valid": true, "valid_scripts_flags": [true, false]})
    );

    let single = DoctorValidationPolicy::probe(&json!({
        "mode": "validate_preview_batch",
        "projects": ["/p1"],
        "include_scripts": true,
        "reply": {"rows": []},
    }))
    .unwrap();
    assert_eq!(single["eligible"], json!(false));
}

#[test]
fn computes_repo_identity_key_and_parses_gitfile() {
    let ptr = DoctorValidationPolicy::probe(&json!({
        "mode": "repo_identity_key",
        "submode": "parse_gitfile",
        "first_line": "  gitdir: ../primary/.git/worktrees/linked  ",
    }))
    .unwrap();
    assert_eq!(
        ptr,
        json!({"valid": true, "raw_gitdir": "../primary/.git/worktrees/linked"})
    );

    let key = DoctorValidationPolicy::probe(&json!({
        "mode": "repo_identity_key",
        "submode": "key_from_identity",
        "resolved_project": "/ws/repo",
        "fast_common_dir": Value::Null,
        "git_returncode": 0,
        "git_stdout": "/ws/repo/.git\n",
    }))
    .unwrap();
    assert_eq!(key["identity"], json!("/ws/repo/.git"));
    assert_eq!(key["repository_key"].as_str().unwrap().len(), 24);
    assert_eq!(
        key["repository_key"],
        json!(sha256_prefix24("/ws/repo/.git"))
    );
}
