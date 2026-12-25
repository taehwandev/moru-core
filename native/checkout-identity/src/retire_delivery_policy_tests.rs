use super::RetireDeliveryPolicy;
use serde_json::json;

#[test]
fn cli_validate_enforces_no_abbrev_mutual_exclusion_and_positionals() {
    let tip = "a".repeat(40);
    let ok = RetireDeliveryPolicy::probe(
        "retire-delivery-cli-validate",
        &json!({"argv": ["owner/fix/topic", &tip, "--local-only"]}),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["worktree"], json!(null));
    assert_eq!(ok["branch"], "owner/fix/topic");
    assert_eq!(ok["local_only"], true);

    let conflict = RetireDeliveryPolicy::probe(
        "retire-delivery-cli-validate",
        &json!({"argv": ["owner/fix/topic", &tip, "--local-only", "--delete-remote"]}),
    )
    .unwrap();
    assert_eq!(conflict["error_kind"], "mutually_exclusive_modes");

    let abbrev = RetireDeliveryPolicy::probe(
        "retire-delivery-cli-validate",
        &json!({"argv": ["owner/fix/topic", &tip, "--local"]}),
    )
    .unwrap();
    assert_eq!(abbrev["error_kind"], "unrecognized_arguments");
}

#[test]
fn target_validation_enforces_branch_units_tip_and_dirty_mode_rules() {
    let tip = "a".repeat(40);
    let perf_remote = RetireDeliveryPolicy::probe(
        "retire-delivery-validate-target",
        &json!({
            "branch": "owner/perf/fast", "tip": &tip,
            "delete_remote": true, "local_only": false, "integrate": false,
        }),
    )
    .unwrap();
    assert_eq!(perf_remote["allowed"], false);
    assert_eq!(perf_remote["error"], "expected owner/type/task branch");

    let perf_local = RetireDeliveryPolicy::probe(
        "retire-delivery-validate-target",
        &json!({
            "branch": "owner/perf/fast", "tip": &tip,
            "delete_remote": false, "local_only": true, "integrate": false,
            "base": "refs/heads/main", "primary_and_distinct_ok": true,
            "cwd_inside_work": false, "primary_dirty": true,
            "origin_url": "https://github.com/owner/repo.git",
        }),
    )
    .unwrap();
    assert_eq!(perf_local["allowed"], true);

    let dirty_integrate = RetireDeliveryPolicy::probe(
        "retire-delivery-validate-target",
        &json!({
            "branch": "owner/fix/t", "tip": &tip,
            "delete_remote": false, "local_only": false, "integrate": true,
            "base": "refs/heads/main", "primary_dirty": true,
        }),
    )
    .unwrap();
    assert_eq!(dirty_integrate["allowed"], false);
    assert_eq!(dirty_integrate["error"], "dirty integration checkout");

    let release_protected = RetireDeliveryPolicy::probe(
        "retire-delivery-validate-target",
        &json!({
            "branch": "release/fix/t", "tip": &tip,
            "delete_remote": false, "local_only": true, "integrate": false,
        }),
    )
    .unwrap();
    assert_eq!(release_protected["allowed"], false);
    assert_eq!(
        release_protected["error"],
        "protected branch or conflicting mode"
    );
}

#[test]
fn forge_remote_merge_error_and_registered_checkout_enforce_invariants() {
    let tip = "a".repeat(40);
    let forge_bad = RetireDeliveryPolicy::probe(
        "retire-delivery-forge-remote-policy",
        &json!({
            "mode": "forge_verify", "url": "https://github.com/owner/repo.git",
            "branch": "owner/fix/t", "target": "main", "tip": &tip,
            "gh_user": "other", "pulls": [],
        }),
    )
    .unwrap();
    assert_eq!(forge_bad["valid"], false);
    assert_eq!(forge_bad["error"], "branch owner mismatch");

    let remote_moved = RetireDeliveryPolicy::probe(
        "retire-delivery-forge-remote-policy",
        &json!({
            "mode": "remote_verify",
            "lines": [
                "ref: refs/heads/main\tHEAD",
                format!("{tip}\trefs/heads/main"),
                format!("{}\trefs/heads/owner/fix/t", "b".repeat(40)),
            ],
            "ref_name": "refs/heads/owner/fix/t", "base": "refs/heads/main", "tip": &tip,
        }),
    )
    .unwrap();
    assert_eq!(remote_moved["valid"], false);
    assert_eq!(remote_moved["error"], "remote branch moved");

    let lock_err = RetireDeliveryPolicy::probe(
        "retire-delivery-forge-remote-policy",
        &json!({
            "mode": "merge_error", "cmd0": "git", "cmd1": "merge", "merging": true,
            "stderr": "fatal: Unable to create '/private/.git/index.lock': File exists.",
        }),
    )
    .unwrap();
    assert!(lock_err["message"]
        .as_str()
        .unwrap()
        .contains("could not acquire .git/index.lock"));
    assert!(!lock_err["message"].as_str().unwrap().contains("private"));

    let lock_old = RetireDeliveryPolicy::probe(
        "retire-delivery-forge-remote-policy",
        &json!({
            "mode": "merge_error", "cmd0": "git", "cmd1": "merge", "merging": true,
            "stderr": "Unable to create '/private/.git/index.lock.old'",
        }),
    )
    .unwrap();
    assert_eq!(
        lock_old["message"],
        "git merge failed, inspect current state before retry"
    );

    let wt = RetireDeliveryPolicy::probe(
        "retire-delivery-registered-checkout",
        &json!({
            "blocks": [
                ["worktree /repo", format!("HEAD {tip}"), "branch refs/heads/main"],
                ["worktree /task", format!("HEAD {tip}"), "branch refs/heads/owner/fix/t"],
            ],
            "root": "/repo", "branch": "owner/fix/t", "tip": &tip,
        }),
    )
    .unwrap();
    assert_eq!(wt["valid"], true);
    assert_eq!(wt["worktree"], "/task");
}
