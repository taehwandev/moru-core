//! Unit tests for workflow_core_profile.

use super::*;
use std::fs;
use std::time::{SystemTime, UNIX_EPOCH};

fn tmp_dir(tag: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = env::temp_dir().join(format!("moru_core_prof_{tag}_{nanos}"));
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn marker_detection_respects_managed_block_and_git_boundary() {
    let root = tmp_dir("boundary");
    let parent = root.join("parent");
    fs::create_dir_all(&parent).unwrap();
    fs::write(
        parent.join("AGENTS.md"),
        format!("{MANAGED_ROUTING_BEGIN}\n<!-- moru-profile: core -->\n{MANAGED_ROUTING_END}\n"),
    )
    .unwrap();
    assert_eq!(
        WorkflowCoreProfile::detect_project_workflow_profile(Some(&parent)),
        Some("core")
    );
    assert_eq!(
        WorkflowCoreProfile::active_workflow_profile(Some("standard"), Some(&parent)),
        "standard"
    );

    let child = parent.join("child");
    fs::create_dir_all(child.join(".git")).unwrap();
    assert_eq!(
        WorkflowCoreProfile::detect_project_workflow_profile(Some(&child)),
        None
    );

    let prose = root.join("prose");
    fs::create_dir_all(prose.join(".git")).unwrap();
    fs::write(prose.join("AGENTS.md"), "# Doc\n<!-- moru-profile: core -->\n").unwrap();
    assert_eq!(
        WorkflowCoreProfile::detect_project_workflow_profile(Some(&prose)),
        None
    );

    let _ = fs::remove_dir_all(&root);
}

#[test]
fn core_tiers_and_compact_verdicts_match_contract() {
    assert_eq!(WorkflowCoreProfile::core_tier_for_command("analysis"), "lookup");
    assert_eq!(WorkflowCoreProfile::core_tier_for_command("commit"), "publish");
    assert_eq!(WorkflowCoreProfile::core_tier_for_command("feature"), "change");
    assert_eq!(WorkflowCoreProfile::core_automatic_gates("feature"), vec!["tests"]);
    assert_eq!(
        WorkflowCoreProfile::core_automatic_gates("cleanup"),
        vec!["source docs"]
    );
    assert!(WorkflowCoreProfile::core_automatic_gates("docs").is_empty());
    assert!(WorkflowCoreProfile::core_automatic_gates("commit").is_empty());

    let lines = WorkflowCoreProfile::compact_hook_lines(
        "start",
        true,
        &[
            "Route: feature gates=['tests']".into(),
            "Global lessons: noise".into(),
            "VibeGuard overall: Ready".into(),
        ],
    );
    let joined = lines.join("\n");
    assert!(joined.contains("VibeGuard overall: Ready"));
    assert!(joined.contains("STATUS: PASS"));
    assert!(!joined.contains("Global lessons"));
}
