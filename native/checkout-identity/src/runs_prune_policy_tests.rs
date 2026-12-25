use super::RunsPrunePolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_defaults_prefixes_ambiguity_and_errors() {
    let ok = RunsPrunePolicy::probe(
        "runs-prune-cli-parse",
        &json!({
            "argv": ["--p", "/tmp/demo", "--kee=5", "--keep", "-1", "--ab=+0", "--or=-1", "--ap"]
        }),
    )
    .expect("valid cli");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/demo");
    assert_eq!(ok["keep"], -1);
    assert_eq!(ok["abandoned_after_seconds"], 0);
    assert_eq!(ok["orphan_after_seconds"], -1);
    assert_eq!(ok["apply"], true);

    let ambig = RunsPrunePolicy::probe("runs-prune-cli-parse", &json!({"argv": ["--a"]}))
        .expect("ambiguous --a");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--a");

    let bad_int = RunsPrunePolicy::probe(
        "runs-prune-cli-parse",
        &json!({"argv": ["--keep", "not-an-int"]}),
    )
    .expect("bad int");
    assert_eq!(bad_int["error_kind"], "invalid_int");
    assert_eq!(bad_int["error_detail"], "--keep");

    let help =
        RunsPrunePolicy::probe("runs-prune-cli-parse", &json!({"argv": ["-h"]})).expect("help");
    assert_eq!(help["status"], "help");
    assert_eq!(help["exit_code"], 0);

    let bad_apply =
        RunsPrunePolicy::probe("runs-prune-cli-parse", &json!({"argv": ["--apply=true"]}))
            .expect("inline apply");
    assert_eq!(bad_apply["error_kind"], "ignored_argument");
}

#[test]
fn classify_enforces_symlinks_human_names_active_runs_orphans_and_keep() {
    let run = |n: u8| format!("{n:032x}");
    let reply = RunsPrunePolicy::probe(
        "runs-prune-classify",
        &json!({
            "entries": [
                {"name": run(1), "is_dir": true, "is_symlink": false, "mtime": 100.0, "phase": "done"},
                {"name": run(2), "is_dir": true, "is_symlink": false, "mtime": 200.0, "phase": "done"},
                {"name": run(3), "is_dir": true, "is_symlink": false, "mtime": 50.0, "phase": "acting"},
                {"name": run(4), "is_dir": true, "is_symlink": false, "mtime": 50.0, "phase": ""},
                {"name": run(5), "is_dir": true, "is_symlink": false, "mtime": 50.0, "phase": "acting"},
                {"name": run(6), "is_dir": true, "is_symlink": true, "mtime": 10.0, "phase": "done"},
                {"name": "ship-notes", "is_dir": true, "is_symlink": false, "mtime": 10.0, "phase": "done"},
                {"name": run(7), "is_dir": true, "is_symlink": false, "mtime": 10.0, "phase": "done"}
            ],
            "registry_states": {
                run(1): "completed",
                run(2): "completed",
                run(3): "failed",
                run(4): "failed",
                run(7): "running"
            },
            "registry_uncertain": false,
            "protected": [],
            "keep": 1,
            "cutoff": 80.0,
            "orphan_cutoff": 80.0,
            "holding_states": ["running", "paused", "resuming", "claiming"],
            "settled_states": ["completed", "cancelled"],
            "finished_phases": ["done"],
            "run_id_length": 32
        }),
    )
    .expect("classify");
    assert_eq!(reply["finished"], json!([1, 0]));
    assert_eq!(reply["kept"], json!([1]));
    assert_eq!(reply["abandoned"], json!([2]));
    assert_eq!(reply["unfinished"], json!([3, 7]));
    assert_eq!(reply["orphaned"], json!([4]));
    assert_eq!(reply["unclassified"], json!([5, 6]));
    assert_eq!(reply["removable"], json!([0, 2, 4]));
}

#[test]
fn apply_guard_and_report_format_enforce_deletion_invariants() {
    let ok_id = format!("{:032x}", 1);
    let guard = RunsPrunePolicy::probe(
        "runs-prune-apply-guard",
        &json!({
            "is_removal_candidates": true,
            "run_id_length": 32,
            "candidates": [
                {"name": ok_id, "is_dir": true, "is_symlink": false, "in_live_removable": true, "has_observed_identity": true, "identity_matches": true, "observed_regular_bytes": 40},
                {"name": ok_id, "is_dir": true, "is_symlink": true, "in_live_removable": true, "has_observed_identity": true, "identity_matches": true, "observed_regular_bytes": 10},
                {"name": ok_id, "is_dir": true, "is_symlink": false, "in_live_removable": true, "has_observed_identity": true, "identity_matches": false, "observed_regular_bytes": 20},
                {"name": ok_id, "is_dir": true, "is_symlink": false, "in_live_removable": false, "has_observed_identity": true, "identity_matches": true, "observed_regular_bytes": 30}
            ]
        }),
    )
    .expect("guard");
    assert_eq!(guard["approved_indices"], json!([0]));
    assert_eq!(guard["expected_freed_bytes"], 40);
    assert_eq!(guard["all_approved"], false);
    assert_eq!(guard["skipped"][0]["reason"], "not_run_directory");
    assert_eq!(guard["skipped"][1]["reason"], "identity_changed");
    assert_eq!(guard["skipped"][2]["reason"], "not_in_live_removable");

    let report = RunsPrunePolicy::probe(
        "runs-prune-report-format",
        &json!({
            "mode": "report",
            "directory": "/tmp/.moru/runs",
            "finished_count": 2,
            "unfinished_count": 6,
            "abandoned_count": 0,
            "orphaned_count": 0,
            "unclassified_count": 1,
            "unclassified_bytes": 12,
            "kept_count": 1,
            "removable_count": 1,
            "unfinished_preview": [
                {"name": "r1", "phase": "acting"},
                {"name": "r2", "phase": ""},
                {"name": "r3", "phase": "blocked"},
                {"name": "r4", "phase": "paused"},
                {"name": "r5", "phase": "reviewing"},
                {"name": "r6", "phase": "scoped"}
            ],
            "removable_bytes": 99,
            "apply": true,
            "removed_count": 0
        }),
    )
    .expect("report");
    assert_eq!(report["exit_code"], 1);
    let lines = report["lines"].as_array().unwrap();
    assert!(lines.iter().any(|l| l == "    r2  phase=unreadable"));
    assert!(lines.iter().any(|l| l == "    ... and 1 more"));
    assert!(lines.iter().any(|l| l == "removed 0 run(s)"));
}
