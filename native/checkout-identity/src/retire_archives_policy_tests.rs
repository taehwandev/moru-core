use super::RetireArchivesPolicy;
use serde_json::json;

#[test]
fn cli_validate_enforces_no_abbrev_and_negative_age_clamping() {
    let ok = RetireArchivesPolicy::probe(
        "retire-archives-cli-validate",
        &json!({
            "argv": ["/tmp/repo", "--discard", "item-a", "--discard=item-b", "--minimum-age", "-5", "--dry-run"]
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/repo");
    assert_eq!(ok["discard"], json!(["item-a", "item-b"]));
    assert_eq!(ok["minimum_age"], -5);
    assert_eq!(ok["effective_minimum_age"], 0);
    assert_eq!(ok["dry_run"], true);

    let abbrev = RetireArchivesPolicy::probe(
        "retire-archives-cli-validate",
        &json!({"argv": ["/tmp/repo", "--dry"]}),
    )
    .unwrap();
    assert_eq!(abbrev["status"], "error");
    assert_eq!(abbrev["error_kind"], "unrecognized_arguments");

    let missing = RetireArchivesPolicy::probe(
        "retire-archives-cli-validate",
        &json!({"argv": ["--dry-run"]}),
    )
    .unwrap();
    assert_eq!(missing["error_kind"], "missing_required");
}

#[test]
fn classify_item_protects_receipts_recent_and_unapproved_discards() {
    let receipt = RetireArchivesPolicy::probe(
        "retire-archives-classify-item",
        &json!({
            "path_resolved_matches": true, "has_link_or_special": false,
            "file_names": ["moru-checkout-retirement.ndjson"], "in_discard": true,
            "owner_named_discard": true, "age_seconds": 99999, "minimum_age": 0,
            "base": "refs/remotes/origin/main", "is_dir": true,
            "top_entry_names": ["moru-checkout-retirement.ndjson"], "proof": "ignored",
        }),
    )
    .unwrap();
    assert_eq!(receipt["eligible"], false);
    assert_eq!(receipt["kept"], "holds a deletion receipt");

    let unapproved_discard = RetireArchivesPolicy::probe(
        "retire-archives-classify-item",
        &json!({
            "path_resolved_matches": true, "has_link_or_special": false,
            "file_names": ["draft.txt"], "in_discard": true, "owner_named_discard": false,
            "age_seconds": 99999, "minimum_age": 0, "base": "refs/remotes/origin/main",
            "is_dir": true, "top_entry_names": ["draft.txt"], "proof": null,
        }),
    )
    .unwrap();
    assert_eq!(
        unapproved_discard["kept"],
        "no owner message names this item"
    );

    let runtime = RetireArchivesPolicy::probe(
        "retire-archives-classify-item",
        &json!({
            "path_resolved_matches": true, "has_link_or_special": false,
            "file_names": ["retired-checkout.json", "run-registry.json"], "in_discard": false,
            "owner_named_discard": false, "age_seconds": 90000, "minimum_age": 86400,
            "base": "refs/remotes/origin/main", "is_dir": true,
            "top_entry_names": ["retired-checkout.json", "run-registry.json"],
            "proof": "checkout commit on refs/remotes/origin/main: ancestor",
        }),
    )
    .unwrap();
    assert_eq!(runtime["eligible"], true);
    assert_eq!(runtime["runtime_only"], true);
    assert_eq!(runtime["mode"], "runtime");
}

#[test]
fn runtime_proof_and_report_projection_enforce_safety_invariants() {
    let active_wt = RetireArchivesPolicy::probe(
        "retire-archives-runtime-proof",
        &json!({
            "item_name": "task-abcdefgh", "base": "refs/remotes/origin/main",
            "provenance": {"source": "task", "tip": "abc"},
            "worktree_listing": "worktree /tmp/repo\nworktree /tmp/repo/.moru/worktrees/task\n",
            "run_states": ["completed"], "integration_found": "ancestor",
            "retirement_log_lines": null,
        }),
    )
    .unwrap();
    assert_eq!(active_wt["eligible"], false);
    assert_eq!(active_wt["reason"], "worktree_still_active");

    let log_ok = RetireArchivesPolicy::probe(
        "retire-archives-runtime-proof",
        &json!({
            "item_name": "task-abcdefgh", "base": "refs/remotes/origin/main",
            "provenance": null, "worktree_listing": "worktree /tmp/repo\n",
            "run_states": ["completed", "cancelled"], "integration_found": null,
            "retirement_log_lines": [
                "{\"path\":\"/tmp/repo/.moru/worktrees/task\",\"reason\":\"HQ landed checkout\"}"
            ],
        }),
    )
    .unwrap();
    assert_eq!(log_ok["eligible"], true);
    assert_eq!(log_ok["proof"], "retirement log: HQ landed checkout");

    let bad_report = RetireArchivesPolicy::probe(
        "retire-archives-project-report",
        &json!({"rows": [{"path": "/a", "removed": true, "proof": "", "kept": "recent"}]}),
    )
    .unwrap();
    assert_eq!(bad_report["valid"], false);

    let dry_run_report = RetireArchivesPolicy::probe(
        "retire-archives-project-report",
        &json!({
            "rows": [
                {"path": "/a", "removed": false, "proof": "every file is on refs/remotes/origin/main", "kept": ""},
                {"path": "/b", "removed": false, "proof": "", "kept": "recent"},
            ]
        }),
    )
    .unwrap();
    assert_eq!(dry_run_report["valid"], true);
    assert_eq!(dry_run_report["eligible_count"], 1);
    assert_eq!(dry_run_report["removed_count"], 0);
    assert_eq!(dry_run_report["kept_count"], 1);
}
