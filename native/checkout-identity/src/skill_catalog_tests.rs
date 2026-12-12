//! owner: unit tests for native canonical skill catalog and doc-path IDs.
//! allowed imports: parent SkillCatalog, std temp fs/symlinks, JSON.
//! forbidden imports: production state paths, network, subprocesses.
//! callers/tests: skill_catalog.rs cfg(test) module.
//! verification: rules/project roots, .moru/runs pruning, symlink escapes, doc paths.
use super::*;
use std::os::unix::fs::symlink;
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn temp_workspace() -> (PathBuf, PathBuf, PathBuf) {
    let id = COUNTER.fetch_add(1, Ordering::Relaxed);
    let base = std::env::temp_dir().join(format!(
        "moru-skill-catalog-test-{}-{id}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&base);
    let project = base.join("project");
    let rules = base.join("rules");
    fs::create_dir_all(&project).unwrap();
    fs::create_dir_all(&rules).unwrap();
    (base, project, rules)
}

fn write_skill(dir: &Path) {
    fs::create_dir_all(dir).unwrap();
    fs::write(dir.join("SKILL.md"), "# Skill\n").unwrap();
}

#[test]
fn canonical_discovers_rules_and_project_roots_and_prunes_run_state() {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    write_skill(&rules.join(".moru/skills/tracked-skill"));
    write_skill(&rules.join(".moru/runs/r1/common/skills/run-copy"));
    write_skill(&project.join(".agent/skills/editor-qa"));
    write_skill(&project.join(".agents/shared/llm-skills/house-style"));
    write_skill(&project.join("docs/skills/arbitrary"));
    fs::create_dir_all(project.join(".agent/skills/not-a-document/SKILL.md")).unwrap();

    let result = SkillCatalog::canonical(&json!({
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
    }))
    .unwrap();
    assert_eq!(
        result["ids"],
        json!(["editor_qa", "house_style", "refactoring", "tracked_skill"])
    );
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn symlink_escapes_are_rejected() {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    let external = base.join("external");
    write_skill(&external.join("escaped-root"));
    fs::create_dir_all(project.join(".codex")).unwrap();
    symlink(&external, project.join(".codex/skills")).unwrap();
    let agent_skills = project.join(".agent/skills");
    fs::create_dir_all(&agent_skills).unwrap();
    symlink(
        external.join("escaped-root"),
        agent_skills.join("escaped-dir"),
    )
    .unwrap();
    fs::create_dir_all(agent_skills.join("escaped-file")).unwrap();
    symlink(
        external.join("escaped-root/SKILL.md"),
        agent_skills.join("escaped-file/SKILL.md"),
    )
    .unwrap();

    let result = SkillCatalog::canonical(&json!({
        "project": project.to_str().unwrap(),
        "rules": rules.to_str().unwrap(),
    }))
    .unwrap();
    assert_eq!(result["ids"], json!(["refactoring"]));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn doc_paths_normalize_containers_aliases_and_windows_separators() {
    let result = SkillCatalog::doc_paths(&json!({
        "paths": [
            "workflows/skills/agent-task-lifecycle/SKILL.md",
            "workflows/skills/agent-task-lifecycle/references/current-guidance.md",
            ".agents/shared/llm-skills/house-style/references/deep/note.md",
            "common/skills/outer/references/skills/inner.md",
            "workflows\\skills\\small-change\\SKILL.md",
            "AGENTS.md",
            "skills/SKILL.md"
        ]
    }))
    .unwrap();
    assert_eq!(
        result["ids"],
        json!([
            "agent_operating_skill",
            "agent_task_lifecycle",
            "house_style",
            "outer"
        ])
    );
}

fn route_catalog(paths: Value) -> Option<Value> {
    let (base, project, rules) = temp_workspace();
    write_skill(&rules.join("common/skills/refactoring"));
    write_skill(&project.join(".agents/shared/llm-skills/house-style"));
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "paths": paths,
    }));
    let _ = fs::remove_dir_all(&base);
    result
}

#[test]
fn loaded_reference_does_not_load_every_registered_skill() {
    let result = route_catalog(json!(["common/skills/refactoring/references/cleanup.md"])).unwrap();
    assert_eq!(result["ids"], json!(["house_style", "refactoring"]));
    assert_eq!(result["loaded"], json!(["refactoring"]));
}

#[test]
fn route_entry_cannot_register_an_arbitrary_project_skill() {
    let (base, project, rules) = temp_workspace();
    write_skill(&project.join("docs/skills/arbitrary"));
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "paths": ["docs/skills/arbitrary/SKILL.md"]
    }));
    assert_eq!(result, Some(json!({"ids": [], "loaded": ["arbitrary"]})));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn nested_references_deduplicate_under_the_first_skill_container() {
    let result = route_catalog(json!([
        ".agents/shared/llm-skills/house-style/SKILL.md",
        ".agents/shared/llm-skills/house-style/references/skills/refactoring/note.md"
    ]))
    .unwrap();
    assert_eq!(result["loaded"], json!(["house_style"]));
}

#[test]
fn windows_manifest_matches_project_local_bundle() {
    let result = route_catalog(json!([r".agents\shared\llm-skills\house-style\SKILL.md"])).unwrap();
    assert_eq!(result["loaded"], json!(["house_style"]));
}

#[test]
fn legacy_route_alias_and_current_document_share_one_id() {
    let result = route_catalog(json!([
        "workflows/skills/small-change/SKILL.md",
        "common/skills/agent-operating-skill/references/small-change.md"
    ]))
    .unwrap();
    assert_eq!(result["loaded"], json!(["agent_operating_skill"]));
}

#[test]
fn ordinary_docs_and_bad_slugs_do_not_imply_loaded_skills() {
    let result =
        route_catalog(json!(["AGENTS.md", "skills/SKILL.md", "skills/../note.md"])).unwrap();
    assert_eq!(result["loaded"], json!([]));
}

#[test]
fn explicit_empty_manifest_still_returns_a_catalog() {
    let result = route_catalog(json!([])).unwrap();
    assert_eq!(
        result,
        json!({"ids": ["house_style", "refactoring"], "loaded": []})
    );
}

#[test]
fn omitted_manifest_keeps_the_original_envelope() {
    let (base, project, rules) = temp_workspace();
    let result = SkillCatalog::canonical(&json!({
        "project": project, "rules": rules, "loaded": ["forged"]
    }));
    assert_eq!(result, Some(json!({"ids": []})));
    let _ = fs::remove_dir_all(&base);
}

#[test]
fn malformed_manifest_declines_the_whole_request() {
    for paths in [
        json!(null),
        json!("docs"),
        json!(["skills/known/SKILL.md", 0]),
    ] {
        assert!(route_catalog(paths).is_none());
    }
}

#[test]
fn supplying_a_manifest_does_not_admit_relative_roots() {
    for (project, rules) in [("relative", "/rules"), ("/project", "relative")] {
        assert!(SkillCatalog::canonical(&json!({
            "project": project, "rules": rules, "paths": ["skills/known/SKILL.md"]
        }))
        .is_none());
    }
}
