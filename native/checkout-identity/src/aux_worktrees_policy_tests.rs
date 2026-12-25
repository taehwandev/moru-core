use super::AuxWorktreesPolicy;
use serde_json::json;

#[test]
fn evaluates_owner_markers_archive_provenance_and_registry_settlement() {
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "marker",
                "project": "/repo",
                "run_id": "run-1",
                "is_absolute": true,
                "canonical_str_match": true,
                "is_resolved_same": true,
            })
        ),
        Some(json!({"valid": true}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "provenance",
                "sibling_ok": true,
                "owner_name": "owner",
                "source": "owner",
                "tip": "a".repeat(40),
            })
        ),
        Some(json!({"valid": true, "matched": true, "error": null}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "provenance",
                "sibling_ok": true,
                "owner_name": "owner",
                "source": "owner",
                "tip": "not-a-sha",
            })
        ),
        Some(json!({"valid": false, "matched": false, "error": "invalid archive provenance"}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "registry",
                "mode": "settled",
                "run_id": "done",
                "entries": [["done", "completed"], ["done", "completed"]],
            })
        ),
        Some(json!({"matched": false}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "registry",
                "mode": "settled",
                "run_id": "done",
                "entries": [["done", "cancelled"]],
            })
        ),
        Some(json!({"matched": true}))
    );
}

#[test]
fn classifies_porcelain_blocks_and_removal_guards() {
    let sha = "a".repeat(40);
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-guard-policy",
            &json!({
                "kind": "porcelain_block",
                "fields": ["worktree /repo/.moru/worktrees/base", format!("HEAD {sha}"), "detached"],
                "work_parent_matches": true,
                "only_matches": true,
                "work_is_dir": true,
                "work_resolved_same": true,
            })
        ),
        Some(json!({"candidate": true, "reason": "", "tip": sha}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-guard-policy",
            &json!({
                "kind": "porcelain_block",
                "fields": ["worktree /repo/.moru/worktrees/base", format!("HEAD {sha}"), "detached", "locked"],
                "work_parent_matches": true,
                "only_matches": true,
                "work_is_dir": true,
                "work_resolved_same": true,
            })
        ),
        Some(json!({"candidate": true, "reason": "locked, missing or unsafe path", "tip": null}))
    );
    let block = format!("worktree /repo/.moru/worktrees/base\0HEAD {sha}\0detached");
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-guard-policy",
            &json!({
                "kind": "removal_guard",
                "current_listing": format!("{block}\0\0"),
                "work_path": "/repo/.moru/worktrees/base",
                "expected_block": block,
                "identity_matches": true,
                "owner_matches": false,
                "status_dirty": false,
            })
        ),
        Some(json!({"reason": "owning run changed during inspection"}))
    );
}

#[test]
fn parses_lsof_cwd_and_validates_cli_and_reclaim_rows() {
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-cwd-policy",
            &json!({
                "kind": "parse_lsof",
                "returncode": 0,
                "stdout": "p123\nfcwd\nn/repo/.moru/worktrees/base\nnother\n",
                "stderr": "",
            })
        ),
        Some(json!({"ok": true, "error": null, "paths": ["/repo/.moru/worktrees/base"]}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-cwd-policy",
            &json!({
                "kind": "in_use",
                "work_parts": ["/", "repo", "wt"],
                "cwd_paths_parts": [["/", "repo", "wt", "sub"]],
            })
        ),
        Some(json!({"in_use": true}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-cli-policy",
            &json!({
                "kind": "validate_cli",
                "minimum_age": -1,
                "create": null,
                "dry_run": false,
                "has_owner_project": false,
                "has_run_id": false,
                "owner_running": null,
                "work_parent_matches": null,
                "work_resolved_same": null,
            })
        ),
        Some(json!({"valid": false, "error": "minimum age must be nonnegative"}))
    );
    assert_eq!(
        AuxWorktreesPolicy::probe(
            "aux-worktree-cli-policy",
            &json!({"kind": "reclaim_row", "path": "/repo/wt", "reason": "", "dry_run": true})
        ),
        Some(json!({"path": "/repo/wt", "removed": false, "kept": "eligible"}))
    );
}
