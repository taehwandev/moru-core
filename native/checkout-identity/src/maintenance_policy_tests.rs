use super::MaintenancePolicy;
use serde_json::json;

#[test]
fn cli_validate_handles_abbreviations_ambiguity_and_defaults() {
    let ok = MaintenancePolicy::probe(
        "maintenance-cli-validate",
        &json!({
            "argv": ["--project", "/tmp/moru", "--all-projects", "--dry", "--max-records=50"],
            "default_project": "/cwd",
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/moru");
    assert_eq!(ok["all_projects"], true);
    assert_eq!(ok["dry_run"], true);
    assert_eq!(ok["max_records"], 50);
    assert_eq!(ok["retention_seconds"], 2_592_000);

    let ambig = MaintenancePolicy::probe(
        "maintenance-cli-validate",
        &json!({"argv": ["--pro", "/tmp/moru"], "default_project": "/cwd"}),
    )
    .unwrap();
    assert_eq!(ambig["status"], "error");
    assert_eq!(ambig["error_kind"], "ambiguous_option");

    let reg = MaintenancePolicy::probe(
        "maintenance-cli-validate",
        &json!({"argv": ["--projects", "/tmp/reg.json"], "default_project": "/cwd"}),
    )
    .unwrap();
    assert_eq!(reg["status"], "ok");
    assert_eq!(reg["projects_registry"], "/tmp/reg.json");
}

#[test]
fn retention_options_and_sweep_admission_enforce_privacy_and_bounds() {
    let bad_opts = MaintenancePolicy::probe(
        "maintenance-retention-options",
        &json!({
            "stale_after_seconds": -1, "retention_seconds": 100,
            "orphan_after_seconds": 200, "max_records": -5,
            "dry_run": false, "all_projects": true, "curate_skills": true,
        }),
    )
    .unwrap();
    assert_eq!(bad_opts["valid"], false);
    assert_eq!(
        bad_opts["reasons"],
        json!(["negative_stale_after", "negative_max_records"])
    );
    assert_eq!(bad_opts["skill_curation_scope"], "batch_once");
    assert_eq!(bad_opts["evidence_orphan_within_retention"], false);

    let sweep = MaintenancePolicy::probe(
        "maintenance-checkout-sweep-admit",
        &json!({
            "entries": [
                {"path": "/home/Documents", "name": "Documents", "is_dir": true, "is_default_root": true,
                 "is_explicit_candidate": false, "is_worktree": false, "has_state_dir": true,
                 "has_run_registry": true, "has_runs_dir": true},
                {"path": "/src/node_modules", "name": "node_modules", "is_dir": true, "is_default_root": false,
                 "is_explicit_candidate": false, "is_worktree": false, "has_state_dir": true,
                 "has_run_registry": true, "has_runs_dir": true},
                {"path": "/src/app", "name": "app", "is_dir": true, "is_default_root": false,
                 "is_explicit_candidate": true, "is_worktree": false, "has_state_dir": true,
                 "has_run_registry": false, "has_runs_dir": false},
                {"path": "/src/app", "name": "app", "is_dir": true, "is_default_root": false,
                 "is_explicit_candidate": true, "is_worktree": false, "has_state_dir": true,
                 "has_run_registry": true, "has_runs_dir": true},
            ]
        }),
    )
    .unwrap();
    assert_eq!(sweep["admitted"], json!(["/src/app"]));
    assert_eq!(sweep["admitted_count"], 1);
    assert_eq!(sweep["skipped_count"], 3);
    assert_eq!(
        sweep["skipped"][0]["reason"],
        "privacy_protected_home_folder"
    );
    assert_eq!(sweep["skipped"][1]["reason"], "excluded_scan_name");
    assert_eq!(sweep["skipped"][2]["reason"], "duplicate_checkout");
}

#[test]
fn batch_summary_rolls_up_counts_and_exit_code() {
    let summary = MaintenancePolicy::probe(
        "maintenance-batch-summary",
        &json!({
            "dry_run": true,
            "projects": {
                "/ok": {
                    "dry_run": true, "settled_runs": 2, "pruned": {"runs": 3},
                    "pruned_run_evidence": {"removable": 4, "removable_bytes": 512},
                },
                "/err": {"error": "OSError"},
            }
        }),
    )
    .unwrap();
    assert_eq!(summary["checkout_count"], 2);
    assert_eq!(summary["succeeded_count"], 1);
    assert_eq!(summary["failed_count"], 1);
    assert_eq!(summary["total_settled_runs"], 2);
    assert_eq!(summary["total_pruned_runs"], 3);
    assert_eq!(summary["total_evidence_count"], 4);
    assert_eq!(summary["total_removable_bytes"], 512);
    assert_eq!(summary["exit_code"], 1);
    assert_eq!(summary["status"], "failed");
}
